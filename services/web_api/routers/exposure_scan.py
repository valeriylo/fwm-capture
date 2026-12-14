from fastapi import APIRouter, HTTPException, Request

from shared.schemas.exposure_scan import ExposureScanRequest

router = APIRouter()


@router.get("/status")
async def exposure_status(request: Request):
    return request.app.state.capture_service.exposure_scan_status()


@router.post("/start", status_code=202)
async def exposure_start(request: Request, body: ExposureScanRequest):
    try:
        return await request.app.state.capture_service.start_exposure_scan(body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/cancel")
async def exposure_cancel(request: Request):
    return request.app.state.capture_service.cancel_exposure_scan()


@router.post("/{job_id}/restore")
async def exposure_restore(request: Request, job_id: str):
    try:
        return await request.app.state.capture_service.restore_exposure_scan(job_id)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
