from __future__ import annotations

import queue
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from typing import Callable

from .binning import SensorBinning
from .modes import CaptureMode
from .roi import SensorRoi
from .scan_output import finalize_scan_capture_output
from .scan_settings import ScanCaptureSettings
from .video_writer import VideoCaptureResult, create_scan_video_writer


def _snap_timeout_us(fps: float, exposure_us: float, *, min_ms: int = 500) -> int:
    frame_period_ms = 1000.0 / max(fps, 1.0)
    exposure_ms = max(exposure_us / 1000.0, frame_period_ms)
    timeout_ms = max(min_ms, int(exposure_ms * 2.0 + frame_period_ms * 3.0 + 500))
    return int(timeout_ms * 1000)


def _pixel_format_string(pixel_format: str) -> str:
    normalized = pixel_format.strip().lower()
    if normalized in {"mono8", "8"}:
        return "Mono8"
    if normalized in {"mono16", "16"}:
        return "Mono16"
    raise ValueError("pixel_format must be 'mono8' or 'mono16'")


def _set_auto_off(device, feature_name: str) -> None:
    if not device.is_feature_available(feature_name):
        return
    try:
        device.set_string_feature_value(feature_name, "Off")
    except Exception:
        pass


def _set_integer_feature(device, name: str, value: int) -> int:
    minimum, maximum = device.get_integer_feature_bounds(name)
    increment = device.get_integer_feature_increment(name)
    value = max(int(minimum), min(int(maximum), int(value)))
    if increment and int(increment) > 1:
        inc = int(increment)
        value -= (value - int(minimum)) % inc
    device.set_integer_feature_value(name, value)
    return int(device.get_integer_feature_value(name))


def _set_binning(device, binning: SensorBinning) -> None:
    device.set_integer_feature_value("BinningHorizontal", int(binning.horizontal))
    device.set_integer_feature_value("BinningVertical", int(binning.vertical))


