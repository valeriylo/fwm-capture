from __future__ import annotations

import asyncio
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from services.capture.preview import PreviewController, _RawFrameSettings
from services.capture.service import CaptureService
from tis_camera.binning import SensorBinning
from tis_camera.modes import CaptureMode
from tis_camera.roi import SensorRoi


@pytest.fixture
def active_preview():
    preview = PreviewController(SimpleNamespace())
    preview._thread = threading.Thread(target=lambda: preview._stop.wait(10), daemon=True)
    preview._thread.start()
    try:
        yield preview
    finally:
        preview.stop()


def publish(preview, array, timestamp=None):
    settings, epoch = preview._current_settings()
    preview._publish_raw_sample(
        array.tobytes(), array.shape[1], array.shape[0], array.shape[1] * array.dtype.itemsize,
        "mono16" if array.dtype == np.uint16 else "mono8", settings, epoch, timestamp,
    )


class Sampler:
    """Publish one frame only after the consumer has started waiting for it."""

    def __init__(self, preview, region, count, expected_settings=None):
        self.preview = preview
        self.waiting = threading.Event()
        self.original_wait = preview._raw_condition.wait

        def wait(timeout=None):
            self.waiting.set()
            return self.original_wait(timeout)

        preview._raw_condition.wait = wait
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.future = self.executor.submit(preview.sample_calibration, region, count, 1.0, expected_settings=expected_settings)

    def ready(self):
        assert self.waiting.wait(1), "Sampler did not wait for the next fresh frame"
        self.waiting.clear()

    def send(self, array, timestamp=None):
        self.ready()
        publish(self.preview, array, timestamp)

    def close(self):
        self.preview._raw_condition.wait = self.original_wait
        self.executor.shutdown(wait=True)


def test_native_mono16_trace_uses_all_rows_and_region_diagnostics(active_preview):
    preview = active_preview
    preview.configure(pixel_format="mono16", exposure_us=12000, gain_db=4)
    region = {"x_start": 1, "x_end": 3, "y_start": 1, "y_end": 2}
    first = np.array([[1, 257, 65535, 0], [5, 1001, 2001, 0], [6, 40000, 50000, 0], [7, 333, 444, 0]], np.uint16)
    second = np.array([[2, 513, 65001, 0], [8, 3001, 65535, 0], [9, 30000, 35000, 0], [10, 555, 666, 0]], np.uint16)
    sampler = Sampler(preview, region, 2)
    try:
        sampler.send(first)
        sampler.send(second)
        result = sampler.future.result(timeout=1)
    finally:
        sampler.close()
    np.testing.assert_allclose(result["intensity"], np.stack([first[:, 1:3], second[:, 1:3]]).mean(axis=(0, 2)))
    assert len(result["intensity"]) == 4
    assert result["bit_depth"] == 16
    assert result["frame_count"] == 2
    assert result["saturated_fraction"] == 0.25
    assert result["signal_min"] == 1001
    assert result["signal_max"] == 65535
    assert result["signal_mean"] == (1001 + 2001 + 3001 + 65535) / 4
    assert result["settings"]["exposure_us"] == 12000
    assert result["region"] == region
    assert result["sampled_at"].endswith("+00:00")


def test_existing_stale_and_duplicate_snapshots_are_not_counted(active_preview):
    preview = active_preview
    old = np.full((3, 4), 255, np.uint8)
    publish(preview, old)
    region = {"x_start": 0, "x_end": 4, "y_start": 0, "y_end": 3}
    sampler = Sampler(preview, region, 2)
    try:
        sampler.send(old, timestamp=time.monotonic() - 10)
        sampler.ready()
        with preview._raw_condition:
            preview._raw_condition.notify_all()
        first = np.full((3, 4), 10, np.uint8)
        sampler.send(first)
        sampler.ready()
        with preview._raw_condition:
            preview._raw_condition.notify_all()
        sampler.send(np.full((3, 4), 20, np.uint8))
        result = sampler.future.result(timeout=1)
    finally:
        sampler.close()
    assert result["intensity"] == [15, 15, 15]
    assert result["saturated_fraction"] == 0
    assert result["frame_count"] == 2


def test_raw_snapshot_is_immutable_and_does_not_retain_history(active_preview):
    preview = active_preview
    settings, epoch = preview._current_settings()
    # Padding must not become detector pixels. A mutable producer buffer is copied.
    data = bytearray([10, 20, 255, 30, 40, 255])
    preview._publish_raw_sample(data, 2, 2, 3, "mono8", settings, epoch)
    sample = preview.get_latest_raw_sample()
    data[:] = b"\0" * len(data)
    np.testing.assert_array_equal(sample.data, [[10, 20], [30, 40]])
    assert sample.data.flags.writeable is False
    with pytest.raises(ValueError):
        sample.data[0, 0] = 1
    with pytest.raises(ValueError):
        sample.data.setflags(write=True)
    publish(preview, np.zeros((2, 2), np.uint8))
    assert preview.get_latest_raw_sample() is not sample
    assert preview.get_latest_raw_sample().frame_number > sample.frame_number


