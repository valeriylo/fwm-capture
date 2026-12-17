from __future__ import annotations

import asyncio
import math

import pytest

from services.acquisition.auto_setup import (
    AutoSetupError,
    AutoSetupRunner,
    measurement_verdict,
    next_probe_exposure,
    plan_auto_parameters,
)
from services.acquisition.orchestrator import motion_frame_range
from services.acquisition.stage_profile import StageProfileStore
from shared.schemas.acquisition import (
    AutoSetupRequest,
    LightMeasurement,
    SamplingMode,
    StageMotionTelemetry,
    StageProfile,
)
from shared.schemas.recording import RecordingConfig
from tis_camera.light_probe import LightAccumulator, LightStats

import numpy as np


def _request(**updates) -> AutoSetupRequest:
    camera = RecordingConfig(exposure_us=1000, pixel_format="mono16")
    return AutoSetupRequest(camera_settings=camera, **updates)


def _light(exposure_us: float, p999: float, **updates) -> LightMeasurement:
    data = dict(
        pass_index=0,
        probe="sweep",
        exposure_us=exposure_us,
        gain_db=0.0,
        requested_fps=200,
        fps_max=1193.0,
        exposure_min_us=20.0,
        gain_min_db=0.0,
        gain_max_db=48.0,
        black_level=240.0,
        p999=p999,
        frame_width=1024,
    )
    data.update(updates)
    measurement = LightMeasurement(**data)
    return measurement.model_copy(update={"verdict": measurement_verdict(measurement)})


def test_bright_light_uses_full_fps_cap_without_gain():
    # 1 ms gives half the range above black -> 1.5 ms reaches 75 %.
    light = _light(1000, 240 + 0.5 * (4095 - 240))
    plan = plan_auto_parameters(
        _request(sampling_mode=SamplingMode.LINES, lines=1000),
        light,
        distance_units=10_000,
        stage_start=0,
        stage_end=10_000,
    )
    assert plan.exposure_us == pytest.approx(1500, abs=2)
    assert plan.gain_db == 0
    # light would allow ~633 fps; mono16 writer cap is 250
    assert plan.fps == 250
    assert plan.limiting_factor == "fps_cap"
    assert plan.expected_lines == 1000
    assert plan.expected_duration_s == pytest.approx(4.0)
    assert plan.stage_speed == pytest.approx(2500)
    assert plan.predicted_level == pytest.approx(0.75, rel=0.01)
    assert plan.scan_request.camera_settings.mode == "2048x1536@250"
    assert plan.scan_request.stage_speed == plan.stage_speed
    assert plan.warnings == []


def test_light_limits_fps_in_lines_mode():
    # 10 ms gives 30 % -> needs 25 ms -> fps = 0.95 / 25 ms = 38 fps
    light = _light(10_000, 240 + 0.3 * (4095 - 240))
    plan = plan_auto_parameters(
        _request(sampling_mode=SamplingMode.LINES, lines=500),
        light,
        distance_units=5_000,
    )
    assert plan.gain_db == 0
    assert plan.exposure_us == pytest.approx(25_000, rel=0.01)
    assert plan.fps == pytest.approx(38, rel=0.01)
    assert plan.limiting_factor == "light"
    assert plan.expected_duration_s == pytest.approx(500 / plan.fps)


def test_duration_mode_adds_gain_when_min_lines_force_short_exposure():
    # very dim: 100 ms gives 10 % -> needs 750 ms at 0 dB
    light = _light(100_000, 240 + 0.1 * (4095 - 240))
    plan = plan_auto_parameters(
        _request(sampling_mode=SamplingMode.DURATION, duration_s=10, min_lines=200, max_gain_db=12),
        light,
        distance_units=20_000,
    )
    # 200 lines in 10 s -> at least 20 fps -> exposure <= 47.5 ms
    assert plan.fps == pytest.approx(20)
    assert plan.exposure_us == pytest.approx(47_500, rel=0.01)
    assert plan.gain_db == pytest.approx(12.0)  # capped by max_gain_db
    assert any("Недостаточно света" in item for item in plan.warnings)
    assert plan.stage_speed == pytest.approx(2000)
    assert plan.expected_lines == 200


def test_velocity_ratio_from_profile_scales_speed_command():
    light = _light(1000, 240 + 0.5 * (4095 - 240))
    plan = plan_auto_parameters(
        _request(sampling_mode=SamplingMode.DURATION, duration_s=5),
        light,
        distance_units=10_000,
        profile=StageProfile(device_id="x", velocity_ratio=0.98),
    )
    assert plan.stage_speed == pytest.approx(round(2000 / 0.98))


def test_step_mode_requires_step():
    light = _light(1000, 2000)
    with pytest.raises(AutoSetupError):
        plan_auto_parameters(_request(sampling_mode=SamplingMode.STEP), light, distance_units=1000)


def test_static_plan_without_stage_has_no_speed():
    light = _light(1000, 240 + 0.5 * (4095 - 240))
    plan = plan_auto_parameters(_request(duration_s=3), light, distance_units=None)
    assert plan.stage_speed is None
    assert plan.scan_request.stage_start is None


def test_probe_iteration_rules():
    saturated = _light(1000, 4095, saturated_fraction=0.01)
    assert saturated.verdict == "saturated"
    assert next_probe_exposure(saturated) == pytest.approx(125)
    dark = _light(1000, 260)
    assert dark.verdict == "too_dark"
    assert next_probe_exposure(dark) == pytest.approx(32_000)  # capped factor 32
    good = _light(1000, 2500)
    assert good.verdict == "ok"
    assert next_probe_exposure(good) is None


