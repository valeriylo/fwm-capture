from __future__ import annotations

from shared.schemas.acquisition import (
    AcquisitionSession,
    ScanPlan,
    ScanPlanRequest,
    StageMode,
    StageProfile,
)
from shared.schemas.slider import SliderStatus


def check_range(status: SliderStatus, start: float | None, end: float | None) -> None:
    if status.points_restored_at:
        raise ValueError("Начало и конец восстановлены из памяти. Проверьте их на шаге «Начало и конец съёмки».")
    if not status.points_ready or status.jogging or status.motion_active:
        raise ValueError("Остановите каретку и задайте начало и конец съёмки")
    if (start, end) != (status.point_a, status.point_b):
        raise ValueError("Начало или конец съёмки изменились. Повторите автонастройку для нового прохода.")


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
    profile: StageProfile | None = None,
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
    # Snapshot from session creation may predate the BLE connection.
    # Explicit manual intent never initiates a move. Loss of control does
    # not implicitly convert a planned automatic scan into a manual one.
    stage_mode = request.stage_mode or (
        StageMode.AUTOMATED if slider_status.connected else session.stage_mode
    )
    if stage_mode == StageMode.AUTOMATED:
        if slider_status.control_available:
            check_range(slider_status, stage_start, stage_end)
        if stage_start is None or stage_end is None:
            raise ValueError("Для автоматического скана задайте начало и конец съёмки")
        distance = abs(stage_end - stage_start)
        fps = _fps_from_mode(camera_settings.mode)
        if fps and camera_settings.exposure_us * fps > 1_000_000:
            raise ValueError("Экспозиция длиннее периода кадра. Уменьшите экспозицию или частоту кадров.")
        ratio = profile.velocity_ratio if profile else 1.0
        if request.sync_from_setup and not (session.plan and session.plan.stage_speed and session.plan.expected_lines):
            raise ValueError("План движения недоступен. Повторите автонастройку.")
        stage_speed = None if request.sync_from_setup else request.stage_speed
        speed_selection = "request_override"
        if stage_speed is None:
            previous = session.plan
            if previous and previous.stage_speed and previous.expected_lines:
                old = previous.scan_request
                if (old.stage_start, old.stage_end) != (stage_start, stage_end) or (
                    previous.stage_device_id and previous.stage_device_id != (slider_status.device_id or "unknown")
                    and slider_status.control_available
                ):
                    raise ValueError("Слайдер, начало или конец съёмки изменились. Повторите автонастройку.")
                if not fps:
                    raise ValueError("Для пересчёта скорости задайте частоту кадров")
                # Changing gain/exposure/name alone must keep the measured
                # trajectory. Scale velocity with line rate and spatial binning.
                scale = camera_settings.binning.horizontal / old.camera_settings.binning.horizontal
                stage_speed = round(previous.stage_speed * fps / previous.fps * scale)
                expected_frames = max(1, round(previous.expected_lines / scale))
                speed_selection = "auto_setup" if fps == previous.fps and scale == 1 else "resampled"
            elif profile and profile.units_per_line and fps:
                step = profile.units_per_line * camera_settings.binning.horizontal
                stage_speed = round(step * fps / ratio)
                expected_frames = max(1, round(distance / step))
                speed_selection = "calibrated_step"
            elif expected_duration and expected_duration > 0:
                stage_speed = round(distance / expected_duration / ratio)
                speed_selection = "duration"
            elif fps:
                width = camera_settings.roi.width if camera_settings.roi else 2048
                lines = request.expected_frames or max(1, width // camera_settings.binning.horizontal)
                stage_speed = max(1, round(distance * fps / lines / ratio))
                speed_selection = "uncalibrated_lines"
            else:
                raise ValueError("Нет масштаба слайдера. Выполните автонастройку или задайте длительность.")
            if not 1 <= stage_speed <= 40_000:
                raise ValueError("Расчётная скорость за пределами диапазона. Измените частоту кадров или повторите автонастройку.")
        if request.sync_from_setup and request.stage_speed is not None and request.stage_speed != stage_speed:
            raise ValueError("Скорость слайдера в плане изменилась. Проверьте автонастройку перед сканом.")
        if not 1 <= stage_speed <= 74_800:
            raise ValueError("Недопустимая скорость слайдера")
        expected_duration = distance / (stage_speed * ratio)
        if fps and speed_selection in {"duration", "uncalibrated_lines", "request_override"}:
            expected_frames = max(1, round(expected_duration * fps))
        # Endpoint feedback normally stops recording. Never inherit a short
        # timer from a previous pass after a change in frame rate.
        safety_limit = expected_duration * 2 + request.pre_roll_s + request.post_roll_s + 5.0
        camera_settings = camera_settings.model_copy(
            update={"max_duration_s": safety_limit}
        )
        sync_strategy = "camera_first_with_stage_feedback"
    else:
        stage_speed = request.stage_speed
        speed_selection = "manual_recommendation" if stage_speed else "not_applicable"
        sync_strategy = "user_triggered"

    return ScanPlan(
        camera_settings=camera_settings,
        capture_type=request.capture_type,
        stage_mode=stage_mode,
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
