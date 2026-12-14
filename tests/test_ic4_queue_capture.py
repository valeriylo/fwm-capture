from __future__ import annotations

import ctypes
import queue
import threading
import weakref
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import create_autospec

import numpy as np
import pytest

from tis_camera import ic4_backend as backend
from tis_camera.mkv import iter_mkv_frames
from tis_camera.modes import CaptureMode
from tis_camera.roi import SensorRoi
from tis_camera.scan_settings import ScanCaptureSettings
from tis_camera.video_writer import VideoCaptureResult, _resolve_ffmpeg, create_scan_video_writer


class Image:
    def __init__(self, pixels, number, timestamp, *, metadata=True, padding=0):
        self.original = np.asarray(pixels)
        height, width = self.original.shape
        self.image_type = SimpleNamespace(width=width, height=height)
        self.pitch = width * self.original.dtype.itemsize + padding
        data = b"".join(row.tobytes() + b"\xff" * padding for row in self.original)
        self._storage = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        self.buffer_size = len(data)
        self.pointer = ctypes.addressof(self._storage)
        self._metadata = SimpleNamespace(device_frame_number=number, device_timestamp_ns=timestamp)
        self.metadata_available = metadata
        self.release_calls = 0

    @property
    def meta_data(self):
        if not self.metadata_available:
            raise RuntimeError("metadata unavailable")
        return self._metadata

    def release(self):
        self.release_calls += 1
        assert self.release_calls == 1, "native image released more than once"
        # Reusing native memory must not change an already-written frame.
        ctypes.memset(self.pointer, 0, self.buffer_size)


class Sink:
    def __init__(self, listener, accepted_pixel_formats, max_output_buffers):
        self.listener = listener
        self.accepted_pixel_formats = accepted_pixel_formats
        self.max_output_buffers = max_output_buffers
        self.output = queue.Queue()
        self.allocated = 0
        self.images = []
        self.pop_error = False
        self.callback_context = threading.local()

    def alloc_and_queue_buffers(self, count):
        self.allocated = count

    def pop_output_buffer(self):
        if self.pop_error:
            raise RuntimeError("native dequeue failed")
        return self.output.get_nowait()

    def queue_sizes(self):
        retained = sum(image.release_calls == 0 for image in self.images)
        return SimpleNamespace(free_queue_length=max(0, self.allocated - retained),
                               output_queue_length=self.output.qsize())

    def deliver(self, image):
        self.images.append(image)
        self.output.put_nowait(image)
        self.callback_context.active = True
        try:
            self.listener.frames_queued(self)
        finally:
            self.callback_context.active = False


class Grabber:
    def __init__(self, images, stop_event, *, actual_fps=50, min_buffers=2):
        self.images = images
        image_type = images[0].image_type if images else SimpleNamespace(width=4, height=2)
        self.image_type = image_type
        self.device_property_map = SimpleNamespace(get_value_float=lambda prop: actual_fps)
        self.min_buffers = min_buffers
        self.stop_event = stop_event
        self.native_stop = threading.Event()
        self.producer = None
        self.sink = None
        self.setup_calls = self.stop_calls = self.close_calls = 0
        self.setup_error = self.start_error = self.stop_error = self.close_error = False
        self.valid = True
        self.before_deliver = None
        self.after_delivery = None
        self.statistics_error = False
        self.stats = dict(device_delivered=0, device_transmission_error=0,
                          device_transform_underrun=0, device_underrun=0,
                          transform_delivered=0, transform_underrun=0,
                          sink_delivered=0, sink_underrun=0, sink_ignored=0)

    @property
    def is_device_valid(self):
        return self.valid

    @property
    def stream_statistics(self):
        if self.statistics_error:
            raise RuntimeError("statistics unsupported")
        return SimpleNamespace(**self.stats)

    def stream_setup(self, sink, setup_option):
        self.setup_calls += 1
        self.sink = sink
        assert setup_option == "deferred"
        if self.setup_error:
            raise RuntimeError("stream configuration failed")
        if not sink.listener.sink_connected(sink, self.image_type, self.min_buffers):
            raise RuntimeError("native sink refused connection")

    def acquisition_start(self):
        if self.start_error:
            raise RuntimeError("acquisition start failed")

        def produce():
            for index, image in enumerate(self.images):
                if self.native_stop.is_set():
                    break
                if self.before_deliver is not None:
                    self.before_deliver(index)
                self.stats["device_delivered"] += 1
                self.stats["sink_delivered"] += 1
                self.sink.deliver(image)
            if self.after_delivery is not None:
                self.after_delivery()
            self.native_stop.wait(2)

        self.producer = threading.Thread(target=produce, name="fake-ic4-native")
        self.producer.start()

    def _stop(self):
        self.native_stop.set()
        if self.producer is not None:
            self.producer.join(timeout=2)
            assert not self.producer.is_alive()
        if self.sink is not None:
            while not self.sink.output.empty():
                self.sink.output.get_nowait().release()
            self.sink.listener.sink_disconnected(self.sink)

    def stream_stop(self):
        self.stop_calls += 1
        if self.stop_error:
            raise RuntimeError("stream stop failed")
        self._stop()

    def device_close(self):
        self.close_calls += 1
        if self.close_error:
            raise RuntimeError("device close failed")
        self.valid = False
        self._stop()


