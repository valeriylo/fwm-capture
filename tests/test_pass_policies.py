"""Exposure policies, geometry, and synchronization of automated passes."""

import asyncio

import pytest

from services.acquisition.auto_setup import AutoSetupRunner, PRESETS, plan_auto_parameters
from services.acquisition.orchestrator import ScanOrchestrator
from services.acquisition.planning import build_scan_plan
from services.acquisition.service import AcquisitionService
from shared.schemas.acquisition import (
    AutoSetupRequest, ScanPlanRequest, ScanState, StageMode, StageProfile,
)
from shared.schemas.hsi import Binning
from shared.schemas.recording import RecordingConfig
from tests.test_auto_setup import _FakeCapture, _FakeStage, _light
from tests.test_scan_orchestrator import FakeCapture, FakeStage, _automated_plan

CAMERA = RecordingConfig(exposure_us=1000, binning=Binning(horizontal=2, vertical=2))
PROFILE = StageProfile(device_id="slide", units_per_line=181.77, velocity_ratio=1.0039)
# Weak halogen illumination, close to the 2026-12-17 session.
DIM = _light(190_000, 240 + 190_000 * 0.00654)


def predicted(preset, distance=675104, light=DIM, **overrides):
    return plan_auto_parameters(
        AutoSetupRequest(camera_settings=CAMERA, preset=preset, **overrides),
        light, distance_units=distance, stage_start=distance, stage_end=0, profile=PROFILE,
    )


def test_low_light_presets_change_the_exposure_policy_without_resampling():
    base, detail, balanced, fast = [predicted(name) for name in ("base", "detail", "balanced", "fast")]
    assert base.fps == 5 and base.exposure_us == 190_000 and base.gain_db == 7.3
    assert detail.fps * detail.exposure_us / 1e6 <= 0.6
    assert detail.exposure_us < base.exposure_us
    assert base.fps < balanced.fps < fast.fps
    assert base.gain_db < balanced.gain_db < fast.gain_db <= 20
    for plan in (base, detail, balanced, fast):
        assert plan.expected_lines == 1857
        assert plan.predicted_level == pytest.approx(0.75, abs=0.005)
        assert plan.stage_speed * PROFILE.velocity_ratio / plan.fps == pytest.approx(363.54, abs=0.11)
        assert plan.scan_request.camera_settings.mode == plan.mode
        assert plan.scan_request.stage_speed == plan.stage_speed
        assert plan.scan_request.stage_mode == StageMode.AUTOMATED


@pytest.mark.parametrize("preset", PRESETS)
def test_duration_follows_distance_and_light_not_a_preset_timer(preset):
    full, half = predicted(preset), predicted(preset, distance=337552)
    assert half.fps == full.fps
    assert half.stage_speed == full.stage_speed
    assert half.expected_duration_s * 2 == pytest.approx(full.expected_duration_s)
    bright = predicted(preset, light=_light(500, 3000))
    assert bright.gain_db == 0
    assert bright.expected_duration_s < half.expected_duration_s
    assert bright.stage_speed <= 40_000


def test_hardware_and_user_caps_always_win():
    assert predicted("fast", max_gain_db=12).gain_db == 12
    limited = predicted("fast", light=DIM.model_copy(update={"gain_max_db": 0}))
    assert limited.gain_db == 0
    assert limited.predicted_level < 0.5
    assert any("Недостаточно света" in message for message in limited.warnings)
    assert predicted("fast", max_fps=7).fps <= 7


def test_one_good_sweep_returns_to_a_and_has_all_four_plans():
    async def run():
        stage, capture = _FakeStage(), _FakeCapture(2.0)
        progress_messages = []

        async def progress(state, message, measurements):
            progress_messages.append(message)

        outcome = await AutoSetupRunner(capture, stage).run(
            AutoSetupRequest(camera_settings=CAMERA, preset="base"),
            automated=True, stage_start=10000, stage_end=0,
            profile=PROFILE, on_progress=progress,
        )
        assert len(capture.exposures) == 1
        assert [x for x, _ in stage.moves] == [10000, 0, 10000]
        assert "Возврат в точку A" in progress_messages
        assert set(outcome.alternatives) == {"base", "detail", "balanced", "fast"}

    asyncio.run(run())


