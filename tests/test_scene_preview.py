"""RGB sweep thumbnails, actual stage progress, and plan isolation."""

import asyncio
from io import BytesIO

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from services.acquisition.planning import build_scan_plan
from services.acquisition.scene_preview import MAX_LINES, MAX_SAMPLES, SweepPreview, matching_preview, rgb_rows
from services.acquisition.service import AcquisitionService
from services.acquisition.sessions import scan_progress
from services.web_api.routers.acquisition import router
from shared.schemas.acquisition import AutoSetupRequest, LightMeasurement, ScanState, StageMotionTelemetry
from shared.schemas.hsi import Roi
from shared.schemas.recording import RecordingConfig, RecordingStatus
from tests.test_scan_orchestrator import FakeCapture, FakeStage, _automated_plan
from tis_camera.light_probe import LightAccumulator, LightStats
from tis_camera.spectral_calibration import CaptureGeometry, SpectralCalibration


# Descending spectral axis, rows 4 / 22 / 40 on this ROI.
CALIBRATION = SpectralCalibration(zero_order_row=132, side=-1, coefficients=(5,), range_nm=(400, 650))


class ColourSweep(FakeCapture):
    async def measure_light(self, settings, *, mode=None, stop_event=None, ready_event=None):
        # A → B clips. The chosen B → A sweep starts on blue and ends on red.
        first = settings.exposure_us == 1000
        accumulator = LightAccumulator(settings.frame_orientation, settings.metering_rows, settings.on_sample)
        frame = np.empty((72, 64), dtype=np.uint16)
        for i in range(65):
            frame.fill(240 << 4)
            frame[40 if i < 32 else 4] = (4095 if first else 2800) << 4
            accumulator.add(frame, 100 + i / 64)
        ready_event.set()
        while not stop_event.is_set():
            await asyncio.sleep(0.001)
        return accumulator.fill(LightStats(settings.exposure_us, 0, settings.fps, black_level=240))


class TracedStage(FakeStage):
    async def get_status(self, refresh=True):
        return (await super().get_status(refresh)).model_copy(update={"device_id": "rig"})

    async def move_to(self, position, speed):
        start = self.position
        motion = await super().move_to(position, speed)
        return motion.model_copy(update={"trace": [[100, start, 0], [101, position, 0]]})


def test_reverse_probe_to_scan_and_resumed_image_api(tmp_path):
    CALIBRATION.save(tmp_path / "default")
    camera = RecordingConfig(exposure_us=1000, calibration_profile="default", roi=Roi(width=64, height=72))
    sessions = tmp_path / "sessions"

    async def run():
        stage = TracedStage()
        service = AcquisitionService(ColourSweep(), stage, calibration_dir=tmp_path, sessions_dir=sessions)
        sid = (await service.create_session()).session_id
        started = await service.start_auto_setup(sid, AutoSetupRequest(camera_settings=camera, preset="balanced"))
        await asyncio.wait_for(service._setup_tasks[started.setup_id], 5)
        setup = service.get_auto_setup(started.setup_id)
        assert setup.error is None
        assert [m.verdict for m in setup.measurements] == ["saturated", "ok"]
        preview_id = setup.plan.scene_preview_id
        assert preview_id and len(preview_id) == 16
        setup = await service.select_preset(started.setup_id, "fast")
        assert setup.plan.scene_preview_id == preview_id
        request = setup.plan.scan_request
        plan = build_scan_plan(request, service.get_session(sid), await stage.get_status())
        assert matching_preview(plan, setup.plan, "other") is None
        assert matching_preview(plan.model_copy(update={"stage_start": 9}), setup.plan, "rig") is None
        assert matching_preview(plan.model_copy(update={"stage_mode": "manual"}), setup.plan, "rig") is None
        changed = plan.camera_settings.model_copy(update={"roi": None})
        assert matching_preview(plan.model_copy(update={"camera_settings": changed}), setup.plan, "rig") is None
        request.camera_settings.output_name = "new_name"
        scan = await service.start_scan(sid, request)
        assert scan.scene_preview_id == preview_id
        await service.shutdown()
        return sid, preview_id

    sid, preview_id = asyncio.run(run())
    app = FastAPI()
    app.include_router(router)
    app.state.acquisition_service = AcquisitionService(ColourSweep(), TracedStage(), sessions_dir=sessions)
    with TestClient(app) as client:
        url = f"/sessions/{sid}/scene/{preview_id}"
        response = client.get(url)
        assert response.status_code == 200 and response.headers["content-type"] == "image/jpeg"
        image = np.asarray(Image.open(BytesIO(response.content)))
        assert image.shape == (64, 64, 3)
        assert image[32, 8, 0] > 240 and image[32, 8, 2] < 15
        assert image[32, 56, 2] > 240 and image[32, 56, 0] < 15
        assert client.get(url + "old").status_code == 404
        assert client.get(f"/sessions/other/scene/{preview_id}").status_code == 404
        (sessions / f"{sid}.jpg").write_bytes(b"stale")
        assert client.get(url).status_code == 404


def test_preview_bounds_and_incomplete_data():
    assert rgb_rows(CALIBRATION.band_layout(CaptureGeometry(height=72))) == (4, 22, 40)
    assert rgb_rows(CALIBRATION.band_layout(CaptureGeometry(height=25))) is None
    sweep = SweepPreview((4, 22, 40))
    frame = np.zeros((72, 2048), np.uint16)
    for i in range(MAX_LINES * 5):
        sweep.add(frame, 10 + i / 1000)
    assert len(sweep.lines) <= MAX_LINES
    assert sweep.lines[0][1].shape == (MAX_SAMPLES, 3)
    light = LightMeasurement(pass_index=0, probe="sweep", exposure_us=1000, gain_db=0,
                             requested_fps=200, stage_from=10, stage_to=100)
    incomplete = StageMotionTelemetry(motion_start_epoch_s=10, motion_end_epoch_s=30)
    assert sweep.jpeg(light, incomplete, aspect=1) is None
    assert sweep.jpeg(light, StageMotionTelemetry(), aspect=1) is None


@pytest.mark.parametrize("start, end, position", [(0, 100, 35), (100, 0, 65)])
def test_progress_uses_position_in_both_directions_and_excludes_pre_roll(start, end, position):
    plan = _automated_plan().model_copy(update={
        "stage_start": start, "stage_end": end, "expected_duration_s": 10, "pre_roll_s": 0.25,
    })
    rec = RecordingStatus(recording_id="r", status="recording", frame_count=120, capture_elapsed_s=5.25)
    moving = scan_progress(plan, rec, state=ScanState.ACQUIRING, stage_position=position)
    assert moving.from_position and moving.fraction == 0.35 and moving.remaining_s == 6.5
    estimate = scan_progress(plan, rec, state=ScanState.ACQUIRING)
    assert not estimate.from_position and estimate.fraction == 0.5
    assert scan_progress(plan, rec, state=ScanState.PRE_ROLL).fraction == 0
    assert scan_progress(plan, rec, state=ScanState.POST_ROLL).fraction == 1