class Writer:
    def __init__(self, path, width, height, bits, fps, exposure):
        self.path, self.width, self.height, self.bits = Path(path), width, height, bits
        self.fps = fps
        self.frames = []
        self.closed = self.aborted = False
        self.first_write = threading.Event()
        self.write_gate = None
        self.fail_write = self.fail_close = False
        self._png_dir = None
        self.sink = None

    def write_frame_raw(self, data, width, height, pitch, **metadata):
        assert isinstance(data, memoryview)
        assert not getattr(self.sink.callback_context, "active", False)
        self.first_write.set()
        if self.write_gate is not None:
            assert self.write_gate.wait(2), "test writer not unblocked by processing transition"
        if self.fail_write:
            raise OSError("disk write failed")
        self.frames.append((bytes(data), width, height, pitch, metadata))

    def close(self):
        if self.fail_close:
            raise OSError("disk flush failed")
        self.closed = True
        return VideoCaptureResult(self.path, "raw" if self.path.suffix == ".raw" else
                                  "images" if self._png_dir is not None else "video",
                                  len(self.frames), self.width, self.height, self.fps,
                                  bits_per_pixel=self.bits,
                                  codec_fourcc="RAW" if self.path.suffix == ".raw" else "H264")

    def abort(self):
        self.aborted = True


