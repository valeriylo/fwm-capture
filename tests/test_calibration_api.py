import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from services.calibration.service import CalibrationService
from services.web_api.app import create_app


class Capture:
    calls = 0

    async def get_status(self):
        return SimpleNamespace(connected=True, serial="camera-1", model="Test camera")

    async def sample_calibration(self, region, frame_count, expected_settings=None):
        self.calls += 1
        return {
            "intensity": [10, 30, 60, 20], "frame_width": 8, "frame_height": 4,
            "region": region, "frame_count": frame_count, "bit_depth": 16,
            "saturated_fraction": 0, "sampled_at": "2026-10-08T00:00:00Z",
            "settings": {"mode": "8x4@60", "pixel_format": "mono16",
                         "binning": {"horizontal": 1, "vertical": 1},
                         "roi": {"offset_x": 0, "offset_y": 0, "width": 8, "height": 4},
                         "exposure_us": 10000, "gain_db": 0},
        }


@pytest.fixture
def client(tmp_path):
    references = tmp_path / "calib.json"
    references.write_text(json.dumps({"Spectralon": {"wavelengths": [400, 600, 800, 1000], "intensity": [1, 3, 6, 2]}}))
    service = CalibrationService(references, tmp_path / "profiles")
    app = create_app()
    app.state.calibration_service = service
    app.state.capture_service = Capture()
    return TestClient(app), service


def measure(client):
    return client.post("/api/v1/calibration/measurements", json={
        "object_id": "Spectralon", "region": {"x_start": 1, "x_end": 4, "y_start": 0, "y_end": 4},
    })


def test_measurement_contains_native_signal_and_reference_revision(client):
    browser, service = client
    references = browser.get("/api/v1/calibration/references").json()
    response = measure(browser)
    assert response.status_code == 201, response.text
    sample = response.json()
    assert sample["intensity"] == [10, 30, 60, 20]
    assert sample["bit_depth"] == 16 and sample["camera_serial"] == "camera-1"
    assert sample["reference_revision"] == references["revision"]
    assert sample["measurement_id"] in service._measurements


def test_unknown_reference_does_not_capture_camera(client):
    browser, _ = client
    response = browser.post("/api/v1/calibration/measurements", json={
        "object_id": "missing", "region": {"x_start": 1, "x_end": 4, "y_start": 0, "y_end": 4},
    })
    assert response.status_code == 404
    assert browser.app.state.capture_service.calls == 0


def test_invalid_rectangle_rejected_before_capture(client):
    browser, _ = client
    response = browser.post("/api/v1/calibration/measurements", json={
        "object_id": "Spectralon", "region": {"x_start": 4, "x_end": 4, "y_start": 0, "y_end": 4},
    })
    assert response.status_code == 422
    assert browser.app.state.capture_service.calls == 0


def test_solver_cannot_use_deleted_measurements(client):
    browser, _ = client
    item = measure(browser).json()
    assert browser.delete(f'/api/v1/calibration/measurements/{item["measurement_id"]}').status_code == 204
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": [item["measurement_id"]], "minimum_nm": 400, "maximum_nm": 1000, "channels": 3,
    })
    assert response.status_code == 404


def test_solve_rejects_changed_reference_catalog(client):
    browser, service = client
    item = measure(browser).json()
    references = json.loads(service.reference_path.read_text())
    references["Spectralon"]["intensity"][0] = 2
    service.reference_path.write_text(json.dumps(references))
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": [item["measurement_id"]], "minimum_nm": 400, "maximum_nm": 1000, "channels": 3,
    })
    assert response.status_code == 422
    assert "изменились" in response.json()["detail"]


def test_profile_cannot_be_saved_from_invented_result(client):
    browser, service = client
    response = browser.post("/api/v1/calibration/profiles", json={"name": "New", "result_id": "fit_untrusted"})
    assert response.status_code == 404
    assert not service.calibration_dir.exists()