def test_light_accumulator_statistics():
    accumulator = LightAccumulator("h")
    frame = np.full((4, 10), 240 << 4, dtype=np.uint16)
    frame[2, 3] = 4095 << 4
    accumulator.add(frame)
    stats = accumulator.fill(LightStats(exposure_us=1, gain_db=0, requested_fps=1))
    assert stats.p50 == 240
    assert stats.maximum == 4095
    assert stats.saturated_fraction == pytest.approx(1 / 40)
    assert stats.band_peak == [240, 240, 4095, 240]


def test_motion_frame_range_uses_exposure_centre():
    frames = [100.0 + 0.01 * i for i in range(100)]  # arrival times, 100 fps
    # 4 ms exposure -> centres 2 ms earlier
    result = motion_frame_range(frames, 4000, 100.2, 100.5)
    assert result == (21, 50)
    assert motion_frame_range(frames, 4000, None, 100.5) is None


def test_stage_profile_learns_ratio(tmp_path):
    store = StageProfileStore(tmp_path)
    motion = StageMotionTelemetry(
        speed_command=1000,
        measured_velocity=980,
        velocity_cv=0.05,
        trace=[[0, 0, 0]] * 6,
    )
    profile = store.learn_from_motion("DEV", motion)
    assert profile.velocity_ratio == pytest.approx(0.98)
    assert StageProfileStore(tmp_path).load("DEV").velocity_samples == 1
    unsteady = motion.model_copy(update={"velocity_cv": 0.9, "measured_velocity": 500})
    assert store.learn_from_motion("DEV", unsteady).velocity_ratio == pytest.approx(0.98)


class _FakeCapture:
    """Linear sensor: p99.9 = black + rate * exposure, clipped at full scale."""

    def __init__(self, rate_dn_per_us: float) -> None:
        self.rate = rate_dn_per_us
        self.exposures: list[float] = []

    async def measure_light(self, settings, *, mode=None, stop_event=None, ready_event=None):
        self.exposures.append(settings.exposure_us)
        if ready_event is not None:
            ready_event.set()
        if stop_event is not None:
            while not stop_event.is_set():
                await asyncio.sleep(0.001)
        value = 240 + self.rate * settings.exposure_us
        return LightStats(
            exposure_us=settings.exposure_us,
            gain_db=settings.gain_db,
            requested_fps=settings.fps,
            applied_fps=settings.fps,
            fps_max=1193.0,
            exposure_min_us=20,
            gain_min_db=0,
            gain_max_db=48,
            black_level=240,
            frames_received=10,
            frames_analyzed=10,
            p999=min(value, 4095),
            maximum=min(value * 1.1, 4095),
            saturated_fraction=0.05 if value >= 4095 else 0.0,
            frame_width=1024,
        )


class _FakeStage:
    def __init__(self) -> None:
        self.moves: list[tuple[float, float]] = []

    async def move_to(self, position: float, speed: float) -> StageMotionTelemetry:
        self.moves.append((position, speed))
        await asyncio.sleep(0.005)
        return StageMotionTelemetry(speed_command=speed, end_position=position)


def test_runner_sweeps_until_unsaturated_then_plans():
    async def scenario():
        capture = _FakeCapture(rate_dn_per_us=20.0)  # 1 ms -> clipped
        stage = _FakeStage()
        runner = AutoSetupRunner(capture, stage)  # type: ignore[arg-type]
        states = []

        async def progress(state, message, measurements):
            states.append(state)

        outcome = await runner.run(
            _request(sampling_mode=SamplingMode.LINES, lines=400),
            automated=True,
            stage_start=0.0,
            stage_end=4000.0,
            profile=None,
            on_progress=progress,
        )
        # travel to A, then alternating sweeps A->B, B->A
        assert stage.moves[0] == (0.0, 20000.0)
        assert [move[0] for move in stage.moves[1:]] == [4000.0, 0.0][: len(stage.moves) - 1]
        assert capture.exposures == [1000.0, 125.0]
        assert outcome.measurements[0].verdict == "saturated"
        assert outcome.measurements[-1].verdict == "ok"
        expected_exposure = 0.75 * (4095 - 240) / 20.0
        assert outcome.plan.exposure_us == pytest.approx(expected_exposure, abs=1)
        assert outcome.plan.stage_speed is not None
        assert math.isclose(outcome.plan.distance_units or 0, 4000)

    asyncio.run(scenario())


def test_runner_static_without_stage():
    async def scenario():
        capture = _FakeCapture(rate_dn_per_us=0.005)  # very dark
        runner = AutoSetupRunner(capture, _FakeStage())  # type: ignore[arg-type]

        async def progress(*_args):
            return None

        outcome = await runner.run(
            _request(duration_s=2),
            automated=False,
            stage_start=None,
            stage_end=None,
            profile=None,
            on_progress=progress,
        )
        assert all(m.probe == "static" for m in outcome.measurements)
        assert capture.exposures[0] == 1000
        assert capture.exposures[-1] > capture.exposures[0]
        assert outcome.plan.stage_speed is None

    asyncio.run(scenario())


def test_square_step_from_profile_scales_with_horizontal_binning():
    light = _light(1000, 240 + 0.5 * (4095 - 240))
    profile = StageProfile(device_id="x", units_per_line=180.0)
    camera = RecordingConfig(exposure_us=1000, pixel_format="mono16", binning={"horizontal": 2, "vertical": 2})
    request = AutoSetupRequest(camera_settings=camera, sampling_mode=SamplingMode.STEP)
    plan = plan_auto_parameters(request, light, distance_units=360_000, profile=profile)
    assert plan.units_per_line == pytest.approx(360.0, rel=0.01)
    assert plan.expected_lines == pytest.approx(1000, abs=2)
