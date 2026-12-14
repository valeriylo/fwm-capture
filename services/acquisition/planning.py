from __future__ import annotations

from shared.schemas.acquisition import (
    AcquisitionSession,
    ScanPlan,
    ScanPlanRequest,
    StageMode,
)
from shared.schemas.slider import SliderStatus


DEFAULT_UNCALIBRATED_SPEED_COMMAND = 964.0


def _fps_from_mode(mode: str | None) -> float | None:
    if not mode or "@" not in mode:
        return None
    try:
        return float(mode.rsplit("@", 1)[1])
    except ValueError:
        return None


def build_scan_plan(
    request: ScanPlanRequest,
    session: AcquisitionSession,
    slider_status: SliderStatus,
) -> ScanPlan:
    expected_duration = request.expected_duration_s
    if expected_duration is None:
        expected_duration = request.camera_settings.max_duration_s

    expected_frames = request.expected_frames
    if expected_frames is None and expected_duration is not None:
        requested_fps = _fps_from_mode(request.camera_settings.mode)
        if requested_fps is not None:
            expected_frames = max(1, int(round(expected_duration * requested_fps)))

    stage_start = request.stage_start
    stage_end = request.stage_end
    if stage_start is None and slider_status.point_a is not None:
        stage_start = float(slider_status.point_a)
    if stage_end is None and slider_status.point_b is not None:
        stage_end = float(slider_status.point_b)

    camera_settings = request.camera_settings
    if session.stage_mode == StageMode.AUTOMATED:
        # Endpoint feedback is the normal stop condition.  The duration is only
        # a generous safety limit until command->travel-time characterization
        # has been measured on the real stage.
        safety_limit = None
        if expected_duration is not None:
            safety_limit = (
                expected_duration * 2
                + request.pre_roll_s
                + request.post_roll_s
                + 5.0
            )
        camera_settings = camera_settings.model_copy(
            update={"max_duration_s": safety_limit}
        )
        stage_speed = request.stage_speed or DEFAULT_UNCALIBRATED_SPEED_COMMAND
        speed_selection = (
            "request_override"
            if request.stage_speed is not None
            else "uncalibrated_safe_default"
        )
        sync_strategy = "camera_first_with_stage_feedback"
    else:
        stage_speed = request.stage_speed
        speed_selection = "manual_recommendation" if stage_speed else "not_applicable"
        sync_strategy = "user_triggered"

    return ScanPlan(
        camera_settings=camera_settings,
        capture_type=request.capture_type,
        stage_mode=session.stage_mode,
        stage_start=stage_start,
        stage_end=stage_end,
        stage_speed=stage_speed,
        speed_selection=speed_selection,
        expected_duration_s=expected_duration,
        expected_frames=expected_frames,
        pre_roll_s=request.pre_roll_s,
        post_roll_s=request.post_roll_s,
        sync_strategy=sync_strategy,
    )


def convert_to_manual_plan(plan: ScanPlan) -> ScanPlan:
    camera_settings = plan.camera_settings.model_copy(
        update={"max_duration_s": plan.expected_duration_s}
    )
    return plan.model_copy(
        update={
            "camera_settings": camera_settings,
            "stage_mode": StageMode.MANUAL,
            "speed_selection": "manual_recommendation",
            "sync_strategy": "user_triggered",
        }
    )
