from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from services.web_api.app import create_app


REQUEST = {
    "name": "Темновой профиль", "mode": "2048x1536@60",
    "exposure_min_us": 100, "exposure_max_us": 100000,
    "gain_min_db": 0, "gain_max_db": 20,
}


class Capture:
    def __init__(self):
        self.calls = []
        self.job = None
        self.failure = None
        self.profiles = [{"id": "dark_test", "name": "Профиль"}]
        self.dark_current_store = SimpleNamespace(
            list_profiles=lambda: self.profiles, rename=self.rename, delete=self.delete,
        )

    async def plan_dark_current(self, body):
        self.calls.append(("plan", body))
        if self.failure:
            raise self.failure
        return {"configurations": 180, "estimated_seconds": 90, "estimated_bytes": 4096}

    async def start_dark_current(self, body):
        self.calls.append(("start", body))
        if self.failure:
            raise self.failure
        self.job = {"job_id": "dark_job", "status": "running", "progress": 0}
        return self.job

    def active_dark_current(self):
        return self.job

    async def get_dark_current_status(self, job_id):
        if not self.job or job_id != self.job["job_id"]:
            raise KeyError(job_id)
        return self.job

    async def cancel_dark_current(self, job_id):
        await self.get_dark_current_status(job_id)
        self.job["status"] = "cancelling"
        return self.job

    def rename(self, profile_id, name):
        if profile_id != "dark_test":
            raise KeyError(profile_id)
        self.profiles[0]["name"] = name
        return self.profiles[0]

    def delete(self, profile_id):
        if profile_id != "dark_test":
            raise KeyError(profile_id)
        self.profiles.clear()


@pytest.fixture
def client():
    app = create_app()
    capture = Capture()
    app.state.capture_service = capture
    return TestClient(app), capture


def test_plan_is_read_only_and_applies_documented_defaults(client):
    browser, capture = client
    result = browser.post("/api/v1/dark-current/plan", json=REQUEST)
    assert result.status_code == 200
    assert capture.job is None
    body = capture.calls[0][1]
    assert body["frame_count"] == 16 and body["exposure_points"] == 9
    assert body["pixel_formats"] == ["mono8", "mono16"]
    assert body["binnings"] == [{"horizontal": 1, "vertical": 1}, {"horizontal": 2, "vertical": 2}]


def test_background_job_status_restore_and_cancel(client):
    browser, _ = client
    assert browser.get("/api/v1/dark-current/jobs/active").json() == {"job": None}
    result = browser.post("/api/v1/dark-current/jobs", json=REQUEST)
    assert result.status_code == 202 and result.json()["status"] == "running"
    assert browser.get("/api/v1/dark-current/jobs/active").json()["job"] == result.json()
    assert browser.get("/api/v1/dark-current/jobs/dark_job").json() == result.json()
    result = browser.post("/api/v1/dark-current/jobs/dark_job/cancel")
    assert result.status_code == 200 and result.json()["status"] == "cancelling"


@pytest.mark.parametrize("patch", [
    {"exposure_min_us": 0}, {"gain_min_db": -1}, {"exposure_max_us": 50},
    {"exposure_points": True}, {"exposure_points": 1}, {"gain_points": 1},
    {"gain_max_db": 0}, {"frame_count": 1}, {"frame_count": 129},
    {"name": "  "}, {"name": "unsafe\nname"}, {"pixel_formats": ["mono8", "mono8"]},
    {"binnings": [{"horizontal": 1, "vertical": 1}] * 2},
    {"exposure_points": 65, "gain_points": 65},
    {"roi": {"x": -1, "y": 0, "width": 10, "height": 10}},
])
def test_invalid_plan_rejected_before_touching_camera(client, patch):
    browser, capture = client
    response = browser.post("/api/v1/dark-current/jobs", json={**REQUEST, **patch})
    assert response.status_code == 422
    assert capture.calls == []


def test_single_measured_exposure_and_gain_are_supported(client):
    browser, _ = client
    response = browser.post("/api/v1/dark-current/plan", json={
        **REQUEST, "exposure_max_us": 100, "exposure_points": 1,
        "gain_max_db": 0, "gain_points": 1,
    })
    assert response.status_code == 200


@pytest.mark.parametrize("failure, status", [
    (RuntimeError("Камера занята"), 409),
    (ValueError("Диапазон не поддерживается камерой"), 422),
    (OSError("private diagnostic"), 500),
])
def test_hardware_errors_are_actionable_and_do_not_expose_os_details(client, failure, status):
    browser, capture = client
    capture.failure = failure
    response = browser.post("/api/v1/dark-current/jobs", json=REQUEST)
    assert response.status_code == status
    assert "private diagnostic" not in response.text


def test_profile_management_and_unknown_id(client):
    browser, _ = client
    assert browser.get("/api/v1/dark-current/profiles").json()["profiles"][0]["name"] == "Профиль"
    renamed = browser.patch("/api/v1/dark-current/profiles/dark_test", json={"name": "Новый"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "Новый"
    assert browser.delete("/api/v1/dark-current/profiles/dark_test").status_code == 204
    assert browser.get("/api/v1/dark-current/profiles").json() == {"profiles": []}
    assert browser.patch("/api/v1/dark-current/profiles/missing", json={"name": "Новый"}).status_code == 404
    assert browser.delete("/api/v1/dark-current/profiles/missing").status_code == 404
    assert browser.get("/api/v1/dark-current/jobs/missing").status_code == 404
    assert browser.post("/api/v1/dark-current/jobs/missing/cancel").status_code == 404


@pytest.mark.parametrize("dark_busy, status", [(True, 409), (False, 503)])
def test_camera_connect_distinguishes_dark_job_conflict_from_device_failure(client, dark_busy, status):
    from services.dark_current.acquisition import DarkCurrentBusyError

    browser, capture = client
    async def connect(serial=None):
        if dark_busy:
            raise DarkCurrentBusyError("Камера занята сбором тёмного тока")
        raise RuntimeError("Device unavailable")
    capture.connect = connect
    assert browser.post("/api/v1/camera/connect", json={}).status_code == status
