from __future__ import annotations

import asyncio
import time
import uuid
from contextlib import nullcontext
from pathlib import Path

from shared.events import EventBus
from shared.hardware_memory import HardwareMemory
from shared.contracts.capture import ICaptureService
from shared.contracts.stage import IStageController
from shared.schemas.acquisition import (
    PixelAspectRequest,
    AcquisitionSession,
    AutoSetupRequest,
    AutoSetupState,
    AutoSetupStatus,
    CaptureFingerprint,
    LightMeasurement,
    ScanPlanRequest,
    SessionBuildRequest,
    SessionDark,
    SessionDarkRequest,
    SessionScan,
    ScanState,
    ScanStatus,
    StageMode,
    StageProfile,
    utc_now_iso,
)

from .auto_setup import AutoSetupRunner
from .orchestrator import ScanExecutionOutcome, ScanOrchestrator
from .planning import build_scan_plan, check_range, convert_to_manual_plan
from .scene_preview import matching_preview
from .sessions import (
    SessionStore,
    dark_matches,
    dark_recording_config,
    matched_dark_path,
    scan_progress,
    usable_dark,
)
from .stage_profile import StageProfileStore

_SETUP_TERMINAL = {
    AutoSetupState.COMPLETED,
    AutoSetupState.FAILED,
    AutoSetupState.CANCELLED,
}
# A session is one sitting at the rig. Past this age the page starts a new
# one instead of resuming: the dark level drifts with sensor temperature.
SESSION_RESUME_MAX_AGE_S = 12 * 3600
# Live scan progress is pushed to the UI at most this often (state changes
# are pushed at once); the orchestrator polls the recorder every 0.1 s.
_PROGRESS_EVENT_INTERVAL_S = 1.0


