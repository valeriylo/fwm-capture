from __future__ import annotations

import io
import logging
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image

from services.dark_current.correction import subtract_dark

from tis_camera.binning import SensorBinning
from tis_camera.ic4_backend import apply_capture_settings, image_buffer_to_bytes, _snap_timeout_ms
from tis_camera.modes import fps_from_mode_string
from tis_camera.roi import SensorRoi

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .manager import CameraManager

# Enough buffers to ride out a slow JPEG encode or a lock held by a status call.
ARAVIS_PREVIEW_BUFFERS = 16
# The browser cannot show more than this usefully; extra frames are skipped.
PREVIEW_MAX_ENCODE_FPS = 30


def _mono8_from_buffer(data: bytes, width: int, height: int, pitch: int) -> np.ndarray:
    row_bytes = width
    if pitch <= row_bytes:
        return np.frombuffer(data, dtype=np.uint8, count=width * height).reshape(height, width)

    frame = np.empty((height, width), dtype=np.uint8)
    for row in range(height):
        start = row * pitch
        frame[row] = np.frombuffer(data[start : start + row_bytes], dtype=np.uint8)
    return frame


def _native_mono_frame(data: bytes, width: int, height: int, pitch: int, pixel_format: str) -> np.ndarray:
    """Keep a read-only view of the original camera bytes, including row stride."""
    normalized = pixel_format.strip().lower()
    if normalized not in {"mono8", "8", "mono16", "16"}:
        raise ValueError("Calibration requires Mono8 or Mono16 camera data")
    dtype = np.dtype(np.uint16 if normalized in {"mono16", "16"} else np.uint8)
    row_bytes = width * dtype.itemsize
    pitch = pitch if pitch > 0 else row_bytes
    if width <= 0 or height <= 0 or pitch < row_bytes:
        raise ValueError("Invalid raw camera frame geometry")
    data = bytes(data)
    if len(data) < (height - 1) * pitch + row_bytes:
        raise ValueError("Incomplete raw camera frame")
    return np.ndarray((height, width), dtype=dtype, buffer=data, strides=(pitch, dtype.itemsize))


def _raw_bytes_to_jpeg(
    data: bytes,
    width: int,
    height: int,
    pitch: int,
    pixel_format: str,
    quality: int,
    statistics: dict | None = None,
    statistics_rows: tuple[int, int] | None = None,
    dark_mean: np.ndarray | None = None,
) -> bytes:
    normalized = pixel_format.strip().lower()
    arr = _native_mono_frame(data, width, height, pitch, pixel_format)
    corrected = subtract_dark(arr, dark_mean) if dark_mean is not None else None
    signal = corrected if corrected is not None else arr
    if statistics is not None:
        measured = signal
        raw_region = arr
        if statistics_rows is not None:
            y_start, y_end = statistics_rows
            measured = signal[y_start:y_end] if 0 <= y_start < y_end <= height else signal[:0]
            raw_region = arr[y_start:y_end] if 0 <= y_start < y_end <= height else arr[:0]
            statistics.update(roi_y_start=y_start, roi_y_end=y_end)
        scalar = float if corrected is not None else int
        statistics.update(
            min=scalar(measured.min()) if measured.size else None,
            max=scalar(measured.max()) if measured.size else None,
            bit_depth=16 if normalized in {"mono16", "16"} else 8,
            frame_height=height,
        )
        if corrected is not None:
            # Subtraction cannot recover a detector sample which already clipped.
            statistics.update(raw_max=int(raw_region.max()) if raw_region.size else None,
                              raw_near_clipped_pixels=int(np.count_nonzero(
                                  raw_region >= np.ceil(.99 * np.iinfo(arr.dtype).max))))
    if corrected is not None:
        if arr.dtype.itemsize == 2:
            corrected /= 256
        arr8 = corrected.astype(np.uint8)
    else:
        arr8 = (arr >> 8).astype(np.uint8) if normalized in {"mono16", "16"} else arr
    buffer = io.BytesIO()
    Image.fromarray(arr8, mode="L").save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def _frame_to_jpeg(
    image,
    quality: int = 80,
    statistics: dict | None = None,
    statistics_rows: tuple[int, int] | None = None,
) -> bytes:
    data = image_buffer_to_bytes(image)
    width = image.image_type.width
    height = image.image_type.height
    pitch = image.pitch
    pixel_format = image.image_type.pixel_format.name
    return _raw_bytes_to_jpeg(data, width, height, pitch, pixel_format, quality, statistics, statistics_rows)


@dataclass(frozen=True)
class _PreviewSettings:
    mode: str | None = None
    pixel_format: str = "mono8"
    max_fps: int = 60
    jpeg_quality: int = 80
    roi: SensorRoi | None = None
    binning: SensorBinning = SensorBinning.default()
    exposure_us: float | None = None
    gain_db: float | None = None
    encode_jpeg: bool = True


