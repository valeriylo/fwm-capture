"""Offline native-frame acquisition fixtures; never open a physical device."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import copy
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest

from services.capture.preview import PreviewController, _RawFrameSettings, _raw_bytes_to_jpeg
from services.capture.service import CaptureService
from services.dark_current.acquisition import DarkCurrentController, _Features
from services.dark_current.store import DarkCurrentStore
from shared.schemas.camera import CameraStatus
from shared.schemas.recording import RecordingConfig
from tis_camera.binning import SensorBinning
from tis_camera.modes import parse_mode
from tis_camera.roi import SensorRoi


class FakeProperties:
    def __init__(self):
        self.values = {"Width": 8, "Height": 6, "OffsetX": 0, "OffsetY": 0,
                       "BinningHorizontal": 1, "BinningVertical": 1,
                       "ExposureTime": 333., "Gain": 3., "AcquisitionFrameRate": 60.,
                       "PixelFormat": "Mono8", "ExposureAuto": "Off", "GainAuto": "Off", "OffsetAutoCenter": "Off",
                       "SensorWidth": 8, "SensorHeight": 6}
        self.formats = ["Mono8", "Mono16"]
        self.maximum_binning = 2
        self.fail_restore = False
        self.writes = []

    def find_integer(self, name):
        horizontal = self.values["BinningHorizontal"]
        vertical = self.values["BinningVertical"]
        bounds = {"Width": (1, 8 // horizontal), "Height": (1, 6 // vertical),
                  "OffsetX": (0, 8 // horizontal - self.values["Width"]),
                  "OffsetY": (0, 6 // vertical - self.values["Height"]),
                  "BinningHorizontal": (1, self.maximum_binning), "BinningVertical": (1, self.maximum_binning)}
        lower, upper = bounds[name]
        return SimpleNamespace(minimum=lower, maximum=upper, increment=1,
                               increment_mode=SimpleNamespace(name="INCREMENT"))

    def find_float(self, name):
        lower, upper = {"ExposureTime": (5., 2e6), "Gain": (0., 12.), "AcquisitionFrameRate": (1., 60.)}[name]
        return SimpleNamespace(minimum=lower, maximum=upper, increment_mode=SimpleNamespace(name="CONTINUOUS"))

    def find_enumeration(self, name):
        assert name == "PixelFormat"
        return SimpleNamespace(entries=[SimpleNamespace(name=value, is_available=True) for value in self.formats])

    def get_value_int(self, name):
        return int(self.values[name])

    def get_value_float(self, name):
        return float(self.values[name])

    def get_value_str(self, name):
        return str(self.values[name])

    def set_value(self, name, value):
        if self.fail_restore:
            raise OSError("fake restore failure")
        if name in {"BinningHorizontal", "BinningVertical"}:
            dimension, maximum = ("Width", 8) if name.endswith("Horizontal") else ("Height", 6)
            if self.values[dimension] > maximum // value:
                raise ValueError("must shrink frame before binning")
        if name in {"Width", "Height", "OffsetX", "OffsetY"}:
            limits = self.find_integer(name)
            assert limits.minimum <= value <= limits.maximum
        self.writes.append((name, value))
        self.values[name] = value


class FakeManager:
    def __init__(self):
        self._lock = threading.RLock()
        self.properties = FakeProperties()
        self._session = SimpleNamespace(backend_name="ic4", grabber=SimpleNamespace(device_property_map=self.properties))
        self.connected = True

    @property
    def is_connected(self):
        return self.connected

    @property
    def session(self):
        if not self.connected:
            raise RuntimeError("Fake camera disconnected")
        return self._session

    def get_status(self):
        return CameraStatus(connected=self.connected, serial="FAKE-DARK-ONLY", model="FAKE 8x6")


class NativePreview(PreviewController):
    """Actual averaging/epoch logic with a synthetic native-frame producer."""

    def __init__(self, manager):
        super().__init__(manager)
        self.hold = threading.Event()
        self.fail_configuration = False
        self.round_exposure = lambda value: value
        self.round_gain = lambda value: value

    def _run(self):
        applied = -1
        counter = 0
        try:
            while not self._stop.is_set():
                if self.hold.is_set():
                    self._stop.wait(.005)
                    continue
                settings, epoch = self._current_settings()
                if applied != epoch:
                    if self.fail_configuration:
                        self._stream_error = "fake unsupported capture settings"
                        self._stop.wait(.01)
                        continue
                    mode = parse_mode(settings.mode or "8x6@60")
                    bh, bv = settings.binning.as_tuple()
                    roi = settings.roi or SensorRoi.full_sensor(mode.width, mode.height)
                    width, height = roi.width // bh, roi.height // bv
                    actual_exposure = self.round_exposure(settings.exposure_us or 333)
                    actual_gain = self.round_gain(settings.gain_db if settings.gain_db is not None else 3)
                    actual_roi = SensorRoi(roi.offset_x // bh, roi.offset_y // bv, width, height)
                    with self._manager._lock:
                        rate_limit = self._manager.properties.find_float("AcquisitionFrameRate")
                        frame_rate = max(rate_limit.minimum, min(rate_limit.maximum, mode.fps))
                        self._manager.properties.values.update(
                            Width=width, Height=height, OffsetX=actual_roi.offset_x, OffsetY=actual_roi.offset_y,
                            BinningHorizontal=bh, BinningVertical=bv, ExposureTime=actual_exposure, Gain=actual_gain,
                            PixelFormat=settings.pixel_format.replace("mono", "Mono"), AcquisitionFrameRate=frame_rate)
                    confirmed = _RawFrameSettings(mode.as_string(), settings.pixel_format, settings.binning,
                                                  actual_roi, actual_exposure, actual_gain, frame_rate=frame_rate)
                    self._applied_raw_settings = (settings, confirmed)
                    applied, counter = epoch, 0
                counter += 1
                dtype = np.uint16 if settings.pixel_format == "mono16" else np.uint8
                value = np.iinfo(dtype).max if counter <= 3 else (1001 if dtype == np.uint16 else 20)
                data = np.full((height, width), value, dtype=dtype)
                self._publish_raw_sample(data.tobytes(), width, height, width * data.dtype.itemsize,
                                         settings.pixel_format, settings, epoch)
                if settings.encode_jpeg:
                    jpeg = _raw_bytes_to_jpeg(data.tobytes(), width, height, width * data.dtype.itemsize,
                                             settings.pixel_format, settings.jpeg_quality)
                    with self._frame_lock:
                        self._latest_frame = jpeg
                        self._frame_number += 1
                self._stop.wait(.005)
        finally:
            self._invalidate_raw_sample()


def request(**changes):
    result = {"name": "Offline dark profile", "mode": "8x6@60",
              "exposure_min_us": 100., "exposure_max_us": 100., "exposure_points": 1,
              "gain_min_db": 0., "gain_max_db": 0., "gain_points": 1, "frame_count": 2,
              "pixel_formats": ["mono8", "mono16"],
              "binnings": [{"horizontal": 1, "vertical": 1}, {"horizontal": 2, "vertical": 2}], "roi": None}
    result.update(changes)
    return result


@pytest.fixture
def controller(tmp_path):
    manager = FakeManager()
    preview = NativePreview(manager)
    recording = SimpleNamespace(is_recording=lambda: False)
    result = DarkCurrentController(manager, preview, recording, DarkCurrentStore(tmp_path / "dark"))
    yield result
    result.finish()
    preview.stop()


def completed(controller, job_id, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = controller.status(job_id)
        if state["status"] in {"completed", "failed", "cancelled"}:
            controller._jobs[job_id].thread.join(1)
            return state
        time.sleep(.005)
    raise AssertionError(f"Fake job did not terminate: {controller.status(job_id)}")


def test_log_exposure_linear_gain_geometry_estimates_and_readonly_plan(controller):
    before = copy.deepcopy(controller._manager.properties.values)
    plan = controller.plan(request(exposure_min_us=10, exposure_max_us=1000, exposure_points=3,
                                   gain_min_db=0, gain_max_db=6, gain_points=3))
    assert plan["exposures_us"] == [10, 100, 1000]
    assert plan["gains_db"] == [0, 3, 6]
    assert plan["configurations"] == 36 and plan["frames"] == 36 * 5
    assert plan["estimated_bytes"] >= 18 * (8 * 6 + 4 * 3) * 4
    assert plan["estimated_seconds"] > 0
    assert controller._manager.properties.values == before
    assert controller._preview.is_active is False and controller.active() is None


def test_native_both_depths_and_binnings_publish_only_complete_profile_and_restore(controller):
    before = copy.deepcopy(controller._manager.properties.values)
    job = controller.start(request())
    state = completed(controller, job["job_id"])
    assert state["status"] == "completed", state
    assert state["progress"] == 1 and state["completed_configurations"] == 4
    assert state["remaining_seconds"] == 0
    profile = controller.store.list_profiles()[0]
    assert len(profile["entries"]) == 4 and state["profile_id"] == profile["id"]
    for entry in profile["entries"]:
        mean, _ = controller.store.lookup(profile["id"], entry["settings"])
        settings = entry["settings"]
        assert mean.dtype == np.float32
        assert mean.shape == (settings["video_height"], settings["video_width"])
        np.testing.assert_array_equal(mean, 1001 if settings["bits_per_pixel"] == 16 else 20)
    assert controller._manager.properties.values == before
    assert controller._preview.is_active is False and controller.active() is None
    assert controller._jobs[job["job_id"]].thread.daemon is False


def test_actual_rounded_readbacks_are_saved_and_warned(controller):
    controller._preview.round_exposure = round
    controller._preview.round_gain = round
    state = completed(controller, controller.start(request(exposure_min_us=100.4, exposure_max_us=100.4,
                        gain_min_db=1.4, gain_max_db=1.4))["job_id"])
    assert state["status"] == "completed", state
    assert any("округлена" in warning for warning in state["warnings"])
    profile = controller.store.list_profiles()[0]
    assert all(entry["settings"]["exposure_us"] == 100 and entry["settings"]["gain_db"] == 1 for entry in profile["entries"])


def test_rounded_duplicate_grid_aborts_instead_of_publishing_partial_profile(controller):
    controller._preview.round_exposure = lambda value: 100.
    state = completed(controller, controller.start(request(exposure_max_us=101., exposure_points=2))["job_id"])
    assert state["status"] == "failed" and "одинаковым" in state["error"]
    assert controller.store.list_profiles() == []
    assert list(controller.store.root.iterdir()) == []


def test_cancel_and_finish_join_without_averaging_cached_or_missing_frames(controller):
    controller._preview.hold.set()
    job = controller.start(request())
    assert controller.active()["job_id"] == job["job_id"]
    assert controller.cancel(job["job_id"])["status"] == "cancelling"
    started = time.monotonic()
    controller.finish()
    assert time.monotonic() - started < 1
    state = controller.status(job["job_id"])
    assert state["status"] == "cancelled" and state["profile_id"] is None
    assert not controller._jobs[job["job_id"]].thread.is_alive()
    assert controller.store.list_profiles() == [] and controller.active() is None


def test_previous_preview_and_actual_geometry_properties_are_restored(controller):
    preview = controller._preview
    preview.start("8x6@60", "mono16", binning=SensorBinning(2, 2), exposure_us=333, gain_db=3)
    deadline = time.monotonic() + 1
    while preview.get_latest_raw_sample() is None and time.monotonic() < deadline:
        time.sleep(.005)
    before = copy.deepcopy(controller._manager.properties.values)
    state = completed(controller, controller.start(request(pixel_formats=["mono8"], binnings=[{"horizontal": 1, "vertical": 1}]))["job_id"])
    assert state["status"] == "completed", state
    assert preview.is_active and preview._current_settings()[0].encode_jpeg is True
    assert controller._manager.properties.values == before


@pytest.mark.parametrize("failure", ["configuration", "write", "restore", "snapshot"])
def test_failure_never_publishes_profile_or_leaves_controller_thread(failure, controller, monkeypatch):
    if failure == "configuration":
        controller._preview.fail_configuration = True
    elif failure == "write":
        monkeypatch.setattr(controller.store, "add_entry", lambda *args: (_ for _ in ()).throw(OSError("disk full")))
    elif failure == "restore":
        controller._manager.properties.fail_restore = True
    else:
        monkeypatch.setattr(controller._preview, "snapshot_configuration", lambda: (_ for _ in ()).throw(RuntimeError("snapshot failure")))
    state = completed(controller, controller.start(request())["job_id"])
    assert state["status"] == "failed" and state["error"]
    assert state["profile_id"] is None and controller.active() is None
    assert controller.store.list_profiles() == []


@pytest.mark.parametrize("change", ["format", "binning", "exposure", "roi", "disconnected", "recording", "bytes", "space"])
def test_unsupported_plan_rejected_before_camera_start(change, controller, monkeypatch):
    payload = request()
    if change == "format":
        controller._manager.properties.formats = ["Mono8"]
    elif change == "binning":
        controller._manager.properties.maximum_binning = 1
    elif change == "exposure":
        payload.update(exposure_min_us=1, exposure_max_us=1)
    elif change == "roi":
        payload["roi"] = {"x": 1, "y": 0, "width": 6, "height": 6}
    elif change == "disconnected":
        controller._manager.connected = False
    elif change == "recording":
        controller._recording.is_recording = lambda: True
    elif change == "bytes":
        monkeypatch.setattr("services.dark_current.acquisition.MAX_PROFILE_BYTES", 1)
    else:
        monkeypatch.setattr("services.dark_current.acquisition.shutil.disk_usage", lambda path: SimpleNamespace(free=1))
    with pytest.raises((ValueError, RuntimeError)):
        controller.start(payload)
    assert controller.active() is None and not controller._preview.is_active


def test_pending_camera_operation_and_active_dark_reservation_are_mutually_exclusive(controller):
    with controller.camera_operation():
        with pytest.raises(RuntimeError, match="занята"):
            controller.start(request())
    controller._preview.hold.set()
    controller.start(request())
    with pytest.raises(RuntimeError, match="занята"):
        with controller.camera_operation():
            raise AssertionError("camera mutation must not run")


def test_job_request_is_effective_and_immutable_for_reloaded_ui(controller):
    controller._preview.hold.set()
    payload = request(mode=None, name="  Recover this name  ")
    job = controller.start(payload)
    payload["name"] = "changed after start"
    payload["binnings"][0]["horizontal"] = 2
    state = controller.status(job["job_id"])
    assert state["request"]["name"] == "Recover this name"
    assert state["request"]["mode"] == "8x6@60"
    assert state["request"]["binnings"][0]["horizontal"] == 1
    state["request"]["name"] = "changed response"
    state["request"]["binnings"][0]["horizontal"] = 2
    recovered = controller.active()["request"]
    assert recovered["name"] == "Recover this name"
    assert recovered["binnings"][0]["horizontal"] == 1


def test_cancel_during_profile_commit_removes_only_new_profile(controller, monkeypatch):
    started, release = threading.Event(), threading.Event()
    complete_profile = controller.store.complete

    def commit(*args):
        started.set()
        assert release.wait(2)
        return complete_profile(*args)

    monkeypatch.setattr(controller.store, "complete", commit)
    job = controller.start(request())
    assert started.wait(2)
    state = controller.status(job["job_id"])
    assert state["stage"] == "finalizing" and state["progress"] < 1
    assert state["remaining_seconds"] is None
    controller.cancel(job["job_id"])
    release.set()
    state = completed(controller, job["job_id"])
    assert state["status"] == "cancelled" and state["profile_id"] is None
    assert controller.store.list_profiles() == []


@pytest.mark.parametrize("method,args", [("connect", ()), ("disconnect", ()), ("start_preview", ()),
    ("stop_preview", ()), ("set_properties", ({"Gain": 2},)), ("sample_calibration", ({},)),
    ("start_recording", (RecordingConfig(exposure_us=100),)), ("stop_recording", ("any",))])
def test_capture_service_mutations_cannot_race_dark_job(method, args, controller):
    service = object.__new__(CaptureService)
    service._dark_current = controller
    controller._preview.hold.set()
    controller.start(request())
    with pytest.raises(RuntimeError, match="тёмного тока"):
        asyncio.run(getattr(service, method)(*args))


def test_dark_start_cannot_race_pending_calibration_sampling(controller):
    service = object.__new__(CaptureService)
    service._dark_current, service._recording = controller, controller._recording
    service._executor = ThreadPoolExecutor(max_workers=1)
    began, release = threading.Event(), threading.Event()

    def sample(*args, **kwargs):
        began.set()
        assert release.wait(2)
        return {"frame_count": 2}

    service._preview = SimpleNamespace(sample_calibration=sample)

    async def run():
        pending = asyncio.create_task(service.sample_calibration({}))
        assert await asyncio.to_thread(began.wait, 1)
        try:
            with pytest.raises(RuntimeError, match="занята"):
                await service.start_dark_current(request())
        finally:
            release.set()
        assert await pending == {"frame_count": 2}

    try:
        asyncio.run(run())
    finally:
        service._executor.shutdown(wait=True)


def test_status_exposes_dark_acquisition_without_user_preview(controller):
    service = object.__new__(CaptureService)
    service._dark_current, service._recording = controller, SimpleNamespace(get_active_status=lambda: None)
    service._preview, service._manager = controller._preview, controller._manager
    service._executor = ThreadPoolExecutor(max_workers=1)
    controller._preview.hold.set()
    controller.start(request())
    try:
        status = asyncio.run(service.get_status())
        assert status.dark_current_active is True and status.preview_active is False
    finally:
        service._executor.shutdown(wait=True)


def test_native_average_fresh_unique_frames_settling_low_bits_and_timeout():
    preview = PreviewController(SimpleNamespace())
    preview.configure("8x6@60", "mono16", exposure_us=100, gain_db=0, encode_jpeg=False)
    preview._thread = threading.Thread(target=lambda: preview._stop.wait(2), daemon=True)
    preview._thread.start()
    settings, epoch = preview._current_settings()
    actual = _RawFrameSettings(settings.mode, "mono16", settings.binning, SensorRoi(0, 0, 2, 2), 100, 0)
    preview._applied_raw_settings = (settings, actual)
    original_wait = preview._raw_condition.wait
    waiting = threading.Event()

    def wait(timeout=None):
        waiting.set()
        return original_wait(timeout)

    preview._raw_condition.wait = wait
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(preview.average_native_frames, 2, threading.Event(), timeout=1)
    try:
        for value in (65535, 65535, 65535, 1001, 1003):
            assert waiting.wait(1)
            waiting.clear()
            data = np.full((2, 2), value, np.uint16)
            preview._publish_raw_sample(data.tobytes(), 2, 2, 4, "mono16", settings, epoch)
        result = future.result(1)
        np.testing.assert_array_equal(result["mean"], np.full((2, 2), 1002, np.float32))
        assert result["frame_count"] == 2 and result["bit_depth"] == 16
        # Re-notifying a cached frame must not count it as a fresh exposure.
        with pytest.raises(TimeoutError, match="fresh"):
            preview.average_native_frames(2, threading.Event(), timeout=.02)
    finally:
        preview._raw_condition.wait = original_wait
        executor.shutdown(wait=True)
        preview.stop()


def test_hardware_restore_shrinks_before_switching_back_to_binning():
    manager = FakeManager()
    features = _Features(manager.session)
    original = features.snapshot()
    original.update(BinningHorizontal=2, BinningVertical=2, Width=4, Height=3)
    features.restore(original)
    writes = manager.properties.writes
    assert writes.index(("Width", 4)) < writes.index(("BinningHorizontal", 2))
    assert features.snapshot() == original


def test_hardware_restore_shortens_exposure_before_restoring_faster_frame_rate():
    manager = FakeManager()
    features = _Features(manager.session)
    original = features.snapshot()
    manager.properties.values.update(ExposureTime=2e6, AcquisitionFrameRate=.5)
    write = manager.properties.set_value

    def set_value(name, value):
        if name == "AcquisitionFrameRate" and value > 1e6 / manager.properties.values["ExposureTime"]:
            raise ValueError("frame rate exceeds exposure-dependent limit")
        return write(name, value)

    manager.properties.set_value = set_value
    features.restore(original)
    assert features.snapshot() == original


def test_aravis_short_native_polls_do_not_restart_long_exposure_or_encode_jpeg(monkeypatch):
    from tis_camera import aravis_capture

    manager = FakeManager()
    manager._alive = lambda: True
    manager._session = SimpleNamespace(camera=SimpleNamespace(stop_acquisition=lambda: None))
    preview = PreviewController(manager)
    preview.configure("8x6@60", "mono16", exposure_us=1e6, gain_db=0, encode_jpeg=False)
    polls = iter([None] * 6 + [b"valid-frame"])
    stream = SimpleNamespace(timeout_pop_buffer=lambda timeout: next(polls), try_pop_buffer=lambda: None,
                             push_buffer=lambda frame: None)
    setups = []
    monkeypatch.setattr(preview, "_apply_aravis_stream_settings", lambda *args: (setups.append(1) or stream, 3_000_000))
    data = np.array([[1001, 65001]], np.uint16)
    monkeypatch.setattr(aravis_capture, "buffer_frame_payload", lambda frame: (data.tobytes(), 2, 1, 4))
    monkeypatch.setattr("services.capture.preview._raw_bytes_to_jpeg", lambda *args, **kwargs: pytest.fail("native acquisition encoded JPEG"))
    publish = preview._publish_raw_sample

    def published(*args, **kwargs):
        publish(*args, **kwargs)
        preview._stop.set()

    monkeypatch.setattr(preview, "_publish_raw_sample", published)
    preview._run_aravis()
    assert len(setups) == 1
    np.testing.assert_array_equal(preview.get_latest_raw_sample().data, data)
    assert preview.get_latest_frame()[0] is None


@pytest.mark.parametrize("fps", [60, 120])
def test_selected_frame_rate_reaches_camera_and_profile_metadata(controller, monkeypatch, fps):
    properties = controller._manager.properties
    original = copy.deepcopy(properties.values)
    find_float = properties.find_float
    def supported_rates(name):
        if name == "AcquisitionFrameRate":
            return SimpleNamespace(minimum=1., maximum=120., increment_mode=SimpleNamespace(name="CONTINUOUS"))
        return find_float(name)
    monkeypatch.setattr(properties, "find_float", supported_rates)
    observed = []
    publish = controller._preview._publish_raw_sample
    def record_rate(*args, **kwargs):
        observed.append(properties.values["AcquisitionFrameRate"])
        return publish(*args, **kwargs)
    monkeypatch.setattr(controller._preview, "_publish_raw_sample", record_rate)
    mode = f"8x6@{fps}"
    job = controller.start(request(mode=mode, pixel_formats=["mono8"], binnings=[dict(horizontal=1, vertical=1)]))
    state = completed(controller, job["job_id"])
    assert state["status"] == "completed", state
    assert state["request"]["mode"] == mode
    assert observed and all(value == fps for value in observed)
    profile = controller.store.list_profiles()[0]
    assert profile["mode"] == mode
    assert all(entry["settings"]["mode"] == mode for entry in profile["entries"])
    assert properties.values == original


def test_planning_does_not_reject_target_fps_using_previous_configuration_limit(controller, monkeypatch):
    props = controller._manager.properties
    find_float = props.find_float
    def current_limits(name):
        if name == "AcquisitionFrameRate":
            return SimpleNamespace(minimum=1., maximum=40., increment_mode=SimpleNamespace(name="CONTINUOUS"))
        return find_float(name)
    monkeypatch.setattr(props, "find_float", current_limits)
    before = copy.deepcopy(props.values)
    plan = controller.plan(request(mode="8x6@60"))
    assert plan["mode"] == "8x6@60"
    assert props.values == before and props.writes == []
    assert not controller._preview.is_active


def test_planning_rejects_nonfinite_frame_rate(controller):
    with pytest.raises(ValueError, match="FPS"):
        controller.plan(request(mode="8x6@" + "9" * 310))


def test_collection_with_configuration_limit_saves_confirmed_rate_and_restores(controller, monkeypatch):
    props = controller._manager.properties
    original = copy.deepcopy(props.values)
    find_float = props.find_float
    def current_limits(name):
        if name == "AcquisitionFrameRate":
            return SimpleNamespace(minimum=1., maximum=40., increment_mode=SimpleNamespace(name="CONTINUOUS"))
        return find_float(name)
    monkeypatch.setattr(props, "find_float", current_limits)
    job = controller.start(request(mode="8x6@60"))
    state = completed(controller, job["job_id"])
    assert state["status"] == "completed", state
    assert any("частоту кадров" in warning for warning in state["warnings"])
    profile = controller.store.list_profiles()[0]
    assert all(entry["frame_rate"] == 40 for entry in profile["entries"])
    assert all(entry["settings"]["mode"] == "8x6@60" for entry in profile["entries"])
    assert state["current_configuration"]["frame_rate"] == 40
    assert props.values == original


def test_collection_rejects_unconfirmed_frame_rate(controller, monkeypatch):
    average = controller._preview.average_native_frames
    def unconfirmed(*args, **kwargs):
        result = average(*args, **kwargs)
        result.pop("frame_rate")
        return result
    monkeypatch.setattr(controller._preview, "average_native_frames", unconfirmed)
    job = controller.start(request())
    state = completed(controller, job["job_id"])
    assert state["status"] == "failed"
    assert "частоту кадров" in state["error"]
    assert controller.store.list_profiles() == []


def test_native_stream_rejects_stale_rate_before_starting_acquisition(controller, monkeypatch):
    from services.capture import preview as preview_module
    manager, preview = controller._manager, controller._preview
    props = manager.properties
    props.values["AcquisitionFrameRate"] = 5.
    manager._resolve_mode_unlocked = parse_mode
    # Reproduce an SDK accepting a write but leaving its previous cadence.
    monkeypatch.setattr(preview_module, "apply_capture_settings", lambda *args, **kwargs: SensorRoi(0, 0, 8, 6))
    setup_calls = []
    grabber = SimpleNamespace(stream_stop=lambda: None, stream_setup=lambda *args, **kwargs: setup_calls.append(True))
    preview.configure(mode="8x6@60", exposure_us=100, gain_db=0, encode_jpeg=False)
    settings, _ = preview._current_settings()
    with pytest.raises(RuntimeError, match="частоту кадров"):
        preview._apply_ic4_stream_settings(SimpleNamespace(), grabber, props, None, settings)
    assert setup_calls == []
