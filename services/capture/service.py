from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from shared.contracts.capture import ICaptureService
from shared.hardware_memory import HardwareMemory
from shared.schemas.camera import CameraProperty, CameraStatus, CaptureModeInfo
from shared.schemas.hsi import Binning, Roi
from shared.schemas.recording import RecordingConfig, RecordingStatus
from tis_camera.light_probe import LightProbeSettings, LightStats

from .manager import CameraManager
from .preview import PreviewController
from .recording import RecordingController


class CaptureService:
    def __init__(
        self,
        recordings_dir: Path,
        calibration_dir: Path,
        memory: HardwareMemory | None = None,
    ) -> None:
        self._memory = memory
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="capture")
        self._manager = CameraManager()
        self._preview = PreviewController(self._manager)
        self._recording = RecordingController(
            manager=self._manager,
            recordings_dir=recordings_dir,
            calibration_dir=calibration_dir,
        )
        self._probe_lock = asyncio.Lock()
        self._probe_active = False

    async def _run(self, func, *args, **kwargs):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: func(*args, **kwargs))

    async def connect(self, serial: str | None = None) -> CameraStatus:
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
        await self._run(self._preview.stop)
        if self._recording.is_recording():
            active = self._recording.get_active_status()
            if active:
                await self._run(self._recording.stop, active.recording_id)
        await self._run(self._manager.disconnect)

    async def get_status(self) -> CameraStatus:
        status = await self._run(self._manager.get_status)
        active = self._recording.get_active_status()
        return status.model_copy(
            update={
                "remembered_serial": self._memory.camera_serial() if self._memory else None,
                "preview_active": self._preview.is_active,
                "recording_active": active is not None and active.status == "recording",
            }
        )

    async def list_modes(self) -> list[CaptureModeInfo]:
        return await self._run(self._manager.list_modes)

    async def get_properties(self) -> list[CameraProperty]:
        return await self._run(self._manager.get_properties)

    async def set_properties(self, values: dict[str, float | int | str]) -> list[CameraProperty]:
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
    ) -> None:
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
            )
        )

    async def stop_preview(self) -> None:
        await self._run(self._preview.stop)

    def get_preview_frame(self) -> tuple[bytes | None, int]:
        return self._preview.get_latest_frame()

    async def start_recording(self, config: RecordingConfig) -> RecordingStatus:
        if not self._manager.is_connected:
            raise RuntimeError("Camera is not connected")
        if self._probe_active:
            raise RuntimeError("Cannot start recording during light measurement")
        if self._preview.is_active:
            await self._run(self._preview.stop)
        return await self._run(self._recording.start, config)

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

        if not self._manager.is_connected:
            raise RuntimeError("Camera is not connected")
        if self._recording.is_recording():
            raise RuntimeError("Cannot measure light while recording")
        if self._probe_lock.locked():
            raise RuntimeError("Light measurement is already running")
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