@pytest.fixture
def setup_case(monkeypatch, tmp_path):
    import tis_camera.raw_stream as raw_stream

    def make(*, bits=8, numbers=(10, 11, 12), metadata=True, actual_fps=50, min_buffers=2):
        dtype = np.uint16 if bits == 16 else np.uint8
        images = [Image(np.arange(8, dtype=dtype).reshape(2, 4) + index + (1000 if bits == 16 else 0),
                        number, 1_000_000_000 + index * 20_000_000, metadata=metadata)
                  for index, number in enumerate(numbers)]
        stop = threading.Event()
        grabber = Grabber(images, stop, actual_fps=actual_fps, min_buffers=min_buffers)
        sdk = SimpleNamespace(QueueSinkListener=object, QueueSink=Sink,
                              PixelFormat=SimpleNamespace(Mono8="mono8", Mono16="mono16"),
                              PropId=SimpleNamespace(ACQUISITION_FRAME_RATE="AcquisitionFrameRate"),
                              StreamSetupOption=SimpleNamespace(DEFER_ACQUISITION_START="deferred"))
        snapshots, stages, counts, writers = [], [], [], []
        owner_thread = threading.get_ident()

        def factory(path, width, height, bits, fps, exposure):
            writer = Writer(path, width, height, bits, fps, exposure)
            writers.append(writer)
            return writer

        monkeypatch.setattr(raw_stream, "RawStreamWriter", factory)
        video_writer_factory = create_autospec(
            create_scan_video_writer,
            side_effect=lambda path, width, height, fps, *, pixel_format:
            factory(path, width, height, bits, fps, 15000),
        )
        monkeypatch.setattr(backend, "create_scan_video_writer", video_writer_factory)
        monkeypatch.setattr(backend, "apply_capture_settings",
                            lambda *args, **kwargs: SensorRoi(0, 0, 4, 2))
        monkeypatch.setattr(backend, "finalize_scan_capture_output",
                            lambda result, **kwargs: (result, tmp_path / "metadata.json"))
        original_setup = grabber.stream_setup

        def stream_setup(sink, setup_option):
            if writers:
                writers[-1].sink = weakref.proxy(sink)
            original_setup(sink, setup_option)

        grabber.stream_setup = stream_setup

        def default_on_diagnostics(value):
            assert threading.get_ident() == owner_thread
            snapshots.append(value)

        def run(*, on_stage=None, on_diagnostics=None, **overrides):
            settings = ScanCaptureSettings(exposure_us=15000, pixel_format=f"mono{bits}",
                                           recording_format="raw", max_frames=len(images), max_duration_s=.5)
            settings = replace(settings, **overrides)
            return backend.Ic4Session(sdk, grabber, None, None).record_scan(
                tmp_path / "capture.avi", settings, CaptureMode(4, 2, 60), stop_event=stop,
                on_frame=counts.append, on_stage=on_stage or stages.append,
                on_diagnostics=on_diagnostics or default_on_diagnostics,
                camera_lock=threading.Lock(),
            )

        return SimpleNamespace(run=run, grabber=grabber, sdk=sdk, images=images, stop=stop,
                               snapshots=snapshots, stages=stages, counts=counts, writers=writers,
                               tmp_path=tmp_path)

    yield make
    assert not any(thread.name in {"ic4-recording-writer", "fake-ic4-native"}
                   for thread in threading.enumerate())


@pytest.mark.parametrize("bits", [8, 16])
def test_continuous_queue_capture_preserves_bytes_and_device_identity(setup_case, bits):
    case = setup_case(bits=bits)
    originals = [image.original.tobytes() for image in case.images]
    result, _ = case.run()
    writer = case.writers[0]
    assert writer.closed and not writer.aborted
    assert [frame[0] for frame in writer.frames] == originals
    assert [frame[4]["frame_number"] for frame in writer.frames] == [10, 11, 12]
    assert all(frame[4]["captured_at_ns"] > 0 for frame in writer.frames)
    assert [image.release_calls for image in case.images] == [1, 1, 1]
    assert case.grabber.sink.max_output_buffers == 0
    assert case.grabber.sink.allocated == 35
    assert case.counts == [1, 2, 3]
    assert case.stages == ["processing"]
    assert result.fps == 50
    assert result.diagnostics["actual_fps"] == 50
    assert result.diagnostics["requested_fps"] == 60
    assert result.diagnostics["device_fps"] == 50
    assert result.diagnostics["written_frames"] == 3
    assert result.diagnostics["io_queue_depth"] == 0


def test_native_gaps_and_transport_losses_warn_but_preserve_valid_raw(setup_case):
    case = setup_case(numbers=(10, 11, 14))
    case.grabber.stats.update(device_transmission_error=2, sink_underrun=1)
    result, _ = case.run()
    assert result.frame_count == 3
    assert result.diagnostics["frame_number_gaps"] == 2
    assert result.diagnostics["stream_statistics"]["transmission_errors"] == 2
    assert result.diagnostics["stream_statistics"]["underruns"] == 1
    assert result.diagnostics["warnings"]
    assert not case.writers[0].aborted


