"""Camera lease: one long-running job owns the camera from start to finish.

Short camera calls (start preview, start recording, light probe, dark-current
job, exposure scan) already exclude each other one call at a time through
``CaptureService._camera_operation``. A slider scan or an auto-setup is a
*sequence* of such calls with slider moves in between. Without a lease another
client can take the camera in one of those gaps: the preview of a second
browser tab, a manual recording, a dark-current job. The scan then fails half
way, or worse, records with someone else's settings.

The holder is identified by a ContextVar. The acquisition task enters
``lease.hold("скан scan_x")``; every camera call made from that task passes,
including calls from threads started with ``asyncio.to_thread`` (which copy
the context). Calls from any other request are refused with
:class:`CameraBusyError`, which names the holder.

Stopping is never refused: ``stop_recording``, ``stop_preview`` and job
cancellation do not check the lease, so STOP always works.
"""

from __future__ import annotations

import contextvars
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_holder: contextvars.ContextVar[str | None] = contextvars.ContextVar("camera_lease_holder", default=None)


class CameraBusyError(RuntimeError):
    """The camera is leased by another job (routers map RuntimeError to 409)."""


class CameraLease:
    def __init__(self) -> None:
        self._owner: str | None = None
        self._lock = threading.Lock()

    @property
    def owner(self) -> str | None:
        """Human-readable holder, e.g. ``"скан scan_ab12"``; None when free."""

        return self._owner

    @contextmanager
    def hold(self, owner: str) -> Iterator[None]:
        """Own the camera for the duration of the block (not re-entrant across owners)."""

        with self._lock:
            if self._owner is not None and self._owner != owner:
                raise CameraBusyError(f"Камера занята: {self._owner}")
            nested = self._owner == owner
            self._owner = owner
        token = _holder.set(owner)
        try:
            yield
        finally:
            _holder.reset(token)
            if not nested:
                with self._lock:
                    self._owner = None

    def check(self, action: str) -> None:
        """Raise CameraBusyError unless the camera is free or held by the caller."""

        owner = self._owner
        if owner is not None and _holder.get() != owner:
            raise CameraBusyError(f"Камера занята: {owner}. {action} — после завершения.")
