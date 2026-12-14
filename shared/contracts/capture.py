from __future__ import annotations

from typing import Any, Protocol

from shared.schemas.camera import CameraProperty, CameraStatus, CaptureModeInfo
from shared.schemas.recording import RecordingConfig, RecordingStatus


class ICaptureService(Protocol):
    async def connect(self, serial: str | None = None) -> CameraStatus: ...

    async def disconnect(self) -> None: ...

    async def get_status(self) -> CameraStatus: ...

    async def list_modes(self) -> list[CaptureModeInfo]: ...

    async def get_properties(self) -> list[CameraProperty]: ...

    async def set_properties(
        self,
        values: dict[str, float | int | str],
    ) -> list[CameraProperty]: ...

    async def start_preview(
        self,
        mode: str | None = None,
        pixel_format: str = "mono8",
    ) -> None: ...

    async def stop_preview(self) -> None: ...

    async def suggest_recording_name(self) -> str: ...

    async def start_recording(self, config: RecordingConfig) -> RecordingStatus: ...

    async def stop_recording(self, recording_id: str) -> RecordingStatus: ...

    async def get_recording_status(self, recording_id: str) -> RecordingStatus: ...

    async def measure_light(
        self,
        settings: Any,
        *,
        mode: str | None = None,
        stop_event: Any = None,
        ready_event: Any = None,
    ) -> Any: ...

    async def get_frame_times(self, recording_id: str) -> list[float]: ...

    async def attach_recording_metadata(
        self,
        recording_id: str,
        metadata: dict[str, Any],
    ) -> None: ...
