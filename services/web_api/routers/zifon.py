from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from services.zifon.service import ports

router = APIRouter()


class ConnectRequest(BaseModel):
    port: str = Field(min_length=1, max_length=255)


class MoveRequest(BaseModel):
    direction: Literal["left", "right", "up", "down"]
    seconds: int = Field(ge=1, le=5, strict=True)


class SpeedRequest(BaseModel):
    axis: Literal["H", "V"]
    value: int = Field(ge=1, le=8, strict=True)


class PositionRequest(BaseModel):
    side: Literal["left", "right", "center"]
    angle_deg: float = Field(ge=2, le=180, multiple_of=0.2, allow_inf_nan=False)
    speed: int = Field(6, ge=1, le=8, strict=True)


class PointRequest(BaseModel):
    action: Literal["set", "goto"]


def perform(action):
    try:
        return action()
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/ports")
def get_ports():
    return {"ports": ports()}


@router.get("/status")
def status(request: Request):
    return request.app.state.zifon_service.status()


@router.post("/connect", status_code=202)
def connect(request: Request, body: ConnectRequest):
    return perform(lambda: request.app.state.zifon_service.connect(body.port))


@router.post("/disconnect")
async def disconnect(request: Request):
    return await asyncio.to_thread(perform, request.app.state.zifon_service.disconnect)


@router.post("/move", status_code=202)
def move(request: Request, body: MoveRequest):
    return perform(lambda: request.app.state.zifon_service.submit(body.direction, body.seconds))


@router.post("/speed", status_code=202)
def speed(request: Request, body: SpeedRequest):
    return perform(lambda: request.app.state.zifon_service.submit("speed_"+body.axis.lower(), body.value))


@router.post("/points/{point}", status_code=202)
def point(request: Request, point: Literal["A", "B"], body: PointRequest):
    return perform(lambda: request.app.state.zifon_service.submit(body.action+"_"+point.lower(), 1))


@router.post("/stop")
def stop(request: Request):
    return request.app.state.zifon_service.stop()


@router.post("/head-off-confirmed")
def head_off_confirmed(request: Request):
    return perform(request.app.state.zifon_service.confirm_head_off)


@router.post("/center")
def center(request: Request):
    return perform(request.app.state.zifon_service.save_center)


@router.post("/position", status_code=202)
def position(request: Request, body: PositionRequest):
    return perform(lambda: request.app.state.zifon_service.check_position(body.side, body.angle_deg, body.speed))