@pytest.mark.parametrize("direction", ["auto", "increasing", "decreasing"])
def test_direction_choice_reaches_calibration_service(client, monkeypatch, direction):
    browser, service = client
    calls = []

    def solve(ids, minimum, maximum, channels, selected_direction, *, model, use_derivative):
        calls.append((ids, minimum, maximum, channels, selected_direction, model, use_derivative))
        return {"direction": selected_direction}

    monkeypatch.setattr(service, "solve", solve)
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": ["sample"], "minimum_nm": 400, "maximum_nm": 1000,
        "channels": 120, "direction": direction,
    })
    assert response.status_code == 200
    assert calls == [(["sample"], 400, 1000, 120, direction, "auto", True)]


@pytest.mark.parametrize("model", ["auto", "linear"])
@pytest.mark.parametrize("use_derivative", [True, False])
def test_model_and_derivative_options_reach_service(client, monkeypatch, model, use_derivative):
    browser, service = client
    calls = []

    def solve(ids, minimum, maximum, channels, direction, **options):
        calls.append(options)
        return options

    monkeypatch.setattr(service, "solve", solve)
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": ["sample"], "minimum_nm": 400, "maximum_nm": 1000,
        "channels": 120, "model": model, "use_derivative": use_derivative,
    })
    assert response.status_code == 200
    assert response.json() == {"model": model, "use_derivative": use_derivative}
    assert calls == [{"model": model, "use_derivative": use_derivative}]


@pytest.mark.parametrize("invalid_options", [
    {"model": "quadratic"}, {"model": None}, {"use_derivative": "false"},
    {"use_derivative": "true"}, {"use_derivative": 0}, {"use_derivative": 1}, {"use_derivative": None},
])
def test_invalid_solver_options_are_rejected_before_service_call(client, monkeypatch, invalid_options):
    browser, service = client
    monkeypatch.setattr(service, "solve", lambda *_args, **_kwargs: pytest.fail("Invalid options reached solver"))
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": ["sample"], "minimum_nm": 400, "maximum_nm": 1000,
        "channels": 120, **invalid_options,
    })
    assert response.status_code == 422


def test_unknown_direction_is_rejected_by_api(client):
    browser, _ = client
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": ["sample"], "minimum_nm": 400, "maximum_nm": 1000,
        "channels": 120, "direction": "sideways",
    })
    assert response.status_code == 422


