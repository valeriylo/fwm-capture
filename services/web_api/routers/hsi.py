from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import FileResponse, Response

from services.hsi.viewer import (
    HsiNotFoundError,
    band_to_png,
    hsi_to_info,
    load_hsi_cube,
    resolve_hsi_path,
    synthesize_rgb_png,
)
from shared.schemas.hsi import (
    BuildJobStatus,
    BuildParams,
    HsiInfo,
    QuicklookInfo,
    RgbPresetInfo,
    RgbSynthesisRequest,
    SpectralLaserCalibrationRequest,
)
from tis_camera.build_metadata import build_metadata_path_for_source
from tis_camera.spectral_calibration import (
    SENSOR_HEIGHT,
    CaptureGeometry,
    SpectralCalibrationError,
    calibrate_from_laser,
    recording_frame_source,
)

router = APIRouter()


@router.get("/presets")
def list_presets():
    return {
        "presets": [
            {
                "id": "scan_video",
                "name": "Scanning capture (video)",
                "description": "Build HSI from a recording (RAW, MKV, or AVI) with build parameters",
            },
            {
                "id": "scan_video_envi",
                "name": "Scanning capture → ENVI",
                "description": "Build HSI cube and save as ENVI .dat + .hdr",
            },
        ]
    }


@router.get("/rgb-presets", response_model=list[RgbPresetInfo])
def list_rgb_presets() -> list[RgbPresetInfo]:
    """Colour presets for POST /{hsi_id}/rgb (services/hsi/rgb.py: PRESETS)."""

    from services.hsi.rgb import PRESETS

    return [
        RgbPresetInfo(
            id=preset.id,
            label=preset.label,
            mode=preset.mode,
            wavelengths_nm=list(preset.wavelengths_nm) if preset.wavelengths_nm else None,
            description=preset.description,
        )
        for preset in PRESETS
    ]


@router.get("/calibration")
def get_calibration(request: Request):
    service = request.app.state.hsi_service
    calibration_dir = request.app.state.calibration_dir
    profiles = service.list_calibration_profiles(calibration_dir)
    return {"profiles": profiles}


def _laser_capture_geometry(source: Path, body: SpectralLaserCalibrationRequest) -> CaptureGeometry:
    capture: dict = {}
    meta = build_metadata_path_for_source(source)
    if meta.is_file():
        try:
            capture = json.loads(meta.read_text(encoding="utf-8")).get("capture_settings") or {}
        except ValueError:
            capture = {}
    binning = body.binning_vertical or int((capture.get("binning") or {}).get("vertical", 1))
    height = int(capture.get("video_height") or 0) or None
    offset = body.sensor_offset_y
    if offset is None:
        offset = capture.get("sensor_offset_y")
    if offset is None:
        if height is not None and height * binning >= SENSOR_HEIGHT:
            offset = 0
        else:
            raise HTTPException(
                status_code=422,
                detail=(
                    "В метаданных записи нет положения ROI на сенсоре: "
                    "укажите sensor_offset_y (первая строка сенсора)"
                ),
            )
    return CaptureGeometry(
        offset_y=int(offset), binning_vertical=binning, height=height or SENSOR_HEIGHT // binning
    )


async def _recording_camera_serial(request: Request, source: Path) -> str | None:
    """Serial of the camera that made a recording: its sidecar, else the connected one."""
    from tis_camera.build_metadata import build_metadata_path_for_source

    metadata = build_metadata_path_for_source(source)
    try:
        serial = json.loads(metadata.read_text(encoding="utf-8")).get("capture_settings", {}).get("camera_serial")
    except (OSError, ValueError, AttributeError):
        serial = None
    if serial:
        return str(serial)
    try:
        status = await request.app.state.capture_service.get_status()
    except Exception:
        return None
    return status.serial if status.connected else None


