from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr
from fastapi.responses import JSONResponse

from services.network_settings import SOCKET_PATH, network_request

router = APIRouter()
HELPER_UNIT = "/etc/systemd/system/csbs-network.service"


def install_guard(app):
    lock = asyncio.Lock()
    starts = {"/api/v1/recording/start", "/api/v1/dark-current/jobs", "/api/v1/exposure-scan/start",
              "/api/v1/zifon/connect", "/api/v1/zifon/move", "/api/v1/zifon/speed", "/api/v1/zifon/position"}
    changes = {"/api/v1/settings/network/hotspot", "/api/v1/settings/network/switch"}

    @app.middleware("http")
    async def protect_switch(request, call_next):
        path = request.url.path.rstrip("/")
        hardware_start = path in starts or path.startswith("/api/v1/zifon/points/")
        if request.method not in {"POST", "PUT"} or not (hardware_start or path in changes):
            return await call_next(request)
        # Serialize admissions: an operation cannot slip between the idle check and
        # arming a switch. STOP/cancel/telemetry remain reachable throughout.
        async with lock:
            if hardware_start and (Path(SOCKET_PATH).exists() or Path(HELPER_UNIT).exists()):
                try:
                    state = await asyncio.to_thread(network_request, "status")
                except RuntimeError:
                    state = {"available": False}
                if not state.get("available") or state.get("pending"):
                    return JSONResponse({"detail": "Завершите переключение Wi-Fi перед запуском записи или движения"}, status_code=409)
            return await call_next(request)


class HotspotRequest(BaseModel):
    ssid: str = Field(min_length=1, max_length=32)
    password: SecretStr


class SwitchRequest(BaseModel):
    mode: Literal["hotspot", "client"]
    profile_uuid: str | None = None


class TransactionRequest(BaseModel):
    transaction_id: str = Field(min_length=1, max_length=64)


def same_origin(request: Request):
    origin = request.headers.get("origin")
    if (request.headers.get("sec-fetch-site") == "cross-site"
            or origin and urlsplit(origin).netloc != request.headers.get("host")):
        raise HTTPException(403, "Настройка Wi-Fi доступна только со страницы этого CSBS")


async def idle(request: Request):
    same_origin(request)
    camera = await request.app.state.capture_service.get_status()
    head = request.app.state.zifon_service.status()
    if (camera.recording_active or camera.dark_current_active or camera.exposure_scan_active
            or head.get("operation") or head.get("may_be_moving") or head.get("reserved_by") or head.get("fault")):
        raise HTTPException(409, "Завершите запись и остановите головку перед настройкой Wi-Fi")


async def perform(action: str, **parameters):
    try:
        return await asyncio.to_thread(network_request, action, **parameters)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("")
async def status():
    return await perform("status")


@router.put("/hotspot")
async def configure(request: Request, body: HotspotRequest):
    await idle(request)
    return await perform("configure", ssid=body.ssid, password=body.password.get_secret_value())


@router.post("/switch", status_code=202)
async def switch(request: Request, body: SwitchRequest):
    await idle(request)
    return await perform("switch", mode=body.mode, profile_uuid=body.profile_uuid)


@router.post("/confirm")
async def confirm(request: Request, body: TransactionRequest):
    same_origin(request)
    return await perform("confirm", transaction_id=body.transaction_id)


@router.post("/cancel")
async def cancel(request: Request, body: TransactionRequest):
    await idle(request)
    return await perform("cancel", transaction_id=body.transaction_id)
