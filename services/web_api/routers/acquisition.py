from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, Response, status

from shared.schemas.acquisition import (
    AcquisitionSession,
    AutoSetupRequest,
    AutoSetupStatus,
    PixelAspectRequest,
    StageProfile,
    ScanPlanRequest,
    ScanPreset,
    ScanStatus,
    SessionBuildRequest,
    SessionDarkRequest,
    StageDecisionRequest,
)


router = APIRouter()


@router.get("/capabilities")
async def acquisition_capabilities(response: Response) -> dict[str, bool]:
    """Capabilities of the running process, independent of the UI build on disk."""
    response.headers["Cache-Control"] = "no-store"
    return {"synchronized_scan": True, "white_roi": True}


@router.post("/sessions", response_model=AcquisitionSession)
async def create_session(request: Request) -> AcquisitionSession:
    try:
        return await request.app.state.acquisition_service.create_session()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.post("/sessions/resume", response_model=AcquisitionSession)
async def resume_session(request: Request) -> AcquisitionSession:
    """The latest session (under 12 h old) with fresh camera/slider state, else a new one."""

    try:
        return await request.app.state.acquisition_service.resume_or_create_session()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# Declared before /sessions/{session_id} so "latest" is not taken for an id.
@router.get("/sessions/latest", response_model=AcquisitionSession | None)
async def latest_session(request: Request) -> AcquisitionSession | None:
    """The most recently changed session (memory or disk), to resume after a reload."""

    return request.app.state.acquisition_service.latest_session()


@router.get("/sessions/{session_id}", response_model=AcquisitionSession)
async def get_session(request: Request, session_id: str) -> AcquisitionSession:
    try:
        return request.app.state.acquisition_service.get_session(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/sessions/{session_id}/scene/{preview_id}", response_class=Response)
def get_scene_preview(request: Request, session_id: str, preview_id: str) -> Response:
    """RGB from the current auto-setup sweep, aligned with increasing stage position."""

    try:
        jpeg = request.app.state.acquisition_service.scene_preview(session_id, preview_id)
    except KeyError:
        jpeg = None
    if jpeg is None:
        raise HTTPException(status_code=404, detail="Предпросмотр сцены недоступен")
    return Response(content=jpeg, media_type="image/jpeg", headers={"Cache-Control": "private, no-store"})


@router.post(
    "/sessions/{session_id}/dark",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AcquisitionSession,
)
async def start_session_dark(
    request: Request,
    session_id: str,
    body: SessionDarkRequest,
) -> AcquisitionSession:
    """Record the session dark (lens cap on); progress arrives as session events."""

    try:
        return await request.app.state.acquisition_service.start_session_dark(session_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/scans/{scan_id}/quicklook",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AcquisitionSession,
)
def start_quicklook(request: Request, session_id: str, scan_id: str) -> AcquisitionSession:
    """Build stage 1: raw minus dark; the job id is in the session's scan record."""

    try:
        return request.app.state.acquisition_service.start_quicklook(session_id, scan_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/scans/{scan_id}/build",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AcquisitionSession,
)
def start_session_build(
    request: Request,
    session_id: str,
    scan_id: str,
    body: SessionBuildRequest,
) -> AcquisitionSession:
    """Build stage 2: save a cube using the selected white-reference rectangle or legacy lines."""

    try:
        output = getattr(request.app.state, "output_settings", None)
        if output is not None:
            output.validate_current()
        return request.app.state.acquisition_service.start_session_build(session_id, scan_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/scans",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=ScanStatus,
)
async def start_scan(
    request: Request,
    session_id: str,
    plan: ScanPlanRequest,
) -> ScanStatus:
    try:
        return await request.app.state.acquisition_service.start_scan(session_id, plan)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/scans/{scan_id}", response_model=ScanStatus)
async def get_scan(request: Request, scan_id: str) -> ScanStatus:
    try:
        return request.app.state.acquisition_service.get_scan(scan_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/scans/{scan_id}/stage-decision", response_model=ScanStatus)
async def decide_stage_unavailable(
    request: Request,
    scan_id: str,
    decision: StageDecisionRequest,
) -> ScanStatus:
    try:
        return await request.app.state.acquisition_service.decide_stage_unavailable(
            scan_id,
            decision.action,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/scans/{scan_id}/stop", response_model=ScanStatus)
async def stop_scan(request: Request, scan_id: str) -> ScanStatus:
    try:
        return await request.app.state.acquisition_service.stop_scan(scan_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/auto-setup",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=AutoSetupStatus,
)
async def start_auto_setup(
    request: Request,
    session_id: str,
    body: AutoSetupRequest,
) -> AutoSetupStatus:
    """Measure light over A..B and compute exposure, gain, fps and stage speed."""

    try:
        return await request.app.state.acquisition_service.start_auto_setup(session_id, body)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/auto-setups/{setup_id}/preset/{preset}", response_model=AutoSetupStatus)
async def select_preset(request: Request, setup_id: str, preset: ScanPreset) -> AutoSetupStatus:
    try:
        return await request.app.state.acquisition_service.select_preset(setup_id, preset)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/auto-setups/{setup_id}", response_model=AutoSetupStatus)
async def get_auto_setup(request: Request, setup_id: str) -> AutoSetupStatus:
    try:
        return request.app.state.acquisition_service.get_auto_setup(setup_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/auto-setups/{setup_id}/cancel", response_model=AutoSetupStatus)
async def cancel_auto_setup(request: Request, setup_id: str) -> AutoSetupStatus:
    try:
        return await request.app.state.acquisition_service.cancel_auto_setup(setup_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/stage-profile", response_model=StageProfile)
async def get_stage_profile(request: Request) -> StageProfile:
    return await request.app.state.acquisition_service.get_stage_profile()


@router.post("/stage-profile/pixel-aspect")
async def calibrate_pixel_aspect(request: Request, body: PixelAspectRequest) -> dict:
    """Square-pixel step from a scan of a flat object of known size (bank card by default)."""

    from services.acquisition.pixel_aspect import PixelAspectError

    try:
        return await request.app.state.acquisition_service.calibrate_pixel_aspect(body)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (PixelAspectError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
