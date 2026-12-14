from __future__ import annotations

import json
import sys
from collections import deque
from threading import Event, Thread
from types import SimpleNamespace
from unittest.mock import create_autospec

import numpy as np
import pytest

from tis_camera import aravis_capture
from tis_camera.aravis_capture import run_scan_capture
from tis_camera.mkv import MkvWriter
from tis_camera.modes import CaptureMode
from tis_camera.raw_stream import RawStreamWriter, iter_raw_frames, read_raw_metadata
from tis_camera.roi import SensorRoi
from tis_camera.scan_settings import ScanCaptureSettings
from tis_camera.video_writer import VideoCaptureResult, _resolve_ffmpeg


class Buffer:
    def __init__(self, data, width, height, number=1, timestamp=1_000_000_000, status=0):
        self.data = bytearray(data)
        self.width = width
        self.height = height
        self.number = number
        self.timestamp = timestamp
        self.status = status
        self.returned = False

    def get_data(self):
        return self.data

    def get_status(self):
        return self.status

    def get_image_width(self):
        return self.width

    def get_image_height(self):
        return self.height

    def get_frame_id(self):
        return self.number

    def get_timestamp(self):
        return self.timestamp


class Stream:
    def __init__(self, items, stop, statistics=(2, 0, 0), on_pop=None):
        self.items = deque(items)
        self.stop = stop
        self.statistics = statistics
        self.native = []
        self.returned = []
        self.popped = []
        self.on_pop = on_pop

    def push_buffer(self, buffer):
        if isinstance(buffer, Buffer):
            buffer.returned = True
            buffer.data[:] = b"\x00" * len(buffer.data)
            self.returned.append(buffer)
        else:
            self.native.append(buffer)

    def timeout_pop_buffer(self, timeout):
        assert timeout <= 250_000
        if self.on_pop:
            self.on_pop()
        if not self.items:
            self.stop.set()
            return None
        value = self.items.popleft()
        if isinstance(value, Exception):
            raise value
        self.popped.append(value)
        return value

    def get_statistics(self):
        if isinstance(self.statistics, Exception):
            raise self.statistics
        return self.statistics


class Camera:
    def __init__(self, stream, payload, fps=8.5, start_check=None):
        self.stream = stream
        self.payload = payload
        self.fps = fps
        self.started = False
        self.stopped = False
        self.start_check = start_check

    def get_payload(self):
        return self.payload

    def create_stream(self, *args):
        return self.stream

    def get_frame_rate(self):
        if isinstance(self.fps, Exception):
            raise self.fps
        return self.fps

    def start_acquisition(self):
        if self.start_check:
            self.start_check()
        self.started = True

    def stop_acquisition(self):
        self.stopped = True


@pytest.fixture
def fake_aravis(monkeypatch):
    module = SimpleNamespace(BufferStatus=SimpleNamespace(SUCCESS=0),
                             Buffer=SimpleNamespace(new_allocate=lambda size: SimpleNamespace(size=size)))
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Aravis=module))
    monkeypatch.setattr(aravis_capture, "apply_capture_settings", lambda *args, **kwargs: SensorRoi(0, 0, 3, 2))
    return module


def _run(tmp_path, monkeypatch, buffers, *, bits=8, fps=8.5, statistics=(2, 0, 0),
         recording_format="raw", stop=None, on_pop=None, start_check=None, on_stage=None, keep_frame_timestamps=False):
    stop = stop or Event()
    stream = Stream(buffers, stop, statistics=statistics, on_pop=on_pop)
    payload = max((len(item.data) for item in buffers if isinstance(item, Buffer)), default=12)
    camera = Camera(stream, payload, fps=fps, start_check=start_check)
    device = SimpleNamespace(get_float_feature_value=lambda name: 8.25)
    settings = ScanCaptureSettings(15000, pixel_format=f"mono{bits}", max_frames=2, recording_format=recording_format, keep_frame_timestamps=keep_frame_timestamps)
    snapshots, counts = [], []
    result, metadata_path = run_scan_capture(camera, device, tmp_path / "capture.avi", settings,
        CaptureMode(3, 2, 9), None, stop, counts.append, on_stage=on_stage, on_diagnostics=snapshots.append)
    return result, metadata_path, camera, stream, snapshots, counts


