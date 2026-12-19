from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from shared.schemas.slider import SliderDevice, SliderStatus


router = APIRouter()


def _check_idle(request: Request) -> None:
    acquisition = getattr(request.app.state, "acquisition_service", None)
    if acquisition and acquisition.motion_job_active():
        raise HTTPException(status_code=409, detail="Сначала остановите скан или замер")


def _cancel_motion(request: Request) -> None:
    acquisition = getattr(request.app.state, "acquisition_service", None)
    if acquisition:
        acquisition.cancel_motion_jobs()


class SliderConnectRequest(BaseModel):
    identifier: str


class SliderJogRequest(BaseModel):
    direction: Literal["left", "right"]
    speed: int = Field(default=964, ge=1, le=74800)


@router.get("/devices", response_model=list[SliderDevice])
async def slider_devices(
    request: Request,
    timeout_s: float = Query(default=6.0, ge=1.0, le=15.0),
) -> list[SliderDevice]:
    try:
        return await request.app.state.slider_service.scan(timeout_s)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/status", response_model=SliderStatus)
async def slider_status(request: Request) -> SliderStatus:
    return await request.app.state.slider_service.get_status()


@router.post("/connect", response_model=SliderStatus)
async def slider_connect(request: Request, body: SliderConnectRequest) -> SliderStatus:
    try:
        return await request.app.state.slider_service.connect(body.identifier)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/disconnect", response_model=SliderStatus)
async def slider_disconnect(request: Request) -> SliderStatus:
    await request.app.state.slider_service.disconnect()
    return await request.app.state.slider_service.get_status(refresh=False)


@router.post("/jog", response_model=SliderStatus)
async def slider_jog(request: Request, body: SliderJogRequest) -> SliderStatus:
    _check_idle(request)
    try:
        return await request.app.state.slider_service.jog(body.direction, body.speed)
    except (RuntimeError, ValueError, TimeoutError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/stop", response_model=SliderStatus)
async def slider_stop(request: Request) -> SliderStatus:
    _cancel_motion(request)
    try:
        return await request.app.state.slider_service.stop()
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/emergency-stop", response_model=SliderStatus)
async def slider_emergency_stop(request: Request) -> SliderStatus:
    _cancel_motion(request)
    try:
        return await request.app.state.slider_service.emergency_stop()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/confirm-points", response_model=SliderStatus)
async def confirm_points(request: Request) -> SliderStatus:
    # After a disconnect a pending scan may need this acknowledgement
    # before retry. It changes neither endpoint and cannot command motion.
    try:
        return await request.app.state.slider_service.confirm_points()
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class SliderPointRequest(BaseModel):
    coordinate: int | None = Field(
        default=None,
        description="Store this coordinate instead of the current position (e.g. to restore points after a restart)",
    )


@router.post("/points/{point}", response_model=SliderStatus)
async def slider_set_point(
    request: Request,
    point: Literal["a", "b"],
    body: SliderPointRequest | None = None,
) -> SliderStatus:
    _check_idle(request)
    coordinate = body.coordinate if body is not None else None
    try:
        return await request.app.state.slider_service.set_point(point, coordinate)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class SliderGotoRequest(BaseModel):
    speed: int = Field(default=20000, ge=1, le=74800)


class SliderMoveRequest(BaseModel):
    coordinate: int
    speed: int = Field(default=20000, ge=1, le=74800)


@router.post("/move", response_model=SliderStatus)
async def slider_move(request: Request, body: SliderMoveRequest) -> SliderStatus:
    """Drive to a coordinate inside the A–B stretch (e.g. park the slit over a target)."""

    _check_idle(request)
    service = request.app.state.slider_service
    status = await service.get_status(refresh=False)
    if status.point_a is None or status.point_b is None:
        raise HTTPException(status_code=409, detail="Сначала задайте начало и конец съёмки")
    low, high = sorted((status.point_a, status.point_b))
    if not low <= body.coordinate <= high:
        raise HTTPException(
            status_code=422,
            detail=f"Координата {body.coordinate} за пределами съёмки [{low}, {high}]",
        )
    try:
        await service.move_to(body.coordinate, body.speed)
    except (RuntimeError, ValueError, TimeoutError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await service.get_status(refresh=True)


@router.post("/goto/{point}", response_model=SliderStatus)
async def slider_goto_point(
    request: Request,
    point: Literal["a", "b"],
    body: SliderGotoRequest | None = None,
) -> SliderStatus:
    """Drive to a stored point with the firmware go-to command (exact stop)."""

    _check_idle(request)
    speed = body.speed if body is not None else 20000
    try:
        return await request.app.state.slider_service.goto_point(point, speed)
    except (RuntimeError, ValueError, TimeoutError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
