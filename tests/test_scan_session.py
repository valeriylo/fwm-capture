"""Milestone 2: scan session, camera lease, live events, two-stage build wiring."""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager

import pytest

from services.acquisition.orchestrator import ScanOrchestrator
from services.acquisition.service import AcquisitionService
from services.acquisition.sessions import SessionStore, dark_recording_config, scan_progress
from services.capture.lease import CameraBusyError, CameraLease
from services.capture.service import CaptureService
from shared.events import QUEUE_SIZE, EventBus
from shared.schemas.acquisition import (
    AcquisitionSession,
    CaptureFingerprint,
    ScanPlanRequest,
    ScanState,
    SessionBuildRequest,
    SessionDark,
    SessionDarkRequest,
    SessionScan,
    StageMode,
)
from shared.schemas.camera import CameraStatus
from shared.schemas.hsi import Binning
from shared.schemas.recording import RecordingConfig, RecordingStatus
from tests.test_scan_orchestrator import FakeCapture, FakeStage, _automated_plan

SETTINGS = RecordingConfig(
    exposure_us=190_000,
    gain_db=6.9,
    pixel_format="mono16",
    mode="2048x1536@5",
    binning=Binning(horizontal=2, vertical=2),
)


# ------------------------------------------------------------------ camera lease


def test_lease_admits_its_holder_and_threads_and_refuses_everyone_else() -> None:
    lease = CameraLease()

    async def run() -> None:
        held = asyncio.Event()
        release = asyncio.Event()

        async def scan_job() -> None:
            with lease.hold("скан scan_1"):
                lease.check("Запись")
                await asyncio.to_thread(lease.check, "Замер")  # to_thread copies the context
                held.set()
                await release.wait()

        job = asyncio.create_task(scan_job())
        await held.wait()
        with pytest.raises(CameraBusyError, match="скан scan_1"):
            lease.check("Превью")
        with pytest.raises(CameraBusyError):
            with lease.hold("автонастройка setup_1"):
                pass
        release.set()
        await job

    asyncio.run(run())
    assert lease.owner is None
    lease.check("Превью")  # free again


def test_capture_entry_points_refuse_while_another_job_holds_the_camera() -> None:
    """Each camera entry point checks the lease before it touches the camera."""

    service = object.__new__(CaptureService)  # nothing initialized: any camera access would raise
    service._lease = CameraLease()

    async def run() -> None:
        held = asyncio.Event()
        release = asyncio.Event()

        async def scan_job() -> None:
            with service.camera_lease.hold("скан scan_1"):
                held.set()
                await release.wait()

        job = asyncio.create_task(scan_job())
        await held.wait()
        calls = [
            service.start_preview(),
            service.start_recording(SETTINGS),
            service.measure_light(None),
            service.connect(),
            service.disconnect(),
            service.set_properties({}),
            service.sample_calibration({}),
            service.start_dark_current({}),
            service.start_exposure_scan({}),
        ]
        for call in calls:
            with pytest.raises(CameraBusyError, match="Камера занята: скан scan_1"):
                await call
        release.set()
        await job

    asyncio.run(run())


# ------------------------------------------------------------------ event bus


def test_event_bus_delivers_from_loop_and_threads_and_drops_the_oldest() -> None:
    async def run() -> None:
        bus = EventBus()
        bus.bind(asyncio.get_running_loop())
        async with bus.subscribe() as queue:
            bus.publish("scan", "scan_1", {"n": 1})
            await asyncio.to_thread(bus.publish, "build", "build_1", {"n": 2})
            first = await asyncio.wait_for(queue.get(), 1)
            second = await asyncio.wait_for(queue.get(), 1)
            assert (first["type"], first["id"], first["data"]) == ("scan", "scan_1", {"n": 1})
            assert (second["type"], second["data"]) == ("build", {"n": 2})

            for index in range(QUEUE_SIZE + 5):
                bus.publish("scan", "scan_1", {"i": index})
            assert queue.qsize() == QUEUE_SIZE
            assert queue.get_nowait()["data"] == {"i": 5}  # the 5 oldest were dropped
        assert bus.subscriber_count == 0

    asyncio.run(run())
    EventBus().publish("scan", "x", {})  # not bound to a loop yet: dropped, no error