class AcquisitionService:
    # Recorder status poll while the session dark is recorded (tests shorten it).
    dark_poll_interval_s = 0.5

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
        events: EventBus | None = None,
        sessions_dir: Path | None = None,
        builds=None,
    ) -> None:
        self._capture = capture
        self._stage = stage
        self._memory = memory
        self._events = events
        self._builds = builds  # HsiBuildService: quicklook and build of session scans
        self._session_store = SessionStore(sessions_dir)
        self._dark_tasks: dict[str, asyncio.Task[None]] = {}
        self._scan_published: dict[str, tuple[str, float]] = {}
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

    async def _hardware_fields(self) -> dict:
        """Camera and slider state; the slider decides automated or manual scans."""

        camera_status = await self._capture.get_status()
        slider_status = await self._stage.get_status(refresh=True)
        control_available = bool(slider_status.control_available)
        return {
            "camera_connected": bool(camera_status.connected),
            "slider_connected": bool(slider_status.connected),
            "slider_control_available": control_available,
            "stage_mode": (
                StageMode.AUTOMATED
                if slider_status.connected and control_available
                else StageMode.MANUAL
            ),
        }

    async def create_session(self) -> AcquisitionSession:
        session = AcquisitionSession(
            session_id=f"session_{uuid.uuid4().hex[:12]}",
            **await self._hardware_fields(),
        )
        return self._store_session(session)

    async def resume_or_create_session(self) -> AcquisitionSession:
        """The latest session with fresh hardware state, or a new one.

        A page reload keeps the session (and its dark); a session older than
        SESSION_RESUME_MAX_AGE_S is not resumed.
        """

        latest = self.latest_session()
        if latest is None or _age_s(latest.updated_at) > SESSION_RESUME_MAX_AGE_S:
            return await self.create_session()
        return self._update_session(latest.session_id, **await self._hardware_fields())

    def get_session(self, session_id: str) -> AcquisitionSession:
        session = self._sessions.get(session_id)
        if session is None:
            # Saved by an earlier server run: its scans and dark stay usable.
            session = self._session_store.load(session_id)
            if session is None:
                raise KeyError("Acquisition session not found")
            self._sessions[session_id] = session
        return session

    def latest_session(self) -> AcquisitionSession | None:
        """Most recently changed session, in memory or on disk (to resume after a reload)."""

        newest = max(self._sessions.values(), key=lambda item: item.updated_at, default=None)
        saved = self._session_store.latest()
        if saved is not None and (newest is None or saved.updated_at > newest.updated_at):
            self._sessions.setdefault(saved.session_id, saved)
            newest = self._sessions[saved.session_id]
        return newest

    def _store_session(self, session: AcquisitionSession) -> AcquisitionSession:
        session = session.model_copy(update={"updated_at": utc_now_iso()})
        self._sessions[session.session_id] = session
        self._session_store.save(session)
        self._publish("session", session.session_id, session.model_dump(mode="json"))
        return session

    def _update_session(self, session_id: str, **updates) -> AcquisitionSession:
        return self._store_session(self.get_session(session_id).model_copy(update=updates))

    def _publish(self, event_type: str, event_id: str, data: dict) -> None:
        if self._events is not None:
            self._events.publish(event_type, event_id, data)

    def _camera_lease(self, owner: str):
        """Hold the camera for a whole job (services/capture/lease.py).

        Test doubles of the capture service have no lease; they need none.
        """

        lease = getattr(self._capture, "camera_lease", None)
        return lease.hold(owner) if lease is not None else nullcontext()

    async def _require_camera_idle(self) -> None:
        """Refuse to start a job while another camera job runs, with a clear reason."""

        status = await self._capture.get_status()
        if not status.connected:
            raise RuntimeError("Камера не подключена")
        busy = getattr(status, "busy_with", None)
        if busy:
            raise RuntimeError(f"Камера занята: {busy}")
        if getattr(status, "recording_active", False):
            raise RuntimeError("Камера занята: идёт запись. Остановите её и повторите.")
        if getattr(status, "dark_current_active", False):
            raise RuntimeError("Камера занята: идёт измерение профиля темновых токов.")
        if getattr(status, "exposure_scan_active", False):
            raise RuntimeError("Камера занята: идёт экспозиционное сканирование.")

    def _has_active_dark(self) -> bool:
        return any(not task.done() for task in self._dark_tasks.values())

    def _busy_reason(self) -> str | None:
        if self._has_active_scan():
            return "Идёт скан"
        if self._has_active_setup():
            return "Идёт автонастройка"
        if self._has_active_dark():
            return "Идёт запись тёмного кадра"
        return None

    # ------------------------------------------------------------ session dark

    async def start_session_dark(self, session_id: str, request: SessionDarkRequest) -> AcquisitionSession:
        """Record the session dark (lens cap on) with the scan's camera settings.

        Settings come from the request or, by default, from the last
        auto-setup plan, so the dark matches the scan that follows.
        """

        session = self.get_session(session_id)
        busy = self._busy_reason()
        if busy:
            raise RuntimeError(f"{busy}; тёмный кадр — после завершения")
        settings = request.camera_settings
        if settings is None:
            if session.plan is None:
                raise ValueError("Сначала выполните автонастройку или передайте настройки камеры")
            settings = session.plan.scan_request.camera_settings
        await self._require_camera_idle()
        config = dark_recording_config(settings, request.frames)
        # A retake keeps the last good dark until the new one is complete:
        # a failed or cancelled retake leaves the session (and its scans) as they were.
        kept = usable_dark(session)
        self._update_session(
            session_id,
            dark=SessionDark(
                state="recording",
                settings=CaptureFingerprint.from_config(config),
                previous=kept.model_copy(update={"previous": None}) if kept else None,
            ),
        )
        self._dark_tasks[session_id] = asyncio.create_task(self._execute_dark(session_id, config))
        return self.get_session(session_id)

    async def _execute_dark(self, session_id: str, config) -> None:
        def update_dark(**updates) -> None:
            dark = self.get_session(session_id).dark
            if dark is not None:
                self._update_session(session_id, dark=dark.model_copy(update=updates))

        try:
            with self._camera_lease(f"тёмный кадр ({session_id})"):
                status = await self._capture.start_recording(config)
                update_dark(recording_id=status.recording_id)
                while status.status not in {"completed", "failed", "stopped"}:
                    await asyncio.sleep(self.dark_poll_interval_s)
                    status = await self._capture.get_recording_status(status.recording_id)
                    update_dark(frame_count=status.frame_count)
            if status.status == "failed":
                raise RuntimeError(status.error or "Запись тёмного кадра не удалась")
            if status.status == "stopped" or not status.file_path:
                raise RuntimeError("Запись тёмного кадра остановлена")
            update_dark(state="completed", file_path=status.file_path, frame_count=status.frame_count,
                        error=None, previous=None)
            self._refresh_dark_matches(session_id)
        except asyncio.CancelledError:
            update_dark(state="failed", error="Отменено")
            raise
        except Exception as exc:
            update_dark(state="failed", error=str(exc))

    # ------------------------------------------------------- two-stage build

    def start_quicklook(self, session_id: str, scan_id: str) -> AcquisitionSession:
        """Stage 1: raw minus the session dark, as an image and a PTFE suggestion."""

        session, scan = self._finished_scan(session_id, scan_id)
        params = self._build_params(session, scan, output_name=f"{Path(scan.file_path).stem}_quicklook")
        job_id = self._require_builds().start_quicklook(params)
        return self._set_scan_job(session_id, scan_id, quicklook_job_id=job_id)

    def start_session_build(
        self, session_id: str, scan_id: str, request: SessionBuildRequest
    ) -> AcquisitionSession:
        """Stage 2: the saved cube, optionally calibrated with a white reference."""

        session, scan = self._finished_scan(session_id, scan_id)
        if request.reflectance and not self._scan_dark_path(session, scan):
            raise ValueError(
                "Для расчёта КСЯ нужен тёмный кадр этой сессии с теми же настройками камеры"
            )
        params = self._build_params(
            session,
            scan,
            output_name=request.output_name or Path(scan.file_path).stem,
            output_format=request.output_format,
            white_lines=request.white_lines if request.reflectance else None,
            white_roi=request.white_roi,
            white_reflectance=request.white_reflectance,
            white_from_scene=request.reflectance and request.white_lines is None and request.white_roi is None,
            illumination_field=request.reflectance and request.white_roi is None,
            stray_light_correction=scan.dark_matches,
        )
        job_id = self._require_builds().start_build(params)
        return self._set_scan_job(session_id, scan_id, build_job_id=job_id)

    def _require_builds(self):
        if self._builds is None:
            raise RuntimeError("Сборка HSI недоступна")
        return self._builds

    def _finished_scan(self, session_id: str, scan_id: str) -> tuple[AcquisitionSession, SessionScan]:
        session = self.get_session(session_id)
        scan = next((item for item in session.scans if item.scan_id == scan_id), None)
        if scan is None:
            raise KeyError("Scan not found in this session")
        if scan.state != ScanState.COMPLETED or not scan.file_path:
            raise ValueError("Скан ещё не завершён или не сохранён")
        return session, scan

    @staticmethod
    def _build_params(session: AcquisitionSession, scan: SessionScan, **overrides):
        """Build settings for a slider scan of this session.

        'recorded' takes the spectral grid saved with the recording (the laser
        calibration of this rig); the motion trim keeps only the lines taken
        while the slider moved; the session dark is used when it matches.
        """

        from shared.schemas.hsi import BuildParams

        values = {
            "source_path": scan.file_path,
            "calibration_profile": "recorded",
            "output_format": "envi",
            "trim_to_motion": True,
            "stray_light_correction": False,
            "white_from_scene": False,
            "illumination_field": False,
            "dark_current_path": AcquisitionService._scan_dark_path(session, scan),
        }
        values.update(overrides)
        return BuildParams(**values)

    @staticmethod
    def _scan_dark_path(session: AcquisitionSession, scan: SessionScan) -> str | None:
        """The dark subtracted from this scan: the one pinned when it matched,
        else (records saved before pinning) the session's valid dark."""

        if not scan.dark_matches:
            return None
        if scan.dark_path:
            return scan.dark_path
        return matched_dark_path(session, scan.settings)

    def _set_scan_job(self, session_id: str, scan_id: str, **job_ids) -> AcquisitionSession:
        session = self.get_session(session_id)
        scans = [
            item.model_copy(update=job_ids) if item.scan_id == scan_id else item
            for item in session.scans
        ]
        return self._update_session(session_id, scans=scans)

    def _refresh_dark_matches(self, session_id: str) -> None:
        """After a new dark: scans with its settings get it; a scan already
        matched to an earlier dark keeps that one (the files stay on disk)."""

        session = self.get_session(session_id)
        scans = []
        for scan in session.scans:
            if scan.dark_matches and scan.dark_path:
                scans.append(scan)
                continue
            path = matched_dark_path(session, scan.settings)
            scans.append(scan.model_copy(update={"dark_matches": path is not None, "dark_path": path}))
        if scans != session.scans:
            self._update_session(session_id, scans=scans)

    async def start_scan(
        self,
        session_id: str,
        request: ScanPlanRequest,
    ) -> ScanStatus:
        self.get_session(session_id)
        busy = self._busy_reason()
        if busy:
            raise RuntimeError(f"{busy}; новый скан — после завершения")
        await self._require_camera_idle()
        # A taken name would only be refused by the recorder after the slider
        # has moved to A: check it first.
        check_name = getattr(self._capture, "check_output_name", None)
        if check_name is not None:
            await check_name(request.camera_settings.output_name)

        slider_status = await self._stage.get_status(refresh=True)
        # Re-check after yielding to BLE: a second client may have started a job.
        if self._busy_reason():
            raise RuntimeError("Камера уже занята другой операцией")
        session = self.get_session(session_id)
        plan = build_scan_plan(request, session, slider_status, self._profiles.load(slider_status.device_id))
        scan = ScanStatus(
            scan_id=f"scan_{uuid.uuid4().hex[:12]}",
            session_id=session_id,
            plan=plan,
            scene_preview_id=matching_preview(plan, session.plan, slider_status.device_id),
        )
        self._scans[scan.scan_id] = scan
        settings = CaptureFingerprint.from_config(plan.camera_settings)
        self._update_session(
            session_id,
            slider_connected=slider_status.connected,
            slider_control_available=slider_status.control_available,
            stage_mode=plan.stage_mode,
            scans=[
                *session.scans,
                SessionScan(
                    scan_id=scan.scan_id,
                    state=scan.state,
                    settings=settings,
                    dark_matches=dark_matches(session, settings),
                    dark_path=matched_dark_path(session, settings),
                ),
            ],
        )
        self._publish_scan(scan, force=True)

        if plan.stage_mode == StageMode.AUTOMATED and not slider_status.control_available:
            self._replace_scan(
                scan.scan_id,
                state=ScanState.STAGE_UNAVAILABLE,
                recovery_actions=["retry", "manual", "cancel"],
                error="Связь со слайдером недоступна до начала скана",
            )
            return self.get_scan(scan.scan_id)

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
                scene_preview_id=None,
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
            # The operator may have cancelled while the BLE status was in flight.
            current = self.get_scan(scan_id)
            if current.state != ScanState.STAGE_UNAVAILABLE:
                return current
            if not status.control_available:
                self._replace_scan(
                    scan_id,
                    error="Повторное подключение не восстановило управление слайдером",
                )
                return self.get_scan(scan_id)
            check_range(status, scan.plan.stage_start, scan.plan.stage_end)
            setup = self.get_session(scan.session_id).plan
            if setup and setup.stage_device_id and setup.stage_device_id != (status.device_id or "unknown"):
                raise ValueError("Для повтора нужен тот же слайдер. Отмените скан и повторите автонастройку.")
            self._replace_scan(
                scan_id,
                state=ScanState.PENDING,
                scene_preview_id=matching_preview(scan.plan, self.get_session(scan.session_id).plan, status.device_id),
                recovery_actions=[],
                error=None,
            )
            self._launch(scan_id)
            return self.get_scan(scan_id)
        raise ValueError("action must be retry, manual, or cancel")

    def motion_job_active(self) -> bool:
        return self._has_active_setup() or self._has_active_scan()

    def cancel_motion_jobs(self) -> None:
        """Latch a slider stop even between sweeps, while arming or in pre-roll."""
        for setup_id, task in self._setup_tasks.items():
            if not task.done():
                task.cancel()
                if self.get_auto_setup(setup_id).state == AutoSetupState.PENDING:
                    self._replace_setup(setup_id, state=AutoSetupState.CANCELLED, message="Автонастройка отменена")
        for scan_id, task in self._tasks.items():
            scan = self.get_scan(scan_id)
            if not task.done() and scan.plan.stage_mode == StageMode.AUTOMATED:
                task.cancel()
                if scan.state == ScanState.PENDING:
                    self._replace_scan(scan_id, state=ScanState.CANCELLED)

    async def stop_scan(self, scan_id: str) -> ScanStatus:
        scan = self.get_scan(scan_id)
        if scan.state == ScanState.STAGE_UNAVAILABLE:
            return await self.decide_stage_unavailable(scan_id, "cancel")
        task = self._tasks.get(scan_id)
        if task is None or task.done():
            return scan
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            self._replace_scan(scan_id, state=ScanState.CANCELLED)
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
        busy = self._busy_reason()
        if busy:
            raise RuntimeError(f"{busy}; автонастройка — после завершения")
        await self._require_camera_idle()
        if self._busy_reason():
            raise RuntimeError("Камера уже занята другой операцией")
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

    def scene_preview(self, session_id: str, preview_id: str) -> bytes | None:
        plan = self.get_session(session_id).plan
        if plan and plan.scene_preview_id == preview_id:
            return self._session_store.scene_preview(session_id, preview_id)
        return None

    async def select_preset(self, setup_id: str, preset: str) -> AutoSetupStatus:
        """Reuse a successful sweep. This never issues a movement command."""
        setup = self.get_auto_setup(setup_id)
        plan = setup.alternatives.get(preset)
        if setup.state != AutoSetupState.COMPLETED or not plan:
            raise ValueError("Для этого режима нужен новый замер")
        slider = await self._stage.get_status(refresh=False)
        check_range(slider, plan.scan_request.stage_start, plan.scan_request.stage_end)
        if not slider.control_available or (plan.stage_device_id and (slider.device_id or "unknown") != plan.stage_device_id):
            raise ValueError("Подключите тот же слайдер и повторите замер")
        if self._busy_reason() or self.get_session(setup.session_id).plan != setup.plan:
            raise ValueError("Замер устарел или идёт съёмка. Обновите параметры.")
        self._update_session(setup.session_id, plan=plan)
        self._replace_setup(setup_id, plan=plan)
        return self.get_auto_setup(setup_id)

    async def cancel_auto_setup(self, setup_id: str) -> AutoSetupStatus:
        setup = self.get_auto_setup(setup_id)
        task = self._setup_tasks.get(setup_id)
        if task is None or task.done():
            return setup
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            self._replace_setup(setup_id, state=AutoSetupState.CANCELLED, message="Автонастройка отменена")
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
            automated = slider.connected and request.probe_mode != "static"
            if automated:
                if not slider.control_available:
                    raise ValueError("Нет управления слайдером. Проверьте соединение.")
                check_range(slider, slider.point_a, slider.point_b)
            profile = self._profiles.load(slider.device_id)
            # The probe passes move the slider between camera calls: hold the
            # camera so no other client starts a preview or recording in a gap.
            with self._camera_lease(f"автонастройка {setup_id}"):
                outcome = await self._auto_setup_runner.run(
                    request,
                    automated=automated,
                    stage_start=float(slider.point_a) if automated and slider.point_a is not None else None,
                    stage_end=float(slider.point_b) if automated and slider.point_b is not None else None,
                    profile=profile,
                    on_progress=on_progress,
                )
            for motion in outcome.motions:
                profile = self._profiles.learn_from_motion(slider.device_id, motion)
            if outcome.scene_jpeg:
                outcome.plan.scene_preview_id = self._session_store.save_scene_preview(
                    setup.session_id, outcome.scene_jpeg,
                )
            for alternative in [outcome.plan, *outcome.alternatives.values()]:
                alternative.setup_id = setup_id
                alternative.scene_preview_id = outcome.plan.scene_preview_id
            self._replace_setup(
                setup_id,
                alternatives=outcome.alternatives,
                state=AutoSetupState.COMPLETED,
                message="Параметры рассчитаны",
                measurements=outcome.measurements,
                plan=outcome.plan,
                error=None,
            )
            # The session keeps the plan: the dark and the scan reuse its settings.
            self._update_session(setup.session_id, plan=outcome.plan)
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
        setup = self.get_auto_setup(setup_id).model_copy(update=updates)
        self._setups[setup_id] = setup
        self._publish("auto_setup", setup_id, setup.model_dump(mode="json"))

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
        for task in [*self._setup_tasks.values(), *self._dark_tasks.values()]:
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
                position = None
                if state == ScanState.ACQUIRING and scan.plan.stage_mode == StageMode.AUTOMATED:
                    # Read the supervisor's cached position without adding BLE traffic.
                    try:
                        slider = await self._stage.get_status(refresh=False)
                        if slider.control_available and slider.motion_active and slider.motion_target == scan.plan.stage_end:
                            position = slider.coordinate
                    except Exception:
                        pass  # The motion supervisor handles lost control.
                updates["progress"] = scan_progress(scan.plan, recording, state=state, stage_position=position)
            self._replace_scan(scan_id, **updates)

        try:
            # Held from the move to A until the recording is closed: slider
            # moves happen between camera calls (see services/capture/lease.py).
            with self._camera_lease(f"скан {scan_id}"):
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
        scan = self.get_scan(scan_id).model_copy(update=updates)
        self._scans[scan_id] = scan
        self._publish_scan(scan)
        self._sync_session_scan(scan)

    def _publish_scan(self, scan: ScanStatus, *, force: bool = False) -> None:
        """Push the scan to the UI: at once on a state change, else at most once a second."""

        now = time.monotonic()
        last_state, last_time = self._scan_published.get(scan.scan_id, ("", 0.0))
        if force or scan.state.value != last_state or now - last_time >= _PROGRESS_EVENT_INTERVAL_S:
            self._scan_published[scan.scan_id] = (scan.state.value, now)
            self._publish("scan", scan.scan_id, scan.model_dump(mode="json"))

    def _sync_session_scan(self, scan: ScanStatus) -> None:
        """Mirror the scan's state and output file into its session record."""

        session = self._sessions.get(scan.session_id)
        if session is None:
            return
        file_path = scan.recording.file_path if scan.recording is not None else None
        scans = []
        changed = False
        for item in session.scans:
            if item.scan_id == scan.scan_id and (item.state != scan.state or item.file_path != file_path):
                item = item.model_copy(update={"state": scan.state, "file_path": file_path})
                changed = True
            scans.append(item)
        if changed:
            self._update_session(session.session_id, scans=scans)

    def _has_active_scan(self, *, exclude_scan_id: str | None = None) -> bool:
        terminal = {ScanState.COMPLETED, ScanState.FAILED, ScanState.CANCELLED}
        return any(
            scan_id != exclude_scan_id and scan.state not in terminal
            for scan_id, scan in self._scans.items()
        )


def _age_s(timestamp: str) -> float:
    from datetime import datetime, timezone

    try:
        then = datetime.fromisoformat(timestamp)
    except ValueError:
        return float("inf")
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds()
