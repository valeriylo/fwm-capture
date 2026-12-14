from __future__ import annotations

import asyncio
from pathlib import Path
import uuid

from shared.hardware_memory import HardwareMemory
from shared.contracts.capture import ICaptureService
from shared.contracts.stage import IStageController
from shared.schemas.acquisition import (
    PixelAspectRequest,
    AcquisitionSession,
    AutoSetupRequest,
    AutoSetupState,
    AutoSetupStatus,
    LightMeasurement,
    ScanPlanRequest,
    ScanState,
    ScanStatus,
    StageMode,
    StageProfile,
    utc_now_iso,
)

from .auto_setup import AutoSetupRunner
from .orchestrator import ScanExecutionOutcome, ScanOrchestrator
from .planning import build_scan_plan, convert_to_manual_plan
from .stage_profile import StageProfileStore

_SETUP_TERMINAL = {
    AutoSetupState.COMPLETED,
    AutoSetupState.FAILED,
    AutoSetupState.CANCELLED,
}


class AcquisitionService:
    def __init__(
        self,
        capture: ICaptureService,
        stage: IStageController,
        *,
        orchestrator: ScanOrchestrator | None = None,
        profile_store: StageProfileStore | None = None,
        auto_setup_runner: AutoSetupRunner | None = None,
        calibration_dir: Path | None = None,
        memory: HardwareMemory | None = None,
    ) -> None:
        self._capture = capture
        self._stage = stage
        self._memory = memory
        self._orchestrator = orchestrator or ScanOrchestrator(capture, stage)
        self._profiles = profile_store or StageProfileStore(None)
        self._auto_setup_runner = auto_setup_runner or AutoSetupRunner(
            capture, stage, calibration_dir=calibration_dir
        )
        self._sessions: dict[str, AcquisitionSession] = {}
        self._scans: dict[str, ScanStatus] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._setups: dict[str, AutoSetupStatus] = {}
        self._setup_tasks: dict[str, asyncio.Task[None]] = {}

    async def create_session(self) -> AcquisitionSession:
        camera_status = await self._capture.get_status()
        slider_status = await self._stage.get_status(refresh=True)
        control_available = bool(slider_status.control_available)
        session = AcquisitionSession(
            session_id=f"session_{uuid.uuid4().hex[:12]}",
            camera_connected=bool(camera_status.connected),
            slider_connected=bool(slider_status.connected),
            slider_control_available=control_available,
            stage_mode=(
                StageMode.AUTOMATED
                if slider_status.connected and control_available
                else StageMode.MANUAL
            ),
        )
        self._sessions[session.session_id] = session
        return session

    def get_session(self, session_id: str) -> AcquisitionSession:
        try:
            return self._sessions[session_id]
        except KeyError as exc:
            raise KeyError("Acquisition session not found") from exc

    async def start_scan(
        self,
        session_id: str,
        request: ScanPlanRequest,
    ) -> ScanStatus:
        session = self.get_session(session_id)
        if self._has_active_scan() or self._has_active_setup():
            raise RuntimeError("Другая съёмка или автонастройка уже выполняется")
        camera_status = await self._capture.get_status()
        if not camera_status.connected:
            raise RuntimeError("Камера не подключена")

        slider_status = await self._stage.get_status(refresh=True)
        plan = build_scan_plan(request, session, slider_status)
        scan = ScanStatus(
            scan_id=f"scan_{uuid.uuid4().hex[:12]}",
            session_id=session_id,
            plan=plan,
        )
        self._scans[scan.scan_id] = scan

        if plan.stage_mode == StageMode.AUTOMATED and not slider_status.control_available:
            scan = scan.model_copy(
                update={
                    "state": ScanState.STAGE_UNAVAILABLE,
                    "updated_at": utc_now_iso(),
                    "recovery_actions": ["retry", "manual", "cancel"],
                    "error": "Связь со слайдером недоступна до начала скана",
                }
            )
            self._scans[scan.scan_id] = scan
            return scan

        self._launch(scan.scan_id)
        return self._scans[scan.scan_id]

    def get_scan(self, scan_id: str) -> ScanStatus:
        try:
            return self._scans[scan_id]
        except KeyError as exc:
            raise KeyError("Scan not found") from exc

    async def decide_stage_unavailable(
        self,
        scan_id: str,
        action: str,
    ) -> ScanStatus:
        scan = self.get_scan(scan_id)
        if scan.state != ScanState.STAGE_UNAVAILABLE:
            raise RuntimeError("Для этого скана решение по слайдеру не требуется")

        if action == "cancel":
            self._replace_scan(
                scan_id,
                state=ScanState.CANCELLED,
                recovery_actions=[],
                error=None,
            )
            return self.get_scan(scan_id)
        if action == "manual":
            if self._has_active_scan(exclude_scan_id=scan_id):
                raise RuntimeError("Другая съёмка уже выполняется")
            self._replace_scan(
                scan_id,
                plan=convert_to_manual_plan(scan.plan),
                state=ScanState.PENDING,
                recovery_actions=[],
                error=None,
            )
            self._launch(scan_id)
            return self.get_scan(scan_id)
        if action == "retry":
            if self._has_active_scan(exclude_scan_id=scan_id):
                raise RuntimeError("Другая съёмка уже выполняется")
            status = await self._stage.get_status(refresh=True)
            if not status.control_available:
                self._replace_scan(
                    scan_id,
                    error="Повторное подключение не восстановило управление слайдером",
                )
                return self.get_scan(scan_id)
            self._replace_scan(
                scan_id,
                state=ScanState.PENDING,
                recovery_actions=[],
                error=None,
            )
            self._launch(scan_id)
            return self.get_scan(scan_id)
        raise ValueError("action must be retry, manual, or cancel")

    async def stop_scan(self, scan_id: str) -> ScanStatus:
        scan = self.get_scan(scan_id)
        task = self._tasks.get(scan_id)
        if task is None or task.done():
            return scan
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return self.get_scan(scan_id)

    # ------------------------------------------------------------ auto setup

    async def _stage_device_id(self) -> str | None:
        """The slider whose stage profile applies, even before it reconnects.

        The square-pixel calibration is measured from a recording and does not
        need the slider. After a server restart the slider is not connected
        yet, so fall back to the last slider remembered in hardware memory
        instead of reading and writing an ``unknown`` profile.
        """

        status = await self._stage.get_status(refresh=False)
        if status.device_id:
            return status.device_id
        if self._memory is not None:
            return self._memory.last_slider().get("device_id")
        return None

    async def get_stage_profile(self) -> StageProfile:
        return self._profiles.load(await self._stage_device_id())

    async def calibrate_pixel_aspect(self, request: PixelAspectRequest) -> dict:
        """Square-pixel step from a scan of a flat object of known size."""

        from services.acquisition.pixel_aspect import ID1_CARD_MM, calibrate_from_recording

        if request.object == "id1_card":
            kind, size = "rectangle", request.size_mm or ID1_CARD_MM
        else:
            if not request.size_mm:
                raise ValueError("Укажите размеры предмета (мм)")
            kind, size = request.object, request.size_mm
        result = await asyncio.to_thread(
            calibrate_from_recording,
            Path(request.source_path),
            kind=kind,
            size_mm=tuple(size),
            long_side=request.long_side,
        )
        payload = result.to_dict()
        if request.save:
            profile = self._profiles.load(await self._stage_device_id()).model_copy(
                update={
                    "units_per_line": result.square_units_per_line_1x,
                    "mm_per_pixel": result.mm_per_pixel_1x,
                    "mm_per_unit": result.mm_per_unit,
                    "pixel_aspect_source": str(request.source_path),
                    "pixel_aspect_at": utc_now_iso(),
                    "updated_at": utc_now_iso(),
                }
            )
            self._profiles.save(profile)
            payload["profile"] = profile.model_dump(mode="json")
        return payload

    async def start_auto_setup(
        self,
        session_id: str,
        request: AutoSetupRequest,
    ) -> AutoSetupStatus:
        self.get_session(session_id)
        if self._has_active_scan() or self._has_active_setup():
            raise RuntimeError("Другая съёмка или автонастройка уже выполняется")
        camera_status = await self._capture.get_status()
        if not camera_status.connected:
            raise RuntimeError("Камера не подключена")
        setup = AutoSetupStatus(
            setup_id=f"setup_{uuid.uuid4().hex[:12]}",
            session_id=session_id,
            request=request,
        )
        self._setups[setup.setup_id] = setup
        self._setup_tasks[setup.setup_id] = asyncio.create_task(
            self._execute_auto_setup(setup.setup_id)
        )
        return setup

    def get_auto_setup(self, setup_id: str) -> AutoSetupStatus:
        try:
            return self._setups[setup_id]
        except KeyError as exc:
            raise KeyError("Auto setup not found") from exc

    async def cancel_auto_setup(self, setup_id: str) -> AutoSetupStatus:
        setup = self.get_auto_setup(setup_id)
        task = self._setup_tasks.get(setup_id)
        if task is None or task.done():
            return setup
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        return self.get_auto_setup(setup_id)

    async def _execute_auto_setup(self, setup_id: str) -> None:
        setup = self.get_auto_setup(setup_id)
        request = setup.request

        async def on_progress(
            state: AutoSetupState,
            message: str,
            measurements: list[LightMeasurement],
        ) -> None:
            self._replace_setup(
                setup_id,
                state=state,
                message=message,
                measurements=list(measurements),
            )

        try:
            slider = await self._stage.get_status(refresh=True)
            automated = bool(
                slider.connected and slider.control_available and slider.points_ready
            )
            profile = self._profiles.load(slider.device_id)
            outcome = await self._auto_setup_runner.run(
                request,
                automated=automated,
                stage_start=float(slider.point_a) if slider.point_a is not None else None,
                stage_end=float(slider.point_b) if slider.point_b is not None else None,
                profile=profile,
                on_progress=on_progress,
            )
            for motion in outcome.motions:
                profile = self._profiles.learn_from_motion(slider.device_id, motion)
            self._replace_setup(
                setup_id,
                state=AutoSetupState.COMPLETED,
                message="Параметры рассчитаны",
                measurements=outcome.measurements,
                plan=outcome.plan,
                error=None,
            )
        except asyncio.CancelledError:
            self._replace_setup(
                setup_id,
                state=AutoSetupState.CANCELLED,
                message="Автонастройка отменена",
            )
            return
        except Exception as exc:
            self._replace_setup(
                setup_id,
                state=AutoSetupState.FAILED,
                message=None,
                error=str(exc),
            )
            return

        if request.start_scan:
            setup = self.get_auto_setup(setup_id)
            assert setup.plan is not None
            try:
                scan = await self.start_scan(setup.session_id, setup.plan.scan_request)
                self._replace_setup(setup_id, scan_id=scan.scan_id)
            except Exception as exc:
                self._replace_setup(setup_id, error=f"Скан не запущен: {exc}")

    def _replace_setup(self, setup_id: str, **updates) -> None:
        updates["updated_at"] = utc_now_iso()
        self._setups[setup_id] = self.get_auto_setup(setup_id).model_copy(update=updates)

    def _has_active_setup(self) -> bool:
        return any(
            setup.state not in _SETUP_TERMINAL
            and not (
                setup.setup_id in self._setup_tasks
                and self._setup_tasks[setup.setup_id].done()
            )
            for setup in self._setups.values()
        )

    async def shutdown(self) -> None:
        for task in self._setup_tasks.values():
            if not task.done():
                task.cancel()
        active = [task for task in self._tasks.values() if not task.done()]
        for task in active:
            task.cancel()
        if active:
            await asyncio.gather(*active, return_exceptions=True)

    def _launch(self, scan_id: str) -> None:
        self._tasks[scan_id] = asyncio.create_task(self._execute(scan_id))

    async def _execute(self, scan_id: str) -> None:
        scan = self.get_scan(scan_id)

        async def on_state(state: ScanState, recording) -> None:
            updates = {"state": state, "recording": recording}
            if recording is not None:
                updates["recording_id"] = recording.recording_id
            self._replace_scan(scan_id, **updates)

        try:
            outcome = await self._orchestrator.execute(
                scan.plan,
                scan_id=scan.scan_id,
                session_id=scan.session_id,
                on_state=on_state,
            )
        except Exception as exc:
            outcome = ScanExecutionOutcome(
                state=ScanState.FAILED,
                recording=None,
                telemetry=self._empty_telemetry(scan),
                error=str(exc),
            )
        if outcome.motion is not None:
            try:
                slider = await self._stage.get_status(refresh=False)
                self._profiles.learn_from_motion(slider.device_id, outcome.motion)
            except Exception:
                pass
        self._replace_scan(
            scan_id,
            state=outcome.state,
            recording=outcome.recording,
            recording_id=(outcome.recording.recording_id if outcome.recording else None),
            telemetry=outcome.telemetry,
            error=outcome.error,
            recovery_actions=[],
        )

    def _empty_telemetry(self, scan: ScanStatus):
        from shared.schemas.acquisition import ScanTelemetry

        automated = scan.plan.stage_mode == StageMode.AUTOMATED
        return ScanTelemetry(
            stage_mode=scan.plan.stage_mode,
            sync_mode=scan.plan.sync_strategy,
            sync_confidence="low",
            stage_start=scan.plan.stage_start,
            stage_end=scan.plan.stage_end,
            stage_speed_command=scan.plan.stage_speed,
            qc_flags=["ORCHESTRATION_FAILED", "SYNC_UNCERTAIN"] if automated else ["SYNC_UNCERTAIN"],
        )

    def _replace_scan(self, scan_id: str, **updates) -> None:
        updates["updated_at"] = utc_now_iso()
        self._scans[scan_id] = self.get_scan(scan_id).model_copy(update=updates)

    def _has_active_scan(self, *, exclude_scan_id: str | None = None) -> bool:
        terminal = {ScanState.COMPLETED, ScanState.FAILED, ScanState.CANCELLED}
        return any(
            scan_id != exclude_scan_id and scan.state not in terminal
            for scan_id, scan in self._scans.items()
        )
