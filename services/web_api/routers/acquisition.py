from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status

from shared.schemas.acquisition import (
    AcquisitionSession,
    AutoSetupRequest,
    AutoSetupStatus,
    PixelAspectRequest,
    StageProfile,
    ScanPlanRequest,
    ScanStatus,
    StageDecisionRequest,
)


router = APIRouter()


@router.post("/sessions", response_model=AcquisitionSession)
async def create_session(request: Request) -> AcquisitionSession:
    try:
        return await request.app.state.acquisition_service.create_session()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.get("/sessions/{session_id}", response_model=AcquisitionSession)
async def get_session(request: Request, session_id: str) -> AcquisitionSession:
    try:
        return request.app.state.acquisition_service.get_session(session_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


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