@pytest.mark.parametrize("bits", [8, 16])
def test_mkv_round_trip_through_hsi_assembly(tmp_path, monkeypatch, fake_aravis, bits):
    if not _resolve_ffmpeg():
        pytest.skip("FFmpeg unavailable")
    from services.hsi.builder import build_cube, load_build_metadata
    from services.hsi.service import _detect_source_data_type

    dtype = np.uint8 if bits == 8 else np.uint16
    first = np.array([[0, 1, np.iinfo(dtype).max], [15, 26, 233]], dtype=dtype)
    if bits == 16:
        first[1] = [256, 32769, 65534]
    second = np.flip(first).copy()
    buffers = [Buffer(b"".join(row.tobytes() + b"\xa5\xa5" for row in frame), 3, 2, number=i + 1)
               for i, frame in enumerate((first, second))]
    result, metadata_path, _, _, _, counts = _run(
        tmp_path, monkeypatch, buffers, bits=bits, fps=30, recording_format="mkv")

    assert counts == [1, 2]
    assert result.path.suffix == ".mkv"
    assert result.diagnostics["actual_format"] == "mkv"
    assert result.diagnostics["actual_codec"] == "FFV1"
    assert set(tmp_path.iterdir()) == {result.path, metadata_path}
    metadata = load_build_metadata(metadata_path)
    assert metadata.capture_settings["bits_per_pixel"] == bits
    assert metadata.capture_settings["fps"] == 30
    cube = build_cube(result.path, _detect_source_data_type(result.path), metadata)
    assert cube.data.dtype == dtype
    np.testing.assert_array_equal(cube.data, [first.T, second.T])



def test_h264_avi_round_trip_through_hsi_assembly(tmp_path, monkeypatch, fake_aravis):
    import cv2
    import imageio_ffmpeg
    from services.hsi.builder import build_cube, load_build_metadata

    monkeypatch.setenv("IMAGEIO_FFMPEG_EXE", imageio_ffmpeg.get_ffmpeg_exe())
    first = np.array([[30, 100, 220], [50, 150, 240]], dtype=np.uint8)
    second = np.flip(first).copy()
    result, metadata_path, camera, _, _, counts = _run(
        tmp_path, monkeypatch, [Buffer(frame.tobytes(), 3, 2) for frame in (first, second)],
        recording_format="avi")
    assert camera.stopped
    assert counts == [1, 2]
    assert result.diagnostics["actual_codec"] == "H264"
    assert result.diagnostics["actual_format"] == "avi"
    metadata = load_build_metadata(metadata_path)
    assert metadata.capture_settings["codec_fourcc"] == "H264"
    assert metadata.capture_settings["pixel_layout"] == "gray8_h264"
    assert set(tmp_path.iterdir()) == {result.path, metadata_path}
    decoded = []
    capture = cv2.VideoCapture(str(result.path))
    try:
        for original in (first, second):
            ok, frame = capture.read()
            assert ok
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            assert gray.shape == original.shape
            assert np.abs(gray.astype(int) - original.astype(int)).max() <= 12
            decoded.append(gray.T)
        assert not capture.read()[0]
    finally:
        capture.release()
    cube = build_cube(result.path, "video", metadata)
    assert cube.data.dtype == np.uint8
    np.testing.assert_array_equal(cube.data, decoded)


def test_mkv_encoder_failure_cleans_up_capture(tmp_path, monkeypatch):
    monkeypatch.setattr("tis_camera.mkv._resolve_ffmpeg", lambda: sys.executable)
    writer = MkvWriter(tmp_path / "capture.mkv", 3, 2, 8, 30, 15000, keep_frame_metadata=True)
    writer.write_frame_raw(bytes(6), 3, 2, 3)
    with pytest.raises(RuntimeError, match="FFV1"):
        writer.close()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("bits", [8, 16])
