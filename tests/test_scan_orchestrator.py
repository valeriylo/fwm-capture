from __future__ import annotations

import asyncio
from datetime import datetime, timezone

from services.acquisition.orchestrator import ScanOrchestrator
from services.acquisition.service import AcquisitionService
from shared.schemas.acquisition import (
    CaptureType,
    ScanPlan,
    ScanPlanRequest,
    ScanState,
    StageMode,
    StageMotionTelemetry,
)
from shared.schemas.camera import CameraStatus
from shared.schemas.recording import RecordingConfig, RecordingStatus
from shared.schemas.slider import SliderStatus


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class FakeCapture:
    def __init__(self, *, auto_complete: bool = False) -> None:
        self.auto_complete = auto_complete
        self.polls = 0
        self.stop_calls = 0
        self.metadata: dict | None = None
        self.status: RecordingStatus | None = None

    async def get_status(self) -> CameraStatus:
        return CameraStatus(connected=True)

    async def start_recording(self, config: RecordingConfig) -> RecordingStatus:
        timestamp = _now()
        self.status = RecordingStatus(
            recording_id="rec_fake",
            status="recording",
            frame_count=1,
            camera_start_timestamp=timestamp,
            camera_first_frame_timestamp=timestamp,
            camera_last_frame_timestamp=timestamp,
            requested_fps=60,
        )
        return self.status

    async def get_recording_status(self, recording_id: str) -> RecordingStatus:
        assert self.status is not None
        self.polls += 1
        if self.auto_complete and self.polls >= 3 and self.status.status == "recording":
            self.status = self.status.model_copy(
                update={
                    "status": "completed",
                    "frame_count": 12,
                    "applied_fps": 60,
                    "measured_fps": 59.7,
                    "metadata_path": "/tmp/fake.json",
                }
            )
        return self.status

    async def stop_recording(self, recording_id: str) -> RecordingStatus:
        assert self.status is not None
        self.stop_calls += 1
        self.status = self.status.model_copy(
            update={
                "status": "completed",
                "frame_count": 20,
                "applied_fps": 60,
                "measured_fps": 59.8,
                "metadata_path": "/tmp/fake.json",
            }
        )
        return self.status

    async def attach_recording_metadata(self, recording_id: str, metadata: dict) -> None:
        self.metadata = metadata


class FakeStage:
    def __init__(self, *, fail_during_run: bool = False) -> None:
        self.connected = True
        self.available = True
        self.position = 10.0
        self.fail_during_run = fail_during_run
        self.events: list[str] = []

    async def is_connected(self) -> bool:
        return self.connected

    async def is_control_available(self) -> bool:
        return self.connected and self.available

    async def get_position(self) -> float | None:
        return self.position if self.connected else None

    async def get_status(self, refresh: bool = True) -> SliderStatus:
        return SliderStatus(
            connected=self.connected,
            status_ready=self.available,
            control_available=self.connected and self.available,
            coordinate=int(self.position),
            point_a=10,
            point_b=100,
            points_ready=True,
        )

    async def move_to(self, position: float, speed: float) -> StageMotionTelemetry:
        self.events.append(f"move_to:{position}")
        self.move_speeds = [*getattr(self, "move_speeds", []), speed]
        self.position = position
        return StageMotionTelemetry(
            command_timestamp=_now(),
            start_position=10,
            end_position=position,
            final_position=position,
            speed_command=speed,
            measured_duration_s=0.01,
        )

    async def run_between(
        self,
        start: float,
        end: float,
        speed: float,
    ) -> StageMotionTelemetry:
        self.events.append(f"run:{start}:{end}")
        await asyncio.sleep(0.02)
        if self.fail_during_run:
            self.connected = False
            raise RuntimeError("stage link lost")
        self.position = end
        timestamp = _now()
        return StageMotionTelemetry(
            command_timestamp=timestamp,
            motion_start_timestamp=timestamp,
            motion_end_timestamp=_now(),
            start_position=start,
            end_position=end,
            final_position=end,
            speed_command=speed,
            measured_duration_s=0.02,
        )

    async def stop(self) -> SliderStatus:
        self.events.append("stop")
        return await self.get_status(refresh=False)


def _automated_plan() -> ScanPlan:
    return ScanPlan(
        camera_settings=RecordingConfig(
            exposure_us=1000,
            mode="2048x1536@60",
            max_duration_s=10,
        ),
        capture_type=CaptureType.EXPERIMENTAL,
        stage_mode=StageMode.AUTOMATED,
        stage_start=10,
        stage_end=100,
        stage_speed=964,
        expected_duration_s=2,
        expected_frames=120,
        pre_roll_s=0,
        post_roll_s=0,
        sync_strategy="camera_first_with_stage_feedback",
    )


