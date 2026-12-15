from __future__ import annotations

import asyncio

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()


@router.websocket("/stream")
async def stream_preview(websocket: WebSocket):
    await websocket.accept()
    service = websocket.app.state.capture_service
    last_frame_number = -1

    acknowledged = websocket.query_params.get("flow") == "ack"
    include_statistics = websocket.query_params.get("stats") == "1"
    ack = asyncio.Event()

    async def receive_messages():
        while True:
            if await websocket.receive_text() == "ack":
                ack.set()

    receiver = asyncio.create_task(receive_messages())
    try:
        while not receiver.done():
            statistics = None
            if include_statistics:
                frame, frame_number, statistics = service.get_preview_sample()
            else:
                frame, frame_number = service.get_preview_frame()
            if frame and frame_number != last_frame_number:
                ack.clear()
                if include_statistics and statistics is not None:
                    await websocket.send_json({"type": "frame_stats", "frame_number": frame_number, **statistics})
                await websocket.send_bytes(frame)
                last_frame_number = frame_number
                if acknowledged:
                    # One frame in flight: slow clients receive the latest frame
                    # after decoding, rather than a growing backlog of JPEGs.
                    await asyncio.wait_for(ack.wait(), timeout=10)
            await asyncio.sleep(1 / 30)
    except (WebSocketDisconnect, asyncio.TimeoutError):
        return
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        if websocket.client_state.name == "CONNECTED":
            await websocket.close()


@router.websocket("/events")
async def stream_events(websocket: WebSocket):
    """Push scan, auto-setup, session and build events (see shared/events.py).

    Server -> client only. Events are notifications; after a reconnect the
    client re-reads the state it shows over REST.
    """

    await websocket.accept()
    bus = websocket.app.state.event_bus

    async def drain_client():
        # Detects the close; anything the client sends is ignored.
        while True:
            await websocket.receive_text()

    receiver = asyncio.create_task(drain_client())
    try:
        async with bus.subscribe() as queue:
            while not receiver.done():
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({getter, receiver}, return_when=asyncio.FIRST_COMPLETED)
                if getter not in done:
                    getter.cancel()
                    break
                await websocket.send_json(getter.result())
    except WebSocketDisconnect:
        return
    finally:
        receiver.cancel()
        await asyncio.gather(receiver, return_exceptions=True)
        if websocket.client_state.name == "CONNECTED":
            await websocket.close()