def import_file(browser, catalog, filename="custom.json"):
    return browser.post(
        "/api/v1/calibration/references/import", params={"filename": filename},
        content=json.dumps(catalog, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def test_json_import_is_persistent_and_new_object_can_be_measured(client):
    browser, service = client
    content = {"Мой эталон": {"wavelengths": [400, 600, 800, 1000], "intensity": [1, 3, 6, 2]}}
    response = import_file(browser, content)
    assert response.status_code == 201, response.text
    assert response.json()["imported_ids"] == ["Мой эталон"]
    assert [item["id"] for item in response.json()["objects"]] == ["Spectralon", "Мой эталон"]
    restarted = CalibrationService(service.reference_path, service.calibration_dir)
    assert restarted.references() == browser.get("/api/v1/calibration/references").json()
    measurement = browser.post("/api/v1/calibration/measurements", json={
        "object_id": "Мой эталон", "region": {"x_start": 1, "x_end": 4, "y_start": 0, "y_end": 4},
    })
    assert measurement.status_code == 201, measurement.text
    assert measurement.json()["object_id"] == "Мой эталон"


def test_import_conflict_does_not_partially_add_objects(client):
    browser, service = client
    before = service.references()
    response = import_file(browser, {
        "New": {"wavelengths": [400, 500, 600], "intensity": [1, 2, 1]},
        "Spectralon": {"wavelengths": [400, 500, 600], "intensity": [1, 3, 1]},
    })
    assert response.status_code == 422, response.text
    assert service.references() == before


@pytest.mark.parametrize("content", [b"", b"broken json", b"[]", b"{}", b'{"x": {"wavelengths": [400,500,600], "intensity": [1,1,1]}}'])
def test_invalid_json_upload_returns_actionable_error_without_writing(client, content):
    browser, service = client
    before = service.references()
    response = browser.post("/api/v1/calibration/references/import", content=content)
    assert response.status_code == 422
    assert isinstance(response.json()["detail"], str)
    assert service.references() == before
    assert not service.calibration_dir.exists()


def test_upload_body_limit_is_enforced_before_service_call(client, monkeypatch):
    browser, service = client
    called = []
    monkeypatch.setattr(service, "import_references", lambda *_: called.append(True))
    response = browser.post(
        "/api/v1/calibration/references/import", content=b" " * (2 * 1024 * 1024 + 1),
    )
    assert response.status_code == 413
    assert "2 МБ" in response.json()["detail"]
    assert not called


def test_additive_import_during_capture_keeps_unchanged_reference(client, monkeypatch):
    browser, service = client
    capture = browser.app.state.capture_service
    original_sample = capture.sample_calibration

    async def import_while_sampling(region, frame_count, expected_settings=None):
        service.import_references(json.dumps({
            "Added": {"wavelengths": [400, 500, 600], "intensity": [1, 2, 1]},
        }).encode(), "additional.json")
        return await original_sample(region, frame_count, expected_settings)

    monkeypatch.setattr(capture, "sample_calibration", import_while_sampling)
    response = measure(browser)
    assert response.status_code == 201, response.text
    assert response.json()["object_reference_revision"] == service.reference("Spectralon")[0]["revision"]


@pytest.mark.parametrize("use_peaks", [True, False])
def test_explicit_search_bounds_and_peak_option_reach_service(client, monkeypatch, use_peaks):
    browser, service = client
    calls = []

    def solve(*args, **options):
        calls.append(options)
        return options

    monkeypatch.setattr(service, "solve", solve)
    bounds = {"y_start": 120, "y_end": 350}
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": ["sample"], "minimum_nm": 400, "maximum_nm": 1000,
        "channels": 120, "search_region": bounds, "use_peaks": use_peaks,
    })
    assert response.status_code == 200
    assert calls[0]["search_region"] == bounds
    assert calls[0].get("use_peaks", True) is use_peaks


@pytest.mark.parametrize("invalid_options", [
    {"search_region": {"y_start": 120, "y_end": 136}},
    {"search_region": {"y_start": 140, "y_end": 120}},
    {"search_region": {"y_start": -1, "y_end": 120}},
    {"search_region": {"y_start": 1.5, "y_end": 120}},
    {"search_region": {"y_start": True, "y_end": 120}},
    {"search_region": {"y_start": 1}},
    {"use_peaks": "true"}, {"use_peaks": 1}, {"use_peaks": None},
])
def test_invalid_peak_or_search_options_rejected_before_service(client, monkeypatch, invalid_options):
    browser, service = client
    monkeypatch.setattr(service, "solve", lambda *_args, **_kwargs: pytest.fail("Invalid search reached service"))
    response = browser.post("/api/v1/calibration/solve", json={
        "measurement_ids": ["sample"], "minimum_nm": 400, "maximum_nm": 1000,
        "channels": 120, **invalid_options,
    })
    assert response.status_code == 422


def test_restore_profile_measurements_reaches_service(client, monkeypatch):
    browser, service = client
    calls = []
    monkeypatch.setattr(service, "restore_profile_measurements", lambda profile_id:
                        calls.append(profile_id) or {"measurements": [{"measurement_id": "restored"}]})
    response = browser.post("/api/v1/calibration/profiles/saved-profile/measurements")
    assert response.status_code == 201
    assert calls == ["saved-profile"]
    assert response.json()["measurements"][0]["measurement_id"] == "restored"


@pytest.mark.parametrize("error,status", [(KeyError("Missing"), 404), (ValueError("No measurements"), 422)])
def test_restore_profile_reports_actionable_error(client, monkeypatch, error, status):
    browser, service = client
    def fail(_profile_id):
        raise error
    monkeypatch.setattr(service, "restore_profile_measurements", fail)
    response = browser.post("/api/v1/calibration/profiles/saved-profile/measurements")
    assert response.status_code == status
    assert isinstance(response.json()["detail"], str)
