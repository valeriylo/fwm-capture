from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, Response, StreamingResponse

from services.hsi.export import EXPORT_PARTS, export_plan, export_sources, stream_zip
from services.hsi.quality import point_spectrum
from services.hsi.review import build_review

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
    CubeExportFormat,
    ExportPlan,
    HsiInfo,
    HsiReview,
    HsiSpectrum,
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


# --- review and export (milestone 5) ----------------------------------------


def _load_cube(hsi_id: str, request: Request):
    try:
        path = resolve_hsi_path(hsi_id, request.app.state.hsi_service.hsi_dir)
        return path, load_hsi_cube(path)
    except HsiNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _same_file(value, path: Path) -> bool:
    try:
        return bool(value) and Path(value).resolve() == path.resolve()
    except OSError:
        return False


def _cube_job(request: Request, path: Path) -> dict | None:
    """The newest completed build that wrote this cube file."""

    return request.app.state.hsi_service.latest_job_record(
        "cube", lambda record: _same_file((record.get("result") or {}).get("hsi_path"), path))


def _quicklook_job(request: Request, job: dict | None) -> dict | None:
    source = ((job or {}).get("params") or {}).get("source_path")
    if not source:
        return None
    return request.app.state.hsi_service.latest_job_record(
        "quicklook", lambda record: (record.get("params") or {}).get("source_path") == source)


def _session(request: Request, cube):
    session_id = ((cube.metadata or {}).get("acquisition") or {}).get("session_id")
    service = getattr(request.app.state, "acquisition_service", None)
    if not session_id or service is None:
        return None
    try:
        return service.get_session(session_id)
    except KeyError:
        return None


def _review(hsi_id: str, request: Request):
    path, cube = _load_cube(hsi_id, request)
    job = _cube_job(request, path)
    session = _session(request, cube)
    review = build_review(hsi_id, path, cube, hsi_to_info(hsi_id, path, cube), job=job, session=session)
    return path, cube, job, session, review


@router.get("/{hsi_id}/review", response_model=HsiReview)
def hsi_review(hsi_id: str, request: Request):
    """Where the cube came from, with a check per part (services/hsi/review.py)."""

    return _review(hsi_id, request)[4]


@router.get("/{hsi_id}/spectrum", response_model=HsiSpectrum)
def hsi_spectrum(
    hsi_id: str,
    request: Request,
    x: int = Query(..., description="Sample, across the slit"),
    y: int = Query(..., description="Line, along the pass"),
    radius: int = Query(1, ge=0, le=10),
):
    path, cube = _load_cube(hsi_id, request)
    info = hsi_to_info(hsi_id, path, cube)
    try:
        mean, std, pixels = point_spectrum(cube.data, x, y, radius, info.reflectance_scale_factor)
    except IndexError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return HsiSpectrum(
        x=x, y=y, radius=radius, pixels=pixels, wavelengths_nm=info.wavelengths_nm,
        mean=[float(value) for value in mean], std=[float(value) for value in std],
        unit="reflectance" if info.reflectance_scale_factor else "counts", revision=info.revision,
    )


@router.get("/{hsi_id}/export", response_model=ExportPlan)
def hsi_export_plan(hsi_id: str, request: Request):
    """Parts of the export archive and their sizes (services/hsi/export.py)."""

    path, cube = _load_cube(hsi_id, request)
    job = _cube_job(request, path)
    return export_plan(export_sources(hsi_id, path, cube, job=job, quicklook_job=_quicklook_job(request, job)))


@router.get("/{hsi_id}/export.zip")
def hsi_export_zip(
    hsi_id: str,
    request: Request,
    parts: list[str] = Query(default=list(EXPORT_PARTS)),
    cube_format: CubeExportFormat | None = Query(None, description="Default: the format the cube was built in"),
):
    unknown = sorted(set(parts) - set(EXPORT_PARTS))
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown export parts: {', '.join(unknown)}")
    path, cube, job, session, review = _review(hsi_id, request)
    sources = export_sources(hsi_id, path, cube, job=job, quicklook_job=_quicklook_job(request, job))
    chosen = set(parts)
    if "raw" in chosen and not sources.raw:
        raise HTTPException(status_code=409, detail="Запись скана для этого куба не найдена")
    if "dark" in chosen and not sources.dark:
        raise HTTPException(status_code=409, detail="Куб собран без тёмного кадра")

    def report() -> dict:
        return {
            "review": review.model_dump(mode="json"),
            "cube_metadata": cube.metadata,
            "build_job": job,
            "session": session.model_dump(mode="json") if session is not None else None,
        }

    def render_rgb() -> bytes:
        return synthesize_rgb_png(cube, RgbSynthesisRequest(mode="natural"))

    # A converted cube is written next to the data (same disk), then removed.
    temp_root = Path(request.app.state.hsi_service.hsi_dir).parent / "exports"
    body = stream_zip(
        sources, chosen, cube_format or sources.native_format,
        load_cube=lambda: cube, render_rgb=render_rgb, report=report, temp_root=temp_root,
    )
    return StreamingResponse(body, media_type="application/zip", headers={
        "Content-Disposition": attachment_disposition(f"{hsi_id}.zip"),
        "Cache-Control": "no-store",
    })


def attachment_disposition(filename: str) -> str:
    """Content-Disposition for any file name (RFC 6266).

    Headers are Latin-1: a Cyrillic cube name gets an ASCII fallback plus the
    UTF-8 ``filename*`` that browsers and WebView2/WKWebView use.
    """

    fallback = "".join(char if 32 <= ord(char) < 127 and char not in '"\\' else "_" for char in filename)
    if fallback == filename:
        return f'attachment; filename="{filename}"'
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"