def test_cancel_during_sweep_does_not_trigger_a_return():
    async def run():
        entered = asyncio.Event()

        class Stage(_FakeStage):
            async def move_to(self, position, speed):
                if position == 0:
                    self.moves.append((position, speed))
                    entered.set()
                    await asyncio.Event().wait()
                return await super().move_to(position, speed)

        async def progress(*args):
            pass

        stage = Stage()
        task = asyncio.create_task(AutoSetupRunner(_FakeCapture(2), stage).run(
            AutoSetupRequest(camera_settings=CAMERA, preset="balanced"),
            automated=True, stage_start=10000, stage_end=0, profile=PROFILE, on_progress=progress,
        ))
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert [x for x, _ in stage.moves] == [10000, 0]

    asyncio.run(run())


def test_camera_first_then_slider_runs_automatically_and_checks_endpoints():
    async def run():
        stage, capture = FakeStage(), FakeCapture()
        stage.connected = False
        service = AcquisitionService(capture, stage)
        session = await service.create_session()
        assert session.stage_mode == StageMode.MANUAL
        stage.connected = True
        request = ScanPlanRequest(
            camera_settings=RecordingConfig(exposure_us=1000, mode="2048x1536@30", max_duration_s=3),
            stage_start=10, stage_end=100, pre_roll_s=0, post_roll_s=0,
        )
        with pytest.raises(ValueError, match="изменились"):
            await service.start_scan(session.session_id, request.model_copy(update={"stage_end": 99}))
        scan = await service.start_scan(session.session_id, request)
        await service._tasks[scan.scan_id]
        assert scan.plan.stage_mode == StageMode.AUTOMATED
        assert scan.plan.stage_speed == 30
        assert service.get_scan(scan.scan_id).state == ScanState.COMPLETED
        assert any(event.startswith("run:") for event in stage.events)
        assert service.get_session(session.session_id).stage_mode == StageMode.AUTOMATED

    asyncio.run(run())


def test_manual_camera_edits_retain_or_rescale_the_automatic_speed():
    async def run():
        stage = FakeStage()
        status = (await stage.get_status()).model_copy(update={
            "device_id": "slide", "point_a": 675104, "point_b": 0,
        })
        measured = predicted("balanced")
        service = AcquisitionService(FakeCapture(), stage)
        session = (await service.create_session()).model_copy(update={"plan": measured})
        camera = measured.scan_request.camera_settings.model_copy(update={"exposure_us": 20000})
        request = ScanPlanRequest(camera_settings=camera)
        plan = build_scan_plan(request, session, status, PROFILE)
        assert plan.stage_speed == measured.stage_speed
        assert plan.expected_frames == measured.expected_lines
        camera.mode = "2048x1536@22.9"
        faster = build_scan_plan(request, session, status, PROFILE)
        assert faster.stage_speed == 2 * measured.stage_speed
        assert faster.expected_duration_s == pytest.approx(plan.expected_duration_s / 2)
        assert faster.camera_settings.max_duration_s > faster.expected_duration_s
        camera.binning = Binning(horizontal=1, vertical=2)
        fine = build_scan_plan(request, session, status, PROFILE)
        assert fine.stage_speed == measured.stage_speed
        assert fine.expected_frames == 2 * measured.expected_lines
        with pytest.raises(ValueError, match="восстановлены"):
            build_scan_plan(request, session, status.model_copy(update={"points_restored_at": "today"}), PROFILE)
        with pytest.raises(ValueError, match="изменились"):
            build_scan_plan(request, session, status.model_copy(update={"point_b": 100}), PROFILE)
        camera.exposure_us = 100000
        with pytest.raises(ValueError, match="периода"):
            build_scan_plan(request, session, status, PROFILE)

    asyncio.run(run())


def test_camera_rate_mismatch_stops_before_the_pass():
    class SlowCamera(FakeCapture):
        async def start_recording(self, config):
            status = await super().start_recording(config)
            status.applied_fps = status.requested_fps / 2
            return status

    async def run():
        stage, camera = FakeStage(), SlowCamera()

        async def event(*args):
            pass

        outcome = await ScanOrchestrator(camera, stage).execute(
            _automated_plan(), scan_id="s", session_id="test", on_state=event,
        )
        assert outcome.state == ScanState.FAILED
        assert "CAMERA_RATE_MISMATCH" in outcome.telemetry.qc_flags
        assert not any(entry.startswith("run:") for entry in stage.events)
        assert camera.stop_calls == 1

    asyncio.run(run())