def test_raw_exact_pixels_native_return_and_camera_timing(tmp_path, monkeypatch, fake_aravis, bits):
    dtype = np.uint8 if bits == 8 else np.uint16
    first = np.array([[0, 1, 255], [15, 26, 233]], dtype=dtype)
    if bits == 16:
        first[1] = [256, 32769, 65535]
    second = np.flip(first).copy()
    buffers = [Buffer(b"".join(row.tobytes() + b"\xa5\xa5" for row in frame), 3, 2,
                      number=40 + i, timestamp=1_000_000_000 + i * 125_000_000)
               for i, frame in enumerate((first, second))]

    def ready_before_camera_start():
        assert (tmp_path / "capture.raw").exists()
        assert json.loads((tmp_path / "capture.raw.json").read_text())["complete"] is False

    stages = []
    result, metadata_path, camera, stream, snapshots, counts = _run(
        tmp_path, monkeypatch, buffers, bits=bits, start_check=ready_before_camera_start, on_stage=stages.append)
    assert camera.started and camera.stopped
    assert result.source_data_type == "raw"
    assert result.frame_count == 2
    assert counts == [1, 2]
    assert stages == ["processing"]
    assert len(stream.native) == 16
    assert stream.returned == buffers
    assert all(not any(buffer.data) for buffer in buffers)
    restored = list(iter_raw_frames(result.path))
    for index, (frame, description) in enumerate(restored):
        np.testing.assert_array_equal(frame, (first, second)[index])
        assert frame.dtype == np.dtype(dtype)
        assert description["frame_number"] == 40 + index
        assert description["timestamp_ns"] == 1_000_000_000 + index * 125_000_000
        assert description["captured_at_ns"] > 0
    assert result.fps == 8.5
    assert read_raw_metadata(result.path)["fps"] == 8.5
    diagnostics = result.diagnostics
    assert diagnostics["requested_fps"] == 9
    assert diagnostics["actual_fps"] == 8.5
    assert diagnostics["device_fps"] == 8
    assert diagnostics["delivered_frames"] == diagnostics["written_frames"] == 2
    assert diagnostics["frame_number_gaps"] == 0
    assert diagnostics["stream_statistics"] == {"delivered": 2, "transmission_errors": 0, "underruns": 0, "ignored": None}
    assert diagnostics["actual_format"] == "raw"
    assert diagnostics["actual_codec"] == "RAW"
    assert diagnostics["io_queue_depth"] == 0
    assert diagnostics["drain_elapsed_s"] >= 0
    assert diagnostics["close_elapsed_s"] >= 0
    assert snapshots[-1] == diagnostics
    capture = json.loads(metadata_path.read_text())["capture_settings"]
    assert capture["diagnostics"]["written_frames"] == 2
    assert capture["hsi_source_data_type"] == "raw"
    assert capture["exposure_us"] == 8.25 and capture["gain_db"] == 8.25
    assert capture["parameter_readback"] == {"exposure_us": True, "gain_db": True}
    assert not list(tmp_path.glob("*.png"))


def test_invalid_buffers_and_native_errors_do_not_hide_gaps(tmp_path, monkeypatch, fake_aravis):
    buffers = [OSError("temporary transport failure"), Buffer(b"bad", 3, 1, status=1),
               Buffer(b"\x01" * 6, 3, 2, number=100), Buffer(b"\x02" * 6, 3, 2, number=103)]
    result, _, _, stream, _, _ = _run(tmp_path, monkeypatch, buffers, statistics=(5, 2, 3))
    assert len(stream.returned) == 3
    diagnostics = result.diagnostics
    assert diagnostics["invalid_buffers"] == 1
    assert diagnostics["stream_pop_errors"] == 1
    assert diagnostics["frame_number_gaps"] == 2
    assert diagnostics["stream_statistics"]["transmission_errors"] == 2
    assert diagnostics["stream_statistics"]["underruns"] == 3
    assert diagnostics["warnings"]


def test_unknown_native_statistics_and_fps_remain_unknown(tmp_path, monkeypatch, fake_aravis):
    monkeypatch.setattr(aravis_capture, "_read_acquisition_frame_rate", lambda *args: None)
    buffers = [Buffer(b"\x01" * 6, 3, 2, number=None, timestamp=None), Buffer(b"\x02" * 6, 3, 2, number=None, timestamp=None)]
    result, _, _, _, _, _ = _run(tmp_path, monkeypatch, buffers, statistics=OSError("unsupported"))
    assert result.fps == 9
    assert result.diagnostics["actual_fps"] is None
    assert result.diagnostics["frame_number_gaps"] is None
    assert result.diagnostics["device_fps"] is None
    assert result.diagnostics["stream_statistics"] == dict(delivered=None, transmission_errors=None, underruns=None, ignored=None)
    assert result.diagnostics["warnings"]


def test_fps_falls_back_to_device_readback():
    camera = SimpleNamespace(get_frame_rate=lambda: float("nan"))
    device = SimpleNamespace(get_float_feature_value=lambda name: 7.75)
    assert aravis_capture._read_acquisition_frame_rate(camera, device) == 7.75


def test_invalid_camera_identity_stays_unknown():
    assert aravis_capture._buffer_identity(SimpleNamespace(get_frame_id=lambda: 0), "get_frame_id") is None
    assert aravis_capture._buffer_identity(SimpleNamespace(), "get_timestamp") is None