def test_events_websocket_streams_published_events() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from services.web_api.routers import ws

    bus = EventBus()

    @asynccontextmanager
    async def lifespan(_app):
        bus.bind(asyncio.get_running_loop())
        yield

    app = FastAPI(lifespan=lifespan)
    app.state.event_bus = bus
    app.include_router(ws.router, prefix="/ws")
    with TestClient(app) as client, client.websocket_connect("/ws/events") as socket:
        for _ in range(200):
            if bus.subscriber_count:
                break
            time.sleep(0.01)
        bus.publish("scan", "scan_1", {"state": "acquiring"})  # from this (non-loop) thread
        event = socket.receive_json()
    assert (event["type"], event["id"], event["data"]) == ("scan", "scan_1", {"state": "acquiring"})


# ------------------------------------------------------------------ progress and dark helpers


def test_manual_scan_progress_counts_frames_against_the_plan() -> None:
    plan = _automated_plan().model_copy(update={"stage_mode": StageMode.MANUAL})  # 120 expected frames
    recording = RecordingStatus(recording_id="r", status="recording", frame_count=30, elapsed_s=0.5, measured_fps=60)
    progress = scan_progress(plan, recording)
    assert (progress.frames, progress.fraction, progress.remaining_s) == (30, 0.25, 1.5)

    late = recording.model_copy(update={"frame_count": 125})
    assert scan_progress(plan, late).fraction == 1.0  # pre/post-roll frames
    assert scan_progress(plan, late).remaining_s == 0.0

    by_time = plan.model_copy(update={"expected_frames": None, "expected_duration_s": 2.0})
    assert scan_progress(by_time, recording).fraction == 0.25


@pytest.mark.parametrize("start,end", [(768222, 1443326), (1443326, 768222)])
def test_late_stage_needs_confirmed_arrival_even_after_all_frames(start, end):
    plan = _automated_plan().model_copy(update={
        "stage_start": start, "stage_end": end, "expected_frames": 1024,
        "expected_duration_s": 204.8, "pre_roll_s": 0.25,
    })
    rec = RecordingStatus(recording_id="r", status="recording", frame_count=1100, capture_elapsed_s=220.25)
    late = scan_progress(plan, rec, state=ScanState.ACQUIRING, stage_position=start + (end - start) / 4)
    assert late.from_position and late.frames == 1100 and late.fraction == 0.25
    assert late.remaining_s == 660  # three times the actual travel time so far

    for state in (ScanState.ACQUIRING, None):
        lost = scan_progress(plan, rec, state=state)
        assert not lost.from_position and lost.fraction == 0.99 and lost.remaining_s is None
        stopped = scan_progress(plan, rec, state=state, stage_position=start)
        assert stopped.fraction == 0 and stopped.remaining_s is None
        waiting = scan_progress(plan, rec, state=state, stage_position=end)
        assert waiting.fraction == 0.99 and waiting.remaining_s is None

    for state in (ScanState.POST_ROLL, ScanState.PROCESSING, ScanState.COMPLETED):
        done = scan_progress(plan, rec, state=state)
        assert done.fraction == 1.0 and done.remaining_s == 0.0


def test_last_moving_sample_does_not_round_to_arrival():
    plan = _automated_plan()
    rec = RecordingStatus(recording_id="r", status="recording", frame_count=120, capture_elapsed_s=1.999)
    for position in (99.99, None):
        moving = scan_progress(plan, rec, state=ScanState.ACQUIRING, stage_position=position)
        assert moving.fraction == 0.99 and moving.remaining_s == 0.1


def test_dark_recording_reuses_scan_settings_and_records_enough_frames() -> None:
    config = dark_recording_config(SETTINGS, 35, now="2026-12-15T15:35:07+00:00")
    assert config.output_name == "dark_190ms_6.9dB_2x2_153507"
    assert config.max_duration_s == 8.0  # 35 frames at 5 fps = 7 s, +1 s for the camera start
    assert CaptureFingerprint.from_config(config).matches(CaptureFingerprint.from_config(SETTINGS))
    other_gain = CaptureFingerprint.from_config(SETTINGS.model_copy(update={"gain_db": 9.0}))
    assert not other_gain.matches(CaptureFingerprint.from_config(SETTINGS))


