from __future__ import annotations

import hashlib
import ast
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import sys
import tarfile
import io
import zipfile

from packaging.requirements import Requirement
import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build_windows_portable.py"
SPEC = importlib.util.spec_from_file_location("csbs_windows_portable_build", SCRIPT)
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def make_wheel(directory, name="example", version="1.0", tag="py3-none-any", dependencies=()):
    path = directory / f"{name}-{version}-{tag}.whl"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nLicense: MIT\n"
    metadata += "".join(f"Requires-Dist: {item}\n" for item in dependencies)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{name}-{version}.dist-info/METADATA", metadata)
        archive.writestr(f"{name}-{version}.dist-info/LICENSE", "Test license\n")
        archive.writestr(f"{name}/__init__.py", "VALUE = 1\n")
    return path


def make_sources(root):
    for relative in ("desktop", "services", "shared", "tis_camera", "frontend/dist", "data/calibration/default", "data/calibration/default_1x1", "data/calibration/default_2x2"):
        directory = root / relative
        directory.mkdir(parents=True)
        (directory / "resource.txt").write_text(relative)
    stage = root / "data/calibration/stage"
    stage.mkdir()
    (stage / "CE5FB902E1A4F7.json").write_text("{}", encoding="utf-8")
    (stage / "local.json").write_text("{}", encoding="utf-8")
    (root / "desktop" / "__pycache__").mkdir()
    (root / "desktop" / "__pycache__" / "ignored.pyc").write_bytes(b"ignored")
    (root / "calib.json").write_text("{}")


def make_python_archive(path):
    with zipfile.ZipFile(path, "w") as archive:
        for name in ("python.exe", "pythonw.exe", "python310.dll", "python310.zip", "LICENSE.txt"):
            archive.writestr(name, name)
    return path


def test_runtime_requirements_use_windows_markers_and_exclude_build_tools(tmp_path):
    path = tmp_path / "requirements.txt"
    path.write_text(
        '\ufeffuvicorn[standard]==0.49.0\npyinstaller==6.22.0\npytest==8.0\n'
        'colorama; sys_platform == "win32"\npyobjc; sys_platform == "darwin"\n', encoding="utf-8")
    requirements = builder.read_requirements(path)
    assert [item.name for item in requirements] == ["uvicorn", "colorama"]
    assert requirements[0].extras == {"standard"}


def test_dependency_closure_uses_windows_markers_and_requested_extras(tmp_path):
    make_wheel(tmp_path, "frontend", dependencies=(
        'winpart; sys_platform == "win32"', 'pyobjc; sys_platform == "darwin"',
        'feature; extra == "gui"', 'absent; extra == "unused"'))
    make_wheel(tmp_path, "winpart", dependencies=('common>=1',))
    make_wheel(tmp_path, "feature", dependencies=('common>=1',))
    make_wheel(tmp_path, "common")
    wheels = builder.resolve_wheels([Requirement("frontend[gui]==1.0")], tmp_path, offline=True)
    assert [item["name"] for item in wheels] == ["common", "feature", "frontend", "winpart"]


@pytest.mark.parametrize("tag", ["cp310-cp310-win_amd64", "cp37-abi3-win_amd64", "py3-none-any"])
def test_supported_windows_wheels(tmp_path, tag):
    assert builder.wheel_info(make_wheel(tmp_path, tag=tag))["name"] == "example"


@pytest.mark.parametrize("tag", ["cp310-cp310-win32", "cp310-cp310-macosx_11_0_arm64", "cp311-cp311-win_amd64"])
def test_foreign_wheels_are_rejected(tmp_path, tag):
    with pytest.raises(ValueError, match="Windows x64"):
        builder.wheel_info(make_wheel(tmp_path, tag=tag))


@pytest.mark.parametrize("name", ["../escape", "/absolute", "C:/drive", "directory\\escape", "a/../../escape", "a//file"])
def test_zip_traversal_is_rejected_before_writing(tmp_path, name):
    archive_path = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("safe.txt", "safe")
        archive.writestr(name, "unsafe")
    stage = tmp_path / "stage"
    with pytest.raises(ValueError, match="Небезопасный путь"):
        builder.extract_archive(archive_path, stage)
    assert not stage.exists()
    assert not (tmp_path / "escape").exists()


