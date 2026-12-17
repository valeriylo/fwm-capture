from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from tis_camera.backend import get_camera_backend
from tis_camera.gentl_env import ensure_gentl_path

from services.capture.service import CaptureService
from services.acquisition.service import AcquisitionService
from services.acquisition.stage_profile import StageProfileStore
from services.calibration.service import CalibrationService
from services.hsi.service import HsiBuildService
from services.output_settings import OutputSettings
from services.slider.service import YcOnionSliderService
from services.web_api.routers import (
    acquisition,
    calibration,
    camera,
    dark_current,
    exposure_scan,
    files,
    hsi,
    network,
    recording,
    settings,
    slider,
    ws,
    zifon,
)
from services.zifon.service import ZifonService
from shared.version import APP_VERSION
from shared.events import EventBus
from shared.hardware_memory import HardwareMemory
from shared.paths import (
    CALIBRATION_DIR,
    DATA_DIR,
    DARK_CURRENT_DIR,
    DEFAULT_CALIBRATION_PROFILE,
    HSI_DIR,
    JOBS_DIR,
    PROJECT_ROOT,
    RECORDINGS_DIR,
)

FRONTEND_DIST = PROJECT_ROOT / "frontend" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    ensure_gentl_path()
    RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    HSI_DIR.mkdir(parents=True, exist_ok=True)
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    from services.calibration.defaults import ensure_default_profiles

    ensure_default_profiles(CALIBRATION_DIR, PROJECT_ROOT)

    app.state.output_settings = OutputSettings(DATA_DIR)
    app.state.event_bus = EventBus()
    app.state.event_bus.bind(asyncio.get_running_loop())
    hardware_memory = HardwareMemory(DATA_DIR / "settings" / "hardware.json")
    app.state.capture_service = CaptureService(
        recordings_dir=app.state.output_settings.recordings_dir,
        calibration_dir=CALIBRATION_DIR,
        memory=hardware_memory,
        dark_current_dir=DARK_CURRENT_DIR,
        zifon=app.state.zifon_service,
    )
    app.state.slider_service = YcOnionSliderService(memory=hardware_memory)
    hsi_backend = os.environ.get("HSI_BACKEND", "native")
    if hsi_backend in {"fw-monitor", "fw_monitor_hs"}:
        hsi_backend = "native"
    app.state.hsi_service = HsiBuildService(
        hsi_dir=app.state.output_settings.hsi_dir,
        jobs_dir=JOBS_DIR,
        backend=hsi_backend,
        calibration_dir=CALIBRATION_DIR,
        dark_current_dir=DARK_CURRENT_DIR,
        events=app.state.event_bus,
    )
    app.state.acquisition_service = AcquisitionService(
        capture=app.state.capture_service,
        stage=app.state.slider_service,
        profile_store=StageProfileStore(CALIBRATION_DIR / "stage"),
        calibration_dir=CALIBRATION_DIR,
        memory=hardware_memory,
        events=app.state.event_bus,
        sessions_dir=DATA_DIR / "sessions",
        builds=app.state.hsi_service,
    )
    app.state.calibration_service = CalibrationService(PROJECT_ROOT / "calib.json", CALIBRATION_DIR)
    app.state.calibration_dir = CALIBRATION_DIR
    app.state.default_calibration_profile = DEFAULT_CALIBRATION_PROFILE
    try:
        yield
    finally:
        # Stop the slider-driven scan first: it owns both camera and stage.
        await app.state.acquisition_service.shutdown()
        await app.state.slider_service.disconnect()
        await asyncio.to_thread(app.state.capture_service.finish_exposure_scan)
        await asyncio.to_thread(app.state.zifon_service.shutdown)
        await asyncio.to_thread(app.state.capture_service.finish_dark_current)
        await app.state.capture_service.disconnect()
        get_camera_backend().shutdown_library()


def create_app() -> FastAPI:
    app = FastAPI(
        title="HSI Web API",
        version=APP_VERSION,
        description="API управления гиперспектральной системой съёмки",
        lifespan=lifespan,
    )

    app.state.zifon_service = ZifonService()
    network.install_guard(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(zifon.router, prefix="/api/v1/zifon", tags=["zifon"])
    app.include_router(settings.router, prefix="/api/v1/settings", tags=["settings"])
    app.include_router(network.router, prefix="/api/v1/settings/network", tags=["settings"])
    app.include_router(calibration.router, prefix="/api/v1/calibration", tags=["calibration"])
    app.include_router(dark_current.router, prefix="/api/v1/dark-current", tags=["dark-current"])
    app.include_router(camera.router, prefix="/api/v1/camera", tags=["camera"])
    app.include_router(slider.router, prefix="/api/v1/slider", tags=["slider"])
    app.include_router(
        acquisition.router,
        prefix="/api/v1/acquisition",
        tags=["acquisition"],
    )
    app.include_router(recording.router, prefix="/api/v1/recording", tags=["recording"])
    app.include_router(exposure_scan.router, prefix="/api/v1/exposure-scan", tags=["exposure-scan"])
    app.include_router(hsi.router, prefix="/api/v1/hsi", tags=["hsi"])
    app.include_router(files.router, prefix="/api/v1/files", tags=["files"])
    app.include_router(ws.router, prefix="/ws", tags=["websocket"])

    @app.get("/health")
    def health():
        return {"status": "ok"}

    if FRONTEND_DIST.is_dir():
        index_html = FRONTEND_DIST / "index.html"
        assets_dir = FRONTEND_DIST / "assets"

        @app.get("/")
        def spa_index():
            if index_html.is_file():
                return FileResponse(index_html, media_type="text/html", headers={"Cache-Control": "no-store"})
            return {"detail": "Frontend not built"}

        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")

        @app.get("/{full_path:path}")
        def spa_fallback(full_path: str):
            if full_path.startswith("api/") or full_path.startswith("ws/"):
                return {"detail": "Not Found"}
            if index_html.is_file():
                return FileResponse(index_html, media_type="text/html", headers={"Cache-Control": "no-store"})
            return {"detail": "Frontend not built"}

    return app