@router.post("/calibration/{profile}/spectral/laser")
async def calibrate_spectral_laser(
    request: Request,
    profile: str,
    body: SpectralLaserCalibrationRequest,
):
    """Find the zero order and laser lines in a recording and fit the dispersion."""

    calibration_dir: Path = request.app.state.calibration_dir
    profile_dir = (calibration_dir / profile).resolve()
    if profile_dir.parent != calibration_dir.resolve() or not profile_dir.is_dir():
        raise HTTPException(status_code=404, detail="Calibration profile not found")
    source = Path(body.source_path)
    if not source.exists():
        raise HTTPException(status_code=404, detail="Recording not found")
    if source.suffix.lower() == ".avi" and source.with_name(f"{source.stem}_frames").is_dir():
        source = source.with_name(f"{source.stem}_frames")
    geometry = _laser_capture_geometry(source, body)
    try:
        fit = await asyncio.to_thread(
            calibrate_from_laser,
            recording_frame_source(source),
            geometry,
            laser_nm=body.laser_nm,
            range_nm=tuple(body.range_nm),
            source=str(body.source_path),
        )
    except SpectralCalibrationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    serial = await _recording_camera_serial(request, source)
    if serial:
        fit.calibration = dataclasses.replace(fit.calibration, camera_serial=serial)
    saved_path = fit.calibration.save(profile_dir) if body.save else None
    return {
        "calibration": fit.calibration.to_dict(),
        "laser_frames": fit.laser_frames,
        "frames_total": fit.frames_total,
        "lamp_zero_order_row": fit.lamp_zero_order_row,
        "symmetry_error_rows": fit.symmetry_error_rows,
        "warnings": fit.warnings,
        "saved_path": str(saved_path) if saved_path else None,
    }


@router.post("/build", status_code=status.HTTP_202_ACCEPTED)
def start_build(request: Request, params: BuildParams):
    service = request.app.state.hsi_service
    output = getattr(request.app.state, "output_settings", None)
    try:
        if output is not None:
            output.validate_current()
        job_id = service.start_build(params)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"job_id": job_id, "status": "queued"}


@router.get("/build/{job_id}", response_model=BuildJobStatus)
def build_status(request: Request, job_id: str) -> BuildJobStatus:
    service = request.app.state.hsi_service
    try:
        return service.get_job_status(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc


@router.get("/build/{job_id}/result", response_model=HsiInfo)
def build_result(request: Request, job_id: str) -> HsiInfo:
    service = request.app.state.hsi_service
    try:
        status_obj = service.get_job_status(job_id)
        if status_obj.status != "completed":
            raise HTTPException(status_code=409, detail=f"Job status: {status_obj.status}")
        return service.get_job_result(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Job not found") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/quicklook/{job_id}", response_model=QuicklookInfo)
def quicklook_result(request: Request, job_id: str) -> QuicklookInfo:
    """Stage 1 of the two-stage build (started by /acquisition/sessions/.../quicklook)."""

    try:
        return request.app.state.hsi_service.get_quicklook(job_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Quicklook not found") from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/quicklook/{job_id}/image")
def quicklook_image(request: Request, job_id: str) -> FileResponse:
    info = quicklook_result(request, job_id)
    path = Path(info.image_path)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Quicklook image is missing")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.get("/{hsi_id}/info", response_model=HsiInfo)
def hsi_info(hsi_id: str, request: Request):
    try:
        path = resolve_hsi_path(hsi_id, request.app.state.hsi_service.hsi_dir)
        hsi = load_hsi_cube(path)
        return hsi_to_info(hsi_id, path, hsi)
    except HsiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/{hsi_id}/band/{band_index}")
def hsi_band(hsi_id: str, band_index: int, request: Request):
    try:
        path = resolve_hsi_path(hsi_id, request.app.state.hsi_service.hsi_dir)
        hsi = load_hsi_cube(path)
        png = band_to_png(hsi, band_index)
        return Response(content=png, media_type="image/png")
    except HsiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except IndexError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/{hsi_id}/rgb")
def hsi_rgb(hsi_id: str, body: RgbSynthesisRequest, request: Request):
    try:
        path = resolve_hsi_path(hsi_id, request.app.state.hsi_service.hsi_dir)
        hsi = load_hsi_cube(path)
        png = synthesize_rgb_png(hsi, body)
        return Response(content=png, media_type="image/png")
    except HsiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, IndexError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
