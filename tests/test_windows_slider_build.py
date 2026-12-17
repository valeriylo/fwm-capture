"""Windows build of the scan workflow: Bluetooth stack, stage profiles, one version.

Checked on the host from sources; the packaged app proves the rest in its
self-test on a Windows runner (scripts/build_windows.ps1).
"""
import ctypes
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from desktop import runtime
from services.calibration.defaults import ensure_default_profiles
from shared.version import APP_VERSION

ROOT = Path(__file__).resolve().parents[1]


def test_one_version_for_api_installer_and_build():
    from services.web_api.app import create_app

    assert re.fullmatch(r"\d+\.\d+\.\d+", APP_VERSION)
    assert create_app().version == APP_VERSION
    iss = (ROOT / "packaging" / "windows-installer.iss").read_text(encoding="utf-8")
    assert f'#define AppVersion "{APP_VERSION}"' in iss
    spec = (ROOT / "packaging" / "windows.spec").read_text(encoding="utf-8")
    assert 'shared" / "version.py"' in spec and '"0.3.21"' not in spec
    script = (ROOT / "scripts" / "build_windows.ps1").read_text(encoding="utf-8")
    assert "shared\\version.py" in script and "'0.3.21'" not in script


def test_installer_code_uses_pascal_comments():
    # ISCC treats a semicolon comment inside [Code] as a Pascal statement.
    installer = (ROOT / "packaging" / "windows-installer.iss").read_text(encoding="utf-8")
    in_code = False
    for line in installer.splitlines():
        if re.fullmatch(r"\[\w+\]", line.strip()):
            in_code = line.strip().lower() == "[code]"
        if in_code:
            assert not line.lstrip().startswith(";"), line


def test_ci_builds_from_a_windows_tag_that_matches_the_version():
    workflow = (ROOT / ".github" / "workflows" / "build-windows.yml").read_text(encoding="utf-8")
    assert "- 'windows-v*'" in workflow
    assert "does not match APP_VERSION" in workflow


def test_windows_bundle_carries_the_bluetooth_backend_and_stage_profiles():
    spec = (ROOT / "packaging" / "windows.spec").read_text(encoding="utf-8")
    assert 'collect_submodules("bleak.backends.winrt")' in spec
    assert 'collect_submodules("winrt")' in spec
    assert '"winrt"):' in spec  # dynamic libraries (msvcp140.dll beside the .pyd files)
    assert '"stage" / "CE5FB902E1A4F7.json"), "data/calibration/stage"' in spec
    requirements = (ROOT / "requirements-windows.txt").read_text(encoding="utf-8")
    for package in ("bleak==", "winrt-runtime==", "winrt-Windows.Devices.Bluetooth==",
                    "winrt-Windows.Devices.Bluetooth.GenericAttributeProfile=="):
        assert package in requirements


def test_stage_profiles_are_seeded_once_and_never_replaced(tmp_path):
    resources = tmp_path / "bundle"
    stage = resources / "data" / "calibration" / "stage"
    stage.mkdir(parents=True)
    (stage / "AAAA.json").write_text(json.dumps({"units_per_line": 181.0}), encoding="utf-8")
    (stage / "BBBB.json").write_text(json.dumps({"units_per_line": 90.0}), encoding="utf-8")
    calibration = tmp_path / "data" / "calibration"
    measured = calibration / "stage" / "AAAA.json"
    measured.parent.mkdir(parents=True)
    measured.write_text(json.dumps({"units_per_line": 200.0}), encoding="utf-8")

    ensure_default_profiles(calibration, resources)

    assert json.loads(measured.read_text())["units_per_line"] == 200.0  # measured here: kept
    assert json.loads((calibration / "stage" / "BBBB.json").read_text())["units_per_line"] == 90.0


def test_the_repository_stage_profile_is_bundled(tmp_path):
    ensure_default_profiles(tmp_path / "calibration", ROOT)
    assert sorted(path.name for path in (tmp_path / "calibration" / "stage").glob("*.json")) == ["CE5FB902E1A4F7.json"]


@pytest.mark.parametrize(("result", "expected"), [(0, "mta"), (1, "mta"), (-2147417850, "sta")])
def test_api_thread_claims_a_multithreaded_com_apartment_on_windows(monkeypatch, result, expected):
    calls = []
    ole32 = SimpleNamespace(CoInitializeEx=lambda reserved, flags: calls.append(flags) or result,
                            CoUninitialize=lambda: calls.append("uninit"))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(ole32=ole32), raising=False)
    apartment = runtime.enter_mta()
    assert apartment == expected and calls == [0]  # COINIT_MULTITHREADED
    runtime.leave_com(apartment)
    assert calls == ([0, "uninit"] if expected == "mta" else [0])


def test_com_apartment_failure_is_not_silent(monkeypatch):
    ole32 = SimpleNamespace(CoInitializeEx=lambda reserved, flags: -2147024882)  # E_OUTOFMEMORY
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(ole32=ole32), raising=False)
    with pytest.raises(OSError):
        runtime.enter_mta()


def test_no_com_setup_off_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert runtime.enter_mta() == "n/a"
    runtime.leave_com("n/a")