def test_saved_session_marks_jobs_cut_by_a_restart_as_failed(tmp_path) -> None:
    store = SessionStore(tmp_path)
    fingerprint = CaptureFingerprint.from_config(SETTINGS)
    session = AcquisitionSession(
        session_id="session_0123456789ab",
        camera_connected=True,
        slider_connected=True,
        slider_control_available=True,
        stage_mode=StageMode.AUTOMATED,
        dark=SessionDark(state="recording", settings=fingerprint),
        scans=[
            SessionScan(scan_id="scan_a", state=ScanState.ACQUIRING, settings=fingerprint),
            SessionScan(scan_id="scan_b", state=ScanState.COMPLETED, settings=fingerprint, file_path="b.avi"),
        ],
    )
    store.save(session)
    loaded = store.load(session.session_id)
    assert loaded.dark.state == "failed" and "перезапуском" in loaded.dark.error
    assert [scan.state for scan in loaded.scans] == [ScanState.FAILED, ScanState.COMPLETED]
    assert store.latest().session_id == session.session_id
    assert store.load("../etc/passwd") is None  # only session ids map to files


# ------------------------------------------------------------------ the session flow


class LeasedCapture(FakeCapture):
    """FakeCapture with the real lease; dark recordings finish on their own."""

    def __init__(self) -> None:
        super().__init__()
        self.camera_lease = CameraLease()
        self.owners: list[str | None] = []
        self.configs: list[RecordingConfig] = []

    async def get_status(self) -> CameraStatus:
        return CameraStatus(connected=True, busy_with=self.camera_lease.owner)

    async def start_recording(self, config: RecordingConfig) -> RecordingStatus:
        self.camera_lease.check("Запись")
        self.owners.append(self.camera_lease.owner)
        self.configs.append(config)
        self.polls = 0
        return await super().start_recording(config)

    async def get_recording_status(self, recording_id: str) -> RecordingStatus:
        status = await super().get_recording_status(recording_id)
        if (self.configs[-1].output_name or "").startswith("dark_") and self.polls >= 3:
            self.status = status.model_copy(
                update={"status": "completed", "frame_count": 40, "file_path": "/rec/dark.avi"}
            )
        return self.status

    async def stop_recording(self, recording_id: str) -> RecordingStatus:
        status = await super().stop_recording(recording_id)
        self.status = status.model_copy(update={"file_path": f"/rec/scan_{len(self.configs)}.avi"})
        return self.status


class SlowStage(FakeStage):
    async def run_between(self, start, end, speed):
        await asyncio.sleep(0.2)  # long enough to probe the camera while the scan runs
        return await super().run_between(start, end, speed)


class FakeBuilds:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def start_quicklook(self, params) -> str:
        self.calls.append(("quicklook", params))
        return f"build_{len(self.calls)}"

    def start_build(self, params) -> str:
        self.calls.append(("cube", params))
        return f"build_{len(self.calls)}"


class RecordedEvents:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict]] = []

    def publish(self, event_type: str, event_id: str, data: dict) -> None:
        self.events.append((event_type, event_id, data))


async def _wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("condition not reached")
        await asyncio.sleep(0.002)


