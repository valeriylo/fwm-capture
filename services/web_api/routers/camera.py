from __future__ import annotations



from fastapi import APIRouter, HTTPException, Request

from pydantic import BaseModel, Field, model_validator



from shared.schemas.hsi import Binning, Roi
from shared.schemas.camera import CameraStatus
from services.dark_current.acquisition import DarkCurrentBusyError
from services.capture.lease import CameraBusyError



router = APIRouter()





class ConnectRequest(BaseModel):

    serial: str | None = None





class PropertiesPatch(BaseModel):

    properties: dict[str, float | int | str]





class PreviewStartRequest(BaseModel):
    mode: str | None = None
    pixel_format: str = "mono8"
    max_fps: int | None = None
    exposure_us: float | None = None
    gain_db: float | None = None
    binning: Binning | None = None
    roi: Roi | None = None
    statistics_y_start: int | None = Field(None, ge=0)
    statistics_y_end: int | None = Field(None, ge=1)
    dark_current_profile: str | None = Field(None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def validate_statistics_rows(self):
        start, end = self.statistics_y_start, self.statistics_y_end
        if (start is None) != (end is None) or (start is not None and end <= start):
            raise ValueError("Statistics ROI requires 0 <= Y start < Y end")
        return self





@router.get("/status", response_model=CameraStatus)

async def camera_status(request: Request) -> CameraStatus:

    service = request.app.state.capture_service

    return await service.get_status()





@router.post("/connect", response_model=CameraStatus)

async def camera_connect(request: Request, body: ConnectRequest | None = None) -> CameraStatus:

    service = request.app.state.capture_service

    serial = body.serial if body else None

    try:

        return await service.connect(serial=serial)

    except (DarkCurrentBusyError, CameraBusyError) as exc:

        raise HTTPException(status_code=409, detail=str(exc)) from exc

    except Exception as exc:

        raise HTTPException(status_code=503, detail=str(exc)) from exc





@router.post("/disconnect")

async def camera_disconnect(request: Request) -> dict:

    service = request.app.state.capture_service

    try:
        await service.disconnect()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"connected": False}





@router.get("/modes")

async def camera_modes(request: Request):

    service = request.app.state.capture_service

    modes = await service.list_modes()

    return {"modes": [mode.model_dump() for mode in modes]}





@router.get("/properties")

async def camera_properties(request: Request):

    service = request.app.state.capture_service

    properties = await service.get_properties()

    return {"properties": [prop.model_dump() for prop in properties]}





@router.patch("/properties")

async def camera_patch_properties(request: Request, body: PropertiesPatch):

    service = request.app.state.capture_service

    try:

        properties = await service.set_properties(body.properties)

    except RuntimeError as exc:

        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"properties": [prop.model_dump() for prop in properties]}





@router.post("/preview/start")

async def preview_start(request: Request, body: PreviewStartRequest | None = None):

    service = request.app.state.capture_service

    body = body or PreviewStartRequest()

    try:

        await service.start_preview(
            body.mode,
            body.pixel_format,
            body.max_fps,
            body.roi,
            body.binning,
            body.exposure_us,
            body.gain_db,
            body.statistics_y_start,
            body.statistics_y_end,
            body.dark_current_profile,
        )

    except RuntimeError as exc:

        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"preview_active": True}





@router.post("/preview/stop")

async def preview_stop(request: Request):

    service = request.app.state.capture_service

    try:
        await service.stop_preview()
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    return {"preview_active": False}