def test_processing_stage_precedes_drain_and_close(tmp_path, monkeypatch, fake_aravis):
    writing, allow_write, written = Event(), Event(), Event()
    original = RawStreamWriter.write_frame_raw

    def write(self, *args, **kwargs):
        writing.set()
        assert allow_write.wait(2)
        original(self, *args, **kwargs)
        written.set()

    monkeypatch.setattr(RawStreamWriter, "write_frame_raw", write)
    pops = 0

    def on_pop():
        nonlocal pops
        pops += 1
        if pops == 2:
            assert writing.wait(2)

    def on_stage(stage):
        assert stage == "processing"
        assert not written.is_set()
        assert read_raw_incomplete()
        allow_write.set()

    def read_raw_incomplete():
        with pytest.raises(ValueError, match="incomplete"):
            read_raw_metadata(tmp_path / "capture.raw")
        return True

    result, _, camera, _, _, _ = _run(tmp_path, monkeypatch, [Buffer(b"\x01" * 6, 3, 2)],
                                     on_pop=on_pop, on_stage=on_stage)
    assert written.is_set() and camera.stopped
    assert result.frame_count == 1
    assert read_raw_metadata(result.path)["complete"] is True


def test_stop_failure_keeps_raw_incomplete_and_reports_error(tmp_path, monkeypatch, fake_aravis):
    stop = Event()
    buffer = Buffer(b"\x01" * 6, 3, 2)
    stream = Stream([buffer], stop)
    camera = Camera(stream, 6)
    snapshots = []

    def stop_failed():
        raise OSError("camera stop failed")

    camera.stop_acquisition = stop_failed
    with pytest.raises(OSError, match="camera stop failed"):
        run_scan_capture(camera, None, tmp_path / "capture.raw", ScanCaptureSettings(15000, max_frames=1, recording_format="raw"),
                         CaptureMode(3, 2, 9), None, stop, None, on_diagnostics=snapshots.append)
    assert buffer.returned
    assert snapshots[-1]["error"] == "camera stop failed"
    assert snapshots[-1]["io_queue_depth"] == 0
    with pytest.raises(ValueError, match="incomplete"):
        read_raw_metadata(tmp_path / "capture.raw")


def test_payload_budget_rejected_before_acquisition_or_file_creation(tmp_path, monkeypatch, fake_aravis):
    stop = Event()
    camera = Camera(Stream([], stop), payload=64 * 1024 * 1024)
    snapshots = []
    with pytest.raises(RuntimeError, match="128 MiB"):
        run_scan_capture(camera, None, tmp_path / "capture.raw", ScanCaptureSettings(15000, recording_format="raw"),
                         CaptureMode(3, 2, 9), None, stop, None, on_diagnostics=snapshots.append)
    assert not camera.started
    assert not list(tmp_path.iterdir())
    assert "128 MiB" in snapshots[-1]["error"]


def test_queue_overflow_stops_camera_aborts_raw_and_never_blocks_sentinel(tmp_path, monkeypatch, fake_aravis):
    monkeypatch.setattr(aravis_capture, "_SCAN_QUEUE_MEMORY_BYTES", 36)
    started, allow_write = Event(), Event()
    original = RawStreamWriter.write_frame_raw

    def blocked_write(self, *args, **kwargs):
        started.set()
        assert allow_write.wait(2)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(RawStreamWriter, "write_frame_raw", blocked_write)
    stop = Event()
    buffers = [Buffer(b"\x01" * 6, 3, 2, number=i) for i in range(10)]
    stream = Stream(buffers, stop)
    original_pop = stream.timeout_pop_buffer
    popped = 0

    def pop(timeout):
        nonlocal popped
        if popped == 1:
            assert started.wait(2)
        popped += 1
        return original_pop(timeout)

    stream.timeout_pop_buffer = pop
    camera = Camera(stream, 6)
    errors, snapshots = [], []

    def capture():
        try:
            run_scan_capture(camera, None, tmp_path / "capture.raw", ScanCaptureSettings(15000, recording_format="raw"),
                CaptureMode(3, 2, 9), None, stop, None, on_stage=lambda stage: allow_write.set(), on_diagnostics=snapshots.append)
        except BaseException as exc:
            errors.append(exc)

    thread = Thread(target=capture)
    thread.start()
    thread.join(3)
    if thread.is_alive():
        allow_write.set()
        thread.join(1)
    assert not thread.is_alive()
    assert len(errors) == 1 and "overflow" in str(errors[0])
    assert camera.stopped
    assert snapshots[-1]["io_dropped_frames"] >= 1
    assert snapshots[-1]["io_queue_depth"] == 0
    assert all(buffer.returned for buffer in buffers[:popped])
    with pytest.raises(ValueError, match="incomplete"):
        read_raw_metadata(tmp_path / "capture.raw")