@dataclass(frozen=True)
class _RawFrameSettings:
    mode: str | None
    pixel_format: str
    binning: SensorBinning
    roi: SensorRoi | None
    exposure_us: float | None
    gain_db: float | None
    exposure_gain_confirmed: bool = True
    frame_rate: float | None = None

    def as_dict(self) -> dict:
        roi = self.roi
        return {
            "mode": self.mode,
            "pixel_format": self.pixel_format,
            "binning": {"horizontal": self.binning.horizontal, "vertical": self.binning.vertical},
            "roi": None if roi is None else {
                "offset_x": roi.offset_x, "offset_y": roi.offset_y,
                "width": roi.width, "height": roi.height,
            },
            "exposure_us": self.exposure_us,
            "gain_db": self.gain_db,
        }


@dataclass(frozen=True)
class _RawPreviewFrame:
    data: np.ndarray
    frame_number: int
    timestamp: float
    sampled_at: str
    settings_epoch: int
    settings: _RawFrameSettings


class PreviewController:
    def __init__(self, manager: CameraManager) -> None:
        self._manager = manager
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._frame_lock = threading.Lock()
        self._raw_condition = threading.Condition(self._frame_lock)
        self._settings_lock = threading.Lock()
        self._latest_frame: bytes | None = None
        self._latest_statistics: dict | None = None
        self._frame_number = 0
        self._raw_frame_number = 0
        self._latest_raw_sample: _RawPreviewFrame | None = None
        self._applied_raw_settings: tuple[_PreviewSettings, _RawFrameSettings] | None = None
        self._settings = _PreviewSettings()
        self._settings_epoch = 0
        self._statistics_rows: tuple[int, int] | None = None
        self._stream_error: str | None = None
        self._native_observer = None
        self._dark_store = None
        self._dark_profile = None
        self._dark_cache_key = None
        self._dark_cache = (None, None)

    def set_dark_profile(self, profile_id, store):
        # Software correction state: changing it must not reconfigure the camera SDK.
        with self._settings_lock:
            if profile_id != self._dark_profile or store is not self._dark_store:
                self._dark_profile, self._dark_store = profile_id, store
                self._dark_cache_key = None
                self._dark_cache = (None, None)

    def _display_dark(self, settings, epoch, width, height, pixel_format):
        with self._settings_lock:
            profile_id, store = self._dark_profile, self._dark_store
            applied = self._applied_raw_settings
            if not profile_id:
                return None, None
            if applied is None or applied[0] is not settings or epoch != self._settings_epoch:
                return None, dict(profile_id=profile_id, applied=False, error="Ожидание подтверждённых настроек камеры")
            actual = applied[1]
            key = (profile_id, store.revision if store is not None else None, epoch, actual, width, height, pixel_format)
            if key == self._dark_cache_key:
                return self._dark_cache
        status = dict(profile_id=profile_id, applied=False, error=None)
        mean = None
        try:
            if store is None:
                raise ValueError("Хранилище темновых профилей недоступно")
            capture = actual.as_dict()
            capture.update(camera_serial=self._manager.get_status().serial, frame_width=width,
                           frame_height=height, pixel_format=pixel_format,
                           parameter_readback=dict(exposure_us=actual.exposure_gain_confirmed,
                                                   gain_db=actual.exposure_gain_confirmed))
            mean, _ = store.lookup(profile_id, capture)
            status['applied'] = True
        except (ValueError, OSError, RuntimeError, KeyError) as exc:
            mean = None
            status['error'] = str(exc)
        with self._settings_lock:
            if profile_id != self._dark_profile or epoch != self._settings_epoch:
                return None, dict(profile_id=self._dark_profile, applied=False, error="Настройки Preview изменились")
            self._dark_cache_key, self._dark_cache = key, (mean, status)
        return mean, status

    @property
    def is_active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _normalize_settings(
        self,
        mode: str | None,
        pixel_format: str,
        max_fps: int | None,
        jpeg_quality: int,
        roi: SensorRoi | None,
        binning: SensorBinning,
        exposure_us: float | None,
        gain_db: float | None,
        encode_jpeg: bool = True,
    ) -> _PreviewSettings:
        target_fps = max_fps if max_fps is not None else fps_from_mode_string(mode)
        return _PreviewSettings(
            mode=mode,
            pixel_format=pixel_format,
            max_fps=max(1, min(int(target_fps), 30 if encode_jpeg else 60)),
            jpeg_quality=jpeg_quality,
            roi=roi,
            binning=binning,
            exposure_us=exposure_us,
            gain_db=gain_db,
            encode_jpeg=encode_jpeg,
        )

    def configure(
        self,
        mode: str | None = None,
        pixel_format: str = "mono8",
        max_fps: int | None = None,
        jpeg_quality: int = 80,
        roi: SensorRoi | None = None,
        binning: SensorBinning | None = None,
        exposure_us: float | None = None,
        gain_db: float | None = None,
        encode_jpeg: bool = True,
    ) -> None:
        settings = self._normalize_settings(
            mode,
            pixel_format,
            max_fps,
            jpeg_quality,
            roi,
            binning or SensorBinning.default(),
            exposure_us,
            gain_db,
            encode_jpeg,
        )
        with self._settings_lock:
            if settings == self._settings:
                return
            self._settings = settings
            self._settings_epoch += 1
            self._stream_error = None
        self._invalidate_raw_sample()

    def camera_properties_changed(self, values: dict[str, float | int | str]) -> None:
        """Invalidate samples before a direct camera-property write can race acquisition."""
        if not values:
            return
        changed = {}
        for key, field_name in (("ExposureTime", "exposure_us"), ("Gain", "gain_db")):
            if key in values:
                changed[field_name] = float(values[key])
        with self._settings_lock:
            self._settings = replace(self._settings, **changed)
            self._settings_epoch += 1
        self._invalidate_raw_sample()

    def _invalidate_raw_sample(self) -> None:
        with self._raw_condition:
            self._latest_raw_sample = None
            self._raw_condition.notify_all()

    def start(
        self,
        mode: str | None = None,
        pixel_format: str = "mono8",
        max_fps: int | None = None,
        jpeg_quality: int = 80,
        roi: SensorRoi | None = None,
        binning: SensorBinning | None = None,
        exposure_us: float | None = None,
        gain_db: float | None = None,
        statistics_rows: tuple[int, int] | None = None,
        encode_jpeg: bool = True,
    ) -> None:
        if not self._manager.is_connected:
            raise RuntimeError("Camera is not connected")

        with self._settings_lock:
            self._statistics_rows = statistics_rows

        self.configure(
            mode=mode,
            pixel_format=pixel_format,
            max_fps=max_fps,
            jpeg_quality=jpeg_quality,
            roi=roi,
            binning=binning,
            exposure_us=exposure_us,
            gain_db=gain_db,
            encode_jpeg=encode_jpeg,
        )
        if self.is_active:
            return

        with self._settings_lock:
            self._settings_epoch += 1
        self._invalidate_raw_sample()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="camera-preview",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        # A restart with identical parameters is still a different camera session.
        with self._settings_lock:
            self._settings_epoch += 1
        self._invalidate_raw_sample()
        if self._thread is not None:
            self._thread.join(timeout=10)
            if self._thread.is_alive():
                raise RuntimeError("Camera preview did not stop; camera is still busy")
            self._thread = None
        with self._frame_lock:
            self._latest_frame = None
            self._latest_statistics = None

    def get_latest_frame(self) -> tuple[bytes | None, int]:
        with self._frame_lock:
            return self._latest_frame, self._frame_number

    def get_latest_sample(self) -> tuple[bytes | None, int, dict | None]:
        with self._frame_lock:
            return self._latest_frame, self._frame_number, self._latest_statistics

    def get_latest_raw_sample(self) -> _RawPreviewFrame | None:
        with self._frame_lock:
            return self._latest_raw_sample

    def set_native_observer(self, observer) -> None:
        """Meter delivered native frames before display conversion, without history."""
        with self._frame_lock:
            self._native_observer = observer

    def wait_native_frame(self, after: int, cancel: threading.Event, timeout: float = 5):
        deadline = time.monotonic() + timeout
        with self._raw_condition:
            while True:
                if cancel.is_set():
                    raise InterruptedError("Сканирование отменено")
                if self._stop.is_set() or not self.is_active:
                    raise RuntimeError("Поток камеры остановлен")
                if self._stream_error:
                    raise RuntimeError(self._stream_error)
                sample = self._latest_raw_sample
                if sample is not None and sample.frame_number > after:
                    return sample
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("Камера не выдаёт свежие кадры")
                self._raw_condition.wait(min(.1, remaining))

    def _publish_raw_sample(
        self, data: bytes, width: int, height: int, pitch: int,
        pixel_format: str, settings: _PreviewSettings, epoch: int,
        timestamp: float | None = None,
    ) -> None:
        frame = _native_mono_frame(data, width, height, pitch, pixel_format)
        applied = self._applied_raw_settings
        if applied is not None and applied[0] is settings:
            raw_settings = applied[1]
        else:
            raw_settings = _RawFrameSettings(
                mode=settings.mode, pixel_format=pixel_format.strip().lower(),
                binning=settings.binning, roi=settings.roi,
                exposure_us=settings.exposure_us, gain_db=settings.gain_db,
                exposure_gain_confirmed=False,
            )
        with self._raw_condition:
            if epoch != self._settings_epoch:
                return
            self._raw_frame_number += 1
            self._latest_raw_sample = _RawPreviewFrame(
                data=frame, frame_number=self._raw_frame_number,
                timestamp=time.monotonic() if timestamp is None else timestamp,
                sampled_at=datetime.now(timezone.utc).isoformat(),
                settings_epoch=epoch, settings=raw_settings,
            )
            sample, observer = self._latest_raw_sample, self._native_observer
            self._raw_condition.notify_all()
        if observer is not None:
            observer(sample)

    def snapshot_configuration(self) -> dict:
        with self._settings_lock:
            return {"settings": self._settings, "statistics_rows": self._statistics_rows,
                    "active": self.is_active}

    def restore_configuration(self, snapshot: dict, *, exposure_us=None, gain_db=None) -> None:
        settings = snapshot["settings"]
        values = {"mode": settings.mode, "pixel_format": settings.pixel_format,
                  "max_fps": settings.max_fps, "jpeg_quality": settings.jpeg_quality,
                  "roi": settings.roi, "binning": settings.binning,
                  "exposure_us": settings.exposure_us if exposure_us is None else exposure_us,
                  "gain_db": settings.gain_db if gain_db is None else gain_db,
                  "encode_jpeg": settings.encode_jpeg}
        if snapshot["active"]:
            self.start(**values, statistics_rows=snapshot["statistics_rows"])
        else:
            self.configure(**values)
            with self._settings_lock:
                self._statistics_rows = snapshot["statistics_rows"]

    def average_native_frames(self, frame_count: int, cancel_event: threading.Event,
                              *, settle_frames: int = 3, timeout: float | None = None) -> dict:
        """Average fresh native detector frames; no display scaling or frame history."""
        if isinstance(frame_count, bool) or not isinstance(frame_count, int) or not 2 <= frame_count <= 128:
            raise ValueError("Dark-current frame_count must be between 2 and 128")
        if isinstance(settle_frames, bool) or not isinstance(settle_frames, int) or settle_frames < 0:
            raise ValueError("Invalid number of settling frames")
        requested, epoch = self._current_settings()
        if requested.encode_jpeg:
            raise RuntimeError("Dark-current acquisition requires native-only preview")
        requested_at = time.monotonic()
        period = max(float(requested.exposure_us or 0) / 1e6, 1 / requested.max_fps)
        deadline = requested_at + (max(5.0, 2 * (frame_count + settle_frames) * period + 2) if timeout is None else timeout)
        with self._raw_condition:
            number = self._raw_frame_number
        total = None
        geometry = None
        confirmed = None
        sample = None
        for index in range(frame_count + settle_frames):
            with self._raw_condition:
                while True:
                    if cancel_event.is_set():
                        raise InterruptedError("Dark-current acquisition cancelled")
                    if self._stop.is_set() or not self.is_active:
                        raise RuntimeError("Camera stopped during dark-current acquisition")
                    if self._settings_epoch != epoch:
                        raise RuntimeError("Camera settings changed during dark-current acquisition")
                    if self._stream_error is not None:
                        raise RuntimeError(f"Camera could not apply dark-current settings: {self._stream_error}")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Timed out waiting for fresh dark-current frames")
                    candidate = self._latest_raw_sample
                    if candidate is not None and candidate.frame_number > number and candidate.timestamp > requested_at:
                        if candidate.settings_epoch != epoch:
                            raise RuntimeError("Camera settings changed during dark-current acquisition")
                        sample, number = candidate, candidate.frame_number
                        break
                    self._raw_condition.wait(min(remaining, .1))
            applied = self._applied_raw_settings
            if applied is None or applied[0] is not requested:
                raise RuntimeError("Camera settings have no confirmed native readback")
            actual = sample.settings
            if any(value is None or not np.isfinite(value) for value in (actual.exposure_us, actual.gain_db)) or actual.exposure_us <= 0:
                raise RuntimeError("Camera exposure/gain readback is unavailable")
            data = sample.data
            current_geometry = (data.shape, data.dtype)
            if data.dtype not in (np.dtype(np.uint8), np.dtype(np.uint16)):
                raise RuntimeError("Dark-current acquisition requires native Mono8 or Mono16")
            if geometry is None:
                geometry, confirmed = current_geometry, actual
                if timeout is None and actual.frame_rate is not None and actual.frame_rate > 0:
                    # Some format/ROI combinations reduce cadence independently
                    # of exposure. Budget against the confirmed camera setting.
                    period = max(period, 1 / actual.frame_rate)
                    deadline = requested_at + max(5.0, 2 * (frame_count + settle_frames) * period + 2)
            elif geometry != current_geometry or actual != confirmed:
                raise RuntimeError("Camera geometry or readback changed during dark-current acquisition")
            if index >= settle_frames:
                if total is None:
                    total = np.zeros(data.shape, dtype=np.float64)
                np.add(total, data, out=total)
        if cancel_event.is_set():
            raise InterruptedError("Dark-current acquisition cancelled")
        with self._raw_condition:
            if self._settings_epoch != epoch or self._stop.is_set() or not self.is_active:
                raise RuntimeError("Camera changed before dark-current averaging completed")
        return {"mean": (total / frame_count).astype(np.float32), "frame_count": frame_count,
                "settings": confirmed.as_dict(), "frame_width": geometry[0][1],
                "frame_height": geometry[0][0], "bit_depth": geometry[1].itemsize * 8,
                "parameter_readback": {"exposure_us": True, "gain_db": True},
                "frame_rate": confirmed.frame_rate, "sampled_at": sample.sampled_at}

    @staticmethod
    def _calibration_rectangle(rect: dict, width: int | None = None, height: int | None = None) -> dict:
        names = ("x_start", "y_start", "x_end", "y_end")
        if not isinstance(rect, dict) or any(name not in rect for name in names):
            raise ValueError("Calibration region requires x_start, y_start, x_end and y_end")
        if any(not isinstance(rect[name], int) or isinstance(rect[name], bool) for name in names):
            raise ValueError("Calibration region coordinates must be integers")
        region = {name: rect[name] for name in names}
        if not (0 <= region["x_start"] < region["x_end"] and 0 <= region["y_start"] < region["y_end"]):
            raise ValueError("Calibration region must be non-empty and inside the frame")
        if width is not None and (region["x_end"] > width or region["y_end"] > height):
            raise ValueError("Calibration region is outside the raw camera frame")
        return region

    @staticmethod
    def _check_expected_settings(expected: dict | None, settings: _PreviewSettings) -> None:
        if expected is None:
            return
        if not isinstance(expected, dict):
            raise ValueError("Expected camera settings must be an object")
        roi = settings.roi
        requested = {
            "mode": settings.mode,
            "pixel_format": settings.pixel_format.strip().lower(),
            "exposure_us": settings.exposure_us,
            "gain_db": settings.gain_db,
            "binning": {"horizontal": settings.binning.horizontal, "vertical": settings.binning.vertical},
            "roi": None if roi is None else {
                "x": roi.offset_x, "y": roi.offset_y, "width": roi.width, "height": roi.height,
            },
        }
        formats = {"8": "mono8", "16": "mono16", "mono8": "mono8", "mono16": "mono16"}
        requested["pixel_format"] = formats.get(requested["pixel_format"], requested["pixel_format"])
        for name, value in requested.items():
            if name not in expected:
                continue
            wanted = expected[name]
            if name == "pixel_format":
                normalized = str(wanted).strip().lower()
                wanted = formats.get(normalized, normalized)
            elif name == "roi" and wanted is not None:
                if not isinstance(wanted, dict):
                    raise ValueError("Expected camera ROI must be an object or null")
                wanted = {"x": wanted.get("x", wanted.get("offset_x")),
                          "y": wanted.get("y", wanted.get("offset_y")),
                          "width": wanted.get("width"), "height": wanted.get("height")}
            if wanted != value:
                raise RuntimeError("Camera settings do not match the requested calibration preview; wait for the new frame")
        for name in ("frame_width", "frame_height"):
            if name in expected and (not isinstance(expected[name], int) or isinstance(expected[name], bool) or expected[name] <= 0):
                raise ValueError("Expected preview frame dimensions must be positive integers")

    def sample_calibration(
        self, rect: dict, frame_count: int = 8, timeout: float = 5.0,
        *, expected_settings: dict | None = None,
    ) -> dict:
        """Average distinct post-request native frames without retaining frame history."""
        region = self._calibration_rectangle(rect)
        if not isinstance(frame_count, int) or isinstance(frame_count, bool) or not 1 <= frame_count <= 64:
            raise ValueError("Calibration frame_count must be between 1 and 64")
        requested_at = time.monotonic()
        deadline = requested_at + timeout
        requested, epoch = self._current_settings()
        self._check_expected_settings(expected_settings, requested)
        with self._raw_condition:
            if self._stop.is_set() or not self.is_active:
                raise RuntimeError("Camera preview must be active for calibration")
            if epoch != self._settings_epoch:
                raise RuntimeError("Camera settings changed during calibration; sample again")
            number = self._raw_frame_number
            latest = self._latest_raw_sample
            if latest is not None and latest.settings_epoch == epoch:
                self._calibration_rectangle(region, latest.data.shape[1], latest.data.shape[0])
        intensity = None
        geometry = None
        settings = None
        saturated = 0
        region_pixels = 0
        signal_sum = 0.0
        signal_min = None
        signal_max = None
        sampled_at = None
        for _ in range(frame_count):
            with self._raw_condition:
                while True:
                    if self._stop.is_set() or not self.is_active:
                        raise RuntimeError("Camera preview stopped during calibration")
                    if self._settings_epoch != epoch:
                        raise RuntimeError("Camera settings changed during calibration; sample again")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError("Timed out waiting for fresh calibration frames")
                    sample = self._latest_raw_sample
                    if sample is not None and sample.frame_number > number and sample.timestamp > requested_at:
                        if sample.settings_epoch != epoch:
                            raise RuntimeError("Camera settings changed during calibration; sample again")
                        number = sample.frame_number
                        break
                    self._raw_condition.wait(min(remaining, 0.1))
            data = sample.data
            height, width = data.shape
            if expected_settings is not None and (
                expected_settings.get("frame_width", width) != width
                or expected_settings.get("frame_height", height) != height
            ):
                raise RuntimeError("Camera geometry does not match the expected preview frame; select the object again")
            self._calibration_rectangle(region, width, height)
            current_geometry = (width, height, data.dtype.itemsize * 8)
            if geometry is None:
                geometry = current_geometry
                settings = sample.settings
                intensity = np.zeros(height, dtype=np.float64)
            elif geometry != current_geometry or settings != sample.settings:
                raise RuntimeError("Camera frame geometry or settings changed during calibration")
            x0, x1, y0, y1 = (region[key] for key in ("x_start", "x_end", "y_start", "y_end"))
            # Keep every detector row: selected Y bounds are diagnostics, not a spectral crop.
            intensity += data[:, x0:x1].mean(axis=1, dtype=np.float64)
            measured = data[y0:y1, x0:x1]
            saturated += int(np.count_nonzero(measured == np.iinfo(data.dtype).max))
            region_pixels += measured.size
            signal_sum += float(measured.sum(dtype=np.float64))
            minimum, maximum = int(measured.min()), int(measured.max())
            signal_min = minimum if signal_min is None else min(signal_min, minimum)
            signal_max = maximum if signal_max is None else max(signal_max, maximum)
            sampled_at = sample.sampled_at
        with self._raw_condition:
            if self._stop.is_set() or not self.is_active or self._settings_epoch != epoch:
                raise RuntimeError("Camera preview or settings changed during calibration")
        width, height, bit_depth = geometry
        return {
            "intensity": (intensity / frame_count).tolist(),
            "frame_width": width, "frame_height": height, "bit_depth": bit_depth,
            "frame_count": frame_count, "region": region, "settings": settings.as_dict(),
            "saturated_fraction": saturated / region_pixels, "sampled_at": sampled_at,
            "signal_min": signal_min, "signal_max": signal_max, "signal_mean": signal_sum / region_pixels,
        }

    def _current_statistics_rows(self) -> tuple[int, int] | None:
        with self._settings_lock:
            return self._statistics_rows

    def _current_settings(self) -> tuple[_PreviewSettings, int]:
        with self._settings_lock:
            return self._settings, self._settings_epoch

    def _run(self) -> None:
        with self._manager._lock:
            if not self._manager._alive():
                return
            backend = getattr(self._manager._session, "backend_name", "ic4")
        try:
            if backend == "aravis":
                self._run_aravis()
            else:
                self._run_ic4()
        finally:
            self._invalidate_raw_sample()

    @staticmethod
    def _confirmed_frame_rate(actual, requested, minimum, maximum) -> float:
        actual, minimum, maximum = map(float, (actual, minimum, maximum))
        if not all(np.isfinite(value) and value > 0 for value in (actual, minimum, maximum)) or minimum > maximum:
            raise RuntimeError("Камера не подтвердила допустимую частоту кадров")
        target = max(minimum, min(maximum, float(requested)))
        # Device FPS registers have finite precision (e.g. milliframes/second).
        if not np.isclose(actual, target, rtol=.001, atol=.001):
            raise RuntimeError(f"Камера не применила частоту кадров: ожидалось {target:g}, получено {actual:g}")
        return actual

    def _apply_ic4_stream_settings(
        self,
        ic4,
        grabber,
        prop_map,
        sink,
        settings: _PreviewSettings,
    ) -> tuple[object, float, int]:
        capture_mode = self._manager._resolve_mode_unlocked(settings.mode)
        exposure_us = settings.exposure_us
        if exposure_us is None:
            exposure_us = 15000.0
            try:
                exposure_us = prop_map.get_value_float("ExposureTime")
            except Exception:
                pass

        try:
            grabber.stream_stop()
        except Exception:
            pass

        active_roi = apply_capture_settings(
            ic4,
            prop_map,
            capture_mode,
            exposure_us,
            settings.pixel_format,
            roi=settings.roi,
            binning=settings.binning,
            gain_db=settings.gain_db,
        )
        actual_exposure, actual_gain = exposure_us, settings.gain_db
        readback_count = 0
        for name, target in (("ExposureTime", "exposure"), ("Gain", "gain")):
            try:
                value = float(prop_map.get_value_float(name))
                readback_count += 1
                if target == "exposure":
                    actual_exposure = value
                else:
                    actual_gain = value
            except Exception:
                pass
        if not settings.encode_jpeg:
            actual_exposure = float(prop_map.get_value_float("ExposureTime"))
            actual_gain = float(prop_map.get_value_float("Gain"))
            actual_binning = SensorBinning(prop_map.get_value_int("BinningHorizontal"), prop_map.get_value_int("BinningVertical"))
            active_roi = SensorRoi(*(int(prop_map.get_value_int(name)) for name in ("OffsetX", "OffsetY", "Width", "Height")))
            actual_format = prop_map.get_value_str("PixelFormat").strip().lower()
            rate = prop_map.find_float("AcquisitionFrameRate")
            actual_frame_rate = self._confirmed_frame_rate(
                prop_map.get_value_float("AcquisitionFrameRate"), capture_mode.fps, rate.minimum, rate.maximum)
        else:
            actual_binning, actual_format = settings.binning, settings.pixel_format.strip().lower()
            actual_frame_rate = None
        self._applied_raw_settings = (settings, _RawFrameSettings(
            mode=capture_mode.as_string(), pixel_format=actual_format,
            binning=actual_binning, roi=active_roi,
            exposure_us=actual_exposure, gain_db=actual_gain,
            exposure_gain_confirmed=not settings.encode_jpeg or readback_count == 2,
            frame_rate=actual_frame_rate,
        ))
        sink = ic4.SnapSink()
        grabber.stream_setup(sink, setup_option=ic4.StreamSetupOption.ACQUISITION_START)
        timeout_ms = _snap_timeout_ms(settings.max_fps, exposure_us, min_ms=250)
        return sink, exposure_us, timeout_ms

    def _apply_aravis_stream_settings(
        self,
        session,
        settings: _PreviewSettings,
    ) -> tuple[object, int]:
        """Reconfigure the camera and open a fresh stream.

        The caller must have dropped its previous stream: a new stream opened
        while the old one is still alive never receives frames.
        """
        from gi.repository import Aravis

        from tis_camera.aravis_capture import _snap_timeout_us, apply_capture_settings

        camera = session.camera
        device = session.device
        capture_mode = self._manager._resolve_mode_unlocked(settings.mode)
        exposure_us = settings.exposure_us
        if exposure_us is None:
            exposure_us = 15000.0
            try:
                exposure_us = float(device.get_float_feature_value("ExposureTime"))
            except Exception:
                pass

        try:
            camera.stop_acquisition()
        except Exception:
            pass

        active_roi = apply_capture_settings(
            camera,
            device,
            capture_mode,
            exposure_us,
            settings.pixel_format,
            roi=settings.roi,
            binning=settings.binning,
            gain_db=settings.gain_db,
        )
        actual_exposure, actual_gain = exposure_us, settings.gain_db
        readback_count = 0
        for name, target in (("ExposureTime", "exposure"), ("Gain", "gain")):
            try:
                value = float(device.get_float_feature_value(name))
                readback_count += 1
                if target == "exposure":
                    actual_exposure = value
                else:
                    actual_gain = value
            except Exception:
                pass
        if not settings.encode_jpeg:
            actual_exposure = float(device.get_float_feature_value("ExposureTime"))
            actual_gain = float(device.get_float_feature_value("Gain"))
            actual_binning = SensorBinning(device.get_integer_feature_value("BinningHorizontal"), device.get_integer_feature_value("BinningVertical"))
            active_roi = SensorRoi(*(int(device.get_integer_feature_value(name)) for name in ("OffsetX", "OffsetY", "Width", "Height")))
            actual_format = str(camera.get_pixel_format_as_string()).strip().lower()
            actual_frame_rate = self._confirmed_frame_rate(
                device.get_float_feature_value("AcquisitionFrameRate"), capture_mode.fps,
                *device.get_float_feature_bounds("AcquisitionFrameRate"))
        else:
            actual_binning, actual_format = settings.binning, settings.pixel_format.strip().lower()
            actual_frame_rate = None
        self._applied_raw_settings = (settings, _RawFrameSettings(
            mode=capture_mode.as_string(), pixel_format=actual_format,
            binning=actual_binning, roi=active_roi,
            exposure_us=actual_exposure, gain_db=actual_gain,
            exposure_gain_confirmed=not settings.encode_jpeg or readback_count == 2,
            frame_rate=actual_frame_rate,
        ))

        payload = int(camera.get_payload())
        stream = camera.create_stream(None, None)
        for _ in range(ARAVIS_PREVIEW_BUFFERS):
            stream.push_buffer(Aravis.Buffer.new_allocate(payload))
        camera.start_acquisition()
        timeout_us = _snap_timeout_us(settings.max_fps, exposure_us, min_ms=250)
        return stream, timeout_us

    def _run_ic4(self) -> None:
        sink = None
        grabber = None
        applied_epoch = -1
        interval_s = 1.0 / 60.0
        timeout_ms = 500

        try:
            while not self._stop.is_set():
                settings, epoch = self._current_settings()
                interval_s = 1.0 / settings.max_fps

                if epoch != applied_epoch:
                    try:
                        with self._manager._lock:
                            if not self._manager._alive():
                                return
                            session = self._manager._session
                            ic4 = session.ic4
                            grabber = session.grabber
                            prop_map = grabber.device_property_map
                            sink, _exposure_us, timeout_ms = self._apply_ic4_stream_settings(
                                ic4,
                                grabber,
                                prop_map,
                                sink,
                                settings,
                            )
                        applied_epoch = epoch
                        time.sleep(0.05)
                    except Exception as exc:
                        self._stream_error = str(exc)
                        if self._stop.wait(0.2):
                            break
                        continue

                if sink is None or grabber is None:
                    if self._stop.wait(0.05):
                        break
                    continue

                loop_start = time.monotonic()
                try:
                    with self._manager._lock:
                        if not self._manager._alive():
                            break
                        if self._settings_epoch != epoch:
                            continue
                        image = sink.snap_single(timeout_ms if settings.encode_jpeg else min(timeout_ms, 100))
                        timestamp = time.monotonic()
                    try:
                        data = image_buffer_to_bytes(image)
                        width, height = image.image_type.width, image.image_type.height
                        pixel_format = image.image_type.pixel_format.name
                        self._publish_raw_sample(data, width, height, image.pitch, pixel_format, settings, epoch, timestamp)
                        if settings.encode_jpeg:
                            dark_mean, dark_status = self._display_dark(settings, epoch, width, height, pixel_format)
                            statistics = {}
                            if dark_status is not None:
                                statistics['dark_current'] = dark_status
                            jpeg = _raw_bytes_to_jpeg(
                                data, width, height, image.pitch, pixel_format,
                                quality=settings.jpeg_quality, statistics=statistics,
                                statistics_rows=self._current_statistics_rows(),
                                dark_mean=dark_mean,
                            )
                            with self._frame_lock:
                                self._latest_frame = jpeg
                                self._latest_statistics = statistics
                                self._frame_number += 1
                    finally:
                        image.release()
                except Exception:
                    if self._settings_epoch != epoch:
                        continue

                elapsed = time.monotonic() - loop_start
                wait_s = max(0.0, interval_s - elapsed)
                if self._stop.wait(wait_s):
                    break
        finally:
            if grabber is not None:
                with self._manager._lock:
                    try:
                        grabber.stream_stop()
                    except Exception:
                        pass

    def _run_aravis(self) -> None:
        """Keep up with the camera and encode only the newest frame.

        The loop never sleeps: a consumer slower than the camera starves the
        buffer pool and Aravis then delivers truncated (size-mismatch) frames.
        JPEG preview frames are encoded at most PREVIEW_MAX_ENCODE_FPS; frames
        in between go straight back to the pool. Raw sampling (encode_jpeg
        off, used by native averaging) is never throttled.
        """
        from tis_camera.aravis_capture import buffer_frame_payload

        stream = None
        applied_epoch = -1
        timeout_us = 500_000
        next_encode = 0.0
        missed_frames = 0
        last_error_log = float("-inf")

        def drop_stream() -> None:
            # A new stream opened while the old one is alive never gets frames:
            # stop acquisition and release our reference before reopening.
            nonlocal stream
            if stream is None:
                return
            with self._manager._lock:
                try:
                    session = self._manager._session
                    if session is not None and getattr(session, "camera", None) is not None:
                        session.camera.stop_acquisition()
                except Exception:
                    pass
                stream = None

        def count_miss() -> None:
            # Five invalid or missing frames in a row: reopen the stream.
            nonlocal missed_frames, applied_epoch
            missed_frames += 1
            if missed_frames >= 5:
                applied_epoch = -1

        try:
            while not self._stop.is_set():
                settings, epoch = self._current_settings()

                if epoch != applied_epoch:
                    drop_stream()
                    try:
                        with self._manager._lock:
                            if not self._manager._alive():
                                return
                            stream, timeout_us = self._apply_aravis_stream_settings(
                                self._manager._session,
                                settings,
                            )
                        applied_epoch = epoch
                        next_encode = 0.0
                        missed_frames = 0
                    except Exception as exc:
                        stream = None
                        self._stream_error = str(exc)
                        if time.monotonic() - last_error_log > 5:
                            logger.warning("Failed to configure camera preview", exc_info=True)
                            last_error_log = time.monotonic()
                        if self._stop.wait(0.2):
                            break
                        continue

                if stream is None:
                    if self._stop.wait(0.05):
                        break
                    continue

                try:
                    with self._manager._lock:
                        if not self._manager._alive():
                            break
                        if self._settings_epoch != epoch:
                            continue
                        buffer = stream.timeout_pop_buffer(
                            timeout_us if settings.encode_jpeg else min(timeout_us, 100_000)
                        )
                        # Skip to the newest queued frame to keep latency low.
                        # Bounded so a fast camera cannot pin this lock.
                        if buffer is not None:
                            for _ in range(ARAVIS_PREVIEW_BUFFERS):
                                newer = stream.try_pop_buffer()
                                if newer is None:
                                    break
                                stream.push_buffer(buffer)
                                buffer = newer
                        timestamp = time.monotonic()

                    if buffer is None:
                        # Native averaging polls in short intervals so cancel
                        # stays responsive during a long exposure. A poll timeout
                        # must not restart that exposure before it can finish.
                        if settings.encode_jpeg:
                            count_miss()
                        continue

                    now = time.monotonic()
                    if settings.encode_jpeg and now < next_encode:
                        # Faster than the preview needs: return it unread.
                        with self._manager._lock:
                            stream.push_buffer(buffer)
                        continue

                    try:
                        frame = buffer_frame_payload(buffer)
                    finally:
                        # Return the camera buffer before the expensive encoding.
                        with self._manager._lock:
                            stream.push_buffer(buffer)
                    if frame is None:
                        count_miss()
                        continue

                    missed_frames = 0
                    data, width, height, pitch = frame
                    self._publish_raw_sample(
                        data, width, height, pitch, settings.pixel_format, settings, epoch, timestamp,
                    )
                    if not settings.encode_jpeg:
                        continue

                    # 0.9: frames land on the camera period, so allow a little slack.
                    next_encode = now + 0.9 / min(settings.max_fps, PREVIEW_MAX_ENCODE_FPS)
                    dark_mean, dark_status = self._display_dark(settings, epoch, width, height, settings.pixel_format)
                    statistics = {}
                    if dark_status is not None:
                        statistics["dark_current"] = dark_status
                    jpeg = _raw_bytes_to_jpeg(
                        data, width, height, pitch,
                        settings.pixel_format, settings.jpeg_quality, statistics,
                        self._current_statistics_rows(), dark_mean,
                    )
                    with self._frame_lock:
                        self._latest_frame = jpeg
                        self._latest_statistics = statistics
                        self._frame_number += 1
                except Exception:
                    if self._settings_epoch != epoch:
                        continue
                    count_miss()
                    if self._stop.wait(0.05):
                        break
        finally:
            drop_stream()
