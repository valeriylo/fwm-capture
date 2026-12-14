import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from services.web_api.app import create_app
from services.web_api.routers import network

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("network_helper", ROOT / "scripts/raspberry/network_helper.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


class Timer:
    def __init__(self, *args, **kwargs):
        self.cancelled = False

    def start(self):
        pass

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def controller(tmp_path, monkeypatch):
    active = {"uuid": "client-uuid", "fail": None}
    calls = []

    def nm(*args):
        calls.append(args)
        if "GENERAL.NM-MANAGED" in args or "WIFI-PROPERTIES.AP" in args:
            return "yes"
        if "connection.autoconnect,connection.autoconnect-priority" in args:
            return "yes\n0"
        return ""

    monkeypatch.setattr(helper, "nm", nm)
    monkeypatch.setattr(helper.threading, "Timer", Timer)
    monkeypatch.setattr(helper, "PROFILE", tmp_path / "hotspot.nmconnection")
    monkeypatch.setattr(helper.subprocess, "check_output", lambda *args, **kwargs: "[]")
    c = helper.Controller(tmp_path / "state.json")
    c.current = lambda: (active["uuid"], ["192.168.50.1" if active["uuid"] == helper.HOTSPOT_UUID else "10.0.0.5"])
    c.profiles = lambda: [{"uuid": "client-uuid", "mode": "client", "ssid": "Shared", "name": "Shared"},
                          {"uuid": helper.HOTSPOT_UUID, "mode": "hotspot", "ssid": "CSBS", "name": "csbs-hotspot"}]

    def activate(identity):
        if active["fail"] == identity:
            raise RuntimeError("Failed")
        active["uuid"] = identity

    c.activate = activate
    return c, active, calls


def test_switch_requires_confirmation_and_persists_recovery(controller):
    c, active, calls = controller
    view = c.switch("hotspot")
    pending = view["pending"]
    assert active["uuid"] == "client-uuid"  # delayed activation lets HTTP return first
    assert json.loads(c.path.read_text())["pending"]["original_uuid"] == "client-uuid"
    assert os.stat(c.path).st_mode & 0o777 == 0o600
    assert 175 <= pending["remaining_seconds"] <= 180
    with pytest.raises(RuntimeError):
        c.finish(pending["transaction_id"])
    with pytest.raises(RuntimeError):
        c.switch("client", "client-uuid")
    c.apply(pending["transaction_id"])
    assert c.status()["pending"]["phase"] == "awaiting_confirmation"
    c.finish(pending["transaction_id"])
    assert c.state["pending"] is None
    assert active["uuid"] == helper.HOTSPOT_UUID
    assert any("connection.autoconnect-priority" in call for call in calls)


def test_timeout_restores_original_and_autoconnect_settings(controller):
    c, active, calls = controller
    transaction = c.switch("hotspot")["pending"]["transaction_id"]
    c.apply(transaction)
    c.expire(transaction)
    assert active["uuid"] == "client-uuid"
    assert c.state["pending"] is None
    assert "Восстановлена" in c.state["message"]
    assert any("connection.autoconnect-priority" in call for call in calls)
    with pytest.raises(RuntimeError):
        c.finish(transaction)


def test_failed_activation_rolls_back_and_failed_rollback_remains_pending(controller):
    c, active, _ = controller
    active["fail"] = helper.HOTSPOT_UUID
    transaction = c.switch("hotspot")["pending"]["transaction_id"]
    c.apply(transaction)
    assert active["uuid"] == "client-uuid" and c.state["pending"] is None
    active["fail"] = None
    transaction = c.switch("hotspot")["pending"]["transaction_id"]
    c.apply(transaction)
    active["fail"] = "client-uuid"
    c.expire(transaction)
    assert c.state["pending"]["phase"] == "rollback_failed"
    active["fail"] = None
    c.expire(transaction)
    assert c.state["pending"] is None


def test_pending_survives_helper_restart(controller):
    c, active, _ = controller
    transaction = c.switch("hotspot")["pending"]["transaction_id"]
    c.apply(transaction)
    restarted = helper.Controller(c.path)
    restarted.activate = c.activate
    restarted.rollback("Restart recovery")
    assert active["uuid"] == "client-uuid"
    assert restarted.state["pending"] is None


def test_expired_switch_cannot_be_confirmed(controller):
    c, active, _ = controller
    transaction = c.switch("hotspot")["pending"]["transaction_id"]
    c.apply(transaction)
    c.state["pending"]["deadline_monotonic"] = 0
    with pytest.raises(RuntimeError):
        c.finish(transaction)


def test_wall_clock_sync_does_not_expire_offline_switch(controller, monkeypatch):
    c, _, _ = controller
    transaction = c.switch("hotspot")["pending"]["transaction_id"]
    monkeypatch.setattr(helper.time, "time", lambda: 9999999999)
    c.apply(transaction)
    assert c.status()["pending"]["remaining_seconds"] > 170
    assert c.finish(transaction)["pending"] is None


def test_cancel_cannot_race_with_confirmation(controller):
    c, active, _ = controller
    transaction = c.switch("hotspot")["pending"]["transaction_id"]
    c.apply(transaction)
    c.finish(transaction, cancel=True)
    assert c.state["pending"]["phase"] == "rolling_back"
    with pytest.raises(RuntimeError):
        c.finish(transaction)
    c.expire(transaction)
    assert active["uuid"] == "client-uuid"


def test_hotspot_load_failure_preserves_previous_file(controller, monkeypatch):
    c, _, _ = controller
    c.configure("CSBS", "first-password")
    before = helper.PROFILE.read_bytes()

    def fail(*args):
        raise RuntimeError("Load failed")

    monkeypatch.setattr(helper, "nm", fail)
    with pytest.raises(RuntimeError):
        c.configure("Renamed", "another-password")
    assert helper.PROFILE.read_bytes() == before


def test_hotspot_secret_is_root_only_and_never_in_commands_or_status(controller):
    c, active, calls = controller
    password = 'a password\\with spaces'
    view = c.configure("CSBS", password)
    assert helper.PROFILE.stat().st_mode & 0o777 == 0o600
    contents = helper.PROFILE.read_text()
    assert 'psk=a\\spassword\\\\with\\sspaces' in contents
    assert "autoconnect=false" in contents
    assert password not in json.dumps(view)
    assert password not in str(calls)
    active["uuid"] = helper.HOTSPOT_UUID
    with pytest.raises(RuntimeError):
        c.configure("CSBS", password)


@pytest.mark.parametrize("ssid,password", [("CSBS", "short"), ("CSBS", "пароль123"), ("bad\nname", "longpassword"), ("я" * 17, "longpassword")])
def test_invalid_credentials_rejected(ssid, password):
    with pytest.raises(ValueError):
        helper.validate_hotspot(ssid, password)


def test_arbitrary_profile_and_shell_action_rejected(controller):
    c, _, _ = controller
    with pytest.raises(ValueError):
        c.switch("client", "arbitrary-ethernet-uuid")
    with pytest.raises(ValueError):
        c.dispatch({"action": "shell", "command": "whoami"})


@pytest.fixture
def browser(monkeypatch):
    app = create_app()
    camera = SimpleNamespace(recording_active=False, dark_current_active=False, exposure_scan_active=False)
    head = {"operation": None, "may_be_moving": False, "reserved_by": None, "fault": False}

    async def status():
        return camera

    app.state.capture_service = SimpleNamespace(get_status=status)
    app.state.zifon_service = SimpleNamespace(status=lambda: head)
    calls = []
    monkeypatch.setattr(network, "network_request", lambda action, **kwargs: calls.append((action, kwargs)) or {"available": True})
    return TestClient(app), camera, head, calls


def test_api_status_and_switch(browser):
    client, _, _, calls = browser
    assert client.get("/api/v1/settings/network").json()["available"]
    response = client.post("/api/v1/settings/network/switch", json={"mode": "hotspot"})
    assert response.status_code == 202
    assert calls[-1] == ("switch", {"mode": "hotspot", "profile_uuid": None})


@pytest.mark.parametrize("field", ["recording_active", "dark_current_active", "exposure_scan_active"])
def test_api_blocks_switch_during_acquisition(browser, field):
    client, camera, _, calls = browser
    setattr(camera, field, True)
    assert client.post("/api/v1/settings/network/switch", json={"mode": "hotspot"}).status_code == 409
    assert not calls


@pytest.mark.parametrize("field,value", [("operation", "move"), ("may_be_moving", True), ("reserved_by", "scan"), ("fault", True)])
def test_api_blocks_switch_during_motion(browser, field, value):
    client, _, head, calls = browser
    head[field] = value
    assert client.post("/api/v1/settings/network/switch", json={"mode": "hotspot"}).status_code == 409
    assert not calls


def test_api_rejects_cross_origin_and_hides_validation_secret(browser):
    client, _, _, calls = browser
    response = client.post("/api/v1/settings/network/switch", json={"mode": "hotspot"}, headers={"Origin": "https://another.example"})
    assert response.status_code == 403 and not calls


def test_pending_switch_blocks_new_motion_and_recording(browser, monkeypatch, tmp_path):
    client, _, _, _ = browser
    marker = tmp_path / "socket"
    marker.touch()
    monkeypatch.setattr(network, "SOCKET_PATH", str(marker))
    monkeypatch.setattr(network, "network_request", lambda *args, **kwargs: {"available": True, "pending": {"phase": "switching"}})
    for path in ["recording/start", "zifon/move", "zifon/points/A", "dark-current/jobs", "exposure-scan/start"]:
        assert client.post("/api/v1/" + path, json={}).status_code == 409


def test_helper_restart_cannot_admit_motion_between_socket_bindings(browser, monkeypatch, tmp_path):
    client, _, _, _ = browser
    installed = tmp_path / "unit"
    installed.touch()
    monkeypatch.setattr(network, "HELPER_UNIT", str(installed))
    monkeypatch.setattr(network, "SOCKET_PATH", str(tmp_path / "missing-socket"))
    monkeypatch.setattr(network, "network_request", lambda *args, **kwargs: {"available": False})
    assert client.post("/api/v1/zifon/move", json={}).status_code == 409
