"""Ready calibrations retain their exact detector ROI through capture and build."""
import copy
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from desktop.runtime import prepare_data_dir
from services.calibration.defaults import ensure_default_profiles
from services.calibration.device_import import import_device_profile, default_profile_id, MAX_CALIBRATION_UPLOAD_BYTES
from services.calibration.geometry import validate_recorded_geometry
from services.calibration.profiles import delete_profile, list_profiles
from services.calibration.service import CalibrationService
from services.capture.recording import RecordingController
from services.hsi.formats import load_cube
from services.hsi.service import HSIBuilderAdapter
from services.web_api.app import create_app
from shared.schemas.hsi import BuildParams
from shared.schemas.recording import RecordingConfig
from tis_camera.build_metadata import resolve_hsi_build_metadata

ROOT = Path(__file__).resolve().parents[1]


def original(binning=2):
    return json.loads((ROOT / "data/calibration" / f"default_{binning}x{binning}" / "device_params.json").read_bytes())


@pytest.mark.parametrize("binning,channels,begin,end", [(1, 247, 1039, 1286), (2, 116, 522, 638)])
def test_bundled_calibration_roundtrip_and_cube_pixels(tmp_path, binning, channels, begin, end):
    calibration = tmp_path / "calibration"
    ensure_default_profiles(calibration, ROOT)
    directory = calibration / default_profile_id(binning, binning)
    supplied = original(binning)
    metadata = resolve_hsi_build_metadata(directory)
    device = metadata.to_build_params_dict()["hyper_device_params"]
    assert device == {key: value for key, value in supplied.items() if key != "undistortion_coefficients"} | {"distortion_coefficients": None}
    assert len(device["wavelengths"]) == channels
    assert device["roi"] == {"top_left": [0, begin], "bottom_right": [2048 // binning, end]}
    source = tmp_path / "scan_frames"
    source.mkdir()
    width, height = 2048 // binning, 1536 // binning
    frame = np.repeat(np.arange(height, dtype=np.uint16)[:, None], width, axis=1)
    assert cv2.imwrite(str(source / "000001.png"), frame)
    metadata.write_json(tmp_path / "scan_build_params.json", capture_settings={
        "video_width": width, "video_height": height, "mode": "2048x1536@120",
        "binning": {"horizontal": binning, "vertical": binning}, "bits_per_pixel": 16,
    })
    for selected in (directory.name, "recorded"):
        output = tmp_path / f"{selected}.tiff"
        HSIBuilderAdapter(calibration).build(BuildParams(source_path=str(source), calibration_profile=selected), output)
        cube = load_cube(output)
        assert cube.data.shape == (1, width, channels)
        assert cube.data.dtype == np.uint16
        np.testing.assert_array_equal(cube.data[0, 0], np.arange(begin, end))
        assert list(cube.wavelengths) == supplied["wavelengths"]


def test_defaults_added_on_upgrade_without_replacing_existing_profiles(tmp_path, monkeypatch):
    monkeypatch.delenv("HSI_DATA_DIR", raising=False)
    data = tmp_path / "data"
    existing = data / "calibration/default"
    existing.mkdir(parents=True)
    (existing / "profile.json").write_text('{"description":"user calibration"}')
    prepare_data_dir(data, ROOT)
    assert (existing / "profile.json").read_text() == '{"description":"user calibration"}'
    assert {p["name"] for p in list_profiles(data / "calibration") if p.get("builtin")} == {"default_1x1", "default_2x2"}
    path = data / "calibration/default_2x2/profile.json"
    before = path.read_bytes()
    prepare_data_dir(data, ROOT)
    assert path.read_bytes() == before
    for name in ("default_1x1", "default_2x2"):
        with pytest.raises(ValueError, match="нельзя удалить"):
            delete_profile(data / "calibration", name)


@pytest.fixture
def client(tmp_path):
    app = create_app()
    service = CalibrationService(ROOT / "calib.json", tmp_path / "profiles")
    app.state.calibration_service = service
    return TestClient(app), service


def test_import_api_persists_unique_profile_and_requires_binning(client):
    browser, service = client
    content = json.dumps(original()).encode()
    endpoint = "/api/v1/calibration/profiles/import?binning=2&filename=моя.json"
    first = browser.post(endpoint, content=content)
    assert first.status_code == 201, first.text
    second = browser.post(endpoint, content=content)
    assert second.status_code == 201
    assert second.json()["name"] != first.json()["name"]
    assert first.json()["display_name"] == "моя"
    assert first.json()["result"]["method"] == "device_params_import"
    assert len(list_profiles(service.calibration_dir)) == 2
    assert browser.post("/api/v1/calibration/profiles/import", content=content).status_code == 422
    assert browser.post(endpoint.replace("binning=2", "binning=3"), content=content).status_code == 422
    assert browser.post(endpoint, content=b'{}').status_code == 422
    assert browser.post(endpoint, content=b'x' * (MAX_CALIBRATION_UPLOAD_BYTES + 1)).status_code == 413
    assert len(list_profiles(service.calibration_dir)) == 2


@pytest.mark.parametrize("change", [
    {"roi": {"top_left": [0, 700], "bottom_right": [1024, 900]}},
    {"wavelengths": [400, 500]}, {"flip_wavelengths": "false"},
    {"wavelengths": [float('nan')] * 116}, {"rotation_angle": float('inf')},
    {"undistortion_coefficients": {"k1": 0.1}}, {"frame_orientation": "v"},
    {"extra": "unsupported"}, {"pitch": None}, {"tangent": None},
])
def test_invalid_import_has_no_filesystem_effects(tmp_path, change):
    device = {**original(), **change}
    target = tmp_path / "profiles"
    with pytest.raises(ValueError):
        import_device_profile(target, json.dumps(device).encode(), "file.json", 2)
    assert not target.exists()


def test_import_rejects_duplicate_keys_and_wrong_binning(tmp_path):
    with pytest.raises(ValueError, match="Повторяющийся"):
        import_device_profile(tmp_path / "profiles", b'{"roi": {}, "roi": {}}', "bad.json", 2)
    with pytest.raises(ValueError, match="ROI"):
        import_device_profile(tmp_path / "profiles", json.dumps(original(1)).encode(), "bad.json", 2)


def test_import_uses_filename_only_as_label_and_validates_geometry(tmp_path):
    profile = import_device_profile(tmp_path, json.dumps(original()).encode(), "../../outside.json", 2)
    assert profile["display_name"] == "outside"
    assert (tmp_path / profile["name"]).is_dir()
    with pytest.raises(ValueError, match="Геометрия"):
        validate_recorded_geometry(profile, {"video_width": 2048, "video_height": 1536,
            "binning": {"horizontal": 1, "vertical": 1}, "mode": "2048x1536@60"})


@pytest.mark.parametrize("binning", [1, 2])
def test_recording_automatic_profile_resolution(tmp_path, monkeypatch, binning):
    calibration = tmp_path / "calibration"
    ensure_default_profiles(calibration, ROOT)
    manager = SimpleNamespace(is_connected=True)
    recorder = RecordingController(manager, tmp_path / "recordings", calibration)
    monkeypatch.setattr(threading.Thread, "start", lambda _: None)
    config = RecordingConfig(exposure_us=1000, binning={"horizontal": binning, "vertical": binning})
    recorder.start(config)
    assert config.calibration_profile == "auto"
    assert recorder._active.config.calibration_profile == f"default_{binning}x{binning}"


def test_imported_flip_is_applied_through_explicit_rows(tmp_path):
    from services.hsi.builder import load_build_metadata, preprocess_frame
    device = copy.deepcopy(original())
    device["flip_wavelengths"] = True
    profile = import_device_profile(tmp_path, json.dumps(device).encode(), "flipped.json", 2)
    metadata = resolve_hsi_build_metadata(tmp_path / profile["name"])
    path = metadata.write_json(tmp_path / "embedded.json")
    frame = np.repeat(np.arange(768, dtype=np.uint16)[:, None], 1024, axis=1)
    pixels = preprocess_frame(frame, load_build_metadata(path).hyper_device_params)
    np.testing.assert_array_equal(pixels[0], np.arange(637, 521, -1))
