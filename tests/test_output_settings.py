import json
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from desktop.api import DesktopApi
from services.capture.recording import RecordingController
from services.hsi.service import HsiBuildService, _BuildJob
from services.output_settings import OutputSettings
from services.web_api.app import create_app
from services.web_api.routers import files
from shared.schemas.hsi import BuildParams
from shared.schemas.recording import RecordingConfig


@pytest.fixture
def client(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    settings = OutputSettings(data)
    recorder = RecordingController(SimpleNamespace(is_connected=True), data / "recordings", data / "calibration")
    capture = SimpleNamespace(_recording=recorder)
    hsi = HsiBuildService(data / "hsi", data / "jobs")
    app = create_app()
    app.state.output_settings = settings
    app.state.capture_service = capture
    app.state.hsi_service = hsi
    return TestClient(app), settings, capture, hsi


def test_change_persists_destinations_and_preserves_original_files(client, tmp_path):
    browser, settings, capture, hsi = client
    old = settings.recordings_dir
    old.mkdir()
    saved = old / "scan.avi"
    saved.write_bytes(b"existing capture")
    destination = tmp_path / "Мои результаты"
    destination.mkdir()
    response = browser.put("/api/v1/settings/output", json={"directory": str(destination)})
    assert response.status_code == 200, response.text
    assert response.json()["directory"] == str(destination)
    assert capture._recording._recordings_dir == destination / "recordings"
    assert hsi.hsi_dir == destination / "hsi"
    assert saved.read_bytes() == b"existing capture"
    assert (destination / "recordings").is_dir() and (destination / "hsi").is_dir()
    assert OutputSettings(settings.path.parent).view() == response.json()
    assert browser.get("/api/v1/settings/output").json() == response.json()


@pytest.mark.parametrize("value", ["relative/path", "", "/missing-csbs-output-folder", "bad\x00path"])
def test_invalid_destination_keeps_current_setting(client, value):
    browser, settings, capture, hsi = client
    before = settings.view()
    response = browser.put("/api/v1/settings/output", json={"directory": value})
    assert response.status_code == 422
    assert settings.view() == before
    assert not settings.path.exists()


@pytest.mark.parametrize("busy", ["recording", "processing", "build"])
def test_changing_folder_is_blocked_during_active_operations(client, tmp_path, busy):
    browser, settings, capture, hsi = client
    target = tmp_path / "target"
    target.mkdir()
    if busy == "build":
        hsi._jobs["one"] = _BuildJob("one", BuildParams(source_path="scan.avi"))
    else:
        capture._recording._active = SimpleNamespace(status=busy)
    before = settings.view()
    response = browser.put("/api/v1/settings/output", json={"directory": str(target)})
    assert response.status_code == 409
    assert settings.view() == before
    assert not settings.path.exists()


def test_write_failure_cannot_publish_partial_settings(client, tmp_path, monkeypatch):
    browser, settings, capture, hsi = client
    target = tmp_path / "target"
    target.mkdir()
    before = settings.view()
    monkeypatch.setattr("services.output_settings.os.replace", lambda *_: (_ for _ in ()).throw(PermissionError()))
    response = browser.put("/api/v1/settings/output", json={"directory": str(target)})
    assert response.status_code == 422
    assert settings.view() == before
    assert capture._recording._recordings_dir == Path(before["recordings_dir"])
    assert hsi.hsi_dir == Path(before["hsi_dir"])
    assert not settings.path.exists()


def test_new_capture_and_build_use_selected_folder_and_remain_viewable(client, tmp_path, monkeypatch):
    browser, settings, capture, hsi = client
    target = tmp_path / "target"
    target.mkdir()
    assert browser.put("/api/v1/settings/output", json={"directory": str(target)}).status_code == 200
    monkeypatch.setattr(capture._recording, "_run_recording", lambda _: None)
    monkeypatch.setattr("services.hsi.service.Thread", lambda *args, **kwargs: SimpleNamespace(start=lambda: None))
    capture._recording.start(RecordingConfig(exposure_us=1000, calibration_profile="default", output_name="scan"))
    assert capture._recording._active.output_path == target / "recordings/scan.avi"
    capture._recording._active.status = "completed"
    frame_dir = target / "recordings/scan_frames"
    frame_dir.mkdir()
    assert cv2.imwrite(str(frame_dir / "000001.png"), np.arange(12, dtype=np.uint16).reshape(3, 4))
    (frame_dir.parent / "scan_build_params.json").write_text(json.dumps({
        "hyper_device_params": {"roi": {"top_left": [0, 0], "bottom_right": [4, 3]},
                                "wavelengths": [450, 550, 650], "frame_orientation": "h"},
        "capture_settings": {"bits_per_pixel": 16},
    }))
    response = browser.post("/api/v1/hsi/build", json={"source_path": str(frame_dir), "calibration_profile": "recorded"})
    assert response.status_code == 202, response.text
    job = hsi._jobs[response.json()["job_id"]]
    assert job.output_dir == target / "hsi"
    hsi._run_build(job)
    assert job.status == "completed", job.error
    assert Path(job.result.hsi_path).parent == target / "hsi"
    assert browser.get("/api/v1/files/recordings").json()["files"][0]["path"] == str(frame_dir)
    assert browser.get("/api/v1/files/hsi").json()["files"][0]["hsi_id"] == "scan"
    assert browser.get("/api/v1/hsi/scan/info").json()["bands"] == 3
    assert browser.get("/api/v1/hsi/scan/band/1").status_code == 200
    assert browser.get("/api/v1/files/download", params={"path": job.result.hsi_path}).status_code == 200
    private = target / "private.txt"
    private.write_text("not an output")
    assert browser.get("/api/v1/files/download", params={"path": str(private)}).status_code == 400


def test_missing_external_directory_is_not_recreated(client, tmp_path):
    browser, settings, capture, hsi = client
    target = tmp_path / "external disk"
    target.mkdir()
    assert browser.put("/api/v1/settings/output", json={"directory": str(target)}).status_code == 200
    (target / "recordings").rmdir()
    (target / "hsi").rmdir()
    target.rmdir()
    response = browser.post("/api/v1/hsi/build", json={"source_path": "scan.avi"})
    assert response.status_code == 422
    assert not target.exists()


def test_download_boundary_rejects_prefix_siblings(tmp_path, monkeypatch):
    data = tmp_path / "data"
    outside = tmp_path / "data-private"
    outside.mkdir()
    private = outside / "secret.txt"
    private.touch()
    monkeypatch.setattr(files, "RECORDINGS_DIR", data / "recordings")
    monkeypatch.setattr(files, "HSI_DIR", data / "hsi")
    with pytest.raises(Exception) as error:
        files._safe_data_path(str(private))
    assert error.value.status_code == 400


def test_desktop_folder_picker_selection_and_cancel(tmp_path, monkeypatch):
    import sys
    calls = []
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(FileDialog=SimpleNamespace(FOLDER=20)))
    api = DesktopApi()
    assert api.choose_output_directory() is None
    def choose(*args, **kwargs):
        calls.append((args, kwargs))
        return [str(tmp_path)]
    api._window = SimpleNamespace(create_file_dialog=choose)
    assert api.choose_output_directory(str(tmp_path)) == str(tmp_path)
    assert calls[0] == ((20,), {"directory": str(tmp_path), "allow_multiple": False})
    api._window.create_file_dialog = lambda *args, **kwargs: None
    assert api.choose_output_directory(str(tmp_path)) is None