def test_zip_symlink_is_rejected(tmp_path):
    item = zipfile.ZipInfo("link")
    item.create_system = 3
    item.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ValueError, match="Небезопасный путь"):
        builder.safe_zip_path(item)


def test_wheel_data_installation_scheme():
    assert builder.wheel_destination(PurePosixPath("example.data/platlib/module.pyd")) == PurePosixPath("site-packages/module.pyd")
    assert builder.wheel_destination(PurePosixPath("example.data/scripts/example.exe")) == PurePosixPath("runtime/Scripts/example.exe")
    with pytest.raises(ValueError, match="scheme"):
        builder.wheel_destination(PurePosixPath("example.data/unknown/example"))


def test_stage_preserves_existing_build_or_user_files(tmp_path):
    stage = tmp_path / "CSBS"
    stage.mkdir()
    user_file = stage / "user.txt"
    user_file.write_text("preserve")
    with pytest.raises(ValueError, match="данные не удалены"):
        builder.stage_application(tmp_path, stage, tmp_path / "not-read.zip", {}, [], [])
    assert user_file.read_text() == "preserve"


def test_failed_stage_does_not_publish_partial_directory(tmp_path):
    root = tmp_path / "source"
    make_sources(root)
    archive_path = tmp_path / "incomplete.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr("python.exe", "incomplete")
    stage = tmp_path / "output" / "CSBS"
    with pytest.raises(ValueError, match="pythonw.exe"):
        builder.stage_application(root, stage, archive_path, {}, [], [])
    assert not stage.exists()
    assert list(stage.parent.iterdir()) == []


def test_stage_has_isolated_paths_bootstrap_hashes_and_licenses(tmp_path):
    root = tmp_path / "source"
    make_sources(root)
    archive_path = make_python_archive(tmp_path / "python.zip")
    wheel = builder.wheel_info(make_wheel(tmp_path))
    record = {"name": wheel["name"], "version": str(wheel["version"]), "sha256": builder.sha256(wheel["path"])}
    stage = tmp_path / "output" / "CSBS"
    manifest = builder.stage_application(root, stage, archive_path, {"version": "fixture"}, [wheel], [record])
    assert (stage / "runtime" / "python310._pth").read_text().splitlines() == [
        "python310.zip", ".", "../site-packages", "../app", "import site"]
    bootstrap = (stage / "app" / "desktop" / "portable_bootstrap.py").read_text()
    assert 'os.environ["IMAGEIO_FFMPEG_EXE"]' in bootstrap
    assert 'root = Path(__file__).resolve().parents[2]' in bootstrap
    assert manifest["native_execution_verified"] is False
    assert manifest["launcher_module"] == "desktop.portable_bootstrap"
    assert [profile.name for profile in (stage / "app/data/calibration/stage").glob("*.json")] == ["CE5FB902E1A4F7.json"]
    assert not (stage / "app" / "desktop" / "__pycache__").exists()
    assert len(manifest["license_files"]) == 2
    stored = json.loads((stage / "build-manifest.json").read_text())
    assert stored == manifest
    for item in manifest["files"]:
        payload = stage / item["path"]
        assert payload.stat().st_size == item["size"]
        assert hashlib.sha256(payload.read_bytes()).hexdigest() == item["sha256"]
    for line in (stage / "SHA256SUMS").read_text().splitlines():
        digest, relative = line.split("  ", 1)
        assert builder.sha256(stage / relative) == digest