def test_session_dark_scan_and_two_stage_build(tmp_path) -> None:
    async def run() -> None:
        capture, stage, builds, events = LeasedCapture(), SlowStage(), FakeBuilds(), RecordedEvents()
        service = AcquisitionService(
            capture,
            stage,
            orchestrator=ScanOrchestrator(capture, stage, poll_interval_s=0.001),
            events=events,
            sessions_dir=tmp_path / "sessions",
            builds=builds,
        )
        service.dark_poll_interval_s = 0.001
        sid = (await service.create_session()).session_id

        with pytest.raises(ValueError, match="автонастройку"):
            await service.start_session_dark(sid, SessionDarkRequest())  # no plan, no settings

        # 1. Session dark: recorded once under the lease, with the scan's settings.
        session = await service.start_session_dark(sid, SessionDarkRequest(camera_settings=SETTINGS, frames=35))
        assert session.dark.state == "recording"
        await _wait_for(lambda: service.get_session(sid).dark.state != "recording")
        dark = service.get_session(sid).dark
        assert (dark.state, dark.file_path, dark.frame_count) == ("completed", "/rec/dark.avi", 40)
        assert capture.owners[-1] == f"тёмный кадр ({sid})"
        assert capture.configs[-1].output_name.startswith("dark_190ms_6.9dB_2x2_")

        # 2. Scan with the same settings: the dark matches; the camera is leased meanwhile.
        request = ScanPlanRequest(
            camera_settings=SETTINGS.model_copy(update={"max_duration_s": 5}),
            stage_start=10,
            stage_end=100,
            pre_roll_s=0,
            post_roll_s=0,
        )
        scan = await service.start_scan(sid, request)
        await _wait_for(lambda: service.get_scan(scan.scan_id).state == ScanState.ACQUIRING)
        with pytest.raises(CameraBusyError, match=f"скан {scan.scan_id}"):
            capture.camera_lease.check("Превью")
        with pytest.raises(RuntimeError, match="Идёт скан"):
            await service.start_session_dark(sid, SessionDarkRequest(camera_settings=SETTINGS))
        await _wait_for(lambda: service.get_scan(scan.scan_id).state == ScanState.COMPLETED)
        assert capture.owners[-1] == f"скан {scan.scan_id}"
        assert capture.camera_lease.owner is None

        record = service.get_session(sid).scans[0]
        assert (record.state, record.dark_matches) == (ScanState.COMPLETED, True)
        assert record.file_path == "/rec/scan_2.avi"
        scan_events = [data for kind, _id, data in events.events if kind == "scan"]
        assert any((data.get("progress") or {}).get("frames") for data in scan_events)
        assert scan_events[-1]["state"] == "completed"

        # 3. Two-stage build: stage 1 and stage 2 get the session dark automatically.
        service.start_quicklook(sid, scan.scan_id)
        kind, quicklook = builds.calls[-1]
        assert kind == "quicklook"
        assert (quicklook.dark_current_path, quicklook.output_name) == ("/rec/dark.avi", "scan_2_quicklook")
        assert quicklook.trim_to_motion and quicklook.calibration_profile == "recorded"

        session = service.start_session_build(sid, scan.scan_id, SessionBuildRequest(white_lines=(285, 557)))
        kind, cube = builds.calls[-1]
        assert kind == "cube"
        assert cube.white_lines == (285, 557) and not cube.white_from_scene
        assert cube.illumination_field and cube.stray_light_correction
        assert (cube.dark_current_path, cube.output_name, cube.output_format) == ("/rec/dark.avi", "scan_2", "envi")
        assert (session.scans[0].quicklook_job_id, session.scans[0].build_job_id) == ("build_1", "build_2")

        service.start_session_build(sid, scan.scan_id, SessionBuildRequest())
        assert builds.calls[-1][1].white_from_scene  # no lines given: the build finds the PTFE

        # 4. Different gain: no dark match, so no reflectance; the raw quicklook still works.
        other = await service.start_scan(
            sid, request.model_copy(update={"camera_settings": request.camera_settings.model_copy(update={"gain_db": 12.0})})
        )
        await _wait_for(lambda: service.get_scan(other.scan_id).state == ScanState.COMPLETED)
        assert not service.get_session(sid).scans[1].dark_matches
        with pytest.raises(ValueError, match="тёмный кадр"):
            service.start_session_build(sid, other.scan_id, SessionBuildRequest())
        service.start_quicklook(sid, other.scan_id)
        assert builds.calls[-1][1].dark_current_path is None

        # 5. The session survives a restart.
        reloaded = AcquisitionService(LeasedCapture(), FakeStage(), sessions_dir=tmp_path / "sessions")
        assert reloaded.latest_session().session_id == sid
        assert reloaded.get_session(sid).scans[0].build_job_id == "build_3"  # the last build of scan 0
        marked = SessionBuildRequest(white_roi={"x": 5, "y": 30, "width": 201, "height": 46}, white_reflectance=0.97)
        service.start_session_build(sid, scan.scan_id, marked)
        _, calibrated = builds.calls[-1]
        assert calibrated.white_roi == marked.white_roi and calibrated.white_reflectance == 0.97
        assert not calibrated.white_from_scene and not calibrated.illumination_field
        assert calibrated.white_lines is None and calibrated.stray_light_correction
        assert any(kind == "session" and (data["dark"] or {}).get("state") == "completed" for kind, _id, data in events.events)
        await service.shutdown()

    asyncio.run(run())


