from __future__ import annotations

from typing import Protocol

from shared.schemas.acquisition import StageMotionTelemetry
from shared.schemas.slider import SliderStatus


class IStageController(Protocol):
    """Hardware-independent contract used by acquisition orchestration."""

    async def is_connected(self) -> bool: ...

    async def is_control_available(self) -> bool: ...

    async def get_position(self) -> float | None: ...

    async def move_to(self, position: float, speed: float) -> StageMotionTelemetry: ...

    async def run_between(
        self,
        start: float,
        end: float,
        speed: float,
    ) -> StageMotionTelemetry: ...

    async def stop(self) -> SliderStatus: ...

    async def get_status(self, refresh: bool = True) -> SliderStatus: ...