def test_wheel_hash_must_match_official_release_record(tmp_path):
    wheel = builder.wheel_info(make_wheel(tmp_path))
    cache = tmp_path / "cache" / "pypi"
    cache.mkdir(parents=True)
    metadata = {"urls": [{"filename": wheel["path"].name, "packagetype": "bdist_wheel",
                           "digests": {"sha256": builder.sha256(wheel["path"])}, "url": "https://files.pythonhosted.org/example.whl"}]}
    (cache / "example-1.0.json").write_text(json.dumps(metadata))
    assert builder.verify_wheel(wheel, cache.parent, offline=True)["sha256"] == builder.sha256(wheel["path"])
    with wheel["path"].open("ab") as output:
        output.write(b"tampered")
    with pytest.raises(ValueError, match="SHA256 wheel"):
        builder.verify_wheel(wheel, cache.parent, offline=True)


def test_finalize_updates_only_inventory_and_hash_documents(tmp_path):
    root = tmp_path / "source"
    make_sources(root)
    stage = tmp_path / "output" / "CSBS"
    builder.stage_application(root, stage, make_python_archive(tmp_path / "python.zip"), {}, [], [])
    launcher = stage / "CSBS.exe"
    launcher.write_bytes(b"launcher fixture")
    before = {path.relative_to(stage): path.read_bytes() for path in stage.rglob("*")
              if path.is_file() and path.name not in {"build-manifest.json", "SHA256SUMS"}}
    manifest = builder.finalize_stage(stage)
    assert "CSBS.exe" in {item["path"] for item in manifest["files"]}
    for relative, content in before.items():
        assert (stage / relative).read_bytes() == content
    for line in (stage / "SHA256SUMS").read_text().splitlines():
        digest, relative = line.split("  ", 1)
        assert builder.sha256(stage / relative) == digest


def test_staging_removes_only_explicit_foreign_architectures(tmp_path):
    root = tmp_path / "source"
    make_sources(root)
    wheel_path = make_wheel(tmp_path)
    with zipfile.ZipFile(wheel_path, "a") as wheel:
        for relative in builder.FOREIGN_PAYLOADS:
            member = relative.removeprefix("site-packages/")
            wheel.writestr(member if member.endswith(".dll") else member + "/native.dll", b"foreign")
        wheel.writestr("clr_loader/ffi/dlls/amd64/ClrLoader.dll", b"keep x64")
        wheel.writestr("webview/lib/runtimes/win-x64/native/WebView2Loader.dll", b"keep x64")
    info = builder.wheel_info(wheel_path)
    stage = tmp_path / "output" / "CSBS"
    manifest = builder.stage_application(root, stage, make_python_archive(tmp_path / "python.zip"), {}, [info], [{}])
    assert manifest["excluded_foreign_payloads"] == list(builder.FOREIGN_PAYLOADS)
    assert not (stage / builder.FOREIGN_PAYLOADS[0]).exists()
    assert not (stage / builder.FOREIGN_PAYLOADS[3]).exists()
    for relative in builder.FOREIGN_PAYLOADS[1:3]:
        assert list((stage / relative).rglob("*.dll")) == []
    assert all((stage / relative).is_file() for relative in builder.ARCHITECTURE_MARKERS)
    assert (stage / "site-packages/clr_loader/ffi/dlls/amd64/ClrLoader.dll").read_bytes() == b"keep x64"
    assert (stage / "site-packages/webview/lib/runtimes/win-x64/native/WebView2Loader.dll").exists()


def test_pywebview_architecture_probe_finds_marker_directories(tmp_path):
    # Exercise the dependency's real path lookup without importing .NET or GUI.
    dependency = Path(__file__).resolve().parents[1] / "dist/windows-portable/CSBS/site-packages/webview/util.py"
    if not dependency.is_file():
        dependency = Path(__file__).resolve().parents[1] / ".venv/lib/python3.10/site-packages/webview/util.py"
    if not dependency.is_file():
        package = importlib.util.find_spec("webview")
        if package is None or not package.origin:
            pytest.skip("pywebview source unavailable for packaging contract check")
        dependency = Path(package.origin).with_name("util.py")
    definition = next(item for item in ast.parse(dependency.read_text(encoding="utf-8")).body
                      if isinstance(item, ast.FunctionDef) and item.name == "interop_dll_path")
    webview = tmp_path / "site-packages/webview"
    x64 = webview / "lib/runtimes/win-x64/native"
    x64.mkdir(parents=True)
    (x64 / "WebView2Loader.dll").write_bytes(b"x64")
    builder.prune_foreign_payloads(tmp_path)
    namespace = {"os": os, "sys": sys, "__file__": str(webview / "util.py"), "architecture": lambda: ("64bit", "")}
    exec(compile(ast.Module(body=[definition], type_ignores=[]), str(dependency), "exec"), namespace)
    for architecture in ("win-arm64", "win-x64", "win-x86"):
        path = Path(namespace["interop_dll_path"](architecture))
        assert path.is_dir()
        if architecture != "win-x64":
            assert list(path.glob("*.dll")) == []