def test_unknown_metadata_and_stats_remain_unknown(setup_case):
    case = setup_case(metadata=False, actual_fps=None)
    case.grabber.statistics_error = True
    result, _ = case.run()
    assert result.diagnostics["actual_fps"] is None
    assert result.diagnostics["frame_number_gaps"] is None
    assert result.diagnostics["dropped_frames"] is None
    assert result.diagnostics["device_fps"] is None
    assert all(value is None for value in result.diagnostics["stream_statistics"].values())
    assert case.writers[0].frames[0][4]["frame_number"] is None


def test_avi_also_uses_queue_and_reports_png_fallback(setup_case):
    case = setup_case()

    def before(index):
        case.writers[0]._png_dir = case.tmp_path / "capture_frames"

    case.grabber.before_deliver = before
    result, _ = case.run(recording_format="avi")
    assert result.source_data_type == "images"
    assert result.diagnostics["actual_format"] == "png"
    assert all(not frame[4] for frame in case.writers[0].frames)
    assert [image.release_calls for image in case.images] == [1, 1, 1]


def test_mkv_uses_queue_and_preserves_mono16(setup_case):
    if not _resolve_ffmpeg():
        pytest.skip("FFmpeg unavailable")
    case = setup_case(bits=16)
    result, _ = case.run(recording_format="mkv", keep_frame_timestamps=True)
    restored = list(iter_mkv_frames(result.path, with_timestamps=True))
    np.testing.assert_array_equal([frame for frame, _ in restored], [image.original for image in case.images])
    assert all(captured_at > 0 for _, captured_at in restored)
    assert result.diagnostics["actual_format"] == "mkv"
    assert result.diagnostics["actual_codec"] == "FFV1"
    assert [image.release_calls for image in case.images] == [1, 1, 1]


def test_geometry_failure_does_not_create_writer_or_start_stream(setup_case, monkeypatch):
    case = setup_case()
    monkeypatch.setattr(backend, "apply_capture_settings",
                        lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("wrong geometry")))
    with pytest.raises(ValueError, match="wrong geometry"):
        case.run()
    assert not case.writers
    assert case.grabber.setup_calls == 0
    assert case.snapshots[-1]["error"] == "wrong geometry"


@pytest.mark.parametrize("failure", ["setup_error", "start_error", "stop_error"])
def test_sdk_failures_abort_raw_and_join_all_threads(setup_case, failure):
    case = setup_case()
    setattr(case.grabber, failure, True)
    with pytest.raises(RuntimeError, match="failed"):
        case.run()
    assert case.writers[0].aborted
    assert not case.writers[0].closed
    assert case.grabber.stop_calls == 1
    if failure == "stop_error":
        assert case.grabber.close_calls == 1
    assert all(image.release_calls == 1 for image in case.grabber.sink.images)


def test_native_pool_budget_rejects_geometry_before_allocating(setup_case, monkeypatch):
    case = setup_case(min_buffers=2)
    monkeypatch.setattr(backend, "_SCAN_QUEUE_MEMORY_BYTES", 3 * 128)
    with pytest.raises(RuntimeError, match="128 MiB buffer budget"):
        case.run()
    assert case.grabber.sink.allocated == 0
    assert case.writers[0].aborted


def test_queue_overflow_never_blocks_callback_or_leaks_buffers(setup_case, monkeypatch):
    case = setup_case(min_buffers=1)
    monkeypatch.setattr(backend, "_SCAN_QUEUE_MEMORY_BYTES", 3 * 128)
    gate = threading.Event()
    original_setup = case.grabber.stream_setup

    def setup(sink, setup_option):
        original_setup(sink, setup_option)
        case.writers[0].write_gate = gate

    case.grabber.stream_setup = setup

    def before(index):
        if index:
            assert case.writers[0].first_write.wait(2)

    case.grabber.before_deliver = before

    def processing(stage):
        case.stages.append(stage)
        gate.set()

    # Stage must precede join, otherwise this bounded writer cannot finish.
    with pytest.raises(RuntimeError, match="IO queue overflow"):
        case.run(max_frames=10, on_stage=processing)
    assert case.writers[0].aborted
    assert case.snapshots[-1]["io_dropped_frames"] >= 1
    assert case.snapshots[-1]["queue_capacity"] == 1
    assert [image.release_calls for image in case.images] == [1, 1, 1]
    assert case.stages == ["processing"]


