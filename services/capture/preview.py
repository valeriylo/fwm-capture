from __future__ import annotations

import io
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from PIL import Image

from tis_camera.binning import SensorBinning
from tis_camera.ic4_backend import apply_capture_settings, image_buffer_to_bytes, _snap_timeout_ms
from tis_camera.modes import fps_from_mode_string
from tis_camera.roi import SensorRoi
from tis_camera.video_writer import raw_bytes_to_frame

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


def _raw_bytes_to_jpeg(
    data: bytes,
    width: int,
    height: int,
    pitch: int,
    pixel_format: str,
    quality: int,
) -> bytes:
    normalized = pixel_format.strip().lower()
    if normalized in {"mono16", "16"}:
        arr = raw_bytes_to_frame(data, width, height, pitch)
        arr8 = (arr / 256).astype(np.uint8)
    else:
        arr8 = _mono8_from_buffer(data, width, height, pitch)

    buffer = io.BytesIO()
    Image.fromarray(arr8, mode="L").save(buffer, format="JPEG", quality=quality)
    return buffer.getvalue()


def _frame_to_jpeg(image, quality: int = 80) -> bytes:
    data = image_buffer_to_bytes(image)
    width = image.image_type.width
    height = image.image_type.height
    pitch = image.pitch
    pixel_format = image.image_type.pixel_format.name
    return _raw_bytes_to_jpeg(data, width, height, pitch, pixel_format, quality)


@dataclass
class _PreviewSettings:
    mode: str | None = None
    pixel_format: str = "mono8"
    max_fps: int = 60
    jpeg_quality: int = 80
    roi: SensorRoi | None = None
    binning: SensorBinning = SensorBinning.default()
    exposure_us: float | None = None
    gain_db: float | None = None


class PreviewController:
    def __init__(self, manager: CameraManager) -> None:
        self._manager = manager
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._frame_lock = threading.Lock()
        self._settings_lock = threading.Lock()
        self._latest_frame: bytes | None = None
        self._frame_number = 0
        self._settings = _PreviewSettings()
        self._settings_epoch = 0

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
    ) -> _PreviewSettings:
        target_fps = max_fps if max_fps is not None else fps_from_mode_string(mode)
        return _PreviewSettings(
            mode=mode,
            pixel_format=pixel_format,
            max_fps=max(1, min(int(target_fps), 60)),
            jpeg_quality=jpeg_quality,
            roi=roi,
            binning=binning,
            exposure_us=exposure_us,
            gain_db=gain_db,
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
        )
        with self._settings_lock:
            self._settings = settings
            self._settings_epoch += 1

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
    ) -> None:
        if not self._manager.is_connected:
            raise RuntimeError("Camera is not connected")

        self.configure(
            mode=mode,
            pixel_format=pixel_format,
            max_fps=max_fps,
            jpeg_quality=jpeg_quality,
            roi=roi,
            binning=binning,
            exposure_us=exposure_us,
            gain_db=gain_db,
        )
        if self.is_active:
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="camera-preview",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
            self._thread = None
        with self._frame_lock:
            self._latest_frame = None
            self._frame_number = 0

    def get_latest_frame(self) -> tuple[bytes | None, int]:
        with self._frame_lock:
            return self._latest_frame, self._frame_number

    def _current_settings(self) -> tuple[_PreviewSettings, int]:
        with self._settings_lock:
            return self._settings, self._settings_epoch

    def _run(self) -> None:
        with self._manager._lock:
            if not self._manager._alive():
                return
            backend = getattr(self._manager._session, "backend_name", "ic4")
        if backend == "aravis":
            self._run_aravis()
        else:
            self._run_ic4()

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

        apply_capture_settings(
            ic4,
            prop_map,
            capture_mode,
            exposure_us,
            settings.pixel_format,
            roi=settings.roi,
            binning=settings.binning,
            gain_db=settings.gain_db,
        )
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

        apply_capture_settings(
            camera,
            device,
            capture_mode,
            exposure_us,
            settings.pixel_format,
            roi=settings.roi,
            binning=settings.binning,
            gain_db=settings.gain_db,
        )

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
                    except Exception:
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
                        image = sink.snap_single(timeout_ms)
                    try:
                        jpeg = _frame_to_jpeg(image, quality=settings.jpeg_quality)
                        with self._frame_lock:
                            self._latest_frame = jpeg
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
        Frames that arrive faster than the preview rate are returned unencoded.
        """
        from tis_camera.aravis_capture import buffer_frame_payload

        stream = None
        applied_epoch = -1
        timeout_us = 500_000
        next_encode = 0.0

        def drop_stream() -> None:
            nonlocal stream
            with self._manager._lock:
                try:
                    session = self._manager._session
                    if session is not None and getattr(session, "camera", None) is not None:
                        session.camera.stop_acquisition()
                except Exception:
                    pass
                stream = None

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
                    except Exception:
                        stream = None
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
                        buffer = stream.timeout_pop_buffer(timeout_us)
                        # Skip to the newest queued frame to keep latency low.
                        while buffer is not None:
                            newer = stream.try_pop_buffer()
                            if newer is None:
                                break
                            stream.push_buffer(buffer)
                            buffer = newer
                    if buffer is None:
                        continue

                    frame = None
                    now = time.monotonic()
                    if now >= next_encode:
                        frame = buffer_frame_payload(buffer)
                    with self._manager._lock:
                        stream.push_buffer(buffer)
                    if frame is None:
                        continue

                    # 0.9: frames land on the camera period, so allow a little slack.
                    next_encode = now + 0.9 / min(settings.max_fps, PREVIEW_MAX_ENCODE_FPS)
                    data, width, height, pitch = frame
                    jpeg = _raw_bytes_to_jpeg(
                        data,
                        width,
                        height,
                        pitch,
                        settings.pixel_format,
                        settings.jpeg_quality,
                    )
                    with self._frame_lock:
                        self._latest_frame = jpeg
                        self._frame_number += 1
                except Exception:
                    if self._settings_epoch != epoch:
                        continue
                    if self._stop.wait(0.05):
                        break
        finally:
            drop_stream()
