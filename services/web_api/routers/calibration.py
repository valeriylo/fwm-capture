from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.calibration.catalog import MAX_REFERENCE_UPLOAD_BYTES
from services.calibration.profiles import delete_profile, rename_profile
from services.calibration.device_import import MAX_CALIBRATION_UPLOAD_BYTES, import_device_profile

router = APIRouter()


class ObjectRegion(BaseModel):
    x_start: int = Field(ge=0, strict=True)
    y_start: int = Field(ge=0, strict=True)
    x_end: int = Field(gt=0, strict=True)
    y_end: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def valid_region(self):
        if self.x_end <= self.x_start or self.y_end <= self.y_start:
            raise ValueError("Конец области должен быть больше начала по X и Y")
        return self


class ExpectedBinning(BaseModel):
    horizontal: int = Field(ge=1, le=2, strict=True)
    vertical: int = Field(ge=1, le=2, strict=True)


class ExpectedRoi(BaseModel):
    x: int = Field(ge=0, strict=True)
    y: int = Field(ge=0, strict=True)
    width: int = Field(gt=0, strict=True)
    height: int = Field(gt=0, strict=True)


class PreviewExpectation(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    mode: str = Field(min_length=1, max_length=64)
    pixel_format: Literal["mono8", "mono16"]
    exposure_us: float = Field(gt=0)
    gain_db: float | None = None
    binning: ExpectedBinning
    roi: ExpectedRoi | None = None
    frame_width: int = Field(gt=0, strict=True)
    frame_height: int = Field(gt=0, strict=True)


class MeasurementRequest(BaseModel):
    object_id: str = Field(min_length=1, max_length=128)
    region: ObjectRegion
    frame_count: int = Field(8, ge=1, le=32, strict=True)
    expected_settings: PreviewExpectation | None = None


class SearchRegion(BaseModel):
    y_start: int = Field(ge=0, strict=True)
    y_end: int = Field(gt=0, strict=True)

    @model_validator(mode="after")
    def valid_range(self):
        if self.y_end - self.y_start < 17:
            raise ValueError("Диапазон поиска по Y должен содержать не меньше 17 строк")
        return self


class SolveRequest(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    measurement_ids: list[str] = Field(min_length=1, max_length=32)
    minimum_nm: float = Field(gt=0, le=100000)
    maximum_nm: float = Field(gt=0, le=100000)
    channels: int = Field(ge=2, le=2048, strict=True)
    direction: Literal["auto", "increasing", "decreasing"] = "auto"
    model: Literal["auto", "linear"] = "auto"
    use_derivative: bool = Field(True, strict=True)
    use_peaks: bool = Field(True, strict=True)
    search_region: SearchRegion | None = None


class SaveRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    result_id: str = Field(min_length=1, max_length=64)


class ProfileNameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=120, strict=True)


class ReferenceNameRequest(BaseModel):
    name: str = Field(min_length=1, max_length=200, strict=True)


def _error(exc: Exception) -> HTTPException:
    code = 404 if isinstance(exc, KeyError) else 409 if isinstance(exc, (RuntimeError, TimeoutError)) else 422
    return HTTPException(status_code=code, detail=str(exc).strip("'"))


@router.get("/references")
def references(request: Request):
    try:
        return request.app.state.calibration_service.references()
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=f"Не удалось прочитать каталог эталонов: {exc}") from exc


@router.post("/references/import", status_code=201)
async def import_references(request: Request, filename: str = Query("references.json", max_length=255)):
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_REFERENCE_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="JSON-файл должен быть не больше 2 МБ.")
        content.extend(chunk)
    try:
        return await asyncio.to_thread(
            request.app.state.calibration_service.import_references, bytes(content), filename,
        )
    except (ValueError, OSError) as exc:
        raise _error(exc) from exc


@router.patch("/references/{object_id:path}")
def rename_reference(request: Request, object_id: str, body: ReferenceNameRequest):
    try:
        return request.app.state.calibration_service.rename_reference(object_id, body.name)
    except (KeyError, ValueError, OSError) as exc:
        raise _error(exc) from exc


@router.patch("/references")
def rename_reference_query(request: Request, body: ReferenceNameRequest,
                           object_id: str = Query(..., min_length=1, max_length=128)):
    # Query addressing preserves IDs such as '.' and '..' that browsers
    # normalize when they appear as URL path segments.
    return rename_reference(request, object_id, body)