def test_upstream_license_hash_and_provenance(tmp_path, monkeypatch):
    payload = b"Fixture permission notice\n"
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(builder, "UPSTREAM_LICENSES", {("example", "1.0"): {
        "repository": "official/example", "ref": "v1.0", "commit": "fixture", "filename": "LICENSE", "sha256": digest}})
    cache = tmp_path / "cache/upstream-licenses"
    cache.mkdir(parents=True)
    (cache / "example-1.0-LICENSE").write_bytes(payload)
    record = {"name": "example", "version": "1.0", "license_files": []}
    downloaded = builder.download_upstream_licenses([record], cache.parent, offline=True)
    stage = tmp_path / "stage"
    paths = builder.add_upstream_licenses(stage, [record], downloaded)
    assert record["license_files"] == paths
    assert (stage / paths[0]).read_bytes() == payload
    assert record["license_provenance"][0]["sha256"] == digest
    assert record["license_provenance"][0]["url"].endswith("/official/example/fixture/LICENSE")
    (cache / "example-1.0-LICENSE").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="SHA256 upstream license"):
        builder.download_upstream_licenses([record], cache.parent, offline=True)


@pytest.mark.parametrize("native", [False, True])
def test_proxy_tools_only_fallback_is_hash_checked_pure_python(tmp_path, monkeypatch, native):
    cache = tmp_path / "sources"
    cache.mkdir()
    source_archive = cache / "proxy_tools-0.1.0.tar.gz"
    with tarfile.open(source_archive, "w:gz") as archive:
        item = tarfile.TarInfo("proxy_tools-0.1.0/setup.py")
        content = b"# Pure Python build fixture\n"
        item.size = len(content)
        archive.addfile(item, io.BytesIO(content))
    digest = builder.sha256(source_archive)
    monkeypatch.setattr(builder, "PROXY_TOOLS_SHA256", digest)
    source = {"filename": source_archive.name, "packagetype": "sdist", "digests": {"sha256": digest},
              "url": "https://files.pythonhosted.org/proxy-fixture.tar.gz"}
    (cache / "proxy-tools-0.1.0.json").write_text(json.dumps({"urls": [source]}))

    def build(command, **kwargs):
        assert "--no-deps" in command and "--no-index" in command and "--no-build-isolation" in command
        output = Path(command[command.index("--wheel-dir") + 1])
        wheel_path = make_wheel(output, name="proxy_tools", version="0.1.0")
        with zipfile.ZipFile(wheel_path, "a") as wheel:
            wheel.writestr("proxy_tools-0.1.0.dist-info/WHEEL", "Root-Is-Purelib: true\nTag: py3-none-any\n")
            if native:
                wheel.writestr("proxy_tools/native.dll", b"native")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(builder.subprocess, "run", build)
    if native:
        with pytest.raises(ValueError, match="только чистый Python"):
            builder._build_proxy_tools(tmp_path, offline=True)
        assert list(tmp_path.glob("*.whl")) == []
    else:
        info = builder._build_proxy_tools(tmp_path, offline=True)
        pypi = tmp_path / "verify" / "pypi"
        pypi.mkdir(parents=True)
        (pypi / "proxy-tools-0.1.0.json").write_text(json.dumps({"urls": [source]}))
        record = builder.verify_wheel(info, pypi.parent, offline=True)
        assert record["source_sha256"] == digest
        assert record["kind"] == "local-pure-python-wheel"
        assert record["sha256"] == builder.sha256(info["path"])
