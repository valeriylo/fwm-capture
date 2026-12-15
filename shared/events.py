"""In-process event bus for live UI updates (``/ws/events``).

Services publish small JSON-able events; every connected WebSocket client gets
its own bounded queue. Events are *notifications*: the REST endpoints stay the
source of truth, so a client that misses events (slow, reconnecting) re-reads
state over REST and loses nothing.

Event shape::

    {"type": "scan" | "auto_setup" | "session" | "build", "id": str,
     "data": {...}, "ts": ISO-8601 UTC}

``publish`` may be called from the event loop or from worker threads (the HSI
build runs in a thread); thread calls are handed to the loop with
``call_soon_threadsafe``. Before ``bind`` (tests, no running app) events are
dropped.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any

# Per client. A client that falls this far behind loses its oldest events.
QUEUE_SIZE = 256


class EventBus:
    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: int | None = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Attach to the app's loop (call once at startup, from that loop)."""

        self._loop = loop
        self._loop_thread = threading.get_ident()

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)

    def publish(self, event_type: str, event_id: str, data: dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        event = {
            "type": event_type,
            "id": event_id,
            "data": data,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        if threading.get_ident() == self._loop_thread:
            self._deliver(event)
        else:
            loop.call_soon_threadsafe(self._deliver, event)

    def _deliver(self, event: dict[str, Any]) -> None:
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()  # drop the oldest; REST has the full state
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait(event)

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[asyncio.Queue[dict[str, Any]]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=QUEUE_SIZE)
        self._subscribers.add(queue)
        try:
            yield queue
        finally:
            self._subscribers.discard(queue)
