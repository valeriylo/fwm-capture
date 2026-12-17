from __future__ import annotations

import math
import queue
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock, Thread
from typing import Callable

from .binning import SensorBinning
from .modes import CaptureMode
from .roi import SensorRoi
from .recording_diagnostics import RecordDiagnostics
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

    _set_auto_off(device, "ExposureAuto")
    device.set_float_feature_value("ExposureTime", float(exposure_us))
    # Apply the new exposure before requesting a faster cadence: the old long
    # exposure can otherwise reject the FPS change and leave the camera slow.
    target_fps = float(mode.fps)
    try:
        minimum, maximum = map(float, device.get_float_feature_bounds("AcquisitionFrameRate"))
        if math.isfinite(minimum) and math.isfinite(maximum) and 0 < minimum <= maximum:
            target_fps = max(minimum, min(maximum, target_fps))
    except Exception:
        pass  # Native collection also requires confirmed bounds/readback.
    device.set_float_feature_value("AcquisitionFrameRate", target_fps)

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
    frame_number: int | None
    timestamp_ns: int | None
    captured_at_ns: int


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


_SCAN_QUEUE_MEMORY_BYTES = 128 * 1024 * 1024
_SCAN_QUEUE_MAX_FRAMES = 32


def _read_acquisition_frame_rate(camera, device) -> float | None:
    for read in (lambda: camera.get_frame_rate(),
                 lambda: device.get_float_feature_value("AcquisitionFrameRate")):
        try:
            value = float(read())
            if math.isfinite(value) and value > 0:
                return value
        except Exception:
            pass
    return None


def _buffer_identity(buffer, getter: str) -> int | None:
    try:
        value = int(getattr(buffer, getter)())
        # Aravis reports frame ID 0 on error; zero timestamps cannot establish
        # a camera clock either. Preserve unknown values as None.
        return value if 0 < value < (1 << 64) - 1 else None
    except Exception:
        return None