def test_unfinished_scan_cannot_be_built(tmp_path) -> None:
    async def run() -> None:
        capture, stage = LeasedCapture(), SlowStage()
        service = AcquisitionService(
            capture, stage, orchestrator=ScanOrchestrator(capture, stage, poll_interval_s=0.001), builds=FakeBuilds()
        )
        sid = (await service.create_session()).session_id
        scan = await service.start_scan(
            sid, ScanPlanRequest(camera_settings=SETTINGS, stage_start=10, stage_end=100, pre_roll_s=0, post_roll_s=0)
        )
        with pytest.raises(ValueError, match="не завершён"):
            service.start_quicklook(sid, scan.scan_id)
        with pytest.raises(KeyError):
            service.start_quicklook(sid, "scan_missing")
        await service.stop_scan(scan.scan_id)
        await service.shutdown()

    asyncio.run(run())


def test_page_reload_resumes_the_session_with_fresh_slider_state(tmp_path) -> None:
    async def run() -> None:
        stage = FakeStage()
        stage.available = False
        service = AcquisitionService(LeasedCapture(), stage, sessions_dir=tmp_path)
        first = await service.create_session()
        assert first.stage_mode == StageMode.MANUAL

        stage.available = True  # the slider reconnected before the reload
        resumed = await service.resume_or_create_session()
        assert resumed.session_id == first.session_id
        assert resumed.stage_mode == StageMode.AUTOMATED

        stale = resumed.model_copy(update={"updated_at": "2020-01-01T00:00:00+00:00"})
        service._sessions[stale.session_id] = stale
        SessionStore(tmp_path).save(stale)
        assert (await service.resume_or_create_session()).session_id != first.session_id

    asyncio.run(run())


# ------------------------------------------------- dark retake and file names (M5 review)


class RetakeCapture(LeasedCapture):
    """Darks finish on their own: the first one at /rec/dark_1.avi, later ones as scripted."""

    def __init__(self, outcomes: list[str]) -> None:
        super().__init__()
        self.outcomes = outcomes  # per dark recording: "completed" or "failed"
        self.darks = 0
        self.taken: set[str] = set()
        self.stage_calls_before_name_check: list[str] = []

    async def start_recording(self, config: RecordingConfig) -> RecordingStatus:
        if (config.output_name or "").startswith("dark_"):
            self.darks += 1
        return await super().start_recording(config)

    async def get_recording_status(self, recording_id: str) -> RecordingStatus:
        status = await FakeCapture.get_recording_status(self, recording_id)
        if (self.configs[-1].output_name or "").startswith("dark_") and self.polls >= 3:
            outcome = self.outcomes[self.darks - 1]
            update = ({"status": "completed", "frame_count": 40, "file_path": f"/rec/dark_{self.darks}.avi"}
                      if outcome == "completed" else {"status": "failed", "error": "камера отключилась"})
            self.status = status.model_copy(update=update)
        return self.status

    async def check_output_name(self, name: str | None) -> None:
        if name in self.taken:
            raise ValueError("Запись с таким именем уже существует. Укажите другое имя.")


def _service(capture, tmp_path, stage=None, builds=None):
    stage = stage or FakeStage()
    service = AcquisitionService(
        capture, stage, orchestrator=ScanOrchestrator(capture, stage, poll_interval_s=0.001),
        sessions_dir=tmp_path / "sessions", builds=builds or FakeBuilds(),
    )
    service.dark_poll_interval_s = 0.001
    return service


async def _record_dark(service, sid, settings=SETTINGS):
    await service.start_session_dark(sid, SessionDarkRequest(camera_settings=settings, frames=35))
    await _wait_for(lambda: service.get_session(sid).dark.state != "recording")
    return service.get_session(sid).dark


async def _scan(service, sid, settings=SETTINGS):
    request = ScanPlanRequest(camera_settings=settings.model_copy(update={"max_duration_s": 5}),
                              stage_start=10, stage_end=100, pre_roll_s=0, post_roll_s=0)
    scan = await service.start_scan(sid, request)
    await _wait_for(lambda: service.get_scan(scan.scan_id).state == ScanState.COMPLETED)
    return scan.scan_id