def test_mono16_padding_and_original_low_bits_are_preserved(active_preview):
    preview = active_preview
    settings, epoch = preview._current_settings()
    data = np.array([[257, 65001, 65535], [12345, 513, 65535]], np.uint16)
    preview._publish_raw_sample(data.tobytes(), 2, 2, 6, "mono16", settings, epoch)
    np.testing.assert_array_equal(preview.get_latest_raw_sample().data, data[:, :2])


@pytest.mark.parametrize("change", ["configure", "properties", "stop"])
def test_settings_change_or_preview_stop_aborts_sampling(active_preview, change):
    preview = active_preview
    sampler = Sampler(preview, {"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, 2)
    try:
        sampler.send(np.zeros((2, 2), np.uint8))
        sampler.ready()
        if change == "configure":
            preview.configure(exposure_us=12345)
        elif change == "properties":
            preview.camera_properties_changed({"Gain": 2.5})
        else:
            preview.stop()
        with pytest.raises(RuntimeError, match="changed|stopped"):
            sampler.future.result(timeout=1)
    finally:
        sampler.close()
    assert preview.get_latest_raw_sample() is None


def test_geometry_change_without_new_epoch_is_rejected(active_preview):
    preview = active_preview
    sampler = Sampler(preview, {"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, 2)
    try:
        sampler.send(np.zeros((2, 2), np.uint8))
        sampler.send(np.zeros((3, 2), np.uint8))
        with pytest.raises(RuntimeError, match="geometry"):
            sampler.future.result(timeout=1)
    finally:
        sampler.close()


def test_rapid_stop_and_restart_aborts_even_if_sampler_misses_stopped_flag(active_preview, monkeypatch):
    preview = active_preview
    preview._manager = SimpleNamespace(is_connected=True)
    monkeypatch.setattr(preview, "_run", lambda: preview._stop.wait(10))
    preview.configure(max_fps=30)
    waiting = threading.Event()
    resume = threading.Event()

    def delayed_wait(timeout=None):
        # Hold the sampler outside the frame lock until the stop flag has cleared again.
        preview._raw_condition.release()
        try:
            waiting.set()
            assert resume.wait(1)
        finally:
            preview._raw_condition.acquire()

    monkeypatch.setattr(preview._raw_condition, "wait", delayed_wait)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(preview.sample_calibration, {"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, 2, 1)
        assert waiting.wait(1)
        epoch = preview._settings_epoch
        preview.stop()
        preview.start(max_fps=30)
        assert preview.is_active and not preview._stop.is_set()
        assert preview._settings_epoch == epoch + 2
        resume.set()
        with pytest.raises(RuntimeError, match="settings changed"):
            future.result(timeout=1)


def test_native_settings_change_without_epoch_is_rejected(active_preview):
    preview = active_preview
    settings, _ = preview._current_settings()
    sampler = Sampler(preview, {"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, 2)
    try:
        sampler.send(np.zeros((2, 2), np.uint8))
        sampler.ready()
        preview._applied_raw_settings = (settings, _RawFrameSettings(None, "mono8", SensorBinning(), None, 99999, 3))
        publish(preview, np.zeros((2, 2), np.uint8))
        with pytest.raises(RuntimeError, match="settings"):
            sampler.future.result(timeout=1)
    finally:
        sampler.close()


def test_missing_fresh_frames_times_out(active_preview):
    with pytest.raises(TimeoutError, match="fresh"):
        active_preview.sample_calibration({"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, 1, timeout=0.03)


@pytest.mark.parametrize("expected", [
    {"mode": "2048x1536@60"}, {"pixel_format": "mono16"}, {"exposure_us": 12345},
    {"gain_db": 10}, {"binning": {"horizontal": 2, "vertical": 2}},
    {"roi": {"x": 0, "y": 0, "width": 2, "height": 2}},
])
def test_unapplied_expected_settings_are_rejected_before_waiting(active_preview, expected):
    with pytest.raises(RuntimeError, match="do not match"):
        active_preview.sample_calibration({"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, 1, expected_settings=expected)


def test_expected_frame_geometry_rejects_region_selected_on_old_frame(active_preview):
    sampler = Sampler(active_preview, {"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, 1,
                      expected_settings={"frame_width": 4, "frame_height": 4})
    try:
        sampler.send(np.zeros((2, 2), np.uint8))
        with pytest.raises(RuntimeError, match="geometry"):
            sampler.future.result(timeout=1)
    finally:
        sampler.close()


def test_expected_requested_sensor_roi_is_compared_before_binning(active_preview):
    preview = active_preview
    preview.configure(pixel_format="mono16", mode="2048x1536@60", roi=SensorRoi(20, 10, 8, 6),
                      binning=SensorBinning(2, 2), exposure_us=12345, gain_db=3)
    expected = {"pixel_format": "Mono16", "mode": "2048x1536@60",
                "roi": {"x": 20, "y": 10, "width": 8, "height": 6},
                "binning": {"horizontal": 2, "vertical": 2}, "exposure_us": 12345,
                "gain_db": 3, "frame_width": 4, "frame_height": 3}
    sampler = Sampler(preview, {"x_start": 0, "x_end": 4, "y_start": 0, "y_end": 3}, 1, expected)
    try:
        sampler.send(np.full((3, 4), 513, np.uint16))
        assert sampler.future.result(timeout=1)["intensity"] == [513, 513, 513]
    finally:
        sampler.close()


def test_inactive_preview_cannot_be_sampled():
    preview = PreviewController(SimpleNamespace())
    with pytest.raises(RuntimeError, match="active"):
        preview.sample_calibration({"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2})


@pytest.mark.parametrize("region", [
    {}, {"x_start": 0, "x_end": 2, "y_start": 0},
    {"x_start": -1, "x_end": 2, "y_start": 0, "y_end": 2},
    {"x_start": 1, "x_end": 1, "y_start": 0, "y_end": 2},
    {"x_start": 0, "x_end": 2, "y_start": 2, "y_end": 1},
    {"x_start": 0.5, "x_end": 2, "y_start": 0, "y_end": 2},
    {"x_start": True, "x_end": 2, "y_start": 0, "y_end": 2},
    {"x_start": 0, "x_end": 20, "y_start": 0, "y_end": 2},
    {"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 20},
])
def test_invalid_regions_are_rejected(active_preview, region):
    publish(active_preview, np.zeros((3, 4), np.uint8))
    with pytest.raises(ValueError, match="region"):
        active_preview.sample_calibration(region)


@pytest.mark.parametrize("count", [0, -1, 65, True, 1.5])
def test_invalid_frame_counts_are_rejected(active_preview, count):
    with pytest.raises(ValueError, match="frame_count"):
        active_preview.sample_calibration({"x_start": 0, "x_end": 2, "y_start": 0, "y_end": 2}, count)


def test_aravis_preserves_actual_binned_roi_and_readback(monkeypatch):
    from tis_camera import aravis_capture

    actual_roi = SensorRoi(offset_x=12, offset_y=6, width=100, height=50)
    monkeypatch.setattr(aravis_capture, "apply_capture_settings", lambda *args, **kwargs: actual_roi)
    aravis = SimpleNamespace(Buffer=SimpleNamespace(new_allocate=lambda payload: payload))
    monkeypatch.setitem(sys.modules, "gi.repository", SimpleNamespace(Aravis=aravis))
    stream = SimpleNamespace(push_buffer=lambda buffer: None)
    camera = SimpleNamespace(stop_acquisition=lambda: None, get_payload=lambda: 1000,
                             create_stream=lambda *args: stream, start_acquisition=lambda: None)
    device = SimpleNamespace(get_float_feature_value=lambda name: {"ExposureTime": 12345.0, "Gain": 4.5}[name])
    manager = SimpleNamespace(_resolve_mode_unlocked=lambda mode: CaptureMode(2048, 1536, 60))
    preview = PreviewController(manager)
    preview.configure(mode="2048x1536@60", binning=SensorBinning(2, 2), roi=SensorRoi(25, 13, 200, 100), gain_db=4)
    settings, epoch = preview._current_settings()
    preview._apply_aravis_stream_settings(SimpleNamespace(camera=camera, device=device), settings)
    preview._publish_raw_sample(bytes(100 * 50), 100, 50, 100, "mono8", settings, epoch)
    snapshot = preview.get_latest_raw_sample().settings.as_dict()
    assert snapshot["roi"] == {"offset_x": 12, "offset_y": 6, "width": 100, "height": 50}
    assert snapshot["binning"] == {"horizontal": 2, "vertical": 2}
    assert snapshot["exposure_us"] == 12345
    assert snapshot["gain_db"] == 4.5


def test_ic4_publishes_original_data_before_jpeg_and_releases_image(monkeypatch):
    data = np.array([[257, 513], [1001, 65001]], np.uint16)
    image = SimpleNamespace(image_type=SimpleNamespace(width=2, height=2, pixel_format=SimpleNamespace(name="Mono16")), pitch=4, release=Mock())
    grabber = SimpleNamespace(device_property_map=SimpleNamespace(), stream_stop=Mock())
    session = SimpleNamespace(ic4=SimpleNamespace(), grabber=grabber)
    manager = SimpleNamespace(_lock=threading.RLock(), _alive=lambda: True, _session=session)
    preview = PreviewController(manager)
    monkeypatch.setattr(preview, "_apply_ic4_stream_settings", lambda *args: (SimpleNamespace(snap_single=lambda timeout: image), 10000, 250))
    monkeypatch.setattr("services.capture.preview.image_buffer_to_bytes", lambda image: data.tobytes())

    def encode(*args, **kwargs):
        sample = preview.get_latest_raw_sample()
        np.testing.assert_array_equal(sample.data, data)
        assert sample.data.dtype == np.uint16
        preview._stop.set()
        return b"jpeg"

    monkeypatch.setattr("services.capture.preview._raw_bytes_to_jpeg", encode)
    preview._run_ic4()
    image.release.assert_called_once()
    assert preview.get_latest_frame() == (b"jpeg", 1)


def test_aravis_publishes_original_data_before_jpeg(monkeypatch):
    from tis_camera import aravis_capture

    data = np.array([[257, 513], [1001, 65001]], np.uint16)
    returned = []
    stream = SimpleNamespace(timeout_pop_buffer=lambda timeout: b"buffer", try_pop_buffer=lambda: None, push_buffer=returned.append)
    manager = SimpleNamespace(_lock=threading.RLock(), _alive=lambda: True,
                              _session=SimpleNamespace(camera=SimpleNamespace(stop_acquisition=Mock())))
    preview = PreviewController(manager)
    preview.configure(pixel_format="mono16")
    monkeypatch.setattr(preview, "_apply_aravis_stream_settings", lambda *args: (stream, 250000))
    monkeypatch.setattr(aravis_capture, "buffer_frame_payload", lambda buffer: (data.tobytes(), 2, 2, 4))

    def encode(*args):
        assert returned == [b"buffer"]
        sample = preview.get_latest_raw_sample()
        np.testing.assert_array_equal(sample.data, data)
        preview._stop.set()
        return b"jpeg"

    monkeypatch.setattr("services.capture.preview._raw_bytes_to_jpeg", encode)
    preview._run_aravis()
    assert preview.get_latest_frame() == (b"jpeg", 1)


def test_sampling_does_not_block_serial_camera_executor():
    service = object.__new__(CaptureService)
    service._executor = ThreadPoolExecutor(max_workers=1)
    service._recording = SimpleNamespace(is_recording=lambda: False)
    started = threading.Event()
    release = threading.Event()

    def sample(*args, **kwargs):
        started.set()
        assert release.wait(1)
        return {"frame_count": 8}

    service._preview = SimpleNamespace(sample_calibration=sample)

    async def run():
        task = asyncio.create_task(service.sample_calibration({}))
        assert await asyncio.to_thread(started.wait, 1)
        try:
            assert await asyncio.wait_for(service._run(lambda: "camera status"), 0.5) == "camera status"
        finally:
            release.set()
        assert await task == {"frame_count": 8}

    try:
        asyncio.run(run())
    finally:
        service._executor.shutdown(wait=True)


@pytest.mark.parametrize("busy_at_start", [True, False])
def test_service_rejects_recording_and_processing(busy_at_start):
    service = object.__new__(CaptureService)
    busy = Mock(side_effect=[busy_at_start, True])
    service._recording = SimpleNamespace(is_recording=busy)
    sampler = Mock(return_value={})
    service._preview = SimpleNamespace(sample_calibration=sampler)
    with pytest.raises(RuntimeError, match="recording|Recording"):
        asyncio.run(service.sample_calibration({}))
    assert sampler.call_count == (0 if busy_at_start else 1)


def test_direct_property_write_invalidates_samples_before_hardware_access(active_preview):
    service = object.__new__(CaptureService)
    service._executor = ThreadPoolExecutor(max_workers=1)
    service._preview = active_preview
    publish(active_preview, np.zeros((2, 2), np.uint8))
    epoch = active_preview._settings_epoch

    def write(values):
        assert active_preview._settings_epoch == epoch + 1
        assert active_preview.get_latest_raw_sample() is None
        assert active_preview._current_settings()[0].exposure_us == 12345
        return []

    service._manager = SimpleNamespace(set_properties=write)
    try:
        assert asyncio.run(service.set_properties({"ExposureTime": 12345})) == []
    finally:
        service._executor.shutdown(wait=True)


def test_camera_status_marks_postprocessing_as_busy():
    from shared.schemas.camera import CameraStatus

    service = object.__new__(CaptureService)
    service._executor = ThreadPoolExecutor(max_workers=1)
    service._manager = SimpleNamespace(get_status=lambda: CameraStatus(connected=True))
    service._preview = SimpleNamespace(is_active=False)
    service._recording = SimpleNamespace(get_active_status=lambda: SimpleNamespace(status="processing"))
    try:
        assert asyncio.run(service.get_status()).recording_active is True
    finally:
        service._executor.shutdown(wait=True)
