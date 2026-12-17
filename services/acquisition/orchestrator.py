from __future__ import annotations

import asyncio
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Awaitable, Callable

from shared.contracts.capture import ICaptureService
from shared.contracts.stage import IStageController
from shared.schemas.acquisition import (
    ScanPlan,
    ScanState,
    ScanTelemetry,
    StageMode,
    StageMotionTelemetry,
)
from shared.schemas.recording import RecordingStatus


StateCallback = Callable[[ScanState, RecordingStatus | None], Awaitable[None]]


# Above this relative spread of segment speeds the pass is flagged unsteady.
MAX_STEADY_VELOCITY_CV = 0.15
# Downsample the stored trace; the full one is only needed for the analysis.
MAX_STORED_TRACE_SAMPLES = 400


@dataclass(slots=True)
class ScanExecutionOutcome:
    state: ScanState
    recording: RecordingStatus | None
    telemetry: ScanTelemetry
    error: str | None = None
    motion: StageMotionTelemetry | None = None


def motion_frame_range(
    frame_epochs: list[float],
    exposure_us: float,
    motion_start_epoch_s: float | None,
    motion_end_epoch_s: float | None,
) -> tuple[int, int] | None:
    """Indices of the first/last frame whose exposure centre lies in the motion.

    Frame times are host arrival times (end of exposure); the exposure centre
    is half an exposure earlier.
    """

    if not frame_epochs or motion_start_epoch_s is None or motion_end_epoch_s is None:
        return None
    half_exposure = exposure_us / 2e6
    centres = [value - half_exposure for value in frame_epochs]
    start = bisect_left(centres, motion_start_epoch_s)
    end = bisect_right(centres, motion_end_epoch_s) - 1
    if start >= len(centres) or end < 0 or end < start:
        return None
    return start, end