def test_disk_failure_returns_native_buffers_and_aborts_raw(tmp_path, monkeypatch, fake_aravis):
    stop = Event()
    buffers = [Buffer(b"\x01" * 6, 3, 2), Buffer(b"\x02" * 6, 3, 2)]
    stream = Stream(buffers, stop)
    camera = Camera(stream, 6)
    snapshots = []

    def failed_write(self, *args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(RawStreamWriter, "write_frame_raw", failed_write)
    with pytest.raises(OSError, match="disk full"):
        run_scan_capture(camera, None, tmp_path / "capture.raw", ScanCaptureSettings(15000, max_frames=2, recording_format="raw"),
                         CaptureMode(3, 2, 9), None, stop, None, on_diagnostics=snapshots.append)
    assert camera.stopped
    assert stream.popped and all(buffer.returned for buffer in stream.popped)
    assert snapshots[-1]["error"] == "disk full"
    assert snapshots[-1]["io_queue_depth"] == 0
    assert snapshots[-1]["io_dropped_frames"] == snapshots[-1]["delivered_frames"]
    with pytest.raises(ValueError, match="incomplete"):
        read_raw_metadata(tmp_path / "capture.raw")


def test_avi_path_keeps_writer_contract_and_reports_actual_format(tmp_path, monkeypatch, fake_aravis):
    frames = []

    class AviWriter:
        _codec_fourcc = "H264"

        def write_frame_raw(self, data, width, height, pitch):
            frames.append((data, width, height, pitch))

        def close(self):
            return VideoCaptureResult(tmp_path / "capture.avi", "video", len(frames), 3, 2, 8.5,
                                      bits_per_pixel=8, codec_fourcc="H264", pixel_layout="gray8_h264")

    writer_factory = create_autospec(aravis_capture.create_scan_video_writer, return_value=AviWriter())
    monkeypatch.setattr(aravis_capture, "create_scan_video_writer", writer_factory)
    result, _, _, _, _, _ = _run(tmp_path, monkeypatch,
        [Buffer(b"\x01" * 6, 3, 2), Buffer(b"\x02" * 6, 3, 2)], recording_format="avi")
    writer_factory.assert_called_once_with(tmp_path / "capture.avi", 3, 2, 8.5, pixel_format="mono8")
    assert frames[0] == (b"\x01" * 6, 3, 2, 3)
    assert frames[1] == (b"\x02" * 6, 3, 2, 3)
    assert result.diagnostics["actual_format"] == "avi"
    assert result.diagnostics["actual_codec"] == "H264"
    assert not (tmp_path / "capture.raw").exists()


def test_session_forwards_diagnostics_callback(monkeypatch):
    from tis_camera.aravis_backend import AravisSession

    camera = SimpleNamespace(get_device=lambda: "device")
    session = AravisSession(None, camera, SimpleNamespace(serial="native-camera"))
    called = {}

    def run(*args, **kwargs):
        called.update(kwargs)
        return "result"

    monkeypatch.setattr(aravis_capture, "run_scan_capture", run)
    callback = lambda value: None
    assert session.record_scan("capture.raw", ScanCaptureSettings(15000), on_diagnostics=callback) == "result"
    assert called["camera_serial"] == "native-camera"
    assert called["on_diagnostics"] is callback


@pytest.mark.parametrize("bits", [8, 16])
def test_avi_zyfon_preserves_frame_identity_and_skips_png_extraction(tmp_path, monkeypatch, fake_aravis, bits):
    from tis_camera.avi import avi_frame_metadata_path
    from tis_camera.raw_stream import FRAME_DESCRIPTION

    result, meta_path, _, _, _, _ = _run(tmp_path, monkeypatch,
        [Buffer(bytes(6 * (bits // 8)), 3, 2, number=7), Buffer(bytes(6 * (bits // 8)), 3, 2, number=9)],
        bits=bits, recording_format="avi", keep_frame_timestamps=True)
    assert result.source_data_type == "video"
    assert result.bits_per_pixel == bits
    records = list(FRAME_DESCRIPTION.iter_unpack(avi_frame_metadata_path(result.path).read_bytes()))
    assert [record[0] for record in records] == [7, 9]
    assert all(record[1] == 1_000_000_000 and record[2] > 0 for record in records)
    assert records[0][2] <= records[1][2]
    assert not (tmp_path / "capture_frames").exists()
    assert json.loads(meta_path.read_text())["capture_settings"]["zifon_scan"] == {}