def _stream_statistics(stream) -> tuple[dict, dict]:
    names = ("completed_buffers", "failures", "underruns")
    try:
        values = stream.get_statistics()
        native = {name: int(value) for name, value in zip(names, values)}
        if len(native) != 3 or any(value < 0 for value in native.values()):
            raise ValueError("Invalid Aravis stream statistics")
    except Exception:
        native = {name: None for name in names}
    return native, {
        "delivered": native["completed_buffers"],
        "transmission_errors": native["failures"],
        "underruns": native["underruns"],
        "ignored": None,
    }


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
    on_diagnostics: Callable[[dict], None] | None = None,
    camera_serial: str | None = None,
) -> tuple[VideoCaptureResult, Path]:
    from gi.repository import Aravis

    def with_camera_lock(func):
        if camera_lock is None:
            return func()
        with camera_lock:
            return func()

    observed_settings = {}
    active_mode = with_camera_lock(lambda: mode or _max_resolution_mode(device))
    recording_format = settings.recording_format
    if recording_format not in {"raw", "avi", "mkv"}:
        raise ValueError("recording_format must be 'raw', 'avi', or 'mkv'")
    bits = 16 if _pixel_format_string(settings.pixel_format) == "Mono16" else 8
    diagnostics = RecordDiagnostics(
        backend="aravis", acquisition="stream", requested_fps=active_mode.fps,
        actual_fps=None, recording_format=recording_format, queue_capacity=0,
        native_pool_size=0, frame_bytes=0,
    )
    diagnostics.update(stream_statistics=dict(delivered=None, transmission_errors=None, underruns=None, ignored=None))
    stream = None
    writer = None
    writer_thread = None
    frame_queue: queue.Queue[_QueuedFrame] = queue.Queue(maxsize=1)
    producer_done = Event()
    failure_lock = Lock()
    errors: list[BaseException] = []
    frame_count = accepted_frames = invalid_buffers = pop_errors = 0
    acquisition_attempted = False
    configured_frame_bytes = 0

    def failed() -> bool:
        with failure_lock:
            return bool(errors)

    def fail(exc: BaseException) -> None:
        with failure_lock:
            if not errors:
                errors.append(exc)
        stop_event.set()

    def warn(message: str) -> None:
        warnings = diagnostics.snapshot()["warnings"]
        if message not in warnings:
            diagnostics.update(warnings=[*warnings, message])

    def notify(snapshot: dict | None = None) -> None:
        if on_diagnostics is not None:
            try:
                on_diagnostics(snapshot if snapshot is not None else diagnostics.snapshot())
            except Exception as exc:
                diagnostics.update(diagnostics_callback_error=str(exc))

    def sample_diagnostics() -> None:
        native, standard = with_camera_lock(lambda: _stream_statistics(stream))
        diagnostics.update(stream_statistics=standard, native_stream_statistics=native,
                           invalid_buffers=invalid_buffers, stream_pop_errors=pop_errors)
        if any(standard[name] for name in ("transmission_errors", "underruns")) or invalid_buffers or pop_errors:
            warn("Aravis сообщает ошибки передачи или пропуски; проверьте счётчики и номера кадров.")
        if diagnostics.snapshot()["frame_number_gaps"]:
            warn("В последовательности номеров кадров камеры обнаружены пропуски.")
        notify()

    def writer_worker() -> None:
        nonlocal frame_count
        while not producer_done.is_set() or not frame_queue.empty():
            try:
                payload = frame_queue.get(timeout=0.05)
            except queue.Empty:
                continue
            frame_written = False
            try:
                diagnostics.queued(frame_queue.qsize())
                if failed():
                    diagnostics.dropped(reason="aborted_recording")
                    continue
                started = time.monotonic()
                if recording_format in {"raw", "mkv"} or settings.keep_frame_timestamps:
                    writer.write_frame_raw(
                        payload.data, payload.width, payload.height, payload.pitch,
                        frame_number=payload.frame_number, timestamp_ns=payload.timestamp_ns,
                        captured_at_ns=payload.captured_at_ns,
                    )
                else:
                    writer.write_frame_raw(payload.data, payload.width, payload.height, payload.pitch)
                frame_written = True
                diagnostics.written(time.monotonic() - started)
                actual_format = "png" if getattr(writer, "_png_dir", None) is not None else recording_format
                diagnostics.update(actual_format=actual_format, actual_codec="RAW" if recording_format == "raw" else getattr(writer, "_codec_fourcc", None))
                frame_count += 1
                if on_frame:
                    on_frame(frame_count)
            except BaseException as exc:
                if not frame_written:
                    diagnostics.dropped(reason="writer_error")
                fail(exc)
            finally:
                frame_queue.task_done()
                # Do not retain the last processed full frame while waiting for
                # the next one; the queue and two transient copies are budgeted.
                del payload

    try:
        def configure_stream() -> SensorRoi:
            nonlocal stream, configured_frame_bytes
            applied = apply_capture_settings(
                camera, device, active_mode, settings.exposure_us, settings.pixel_format,
                roi=settings.roi, gain_db=settings.gain_db, binning=settings.binning,
            )
            for feature, key in (("ExposureTime", "exposure_us"), ("Gain", "gain_db")):
                try:
                    value = float(device.get_float_feature_value(feature))
                    if math.isfinite(value) and (value > 0 if key == "exposure_us" else value >= 0):
                        observed_settings[key] = value
                except Exception:
                    pass
            from services.calibration.geometry import validate_capture_geometry

            validate_capture_geometry(calibration_dir, applied, settings.binning)
            payload = int(camera.get_payload())
            if payload <= 0:
                raise RuntimeError("Aravis camera reported an invalid payload size")
            # Aravis returns a native buffer immediately after making one bytes
            # copy. Reserve one producer and one worker copy outside the queue.
            configured_frame_bytes = payload
            budget_frames = _SCAN_QUEUE_MEMORY_BYTES // payload - 2
            native_pool = min(16, budget_frames - 2)
            queue_capacity = min(_SCAN_QUEUE_MAX_FRAMES, budget_frames - native_pool)
            if native_pool < 2 or queue_capacity < 1:
                raise RuntimeError("Aravis recording geometry exceeds the 128 MiB buffer budget; reduce camera ROI or increase binning")
            frame_queue.maxsize = queue_capacity
            diagnostics.update(queue_capacity=queue_capacity, native_pool_size=native_pool,
                               frame_bytes=payload, native_pool_bytes=payload * native_pool,
                               transient_frame_reserve=2,
                               queue_memory_limit_bytes=_SCAN_QUEUE_MEMORY_BYTES)
            stream = camera.create_stream(None, None)
            for _ in range(native_pool):
                stream.push_buffer(Aravis.Buffer.new_allocate(payload))
            return applied

        applied_roi = with_camera_lock(configure_stream)
        actual_fps = with_camera_lock(lambda: _read_acquisition_frame_rate(camera, device))
        diagnostics.update(actual_fps=actual_fps, actual_format=None)
        notify()  # The scan checks the accepted rate before starting the slider.
        if actual_fps is None:
            warn("Не удалось вычитать AcquisitionFrameRate; частота измеряется по доставке кадров.")
        fps = actual_fps if actual_fps is not None else active_mode.fps
        if recording_format == "raw":
            from .raw_stream import RawStreamWriter

            writer = RawStreamWriter(Path(output_path).with_suffix(".raw"), applied_roi.width,
                                     applied_roi.height, bits, fps, settings.exposure_us)
            diagnostics.update(actual_format="raw", actual_codec="RAW")
        elif recording_format == "mkv":
            from .mkv import MkvWriter

            writer = MkvWriter(Path(output_path), applied_roi.width, applied_roi.height, bits, fps,
                               settings.exposure_us, keep_frame_metadata=settings.keep_frame_timestamps)
        else:
            writer = create_scan_video_writer(Path(output_path), applied_roi.width,
                                              applied_roi.height, fps, pixel_format=settings.pixel_format)
            if settings.keep_frame_timestamps:
                from .avi import TimestampedAviWriter

                writer = TimestampedAviWriter(writer, Path(output_path))
        writer_thread = Thread(target=writer_worker, name="aravis-recording-writer", daemon=False)
        writer_thread.start()
        diagnostics.start_capture()
        started_at = time.monotonic()
        acquisition_attempted = True
        with_camera_lock(camera.start_acquisition)
        snap_timeout_us = min(250_000, _snap_timeout_us(fps, settings.exposure_us))
        next_diagnostics = 0.0
        while not stop_event.is_set():
            now = time.monotonic()
            if settings.max_duration_s is not None and now - started_at >= settings.max_duration_s:
                stop_event.set()
                break
            if now >= next_diagnostics:
                sample_diagnostics()
                next_diagnostics = now + 0.25
            try:
                buffer = with_camera_lock(lambda: stream.timeout_pop_buffer(snap_timeout_us))
            except Exception:
                pop_errors += 1
                stop_event.wait(0.01)
                continue
            if buffer is None:
                continue
            try:
                try:
                    frame = _buffer_frame_payload(buffer)
                except Exception:
                    invalid_buffers += 1
                    continue
                if frame is None:
                    invalid_buffers += 1
                    continue
                data, width, height, pitch = frame
                number = _buffer_identity(buffer, "get_frame_id")
                timestamp = _buffer_identity(buffer, "get_timestamp")
                captured_at = time.monotonic_ns()
                diagnostics.delivered(number, timestamp, captured_at)
                if on_frame_captured is not None:
                    # Host arrival time + frame id: maps slider motion onto frames.
                    on_frame_captured(*buffer_capture_time(buffer))
                # The negotiated payload budgets every queued native copy. Do
                # not let a changed payload silently exceed the memory limit.
                if len(data) > configured_frame_bytes:
                    raise RuntimeError("Aravis payload grew beyond the recording buffer budget")
                try:
                    frame_queue.put_nowait(_QueuedFrame(data, width, height, pitch, number, timestamp, captured_at))
                except queue.Full:
                    diagnostics.dropped(reason="io_queue_full")
                    raise RuntimeError("Aravis recording IO queue overflow: recording is incomplete")
                accepted_frames += 1
                diagnostics.queued(frame_queue.qsize())
                if settings.max_frames is not None and accepted_frames >= settings.max_frames:
                    stop_event.set()
            finally:
                with_camera_lock(lambda: stream.push_buffer(buffer))
                frame = data = None
    except BaseException as exc:
        fail(exc)
    finally:
        stop_event.set()
        if acquisition_attempted:
            try:
                with_camera_lock(camera.stop_acquisition)
            except BaseException as exc:
                fail(exc)
        diagnostics.end_capture()
        notify()
        if writer_thread is not None and writer_thread.ident is not None and on_stage is not None:
            try:
                on_stage("processing")
            except BaseException as exc:
                fail(exc)
        drain_started = time.monotonic()
        producer_done.set()
        if writer_thread is not None and writer_thread.ident is not None:
            writer_thread.join()
        diagnostics.queued(0)
        diagnostics.update(drain_elapsed_s=time.monotonic() - drain_started)
        if stream is not None:
            sample_diagnostics()
        stream = None

    if failed():
        if writer is not None:
            try:
                if recording_format in {"raw", "mkv"}:
                    writer.abort()
                else:
                    writer.close()
            except Exception as exc:
                diagnostics.update(writer_cleanup_error=str(exc))
        diagnostics.update(error=str(errors[0]))
        diagnostics.finished()
        notify()
        raise errors[0]

    close_started = time.monotonic()
    try:
        video_result = writer.close()
    except BaseException as exc:
        if recording_format in {"raw", "mkv"}:
            writer.abort()
        diagnostics.update(close_elapsed_s=time.monotonic() - close_started, error=str(exc))
        diagnostics.finished()
        notify()
        raise
    diagnostics.update(close_elapsed_s=time.monotonic() - close_started,
                       actual_format={"raw": "raw", "video": recording_format, "images": "png"}[video_result.source_data_type],
                       actual_codec=video_result.codec_fourcc, actual_pixel_layout=video_result.pixel_layout)
    diagnostics.finished()
    video_result.diagnostics = diagnostics.snapshot()
    try:
        video_result, meta_path = finalize_scan_capture_output(
            video_result, avi_path=Path(output_path), settings=settings,
            active_mode=active_mode, calibration_dir=calibration_dir, applied_roi=applied_roi,
            camera_serial=camera_serial, observed_settings=observed_settings,
        )
    except BaseException as exc:
        diagnostics.update(error=str(exc))
        notify()
        raise
    notify(video_result.diagnostics)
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
    accumulator = LightAccumulator(settings.frame_orientation, settings.metering_rows, settings.on_sample)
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
                    accumulator.add(raw_bytes_to_frame(data, width, height, pitch), now)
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