def apply_capture_settings(
    camera,
    device,
    mode: CaptureMode,
    exposure_us: float,
    pixel_format: str,
    roi: SensorRoi | None = None,
    gain_db: float | None = None,
    binning: SensorBinning | None = None,
) -> SensorRoi:
    """Configure the stream; returns the applied ROI: offsets in sensor pixels, size in output pixels."""
    try:
        camera.stop_acquisition()
    except Exception:
        pass

    camera.set_pixel_format_from_string(_pixel_format_string(pixel_format))

    active_binning = binning if binning is not None else SensorBinning.default()
    _set_binning(device, active_binning)

    active_roi = roi or SensorRoi.full_sensor(mode.width, mode.height)
    active_roi = active_roi.align_for_binning(
        active_binning.horizontal,
        active_binning.vertical,
        sensor_width=mode.width,
        sensor_height=mode.height,
    )

    # Width/Height are output (binned) pixels; OffsetX/OffsetY stay in sensor
    # pixels on the DMM 37UX252-ML (measured: a 1x2-binned ROI at OffsetY=388
    # starts at sensor row 388, and 2x2 at OffsetX=256 at sensor column 256).
    bh = max(1, int(active_binning.horizontal))
    bv = max(1, int(active_binning.vertical))
    out_width = max(1, active_roi.width // bh)
    out_height = max(1, active_roi.height // bv)
    out_offset_x = active_roi.offset_x
    out_offset_y = active_roi.offset_y

    if device.is_feature_available("OffsetAutoCenter"):
        try:
            device.set_string_feature_value("OffsetAutoCenter", "Off")
        except Exception:
            pass

    _set_integer_feature(device, "OffsetX", 0)
    _set_integer_feature(device, "OffsetY", 0)
    out_width = _set_integer_feature(device, "Width", out_width)
    out_height = _set_integer_feature(device, "Height", out_height)
    out_offset_x = _set_integer_feature(device, "OffsetX", out_offset_x)
    out_offset_y = _set_integer_feature(device, "OffsetY", out_offset_y)

    # The valid frame-rate range depends on the ROI/binning just applied; an
    # out-of-range value used to be rejected silently, leaving the old rate.
    try:
        fps_min, fps_max = device.get_float_feature_bounds("AcquisitionFrameRate")
        fps = min(max(float(mode.fps), float(fps_min)), float(fps_max))
        device.set_float_feature_value("AcquisitionFrameRate", fps)
    except Exception:
        pass

    _set_auto_off(device, "ExposureAuto")
    device.set_float_feature_value("ExposureTime", float(exposure_us))

    if gain_db is not None:
        _set_auto_off(device, "GainAuto")
        device.set_float_feature_value("Gain", float(gain_db))

    return SensorRoi(
        offset_x=out_offset_x,
        offset_y=out_offset_y,
        width=out_width,
        height=out_height,
    )


def buffer_frame_payload(buffer) -> tuple[bytes, int, int, int] | None:
    from gi.repository import Aravis

    if buffer.get_status() != Aravis.BufferStatus.SUCCESS:
        return None

    width = int(buffer.get_image_width())
    height = int(buffer.get_image_height())
    data = buffer.get_data()
    if not data or width <= 0 or height <= 0:
        return None

    if not isinstance(data, bytes):
        data = bytes(data)

    pitch = len(data) // height if height else width
    return data, width, height, pitch


def buffer_capture_time(buffer) -> tuple[float, int | None]:
    """Host epoch seconds when the frame arrived, and the camera frame id.

    Aravis stamps the buffer with the host clock when its leader arrives
    (readout end of the exposure); fall back to "now" if that is missing.
    """

    epoch = time.time()
    try:
        system_ns = int(buffer.get_system_timestamp())
        # Accept only plausible UNIX-epoch nanoseconds (after 2001).
        if system_ns > 1_000_000_000 * 10**9:
            epoch = system_ns / 1e9
    except Exception:
        pass
    frame_id = None
    try:
        frame_id = int(buffer.get_frame_id())
    except Exception:
        pass
    return epoch, frame_id


def _buffer_frame_payload(buffer) -> tuple[bytes, int, int, int] | None:
    return buffer_frame_payload(buffer)


@dataclass
class _QueuedFrame:
    data: bytes
    width: int
    height: int
    pitch: int


def _max_resolution_mode(device) -> CaptureMode:
    from .device_info import DMM_37UX252_ML

    width_min, width_max = device.get_integer_feature_bounds("Width")
    height_min, height_max = device.get_integer_feature_bounds("Height")
    try:
        fps_min, fps_max = device.get_float_feature_bounds("AcquisitionFrameRate")
        fps = float(fps_max)
    except Exception:
        fps = float(DMM_37UX252_ML.max_fps)
    return CaptureMode(width=int(width_max), height=int(height_max), fps=fps)


def run_scan_capture(
    camera,
    device,
    output_path: Path,
    settings: ScanCaptureSettings,
    mode: CaptureMode | None,
    calibration_dir: Path | None,
    stop_event: Event,
    on_frame: Callable[[int], None] | None,
    camera_lock=None,
    on_stage: Callable[[str], None] | None = None,
    on_frame_captured: Callable[[float, int | None], None] | None = None,
) -> tuple[VideoCaptureResult, Path]:
    from gi.repository import Aravis

    def with_camera_lock(func):
        if camera_lock is None:
            return func()
        with camera_lock:
            return func()

    active_mode = with_camera_lock(lambda: mode or _max_resolution_mode(device))
    frame_queue: queue.Queue[_QueuedFrame | None] = queue.Queue(maxsize=32)
    stream = None

    def configure_stream() -> SensorRoi:
        nonlocal stream
        try:
            camera.stop_acquisition()
        except Exception:
            pass
        if stream is not None:
            stream = None

        applied_roi = apply_capture_settings(
            camera,
            device,
            active_mode,
            settings.exposure_us,
            settings.pixel_format,
            roi=settings.roi,
            gain_db=settings.gain_db,
            binning=settings.binning,
        )

        payload = int(camera.get_payload())
        stream = camera.create_stream(None, None)
        for _ in range(16):
            stream.push_buffer(Aravis.Buffer.new_allocate(payload))
        camera.start_acquisition()
        return applied_roi

    applied_roi = with_camera_lock(configure_stream)
    snap_timeout_us = _snap_timeout_us(active_mode.fps, settings.exposure_us)

    writer = create_scan_video_writer(
        Path(output_path),
        width=applied_roi.width,
        height=applied_roi.height,
        fps=active_mode.fps,
        pixel_format=settings.pixel_format,
    )

    started_at = time.monotonic()
    frame_count = 0
    writer_error: list[BaseException] = []

    def writer_worker() -> None:
        nonlocal frame_count
        try:
            while True:
                payload = frame_queue.get()
                try:
                    if payload is None:
                        return
                    writer.write_frame_raw(
                        payload.data,
                        payload.width,
                        payload.height,
                        payload.pitch,
                    )
                    frame_count += 1
                    if on_frame:
                        on_frame(frame_count)
                finally:
                    frame_queue.task_done()
        except BaseException as exc:
            writer_error.append(exc)

    writer_thread = Thread(target=writer_worker, name="aravis-video-writer", daemon=True)
    writer_thread.start()

    try:
        while not stop_event.is_set():
            if writer_error:
                raise writer_error[0]
            if settings.max_duration_s is not None and (time.monotonic() - started_at) >= settings.max_duration_s:
                stop_event.set()
                break
            if settings.max_frames is not None and frame_count >= settings.max_frames:
                stop_event.set()
                break

            try:
                buffer = with_camera_lock(
                    lambda: stream.timeout_pop_buffer(snap_timeout_us) if stream is not None else None
                )
            except Exception:
                if stop_event.is_set():
                    break
                continue

            if buffer is None:
                continue

            try:
                frame = _buffer_frame_payload(buffer)
                if frame is not None and on_frame_captured is not None:
                    on_frame_captured(*buffer_capture_time(buffer))
                if frame is not None:
                    data, width, height, pitch = frame
                    frame_queue.put(
                        _QueuedFrame(data=data, width=width, height=height, pitch=pitch),
                        timeout=5.0,
                    )
            finally:
                with_camera_lock(lambda: stream.push_buffer(buffer))
    finally:
        stop_event.set()
        try:
            with_camera_lock(camera.stop_acquisition)
        except Exception:
            pass
        frame_queue.put(None)
        writer_thread.join(timeout=120)
        if writer_error:
            raise writer_error[0]

    if on_stage:
        on_stage("processing")
    video_result = writer.close()
    video_result, meta_path = finalize_scan_capture_output(
        video_result,
        avi_path=Path(output_path),
        settings=settings,
        active_mode=active_mode,
        calibration_dir=calibration_dir,
        applied_roi=applied_roi,
    )

    return video_result, meta_path


def _float_feature(device, name: str) -> float | None:
    try:
        return float(device.get_float_feature_value(name))
    except Exception:
        try:
            return float(device.get_integer_feature_value(name))
        except Exception:
            return None


def _float_bounds(device, name: str) -> tuple[float | None, float | None]:
    try:
        low, high = device.get_float_feature_bounds(name)
        return float(low), float(high)
    except Exception:
        return None, None


def run_light_probe(
    camera,
    device,
    mode: CaptureMode | None,
    settings,
    stop_event: Event,
    ready_event: Event | None = None,
    camera_lock=None,
):
    """Stream Mono16 frames with fixed exposure/gain and return LightStats."""

    from gi.repository import Aravis

    from .light_probe import LightAccumulator, LightStats, ProbeClock

    def with_camera_lock(func):
        if camera_lock is None:
            return func()
        with camera_lock:
            return func()

    base_mode = with_camera_lock(lambda: mode or _max_resolution_mode(device))
    active_mode = CaptureMode(base_mode.width, base_mode.height, float(settings.fps))
    stats = LightStats(
        exposure_us=float(settings.exposure_us),
        gain_db=float(settings.gain_db),
        requested_fps=float(settings.fps),
    )
    stream = None

    def configure():
        nonlocal stream
        apply_capture_settings(
            camera,
            device,
            active_mode,
            settings.exposure_us,
            "mono16",
            roi=settings.roi,
            gain_db=settings.gain_db,
            binning=settings.binning,
        )
        stats.applied_fps = _float_feature(device, "AcquisitionFrameRate")
        _, stats.fps_max = _float_bounds(device, "AcquisitionFrameRate")
        stats.exposure_min_us, stats.exposure_max_us = _float_bounds(device, "ExposureTime")
        stats.gain_min_db, stats.gain_max_db = _float_bounds(device, "Gain")
        applied_exposure = _float_feature(device, "ExposureTime")
        if applied_exposure is not None:
            stats.exposure_us = applied_exposure
        applied_gain = _float_feature(device, "Gain")
        if applied_gain is not None:
            stats.gain_db = applied_gain
        black = _float_feature(device, "BlackLevel")
        stats.black_level = float(black) if black is not None else 0.0
        payload = int(camera.get_payload())
        stream = camera.create_stream(None, None)
        for _ in range(8):
            stream.push_buffer(Aravis.Buffer.new_allocate(payload))
        camera.start_acquisition()

    with_camera_lock(configure)
    fps_for_timeout = stats.applied_fps or float(settings.fps)
    timeout_us = _snap_timeout_us(fps_for_timeout, stats.exposure_us, min_ms=250)
    accumulator = LightAccumulator(settings.frame_orientation, settings.metering_rows)
    clock = ProbeClock(settings)

    try:
        while not stop_event.is_set() and not clock.expired(stats.frames_received):
            buffer = with_camera_lock(lambda: stream.timeout_pop_buffer(timeout_us))
            if buffer is None:
                continue
            try:
                frame = buffer_frame_payload(buffer)
                if frame is None:
                    continue
                now = time.time()
                if stats.first_frame_epoch_s is None:
                    stats.first_frame_epoch_s = now
                    if ready_event is not None:
                        ready_event.set()
                stats.last_frame_epoch_s = now
                stats.frames_received += 1
                if clock.should_analyze():
                    from .video_writer import raw_bytes_to_frame

                    data, width, height, pitch = frame
                    accumulator.add(raw_bytes_to_frame(data, width, height, pitch))
            finally:
                with_camera_lock(lambda: stream.push_buffer(buffer))
    finally:
        try:
            with_camera_lock(camera.stop_acquisition)
        except Exception:
            pass
        if ready_event is not None:
            ready_event.set()

    stats.duration_s = clock.elapsed
    return accumulator.fill(stats)