@pytest.mark.parametrize("failure", ["fail_write", "fail_close"])
def test_disk_failure_aborts_and_releases_all_images(setup_case, failure):
    case = setup_case()

    def before(index):
        setattr(case.writers[0], failure, True)

    case.grabber.before_deliver = before
    with pytest.raises(OSError, match="disk"):
        case.run()
    assert case.writers[0].aborted
    assert all(image.release_calls == 1 for image in case.grabber.sink.images)
    if failure == "fail_write":
        assert case.snapshots[-1]["io_dropped_frames"] >= 1
        assert case.snapshots[-1]["written_frames"] == 0


def test_disconnect_is_explicit_and_aborts_raw(setup_case):
    case = setup_case()
    case.grabber.after_delivery = lambda: setattr(case.grabber, "valid", False)
    with pytest.raises(RuntimeError, match="disconnected"):
        case.run(max_frames=10)
    assert case.writers[0].aborted
    assert [image.release_calls for image in case.images] == [1, 1, 1]


def test_native_dequeue_exception_is_not_silently_treated_as_no_frames(setup_case):
    case = setup_case()
    case.grabber.before_deliver = lambda index: setattr(case.grabber.sink, "pop_error", True)
    with pytest.raises(RuntimeError, match="native dequeue failed"):
        case.run()
    assert case.writers[0].aborted
    assert all(image.release_calls == 1 for image in case.grabber.sink.images)


def test_real_raw_writer_receives_lossless_mono16_and_padded_rows(setup_case, monkeypatch):
    from tis_camera.raw_stream import RawStreamWriter, iter_raw_frames
    import tis_camera.raw_stream as raw_stream

    case = setup_case(bits=16)
    originals = [image.original.copy() for image in case.images]
    case.grabber.images = case.images = [Image(pixels, 10 + index, 1_000_000_000 + index * 20_000_000,
                                             padding=4)
                                       for index, pixels in enumerate(originals)]
    monkeypatch.setattr(raw_stream, "RawStreamWriter", RawStreamWriter)
    result, _ = case.run()
    frames = list(iter_raw_frames(result.path))
    assert all(np.array_equal(frame, original) for (frame, _), original in zip(frames, originals))
    assert [metadata["frame_number"] for _, metadata in frames] == [10, 11, 12]
    assert [image.release_calls for image in case.images] == [1, 1, 1]


def test_thread_start_failure_aborts_raw_without_joining_unstarted_thread(setup_case, monkeypatch):
    case = setup_case()

    class CannotStart:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("cannot start new thread")

        def join(self):
            pytest.fail("must not join a thread that never started")

    monkeypatch.setattr(backend, "Thread", CannotStart)
    with pytest.raises(RuntimeError, match="cannot start new thread"):
        case.run()
    assert case.writers[0].aborted
    assert not case.stages


def test_frame_observer_failure_after_write_does_not_count_a_false_io_drop(setup_case, monkeypatch):
    case = setup_case(numbers=(10,))
    original_record_scan = backend.Ic4Session.record_scan

    def recording(self, *args, **kwargs):
        kwargs["on_frame"] = lambda count: (_ for _ in ()).throw(RuntimeError("frame observer failed"))
        return original_record_scan(self, *args, **kwargs)

    monkeypatch.setattr(backend.Ic4Session, "record_scan", recording)
    with pytest.raises(RuntimeError, match="frame observer failed"):
        case.run()
    assert case.snapshots[-1]["written_frames"] == 1
    assert case.snapshots[-1]["io_dropped_frames"] == 0
    assert case.writers[0].aborted
    assert case.images[0].release_calls == 1