def test_failed_dark_retake_keeps_the_previous_dark_for_the_session_and_its_scans(tmp_path) -> None:
    async def run() -> None:
        capture, builds = RetakeCapture(["completed", "failed"]), FakeBuilds()
        service = _service(capture, tmp_path, builds=builds)
        sid = (await service.create_session()).session_id
        assert (await _record_dark(service, sid)).file_path == "/rec/dark_1.avi"
        scan_id = await _scan(service, sid)

        # The retake is recording: the good dark stays reachable meanwhile.
        session = await service.start_session_dark(sid, SessionDarkRequest(camera_settings=SETTINGS))
        assert session.dark.state == "recording" and session.dark.previous.file_path == "/rec/dark_1.avi"
        await _wait_for(lambda: service.get_session(sid).dark.state != "recording")

        session = service.get_session(sid)
        assert session.dark.state == "failed" and "отключилась" in session.dark.error
        assert session.dark.previous.file_path == "/rec/dark_1.avi"
        # Earlier scan and a new scan both still build reflectance with the first dark.
        assert session.scans[0].dark_matches and session.scans[0].dark_path == "/rec/dark_1.avi"
        service.start_session_build(sid, scan_id, SessionBuildRequest(white_lines=(0, 10)))
        assert builds.calls[-1][1].dark_current_path == "/rec/dark_1.avi"
        second = await _scan(service, sid)
        assert service.get_session(sid).scans[1].dark_path == "/rec/dark_1.avi"
        service.start_quicklook(sid, second)
        assert builds.calls[-1][1].dark_current_path == "/rec/dark_1.avi"
        await service.shutdown()

    asyncio.run(run())


def test_a_scan_keeps_its_own_dark_after_a_retake_with_other_settings(tmp_path) -> None:
    async def run() -> None:
        capture, builds = RetakeCapture(["completed", "completed"]), FakeBuilds()
        service = _service(capture, tmp_path, builds=builds)
        sid = (await service.create_session()).session_id
        await _record_dark(service, sid)
        first = await _scan(service, sid)

        brighter = SETTINGS.model_copy(update={"gain_db": 12.0})
        dark = await _record_dark(service, sid, brighter)
        assert (dark.state, dark.file_path, dark.previous) == ("completed", "/rec/dark_2.avi", None)
        second = await _scan(service, sid, brighter)

        scans = service.get_session(sid).scans
        assert [(scan.dark_matches, scan.dark_path) for scan in scans] == [
            (True, "/rec/dark_1.avi"), (True, "/rec/dark_2.avi")]
        service.start_session_build(sid, first, SessionBuildRequest(white_lines=(0, 10)))
        assert builds.calls[-1][1].dark_current_path == "/rec/dark_1.avi"
        service.start_session_build(sid, second, SessionBuildRequest(white_lines=(0, 10)))
        assert builds.calls[-1][1].dark_current_path == "/rec/dark_2.avi"
        await service.shutdown()

    asyncio.run(run())


def test_a_taken_file_name_is_refused_before_the_slider_moves(tmp_path) -> None:
    class CountingStage(FakeStage):
        moves = 0

        async def move_to(self, *args, **kwargs):
            CountingStage.moves += 1
            return await super().move_to(*args, **kwargs)

        async def run_between(self, *args, **kwargs):
            CountingStage.moves += 1
            return await super().run_between(*args, **kwargs)

    async def run() -> None:
        capture = RetakeCapture(["completed"])
        capture.taken = {"scan_007"}
        service = _service(capture, tmp_path, stage=CountingStage())
        sid = (await service.create_session()).session_id
        request = ScanPlanRequest(camera_settings=SETTINGS.model_copy(update={"output_name": "scan_007", "max_duration_s": 5}),
                                  stage_start=10, stage_end=100, pre_roll_s=0, post_roll_s=0)
        with pytest.raises(ValueError, match="уже существует"):
            await service.start_scan(sid, request)
        assert CountingStage.moves == 0
        assert service.get_session(sid).scans == []
        await service.shutdown()

    asyncio.run(run())