def test_automated_scan_coordinates_camera_and_stage() -> None:
    async def run() -> None:
        capture = FakeCapture()
        stage = FakeStage()
        states: list[ScanState] = []
        orchestrator = ScanOrchestrator(capture, stage, poll_interval_s=0.001)

        async def on_state(state: ScanState, _recording: RecordingStatus | None) -> None:
            states.append(state)

        outcome = await orchestrator.execute(
            _automated_plan(),
            scan_id="scan_test",
            session_id="session_test",
            on_state=on_state,
        )

        assert outcome.state == ScanState.COMPLETED
        assert stage.events[0] == "move_to:10.0"
        assert "run:10.0:100.0" in stage.events
        assert states.index(ScanState.ARMING_CAMERA) < states.index(ScanState.ACQUIRING)
        assert capture.stop_calls == 1
        assert outcome.telemetry.stage_telemetry_available is True
        assert outcome.telemetry.sync_confidence == "medium"
        assert capture.metadata is not None
        assert capture.metadata["stage_mode"] == "automated"

    asyncio.run(run())


def test_stage_disconnect_preserves_recording_and_sets_qc() -> None:
    async def run() -> None:
        capture = FakeCapture()
        stage = FakeStage(fail_during_run=True)
        orchestrator = ScanOrchestrator(capture, stage, poll_interval_s=0.001)

        async def on_state(_state: ScanState, _recording: RecordingStatus | None) -> None:
            return None

        outcome = await orchestrator.execute(
            _automated_plan(),
            scan_id="scan_test",
            session_id="session_test",
            on_state=on_state,
        )

        assert outcome.state == ScanState.FAILED
        assert outcome.recording is not None
        assert outcome.recording.status == "completed"
        assert capture.stop_calls == 1
        assert "STAGE_CONNECTION_LOST" in outcome.telemetry.qc_flags
        assert "STAGE_TELEMETRY_INCOMPLETE" in outcome.telemetry.qc_flags
        assert "SYNC_UNCERTAIN" in outcome.telemetry.qc_flags

    asyncio.run(run())


def test_connection_loss_before_scan_requires_explicit_decision() -> None:
    async def run() -> None:
        capture = FakeCapture(auto_complete=True)
        stage = FakeStage()
        service = AcquisitionService(
            capture,
            stage,
            orchestrator=ScanOrchestrator(capture, stage, poll_interval_s=0.001),
        )
        session = await service.create_session()
        assert session.stage_mode == StageMode.AUTOMATED

        stage.available = False
        scan = await service.start_scan(
            session.session_id,
            ScanPlanRequest(
                camera_settings=RecordingConfig(
                    exposure_us=1000,
                    mode="2048x1536@60",
                    max_duration_s=1,
                ),
                stage_start=10,
                stage_end=100,
                pre_roll_s=0,
                post_roll_s=0,
            ),
        )
        assert scan.state == ScanState.STAGE_UNAVAILABLE
        assert scan.recovery_actions == ["retry", "manual", "cancel"]
        assert capture.status is None

        scan = await service.decide_stage_unavailable(scan.scan_id, "manual")
        assert scan.plan.stage_mode == StageMode.MANUAL
        for _ in range(100):
            scan = service.get_scan(scan.scan_id)
            if scan.state in {ScanState.COMPLETED, ScanState.FAILED}:
                break
            await asyncio.sleep(0.001)
        assert scan.state == ScanState.COMPLETED
        assert scan.telemetry is not None
        assert scan.telemetry.sync_confidence == "low"
        await service.shutdown()

    asyncio.run(run())


def test_positioning_to_start_uses_travel_speed_not_scan_speed() -> None:
    async def run() -> None:
        stage = FakeStage()
        orchestrator = ScanOrchestrator(FakeCapture(), stage, poll_interval_s=0.001, travel_speed=20_000)

        async def on_state(_state: ScanState, _recording: RecordingStatus | None) -> None:
            return None

        await orchestrator.execute(_automated_plan(), scan_id="s", session_id="x", on_state=on_state)
        assert stage.move_speeds[0] == 20_000  # plan's scan speed is 964

    asyncio.run(run())


def test_stage_profile_uses_remembered_slider_before_it_reconnects(tmp_path) -> None:
    """After a restart the card calibration is found without a slider connection."""

    from services.acquisition.stage_profile import StageProfileStore
    from shared.hardware_memory import HardwareMemory
    from shared.schemas.acquisition import PixelAspectRequest

    memory = HardwareMemory(tmp_path / "hardware.json")
    memory.remember_slider("ble-address", "YC Onion", "CE5FB902E1A4F7")
    store = StageProfileStore(tmp_path / "stage")
    store.save(store.load("CE5FB902E1A4F7").model_copy(update={"units_per_line": 181.8}))
    stage = FakeStage()
    stage.connected = False  # FakeStage reports no device_id, like a fresh server
    service = AcquisitionService(FakeCapture(), stage, profile_store=StageProfileStore(tmp_path / "stage"), memory=memory)

    profile = asyncio.run(service.get_stage_profile())
    assert profile.device_id == "CE5FB902E1A4F7"
    assert profile.units_per_line == 181.8

    # Without memory the old behaviour stays: an empty "unknown" profile.
    bare = AcquisitionService(FakeCapture(), stage, profile_store=StageProfileStore(tmp_path / "stage"))
    assert asyncio.run(bare.get_stage_profile()).device_id == "unknown"
    assert PixelAspectRequest(source_path="x").save is True