class ScanOrchestrator:
    """Coordinates camera and stage; neither frontend nor Auto Setup sends BLE."""

    def __init__(
        self,
        capture: ICaptureService,
        stage: IStageController,
        *,
        poll_interval_s: float = 0.1,
        camera_arm_timeout_s: float = 30.0,
        travel_speed: float = 20_000.0,
    ) -> None:
        self._capture = capture
        self._stage = stage
        self._poll_interval_s = poll_interval_s
        self._camera_arm_timeout_s = camera_arm_timeout_s
        self._travel_speed = travel_speed

    async def execute(
        self,
        plan: ScanPlan,
        *,
        scan_id: str,
        session_id: str,
        on_state: StateCallback,
    ) -> ScanExecutionOutcome:
        if plan.stage_mode == StageMode.MANUAL:
            return await self._execute_manual(
                plan,
                scan_id=scan_id,
                session_id=session_id,
                on_state=on_state,
            )
        return await self._execute_automated(
            plan,
            scan_id=scan_id,
            session_id=session_id,
            on_state=on_state,
        )

    async def _execute_automated(
        self,
        plan: ScanPlan,
        *,
        scan_id: str,
        session_id: str,
        on_state: StateCallback,
    ) -> ScanExecutionOutcome:
        recording: RecordingStatus | None = None
        motion: StageMotionTelemetry | None = None
        qc_flags: list[str] = []
        error: str | None = None
        terminal_state = ScanState.COMPLETED

        try:
            if not await self._stage.is_control_available():
                raise RuntimeError("Автоматическое управление слайдером недоступно")

            assert plan.stage_start is not None
            assert plan.stage_end is not None
            assert plan.stage_speed is not None

            await on_state(ScanState.MOVING_TO_START, None)
            # Positioning is not part of the pass: use travel speed, not the
            # (often much slower) scan speed.
            await self._stage.move_to(plan.stage_start, max(plan.stage_speed, self._travel_speed))

            await on_state(ScanState.ARMING_CAMERA, None)
            recording = await self._capture.start_recording(plan.camera_settings)
            await on_state(ScanState.ARMING_CAMERA, recording)
            recording = await self._wait_for_first_frame(recording.recording_id, on_state)

            # Check the rate actually accepted by the camera before dispatching
            # motion. A slower camera would stretch samples and could hit the
            # recording timeout. Do not infer a rate from startup frame timing.
            if recording.applied_fps and recording.requested_fps and abs(
                recording.applied_fps / recording.requested_fps - 1
            ) > 0.02:
                qc_flags.append("CAMERA_RATE_MISMATCH")
                raise RuntimeError(
                    f"Камера установила {recording.applied_fps:g} вместо {recording.requested_fps:g} кадр/с. "
                    "Проход не начат. Повторите автонастройку."
                )

            await on_state(ScanState.PRE_ROLL, recording)
            if plan.pre_roll_s:
                await asyncio.sleep(plan.pre_roll_s)

            recording = await self._capture.get_recording_status(recording.recording_id)
            if recording.status != "recording":
                qc_flags.append("CAMERA_ENDED_BEFORE_STAGE")
                raise RuntimeError(recording.error or "Камера остановилась до начала движения")

            await on_state(ScanState.ACQUIRING, recording)
            motion_task = asyncio.create_task(
                self._stage.run_between(
                    plan.stage_start,
                    plan.stage_end,
                    plan.stage_speed,
                )
            )
            try:
                while not motion_task.done():
                    recording = await self._capture.get_recording_status(
                        recording.recording_id
                    )
                    await on_state(ScanState.ACQUIRING, recording)
                    if recording.status == "failed":
                        raise RuntimeError(recording.error or "Съёмка камеры завершилась ошибкой")
                    # Camera capture has already stopped while the writer
                    # drains and unpacks the AVI. Stop the motor immediately.
                    if recording.status in {"processing", "completed"} and not motion_task.done():
                        qc_flags.extend(["CAMERA_ENDED_BEFORE_STAGE", "SYNC_UNCERTAIN"])
                        raise RuntimeError("Камера остановилась до достижения точки B")
                    await asyncio.sleep(self._poll_interval_s)
                motion = await motion_task
            except BaseException:
                if not motion_task.done():
                    motion_task.cancel()
                    try:
                        await motion_task
                    except BaseException:
                        pass
                raise

            recording = await self._capture.get_recording_status(recording.recording_id)
            await on_state(ScanState.POST_ROLL, recording)
            if plan.post_roll_s:
                await asyncio.sleep(plan.post_roll_s)
            await on_state(ScanState.PROCESSING, recording)
            recording = await self._finish_recording(recording)
        except asyncio.CancelledError:
            terminal_state = ScanState.CANCELLED
            error = "Сканирование отменено пользователем"
            qc_flags.append("SCAN_CANCELLED")
            recording = await self._safe_shutdown(recording)
        except Exception as exc:
            terminal_state = ScanState.FAILED
            error = str(exc)
            connected = await self._safe_stage_connected()
            if not connected:
                qc_flags.append("STAGE_CONNECTION_LOST")
            qc_flags.extend(["STAGE_TELEMETRY_INCOMPLETE", "SYNC_UNCERTAIN"])
            recording = await self._safe_shutdown(recording)
        finally:
            try:
                if await self._stage.is_connected():
                    await self._stage.stop()
            except Exception:
                pass

        frame_epochs = await self._safe_frame_times(recording)
        telemetry = self._build_telemetry(
            plan,
            recording,
            motion,
            qc_flags=qc_flags,
            frame_epochs=frame_epochs,
        )
        await self._persist_telemetry(
            recording,
            telemetry,
            scan_id=scan_id,
            session_id=session_id,
            capture_type=plan.capture_type.value,
        )
        return ScanExecutionOutcome(terminal_state, recording, telemetry, error, motion)

    async def _safe_frame_times(self, recording: RecordingStatus | None) -> list[float]:
        if recording is None:
            return []
        getter = getattr(self._capture, "get_frame_times", None)
        if getter is None:
            return []
        try:
            return list(await getter(recording.recording_id))
        except Exception:
            return []

    async def _execute_manual(
        self,
        plan: ScanPlan,
        *,
        scan_id: str,
        session_id: str,
        on_state: StateCallback,
    ) -> ScanExecutionOutcome:
        recording: RecordingStatus | None = None
        terminal_state = ScanState.COMPLETED
        error: str | None = None
        qc_flags = ["MANUAL_STAGE", "SYNC_UNCERTAIN"]

        try:
            await on_state(ScanState.ARMING_CAMERA, None)
            recording = await self._capture.start_recording(plan.camera_settings)
            await on_state(ScanState.ARMING_CAMERA, recording)
            recording = await self._wait_for_first_frame(recording.recording_id, on_state)
            await on_state(ScanState.ACQUIRING, recording)
            recording = await self._wait_for_recording_end(recording.recording_id, on_state)
            if recording.status == "failed":
                terminal_state = ScanState.FAILED
                error = recording.error or "Съёмка камеры завершилась ошибкой"
        except asyncio.CancelledError:
            terminal_state = ScanState.CANCELLED
            error = "Сканирование остановлено пользователем"
            qc_flags.append("SCAN_CANCELLED")
            recording = await self._safe_shutdown(recording)
        except Exception as exc:
            terminal_state = ScanState.FAILED
            error = str(exc)
            recording = await self._safe_shutdown(recording)

        telemetry = self._build_telemetry(
            plan,
            recording,
            motion=None,
            qc_flags=qc_flags,
        )
        await self._persist_telemetry(
            recording,
            telemetry,
            scan_id=scan_id,
            session_id=session_id,
            capture_type=plan.capture_type.value,
        )
        return ScanExecutionOutcome(terminal_state, recording, telemetry, error)

    async def _wait_for_first_frame(
        self,
        recording_id: str,
        on_state: StateCallback,
    ) -> RecordingStatus:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._camera_arm_timeout_s
        while True:
            recording = await self._capture.get_recording_status(recording_id)
            await on_state(ScanState.ARMING_CAMERA, recording)
            if recording.camera_first_frame_timestamp is not None:
                return recording
            if recording.status in {"completed", "failed"}:
                raise RuntimeError(recording.error or "Камера остановилась до первого кадра")
            if loop.time() >= deadline:
                raise TimeoutError("Камера не выдала первый кадр после запуска")
            await asyncio.sleep(self._poll_interval_s)

    async def _wait_for_recording_end(
        self,
        recording_id: str,
        on_state: StateCallback,
    ) -> RecordingStatus:
        while True:
            recording = await self._capture.get_recording_status(recording_id)
            state = (
                ScanState.PROCESSING
                if recording.status == "processing"
                else ScanState.ACQUIRING
            )
            await on_state(state, recording)
            if recording.status in {"completed", "failed"}:
                return recording
            await asyncio.sleep(self._poll_interval_s)

    async def _finish_recording(self, recording: RecordingStatus) -> RecordingStatus:
        if recording.status == "recording":
            recording = await self._capture.stop_recording(recording.recording_id)
        while recording.status == "processing":
            await asyncio.sleep(self._poll_interval_s)
            recording = await self._capture.get_recording_status(recording.recording_id)
        return recording

    async def _safe_shutdown(
        self,
        recording: RecordingStatus | None,
    ) -> RecordingStatus | None:
        try:
            if await self._stage.is_connected():
                await self._stage.stop()
        except Exception:
            pass
        if recording is None:
            return None
        try:
            current = await self._capture.get_recording_status(recording.recording_id)
            return await self._finish_recording(current)
        except Exception:
            return recording

    async def _safe_stage_connected(self) -> bool:
        try:
            return await self._stage.is_connected()
        except Exception:
            return False

    def _build_telemetry(
        self,
        plan: ScanPlan,
        recording: RecordingStatus | None,
        motion: StageMotionTelemetry | None,
        *,
        qc_flags: list[str],
        frame_epochs: list[float] | None = None,
    ) -> ScanTelemetry:
        automated = plan.stage_mode == StageMode.AUTOMATED
        qc_flags = list(qc_flags)
        frame_range = None
        motion_lines = None
        units_per_line = None
        if motion is not None:
            frame_range = motion_frame_range(
                frame_epochs or [],
                plan.camera_settings.exposure_us,
                motion.motion_start_epoch_s,
                motion.motion_end_epoch_s,
            )
            if frame_range is not None:
                motion_lines = frame_range[1] - frame_range[0] + 1
                if plan.stage_start is not None and plan.stage_end is not None and motion_lines:
                    units_per_line = abs(plan.stage_end - plan.stage_start) / motion_lines
                if frame_range[0] == 0:
                    qc_flags.append("MOTION_STARTED_BEFORE_FIRST_FRAME")
                if frame_epochs and frame_range[1] >= len(frame_epochs) - 1:
                    qc_flags.append("CAMERA_STOPPED_BEFORE_MOTION_END")
            if (
                motion.velocity_cv is not None
                and motion.velocity_cv > MAX_STEADY_VELOCITY_CV
            ):
                qc_flags.append("STAGE_VELOCITY_UNSTEADY")
        gaps = recording.frame_number_gaps if recording else None
        if gaps:
            qc_flags.append("FRAMES_DROPPED")

        if automated and motion is not None:
            steady = motion.velocity_cv is None or motion.velocity_cv <= MAX_STEADY_VELOCITY_CV
            confidence = (
                "high"
                if frame_range is not None and steady and gaps == 0 and not error_flags(qc_flags)
                else "medium"
            )
        else:
            confidence = "low"

        trace = motion.trace if motion else []
        if len(trace) > MAX_STORED_TRACE_SAMPLES:
            step = len(trace) / MAX_STORED_TRACE_SAMPLES
            trace = [trace[int(i * step)] for i in range(MAX_STORED_TRACE_SAMPLES)]

        return ScanTelemetry(
            motion_frame_start=frame_range[0] if frame_range else None,
            motion_frame_end=frame_range[1] if frame_range else None,
            motion_lines=motion_lines,
            units_per_line=units_per_line,
            measured_velocity=motion.measured_velocity if motion else None,
            velocity_cv=motion.velocity_cv if motion else None,
            stage_trace=trace,
            camera_start_timestamp=recording.camera_start_timestamp if recording else None,
            camera_first_frame_timestamp=(
                recording.camera_first_frame_timestamp if recording else None
            ),
            camera_last_frame_timestamp=(
                recording.camera_last_frame_timestamp if recording else None
            ),
            stage_command_timestamp=motion.command_timestamp if motion else None,
            stage_motion_start_timestamp=(motion.motion_start_timestamp if motion else None),
            stage_motion_end_timestamp=motion.motion_end_timestamp if motion else None,
            requested_fps=recording.requested_fps if recording else None,
            applied_fps=recording.applied_fps if recording else None,
            measured_fps=recording.measured_fps if recording else None,
            stage_start=plan.stage_start,
            stage_end=plan.stage_end,
            stage_speed_command=plan.stage_speed,
            measured_duration_s=motion.measured_duration_s if motion else None,
            frame_count=recording.frame_count if recording else 0,
            frame_number_gaps=recording.frame_number_gaps if recording else None,
            stage_telemetry_available=motion is not None,
            stage_mode=plan.stage_mode,
            sync_mode=plan.sync_strategy,
            sync_confidence=confidence,
            qc_flags=list(dict.fromkeys(qc_flags)),
        )

    async def _persist_telemetry(
        self,
        recording: RecordingStatus | None,
        telemetry: ScanTelemetry,
        *,
        scan_id: str,
        session_id: str,
        capture_type: str,
    ) -> None:
        if recording is None:
            return
        metadata = telemetry.model_dump(mode="json")
        metadata.update(
            {
                "scan_id": scan_id,
                "session_id": session_id,
                "capture_type": capture_type,
            }
        )
        try:
            await self._capture.attach_recording_metadata(recording.recording_id, metadata)
        except Exception:
            # The scan result still exposes telemetry if the camera failed before
            # its build-metadata file could be created.
            pass


_ERROR_FLAGS = {
    "STAGE_CONNECTION_LOST",
    "STAGE_TELEMETRY_INCOMPLETE",
    "SYNC_UNCERTAIN",
    "SCAN_CANCELLED",
    "CAMERA_ENDED_BEFORE_STAGE",
    "MOTION_STARTED_BEFORE_FIRST_FRAME",
    "CAMERA_STOPPED_BEFORE_MOTION_END",
}


def error_flags(qc_flags: list[str]) -> list[str]:
    return [flag for flag in qc_flags if flag in _ERROR_FLAGS]
