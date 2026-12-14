from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status

from shared.schemas.recording import RecordingConfig, RecordingStatus

router = APIRouter()


@router.get("/next-name")
async def next_recording_name(request: Request):
    try:
        name = await request.app.state.capture_service.suggest_recording_name()
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Не удалось подобрать свободное имя записи") from exc
    return {"output_name": name}


@router.post("/start", status_code=status.HTTP_202_ACCEPTED, response_model=RecordingStatus)
async def start_recording(request: Request, config: RecordingConfig) -> RecordingStatus:
    service = request.app.state.capture_service
    try:
        output = getattr(request.app.state, "output_settings", None)
        if output is not None:
            output.validate_current()
        return await service.start_recording(config)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/{recording_id}/stop", response_model=RecordingStatus)
async def stop_recording(request: Request, recording_id: str) -> RecordingStatus:
    service = request.app.state.capture_service
    try:
        return await service.stop_recording(recording_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Recording not found") from exc


@router.get("/{recording_id}", response_model=RecordingStatus)
async def recording_status(request: Request, recording_id: str) -> RecordingStatus:
    service = request.app.state.capture_service
    try:
        return await service.get_recording_status(recording_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Recording not found") from exc


@router.get("/")
async def list_recordings(request: Request):
    service = request.app.state.capture_service
    return {"recordings": await service.list_recordings()}