@router.delete("/references/{object_id:path}")
def delete_reference(request: Request, object_id: str):
    try:
        return request.app.state.calibration_service.delete_reference(object_id)
    except (KeyError, ValueError, OSError) as exc:
        raise _error(exc) from exc


@router.delete("/references")
def delete_reference_query(request: Request,
                           object_id: str = Query(..., min_length=1, max_length=128)):
    return delete_reference(request, object_id)


@router.post("/measurements", status_code=201)
async def measure(request: Request, body: MeasurementRequest):
    service = request.app.state.calibration_service
    capture = request.app.state.capture_service
    try:
        reference, revision = service.reference(body.object_id)
        camera = await capture.get_status()
        raw = await capture.sample_calibration(
            body.region.model_dump(), body.frame_count,
            body.expected_settings.model_dump() if body.expected_settings else None,
        )
        after = await capture.get_status()
        if not after.connected or after.serial != camera.serial:
            raise RuntimeError("Камера изменилась во время измерения. Повторите измерение.")
        raw.update(camera_serial=camera.serial, camera_model=camera.model)
        return service.add_measurement(
            body.object_id, revision, raw, object_reference_revision=reference.get("revision"),
        )
    except (KeyError, ValueError, RuntimeError, TimeoutError) as exc:
        raise _error(exc) from exc


@router.delete("/measurements/{measurement_id}", status_code=204)
def remove_measurement(request: Request, measurement_id: str):
    try:
        request.app.state.calibration_service.remove_measurement(measurement_id)
    except KeyError as exc:
        raise _error(exc) from exc


@router.post("/solve")
async def solve(request: Request, body: SolveRequest):
    try:
        options = {}
        if body.search_region is not None:
            options["search_region"] = body.search_region.model_dump()
        if not body.use_peaks:
            options["use_peaks"] = False
        return await asyncio.to_thread(
            request.app.state.calibration_service.solve,
            body.measurement_ids, body.minimum_nm, body.maximum_nm, body.channels, body.direction,
            model=body.model, use_derivative=body.use_derivative, **options,
        )
    except (KeyError, ValueError, RuntimeError) as exc:
        raise _error(exc) from exc


@router.post("/profiles", status_code=201)
def save(request: Request, body: SaveRequest):
    try:
        return request.app.state.calibration_service.save(body.name, body.result_id)
    except (KeyError, ValueError, RuntimeError) as exc:
        raise _error(exc) from exc


@router.post("/profiles/{profile_id}/measurements", status_code=201)
def restore_measurements(request: Request, profile_id: str):
    try:
        return request.app.state.calibration_service.restore_profile_measurements(profile_id)
    except (KeyError, ValueError, OSError) as exc:
        raise _error(exc) from exc


@router.post("/profiles/import", status_code=201)
async def import_ready_profile(request: Request,
                               binning: int = Query(..., ge=1, le=2),
                               filename: str = Query("calibration.json", max_length=255)):
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > MAX_CALIBRATION_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="JSON-файл должен быть не больше 2 МБ.")
        content.extend(chunk)
    try:
        return await asyncio.to_thread(
            import_device_profile, request.app.state.calibration_service.calibration_dir,
            bytes(content), filename, binning,
        )
    except (ValueError, OSError) as exc:
        raise _error(exc) from exc


@router.patch("/profiles/{profile_id}")
def rename_saved_profile(request: Request, profile_id: str, body: ProfileNameRequest):
    try:
        return rename_profile(request.app.state.calibration_service.calibration_dir, profile_id, body.name)
    except (KeyError, ValueError, OSError) as exc:
        raise _error(exc) from exc


@router.delete("/profiles/{profile_id}", status_code=204)
def delete_saved_profile(request: Request, profile_id: str):
    try:
        capture = getattr(request.app.state, "capture_service", None)
        hsi = getattr(request.app.state, "hsi_service", None)
        if ((capture is not None and capture.has_active_recording())
                or (hsi is not None and hsi.has_active_jobs())):
            raise RuntimeError("Дождитесь завершения записи и сборки перед удалением калибровки")
        delete_profile(request.app.state.calibration_service.calibration_dir, profile_id)
    except (KeyError, ValueError, OSError, RuntimeError) as exc:
        raise _error(exc) from exc
