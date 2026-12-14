from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException, Request, Response

from shared.schemas.dark_current import DarkCurrentRenameRequest, DarkCurrentRequest


router = APIRouter()


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, (KeyError, FileNotFoundError)):
        return HTTPException(status_code=404, detail="Профиль или задача темновых токов не найдены")
    if isinstance(exc, ValueError):
        return HTTPException(status_code=422, detail=str(exc))
    if isinstance(exc, RuntimeError):
        return HTTPException(status_code=409, detail=str(exc))
    return HTTPException(status_code=500, detail="Не удалось прочитать или сохранить профиль темновых токов")


@router.post("/plan")
async def plan(request: Request, body: DarkCurrentRequest):
    try:
        return await request.app.state.capture_service.plan_dark_current(body.model_dump())
    except (ValueError, RuntimeError, OSError) as exc:
        raise _error(exc) from exc


@router.post("/jobs", status_code=202)
async def start(request: Request, body: DarkCurrentRequest):
    try:
        return await request.app.state.capture_service.start_dark_current(body.model_dump())
    except (ValueError, RuntimeError, OSError) as exc:
        raise _error(exc) from exc


@router.get("/jobs/active")
def active(request: Request):
    return {"job": request.app.state.capture_service.active_dark_current()}


@router.get("/jobs/{job_id}")
async def status(request: Request, job_id: str):
    try:
        return await request.app.state.capture_service.get_dark_current_status(job_id)
    except KeyError as exc:
        raise _error(exc) from exc


@router.post("/jobs/{job_id}/cancel")
async def cancel(request: Request, job_id: str):
    try:
        return await request.app.state.capture_service.cancel_dark_current(job_id)
    except (KeyError, RuntimeError) as exc:
        raise _error(exc) from exc


@router.get("/profiles")
async def profiles(request: Request):
    try:
        store = request.app.state.capture_service.dark_current_store
        return {"profiles": await asyncio.to_thread(store.list_profiles)}
    except (ValueError, OSError) as exc:
        raise _error(exc) from exc


@router.patch("/profiles/{profile_id}")
async def rename(request: Request, profile_id: str, body: DarkCurrentRenameRequest):
    try:
        store = request.app.state.capture_service.dark_current_store
        return await asyncio.to_thread(store.rename, profile_id, body.name)
    except (KeyError, ValueError, RuntimeError, OSError) as exc:
        raise _error(exc) from exc


@router.delete("/profiles/{profile_id}", status_code=204)
async def delete(request: Request, profile_id: str):
    try:
        store = request.app.state.capture_service.dark_current_store
        await asyncio.to_thread(store.delete, profile_id)
    except (KeyError, ValueError, RuntimeError, OSError) as exc:
        raise _error(exc) from exc
    return Response(status_code=204)
