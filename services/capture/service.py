from __future__ import annotations

import asyncio
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, nullcontext
from pathlib import Path
from typing import Any

from shared.contracts.capture import ICaptureService
from shared.hardware_memory import HardwareMemory
from shared.schemas.camera import CameraProperty, CameraStatus, CaptureModeInfo
from shared.schemas.hsi import Binning, Roi
from shared.schemas.recording import RecordingConfig, RecordingStatus
from tis_camera.light_probe import LightProbeSettings, LightStats

from .lease import CameraLease
from .manager import CameraManager
from .preview import PreviewController
from .recording import RecordingController

log = logging.getLogger(__name__)

EXPOSURE_SCAN_START_WAIT_S = 5.0


class CaptureService:
    # Class defaults keep partially constructed services (tests) consistent.
    _memory: HardwareMemory | None = None
    _probe_active = False
    _lease: CameraLease | None = None

    def __init__(
        self,
        recordings_dir: Path,
        calibration_dir: Path,
        memory: HardwareMemory | None = None,
        dark_current_dir: Path | None = None,
        zifon=None,
    ) -> None:
        self._memory = memory
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="capture")
        self._manager = CameraManager()
        self._preview = PreviewController(self._manager)
        self._recording = RecordingController(
            manager=self._manager,
            recordings_dir=recordings_dir,
            calibration_dir=calibration_dir,
            zifon=zifon,
        )
        self._probe_lock = asyncio.Lock()
        self._probe_active = False
        from services.dark_current.acquisition import DarkCurrentController
        from services.dark_current.store import DarkCurrentStore

        self._dark_current = DarkCurrentController(
            self._manager, self._preview, self._recording,
            DarkCurrentStore(dark_current_dir or calibration_dir.parent / "dark_current"),
        )
        from .exposure_scan import ExposureScanController
        self._exposure_scan = ExposureScanController(
            self._manager, self._preview, self._recording, self._dark_current, zifon,
            calibration_dir.parent / "exposure_scans",
        )

    @property
    def camera_lease(self) -> CameraLease:
        """Held by acquisition jobs for their whole run (see lease.py)."""

        if self._lease is None:
            self._lease = CameraLease()
        return self._lease

    @contextmanager
    def _camera_operation(self):
        controller = getattr(self, "_dark_current", None)
        metering = getattr(self, "_exposure_scan", None)
        with ExitStack() as stack:
            stack.enter_context(metering.camera_operation() if metering is not None else nullcontext())
            stack.enter_context(controller.camera_operation() if controller is not None else nullcontext())
            yield

    async def start_exposure_scan(self, request):
        from .exposure_scan import CameraOperationPendingError

        self.camera_lease.check("Экспозиционное сканирование")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + EXPOSURE_SCAN_START_WAIT_S
        while True:
            try:
                return await self._run(self._exposure_scan.start, request)
            except CameraOperationPendingError:
                if loop.time() >= deadline:
                    raise RuntimeError("Камера занята другой операцией. Дождитесь её завершения и повторите сканирование.") from None
                # Preview cleanup can retain its guard until the event loop
                # resumes, even after the SDK worker has finished. Wait here,
                # leaving that worker free to drain queued camera operations.
                await asyncio.sleep(.02)

    def exposure_scan_status(self):
        return self._exposure_scan.status()

    def cancel_exposure_scan(self):
        return self._exposure_scan.cancel()

    async def restore_exposure_scan(self, job_id):
        return await self._run(self._exposure_scan.restore_original, job_id)

    def finish_exposure_scan(self):
        self._exposure_scan.finish()

    @property
    def dark_current_store(self):
        return self._dark_current.store

    async def plan_dark_current(self, request: dict) -> dict:
        return await self._run(self._dark_current.plan, request)

    async def start_dark_current(self, request: dict) -> dict:
        self.camera_lease.check("Профиль темновых токов")
        return await self._run(self._dark_current.start, request)

    def get_dark_current_job(self, job_id: str) -> dict:
        return self._dark_current.status(job_id)

    async def get_dark_current_status(self, job_id: str) -> dict:
        return self.get_dark_current_job(job_id)

    def active_dark_current(self) -> dict | None:
        controller = getattr(self, "_dark_current", None)
        return controller.active() if controller is not None else None

    async def cancel_dark_current(self, job_id: str) -> dict:
        return self._dark_current.cancel(job_id)

    def finish_dark_current(self) -> None:
        controller = getattr(self, "_dark_current", None)
        if controller is not None:
            controller.finish()

    async def _run(self, func, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: func(*args, **kwargs))

    async def connect(self, serial: str | None = None) -> CameraStatus:
        self.camera_lease.check("Подключение камеры")
        with self._camera_operation():
            if self._recording.is_recording():
                raise RuntimeError("Cannot connect while recording is in progress")
            if self._preview.is_active:
                await self._run(self._preview.stop)
            remembered = self._memory.camera_serial() if self._memory else None
            if serial is None and remembered:
                # Prefer the camera used last time; fall back to any camera found.
                try:
                    status = await self._run(self._manager.connect, remembered)
                except Exception:
                    status = await self._run(self._manager.connect, None)
            else:
                status = await self._run(self._manager.connect, serial)
            if self._memory is not None and status.connected and status.serial:
                self._memory.remember_camera(status.serial, status.model)
            return status.model_copy(update={"remembered_serial": status.serial})

    async def disconnect(self) -> None:
        self.camera_lease.check("Отключение камеры")
        with self._camera_operation():
            await self._run(self._preview.stop)
            if self._recording.is_recording():
                active = self._recording.get_active_status()
                if active:
                    await self._run(self._recording.stop, active.recording_id)
            await self._run(self._manager.disconnect)

    def has_active_recording(self) -> bool:
        return self._recording.is_recording()

    def finish_recording(self) -> None:
        self._recording.finish()

    async def get_status(self) -> CameraStatus:
        status = await self._run(self._manager.get_status)
        active = self._recording.get_active_status()
        dark = self.active_dark_current()
        memory = self._memory
        return status.model_copy(
            update={
                "remembered_serial": memory.camera_serial() if memory else None,
                "preview_active": self._preview.is_active and dark is None and not (getattr(self, "_exposure_scan", None) and self._exposure_scan.active()),
                "dark_current_active": dark is not None,
                "exposure_scan_active": getattr(self, "_exposure_scan", None) is not None and self._exposure_scan.active() is not None,
                "recording_active": active is not None and active.status in {"recording", "processing"},
                "busy_with": self.camera_lease.owner,
            }
        )

    async def list_modes(self) -> list[CaptureModeInfo]:
        return await self._run(self._manager.list_modes)

    async def get_properties(self) -> list[CameraProperty]:
        return await self._run(self._manager.get_properties)

    async def set_properties(self, values: dict[str, float | int | str]) -> list[CameraProperty]:
        self.camera_lease.check("Изменение свойств камеры")
        with self._camera_operation():
            self._preview.camera_properties_changed(values)
            return await self._run(self._manager.set_properties, values)

    async def start_preview(
        self,
        mode: str | None = None,
        pixel_format: str = "mono8",
        max_fps: int | None = None,
        roi: Roi | None = None,
        binning: Binning | None = None,
        exposure_us: float | None = None,
        gain_db: float | None = None,
        statistics_y_start: int | None = None,
        statistics_y_end: int | None = None,
        dark_current_profile: str | None = None,
    ) -> None:
        self.camera_lease.check("Превью")
        with self._camera_operation():
            if self._recording.is_recording():
                raise RuntimeError("Cannot start preview during recording")
            if self._probe_active:
                raise RuntimeError("Cannot start preview during light measurement")
            from tis_camera.binning import SensorBinning
            from tis_camera.roi import SensorRoi

            sensor_roi = None
            if roi is not None:
                sensor_roi = SensorRoi.from_xywh(roi.x, roi.y, roi.width, roi.height)
            active_binning = binning or Binning()
            sensor_binning = SensorBinning.from_factors(
                active_binning.horizontal,
                active_binning.vertical,
            )
            self._preview.set_dark_profile(dark_current_profile, self.dark_current_store)
            started = time.monotonic()
            log.info("Camera preview configuration requested: mode=%s pixel_format=%s exposure_us=%s gain_db=%s",
                     mode, pixel_format, exposure_us, gain_db)
            await self._run(
                lambda: self._preview.start(
                    mode,
                    pixel_format,
                    max_fps,
                    jpeg_quality=80,
                    roi=sensor_roi,
                    binning=sensor_binning,
                    exposure_us=exposure_us,
                    gain_db=gain_db,
                    statistics_rows=(statistics_y_start, statistics_y_end)
                    if statistics_y_start is not None and statistics_y_end is not None else None,
                )
            )
            log.info("Camera preview configuration returned in %.1f ms", (time.monotonic()-started)*1000)

    async def stop_preview(self) -> None:
        with self._camera_operation():
            await self._run(self._preview.stop)

    def get_preview_frame(self) -> tuple[bytes | None, int]:
        return self._preview.get_latest_frame()

    def get_preview_sample(self) -> tuple[bytes | None, int, dict | None]:
        return self._preview.get_latest_sample()

    async def sample_calibration(self, rect: dict, frame_count: int = 8, expected_settings: dict | None = None) -> dict:
        self.camera_lease.check("Замер калибровки")
        with self._camera_operation():
            if self._recording.is_recording():
                raise RuntimeError("Cannot sample calibration during recording or processing")
            # Sampling waits for camera frames; keep the serial camera/status executor available.
            result = await asyncio.to_thread(self._preview.sample_calibration, rect, frame_count, expected_settings=expected_settings)
            if self._recording.is_recording():
                raise RuntimeError("Recording or processing started during calibration")
            return result

    async def start_recording(self, config: RecordingConfig) -> RecordingStatus:
        self.camera_lease.check("Запись")
        with self._camera_operation():
            if not self._manager.is_connected:
                raise RuntimeError("Camera is not connected")
            if self._probe_active:
                raise RuntimeError("Cannot start recording during light measurement")
            # Reject name collisions before interrupting Preview; the controller
            # checks again immediately before starting the recording thread.
            await asyncio.to_thread(self._recording.ensure_output_name_available, config.output_name)
            if self._preview.is_active:
                await self._run(self._preview.stop)
            return await self._run(self._recording.start, config)

    async def check_output_name(self, name: str | None) -> None:
        """Raise ValueError if a recording with this name exists (before anything moves)."""

        await asyncio.to_thread(self._recording.ensure_output_name_available, name)

    async def suggest_recording_name(self) -> str:
        return await asyncio.to_thread(self._recording.suggest_output_name)

    async def measure_light(
        self,
        settings: LightProbeSettings,
        *,
        mode: str | None = None,
        stop_event: threading.Event | None = None,
        ready_event: threading.Event | None = None,
    ) -> LightStats:
        """Stream frames with fixed exposure/gain and return light statistics.

        Runs on its own thread (not the single capture executor) so status
        queries stay responsive; the camera lock is taken per camera call.
        """

        self.camera_lease.check("Замер освещённости")
        if not self._manager.is_connected:
            raise RuntimeError("Camera is not connected")
        if self._recording.is_recording():
            raise RuntimeError("Cannot measure light while recording")
        if self._probe_lock.locked():
            raise RuntimeError("Light measurement is already running")
        # Also reserves the camera against main's dark-current and exposure-scan
        # jobs, which share this guard.
        with self._camera_operation():
            async with self._probe_lock:
                if self._preview.is_active:
                    await self._run(self._preview.stop)
                self._probe_active = True
                try:
                    session = self._manager.session
                    capture_mode = self._manager.resolve_mode(mode)
                    return await asyncio.to_thread(
                        session.measure_light,
                        settings,
                        capture_mode,
                        stop_event,
                        ready_event,
                        self._manager._lock,
                    )
                finally:
                    self._probe_active = False
                    if stop_event is not None:
                        stop_event.set()
                    await self._run(self._recover_after_probe)

    def _recover_after_probe(self) -> None:
        with self._manager._lock:
            self._manager._recover_session_unlocked()

    async def stop_recording(self, recording_id: str) -> RecordingStatus:
        with self._camera_operation():
            return await self._run(self._recording.stop, recording_id)

    async def get_recording_status(self, recording_id: str) -> RecordingStatus:
        return self._recording.get_status(recording_id)

    async def get_frame_times(self, recording_id: str) -> list[float]:
        return self._recording.get_frame_times(recording_id)

    async def attach_recording_metadata(
        self,
        recording_id: str,
        metadata: dict[str, Any],
    ) -> None:
        await self._run(self._recording.attach_metadata, recording_id, metadata)

    async def list_recordings(self) -> list[dict]:
        return await self._run(self._list_recordings)

    def _list_recordings(self) -> list[dict]:
        items = []
        recordings_dir = self._recording._recordings_dir
        if recordings_dir.is_dir():
            frame_dirs = {
                path.name.removesuffix("_frames")
                for path in recordings_dir.glob("*_frames")
                if path.is_dir() and any(path.glob("*.png"))
            }
            from tis_camera.raw_stream import read_raw_metadata
            for path in sorted(recordings_dir.glob("*.raw")):
                try:
                    read_raw_metadata(path)
                except (ValueError, OSError):
                    # Active/failed captures are explicitly incomplete.
                    continue
                meta = path.with_name(f"{path.stem}_build_params.json")
                if meta.is_file():
                    items.append({"name": path.stem, "file_path": str(path),
                                  "metadata_path": str(meta), "source_data_type": "raw"})
            for path in sorted(recordings_dir.glob("*.avi")):
                if path.stem in frame_dirs:
                    continue
                meta = path.with_name(f"{path.stem}_build_params.json")
                items.append(
                    {
                        "name": path.stem,
                        "file_path": str(path),
                        "metadata_path": str(meta) if meta.is_file() else None,
                        "source_data_type": "video",
                    }
                )
            for path in sorted(recordings_dir.iterdir()):
                if path.suffix.lower() == ".mkv" and path.is_file() and path.stat().st_size:
                    meta = path.with_name(f"{path.stem}_build_params.json")
                    if meta.is_file():
                        items.append({"name": path.stem, "file_path": str(path),
                                      "metadata_path": str(meta), "source_data_type": "video"})
            for path in sorted(recordings_dir.glob("*_frames")):
                if path.is_dir():
                    stem = path.name.removesuffix("_frames")
                    meta = path.with_name(f"{stem}_build_params.json")
                    items.append(
                        {
                            "name": stem,
                            "file_path": str(path),
                            "metadata_path": str(meta) if meta.is_file() else None,
                            "source_data_type": "images",
                        }
                    )
        return items


# Satisfy Protocol for type checkers
def _assert_protocol(service: CaptureService) -> ICaptureService:
    return service