def test_stop_while_camera_is_armed_cancels_the_planned_move():
    async def run():
        stage, camera = FakeStage(), FakeCapture()
        service = AcquisitionService(camera, stage)
        session = await service.create_session()
        scan = await service.start_scan(session.session_id, ScanPlanRequest(
            camera_settings=RecordingConfig(exposure_us=1000, mode="2048x1536@60", max_duration_s=1),
            stage_start=10, stage_end=100, pre_roll_s=1,
        ))
        for _ in range(100):
            if service.get_scan(scan.scan_id).state == ScanState.PRE_ROLL:
                break
            await asyncio.sleep(0.001)
        assert service.get_scan(scan.scan_id).state == ScanState.PRE_ROLL
        service.cancel_motion_jobs()
        await service._tasks[scan.scan_id]
        assert service.get_scan(scan.scan_id).state == ScanState.CANCELLED
        assert camera.stop_calls == 1
        assert not any(event.startswith("run:") for event in stage.events)

    asyncio.run(run())


def test_retry_cannot_launch_a_scan_cancelled_while_waiting_for_ble():
    async def run():
        requested, ready = asyncio.Event(), asyncio.Event()

        class ReconnectingStage(FakeStage):
            checking = False

            async def get_status(self, refresh=True):
                if self.checking:
                    requested.set()
                    await ready.wait()
                return await super().get_status(refresh)

        stage, camera = ReconnectingStage(), FakeCapture()
        service = AcquisitionService(camera, stage)
        session = await service.create_session()
        stage.available = False
        scan = await service.start_scan(session.session_id, ScanPlanRequest(
            camera_settings=RecordingConfig(exposure_us=1000, mode="2048x1536@60", max_duration_s=1),
            stage_start=10, stage_end=100,
        ))
        assert scan.state == ScanState.STAGE_UNAVAILABLE
        stage.available = stage.checking = True
        retry = asyncio.create_task(service.decide_stage_unavailable(scan.scan_id, "retry"))
        await asyncio.wait_for(requested.wait(), timeout=1)
        await service.stop_scan(scan.scan_id)
        ready.set()
        assert (await retry).state == ScanState.CANCELLED
        assert not stage.events and camera.status is None

    asyncio.run(run())


def test_saved_1024_line_plan_uses_measured_speed_instead_of_964():
    """Regression for a pre-upgrade session, a 5 fps scan and a 25.3 cm pass."""
    async def run():
        stage = FakeStage()
        status = (await stage.get_status()).model_copy(update={
            "device_id": "slide", "point_a": 768222, "point_b": 1443326,
        })
        legacy = plan_auto_parameters(
            AutoSetupRequest(camera_settings=CAMERA, lines=1024), DIM, distance_units=675104,
            stage_start=768222, stage_end=1443326, profile=PROFILE,
        ).model_copy(update={"setup_id": None, "stage_device_id": None})
        assert legacy.stage_speed == 3284
        service = AcquisitionService(FakeCapture(), stage)
        session = (await service.create_session()).model_copy(update={"plan": legacy})
        request = ScanPlanRequest(
            camera_settings=legacy.scan_request.camera_settings, stage_mode=StageMode.AUTOMATED,
            stage_start=768222, stage_end=1443326, expected_duration_s=204.8,
            sync_from_setup=True, stage_speed=3284,
        )
        for checked in (request, request.model_copy(update={"stage_speed": None})):
            plan = build_scan_plan(checked, session, status, PROFILE)
            assert plan.stage_speed == 3284 and plan.speed_selection == "auto_setup"
            assert plan.expected_frames == 1024
            assert plan.expected_duration_s == pytest.approx(204.8, abs=0.1)
        with pytest.raises(ValueError, match="Скорость"):
            build_scan_plan(request.model_copy(update={"stage_speed": 964}), session, status, PROFILE)
        with pytest.raises(ValueError, match="План движения"):
            build_scan_plan(request, session.model_copy(update={"plan": None}), status, PROFILE)

    asyncio.run(run())


@pytest.mark.parametrize("stop_before_motion", [True, False])
def test_camera_processing_stops_motion_before_avi_unpacking_finishes(stop_before_motion):
    class EndedCamera(FakeCapture):
        async def get_recording_status(self, recording_id):
            status = await super().get_recording_status(recording_id)
            if self.polls >= (2 if stop_before_motion else 4):
                status.status = "completed" if "stop" in stage.events else "processing"
            return status

    stage = FakeStage()

    async def run():
        async def event(*args):
            pass

        outcome = await asyncio.wait_for(ScanOrchestrator(
            EndedCamera(), stage, poll_interval_s=0.001,
        ).execute(_automated_plan(), scan_id="s", session_id="test", on_state=event), timeout=2)
        assert outcome.state == ScanState.FAILED
        assert "CAMERA_ENDED_BEFORE_STAGE" in outcome.telemetry.qc_flags
        assert ("stop" in stage.events) and (stage.position != 100)
        assert any(entry.startswith("run:") for entry in stage.events) != stop_before_motion

    asyncio.run(run())