def test_external_stop_transitions_to_processing_before_draining_and_close(setup_case):
    case = setup_case()
    gate = threading.Event()
    case.grabber.before_deliver = lambda index: setattr(case.writers[0], "write_gate", gate)
    case.grabber.after_delivery = case.stop.set

    def processing(stage):
        assert stage == "processing"
        assert not case.writers[0].closed
        assert case.snapshots[-1]["capture_elapsed_s"] > 0 if case.snapshots else True
        gate.set()

    result, _ = case.run(max_frames=None, on_stage=processing)
    assert result.frame_count == 3
    assert case.writers[0].closed
    assert result.diagnostics["drain_elapsed_s"] >= 0
    assert all(image.release_calls == 1 for image in case.images)


def test_stop_and_device_close_failure_prevents_late_handoff_to_dead_worker(setup_case, monkeypatch):
    case = setup_case()
    case.grabber.stop_error = case.grabber.close_error = True
    returned = threading.Event()
    late_done = threading.Event()
    late = Image(np.ones((2, 4), dtype=np.uint8), 13, 1_060_000_000)
    collections = []
    monkeypatch.setattr(backend.gc, "collect", lambda: collections.append(True))

    def after_delivery():
        assert returned.wait(2)
        case.grabber.sink.deliver(late)
        late_done.set()

    case.grabber.after_delivery = after_delivery
    try:
        with pytest.raises(RuntimeError, match="stream stop failed"):
            case.run()
        saved = len(case.writers[0].frames)
        assert case.writers[0].aborted
        assert case.snapshots[-1]["native_cleanup_pending"] is True
        assert not collections  # Attached native pool must remain alive.
        assert not any(thread.name == "ic4-recording-writer" for thread in threading.enumerate())
        returned.set()
        assert late_done.wait(2)
        assert late.release_calls == 1
        assert len(case.writers[0].frames) == saved
    finally:
        returned.set()
        case.grabber._stop()


def test_stopped_callback_cycles_are_collected_between_repeated_recordings(setup_case):
    references = []
    for _ in range(3):
        case = setup_case()
        original_stop = case.grabber._stop

        def stop_and_detach():
            original_stop()
            sink = case.grabber.sink
            # Model IC4's ctypes callback -> self cycle. The real Grabber
            # releases its strong sink reference after a successful stop.
            sink.callback_cycle = sink
            references.append(weakref.ref(sink))
            case.grabber.sink = None

        case.grabber._stop = stop_and_detach
        result, _ = case.run()
        assert result.diagnostics["native_cleanup_pending"] is False
        assert references[-1]() is None
    assert all(reference() is None for reference in references)


def test_recording_metadata_uses_applied_manual_parameters(setup_case, monkeypatch):
    case = setup_case()
    observed = {}
    values = {"ExposureTime": 14999.8, "Gain": 10.2, "AcquisitionFrameRate": 50}
    case.grabber.device_property_map.get_value_float = values.__getitem__
    def finalize(result, **kwargs):
        observed.update(kwargs)
        return result, case.tmp_path / "metadata.json"
    monkeypatch.setattr(backend, "finalize_scan_capture_output", finalize)
    case.run(gain_db=10)
    assert observed["observed_settings"] == {"exposure_us": 14999.8, "gain_db": 10.2}


@pytest.mark.parametrize("bits", [8, 16])
def test_avi_zyfon_passes_native_timestamps_to_sidecar(setup_case, bits):
    from tis_camera.avi import avi_frame_metadata_path
    from tis_camera.raw_stream import FRAME_DESCRIPTION

    case = setup_case(bits=bits)
    result, _ = case.run(recording_format="avi", keep_frame_timestamps=True)
    records = list(FRAME_DESCRIPTION.iter_unpack(avi_frame_metadata_path(result.path).read_bytes()))
    assert [record[0] for record in records] == [10, 11, 12]
    assert [record[1] for record in records] == [1_000_000_000, 1_020_000_000, 1_040_000_000]
    assert all(record[2] > 0 for record in records)
    assert [record[2] for record in records] == sorted(record[2] for record in records)
    assert all(not frame[4] for frame in case.writers[0].frames)
