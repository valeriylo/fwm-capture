#!/usr/bin/env python3
"""Stage an application-local Windows runtime without executing Windows binaries.

Run with the build environment's Python (which supplies pip and packaging).
Runtime dependencies are vendored from official, hash-checked PyPI wheels.
"""
from __future__ import annotations

import argparse
import base64
from collections import deque
from email.parser import BytesParser
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import quote
from urllib.request import urlopen
import zipfile

from packaging.requirements import Requirement
from packaging.tags import compatible_tags, cpython_tags
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version


ROOT = Path(__file__).resolve().parents[1]
PYTHON_VERSION = "3.10.11"
PYTHON_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"
# Published messageDigest in the Python.org .sigstore record, checked 2026-10-09.
PYTHON_SHA256 = "608619f8619075629c9c69f361352a0da6ed7e62f83a0e19c63e0ea32eb7629d"
# pywebview requires this pure-Python package, whose publisher supplies only sdist.
PROXY_TOOLS_VERSION = "0.1.0"
PROXY_TOOLS_SHA256 = "ccb3751f529c047e2d8a58440d86b205303cf0fe8146f784d1cbcd94f0a28010"
EXCLUDED = {"pyinstaller", "pyinstaller-hooks-contrib", "pytest"}
FOREIGN_PAYLOADS = (
    "site-packages/clr_loader/ffi/dlls/x86",
    "site-packages/webview/lib/runtimes/win-arm64",
    "site-packages/webview/lib/runtimes/win-x86",
    "site-packages/webview/lib/WebBrowserInterop.x86.dll",
)
ARCHITECTURE_MARKERS = tuple(
    f"site-packages/webview/lib/runtimes/{architecture}/native/CSBS-x64.txt"
    for architecture in ("win-arm64", "win-x86")
)
UPSTREAM_LICENSES = {
    ("clr-loader", "0.2.8"): {
        "repository": "pythonnet/clr-loader", "ref": "v0.2.8",
        "commit": "604264869e87ae3ff731c22f9c5eaa7de9d92257", "filename": "LICENSE",
        "sha256": "b00f9a4b112b44f91276ad8388ed470ad36668ff80f56f15e1e6981c85e6d23d",
    },
    ("pythonnet", "3.0.5"): {
        "repository": "pythonnet/pythonnet", "ref": "v3.0.5",
        "commit": "0826fc0bffb9aa6f91abae37f05e4b259c0ca94f", "filename": "LICENSE",
        "sha256": "e1dc3a6ff017a6800dc27a7220500f512b95fbcd996d38ebbbff85c693245369",
    },
    ("proxy-tools", "0.1.0"): {
        "repository": "jtushman/proxy_tools", "ref": "source-identical commit (upstream has no tags)",
        "commit": "db43f1e35d4f90a65c5a4d56d9e9af88212ec6e6", "filename": "LICENSE.txt",
        "sha256": "a428fb8a2e762af3eb0a6edbbb88e9b42ccfee80fd9b423958bcacf9b9abbfe4",
        "source_match": {
            "setup.py": "2bb5e8e3c91a5cc5768310b67c2da6c7e5942f8d348402b5e9cee2fcce558b5b",
            "proxy_tools/__init__.py": "d1539d95e1a713c068ca81d42e047b2c76568964cf277596d4e19efb22f476be",
        },
    },
}
TARGET_ENV = {
    "implementation_name": "cpython", "implementation_version": PYTHON_VERSION,
    "os_name": "nt", "platform_machine": "AMD64", "platform_release": "10",
    "platform_system": "Windows", "platform_version": "10.0",
    "python_full_version": PYTHON_VERSION, "python_version": "3.10", "sys_platform": "win32",
}
TARGET_TAGS = set(cpython_tags((3, 10), abis=["cp310"], platforms=["win_amd64"]))
TARGET_TAGS.update(compatible_tags((3, 10), interpreter="cp310", platforms=["win_amd64"]))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fetch(url: str, path: Path, *, offline: bool = False) -> None:
    if path.is_file():
        return
    if offline:
        raise ValueError(f"Отсутствует файл offline-кэша: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".download-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as output, urlopen(url, timeout=60) as source:
            shutil.copyfileobj(source, output)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def python_archive(cache_dir: Path, *, offline: bool = False) -> tuple[Path, dict]:
    signature = cache_dir / "python-embed.sigstore.json"
    _fetch(PYTHON_URL + ".sigstore", signature, offline=offline)
    record = json.loads(signature.read_text(encoding="utf-8"))
    digest = record["messageSignature"]["messageDigest"]
    if (digest.get("algorithm") != "SHA2_256"
            or base64.b64decode(digest["digest"], validate=True).hex() != PYTHON_SHA256):
        raise ValueError("Опубликованный digest Python.org не совпадает с закреплённым SHA256")
    archive = cache_dir / PYTHON_URL.rsplit("/", 1)[1]
    _fetch(PYTHON_URL, archive, offline=offline)
    if sha256(archive) != PYTHON_SHA256:
        raise ValueError("SHA256 Windows Python не совпадает с опубликованным digest")
    return archive, {"version": PYTHON_VERSION, "url": PYTHON_URL, "sha256": PYTHON_SHA256,
                     "sha256_source": PYTHON_URL + ".sigstore"}


def read_requirements(path: Path) -> list[Requirement]:
    requirements = []
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.partition("#")[0].strip()
        if not line:
            continue
        requirement = Requirement(line)
        if requirement.url:
            raise ValueError("Portable runtime принимает только пакеты официального PyPI")
        if canonicalize_name(requirement.name) not in EXCLUDED and applies(requirement, set()):
            requirements.append(requirement)
    if not requirements:
        raise ValueError("Список runtime-зависимостей пуст")
    return requirements


def applies(requirement: Requirement, extras: set[str]) -> bool:
    return requirement.marker is None or any(
        requirement.marker.evaluate({**TARGET_ENV, "extra": extra}) for extra in {"", *extras})


def wheel_info(path: Path) -> dict:
    name, version, _, tags = parse_wheel_filename(path.name)
    if not tags.intersection(TARGET_TAGS):
        raise ValueError(f"Wheel не поддерживает Windows x64 / CPython 3.10: {path.name}")
    with zipfile.ZipFile(path) as archive:
        metadata_paths = [item for item in archive.namelist() if item.endswith(".dist-info/METADATA")]
        if len(metadata_paths) != 1:
            raise ValueError(f"Недопустимые METADATA wheel: {path.name}")
        metadata = BytesParser().parsebytes(archive.read(metadata_paths[0]))
    if canonicalize_name(metadata["Name"]) != name or Version(metadata["Version"]) != version:
        raise ValueError(f"Имя/version METADATA не совпадают с wheel: {path.name}")
    requires_python = metadata.get("Requires-Python")
    if requires_python:
        from packaging.specifiers import SpecifierSet

        if not SpecifierSet(requires_python).contains(PYTHON_VERSION, prereleases=True):
            raise ValueError(f"Wheel требует другую версию Python: {path.name}")
    return {"name": name, "version": version, "path": path,
            "dist_info": metadata_paths[0].split("/", 1)[0],
            "dependencies": [Requirement(value) for value in metadata.get_all("Requires-Dist", [])],
            "license": metadata.get("License-Expression") or metadata.get("License") or ""}


def _dependency_graph(roots: list[Requirement], selected: dict[str, dict]) -> dict[str, list[Requirement]]:
    constraints: dict[str, list[Requirement]] = {}
    extras: dict[str, set[str]] = {}
    queue = deque(roots)
    visited: dict[str, set[str]] = {}
    seen = set()
    while queue:
        requirement = queue.popleft()
        name = canonicalize_name(requirement.name)
        if requirement.url:
            raise ValueError(f"URL dependency не допускается: {name}")
        if name in EXCLUDED:
            continue
        key = (name, str(requirement))
        if key not in seen:
            constraints.setdefault(name, []).append(requirement)
            seen.add(key)
        extras.setdefault(name, set()).update(requirement.extras)
        if name not in selected or visited.get(name) == extras[name]:
            continue
        visited[name] = set(extras[name])
        queue.extend(dependency for dependency in selected[name]["dependencies"] if applies(dependency, extras[name]))
    return constraints


def _satisfies(info: dict, requirements: list[Requirement]) -> bool:
    return all(item.specifier.contains(info["version"], prereleases=True) for item in requirements)


def _build_proxy_tools(directory: Path, *, offline: bool) -> dict:
    cache = directory / "sources"
    metadata_path = cache / "proxy-tools-0.1.0.json"
    metadata_url = f"https://pypi.org/pypi/proxy-tools/{PROXY_TOOLS_VERSION}/json"
    _fetch(metadata_url, metadata_path, offline=offline)
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    source = next((item for item in metadata["urls"]
                   if item["filename"] == "proxy_tools-0.1.0.tar.gz" and item["packagetype"] == "sdist"), None)
    if source is None or source["digests"]["sha256"] != PROXY_TOOLS_SHA256:
        raise ValueError("Официальный source proxy-tools не совпадает с проверенным SHA256")
    archive_path = cache / source["filename"]
    _fetch(source["url"], archive_path, offline=offline)
    if sha256(archive_path) != PROXY_TOOLS_SHA256:
        raise ValueError("SHA256 source proxy-tools не совпадает с PyPI")
    print("Building pure-Python wheel from verified proxy-tools 0.1.0 source", flush=True)
    with tempfile.TemporaryDirectory(prefix=".proxy-build-", dir=directory) as temporary_name:
        temporary = Path(temporary_name)
        with tarfile.open(archive_path) as archive:
            entries = list(archive)
            for item in entries:
                safe_zip_path(zipfile.ZipInfo(item.name))
                if not (item.isfile() or item.isdir()) or not item.name.startswith("proxy_tools-0.1.0/") and item.name != "proxy_tools-0.1.0":
                    raise ValueError("Небезопасная запись source proxy-tools")
            for item in entries:
                destination = temporary.joinpath(*PurePosixPath(item.name).parts)
                if item.isdir():
                    destination.mkdir(parents=True, exist_ok=True)
                else:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    with archive.extractfile(item) as content, destination.open("wb") as output:
                        shutil.copyfileobj(content, output)
        source_dir = temporary / "proxy_tools-0.1.0"
        result = subprocess.run([
            sys.executable, "-m", "pip", "--isolated", "wheel", "--no-index", "--no-deps",
            "--no-build-isolation", "--disable-pip-version-check", "--wheel-dir", str(temporary), str(source_dir),
        ], capture_output=True, text=True)
        if result.returncode:
            raise ValueError(f"Не удалось собрать pure-Python proxy-tools:\n{result.stdout}\n{result.stderr}")
        built = list(temporary.glob("*.whl"))
        if len(built) != 1:
            raise ValueError("Сборка proxy-tools не предоставила один wheel")
        info = wheel_info(built[0])
        with zipfile.ZipFile(built[0]) as wheel:
            wheel_metadata = wheel.read(f"{info['dist_info']}/WHEEL").decode("utf-8")
            if "Root-Is-Purelib: true" not in wheel_metadata or any(
                    Path(name).suffix.casefold() in {".so", ".pyd", ".dll", ".exe", ".dylib"}
                    for name in wheel.namelist()):
                raise ValueError("Fallback proxy-tools разрешает только чистый Python")
        destination = directory / built[0].name
        shutil.copy2(built[0], destination)
        provenance = {"kind": "local-pure-python-wheel", "source_filename": source["filename"],
                      "source_url": source["url"], "source_sha256": PROXY_TOOLS_SHA256,
                      "source_sha256_source": metadata_url, "wheel_sha256": sha256(destination)}
        destination.with_suffix(".whl.source.json").write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
        return wheel_info(destination)


def _select_wheel(name: str, requirements: list[Requirement], directory: Path, *, offline: bool) -> dict:
    def available():
        candidates = []
        for path in directory.glob("*.whl"):
            wheel_name, _, _, tags = parse_wheel_filename(path.name)
            if wheel_name == name and tags.intersection(TARGET_TAGS):
                info = wheel_info(path)
                if _satisfies(info, requirements):
                    candidates.append(info)
        return max(candidates, key=lambda item: item["version"]) if candidates else None

    found = available()
    if found is not None:
        return found
    if name == "proxy-tools" and all(item.specifier.contains(PROXY_TOOLS_VERSION) for item in requirements):
        return _build_proxy_tools(directory, offline=offline)
    if offline:
        raise ValueError(f"В offline-кэше нет совместимого wheel: {name}")
    specifiers = sorted({str(item.specifier) for item in requirements if str(item.specifier)})
    requirement = name + ",".join(specifiers)
    print(f"Downloading Windows wheel: {requirement}", flush=True)
    result = subprocess.run([
        sys.executable, "-m", "pip", "--isolated", "download", "--disable-pip-version-check",
        "--no-input", "--progress-bar", "off", "--index-url", "https://pypi.org/simple",
        "--only-binary=:all:", "--no-deps", "--platform", "win_amd64", "--implementation", "cp",
        "--python-version", PYTHON_VERSION, "--abi", "cp310", "--dest", str(directory), requirement,
    ], capture_output=True, text=True)
    if result.returncode:
        raise ValueError(f"Не удалось скачать wheel {requirement}:\n{result.stdout}\n{result.stderr}")
    found = available()
    if found is None:
        raise ValueError(f"pip не предоставил подходящий wheel: {name}")
    return found


def resolve_wheels(roots: list[Requirement], directory: Path, *, offline: bool = False) -> list[dict]:
    directory.mkdir(parents=True, exist_ok=True)
    selected: dict[str, dict] = {}
    # Recompute the graph after changing a version, so old dependency edges
    # cannot retain packages or constraints from the replaced wheel.
    for _ in range(128):
        graph = _dependency_graph(roots, selected)
        pending = [name for name, constraints in graph.items()
                   if name not in selected or not _satisfies(selected[name], constraints)]
        if not pending:
            return [selected[name] for name in sorted(graph)]
        for name in pending:
            selected[name] = _select_wheel(name, graph[name], directory, offline=offline)
    raise ValueError("Не удалось стабилизировать зависимости Windows runtime")


def verify_wheel(info: dict, cache_dir: Path, *, offline: bool = False) -> dict:
    metadata_path = cache_dir / "pypi" / f"{info['name']}-{info['version']}.json"
    url = f"https://pypi.org/pypi/{quote(info['name'])}/{quote(str(info['version']))}/json"
    _fetch(url, metadata_path, offline=offline)
    release = json.loads(metadata_path.read_text(encoding="utf-8"))
    file = next((item for item in release["urls"] if item["filename"] == info["path"].name), None)
    if info["name"] == "proxy-tools" and str(info["version"]) == PROXY_TOOLS_VERSION and file is None:
        provenance = json.loads(info["path"].with_suffix(".whl.source.json").read_text(encoding="utf-8"))
        source = next((item for item in release["urls"] if item["filename"] == provenance["source_filename"]), None)
        if (source is None or source.get("packagetype") != "sdist"
                or source["digests"]["sha256"] != PROXY_TOOLS_SHA256
                or provenance["source_sha256"] != PROXY_TOOLS_SHA256
                or source["url"] != provenance["source_url"]
                or sha256(info["path"]) != provenance["wheel_sha256"]):
            raise ValueError("Source или SHA256 локального wheel proxy-tools изменены")
        return {"name": info["name"], "version": str(info["version"]), "wheel": info["path"].name,
                "sha256": provenance["wheel_sha256"], "license": info["license"], **provenance}
    if file is None or file.get("packagetype") != "bdist_wheel":
        raise ValueError(f"Wheel отсутствует в официальном PyPI release: {info['path'].name}")
    digest = sha256(info["path"])
    if digest != file["digests"]["sha256"]:
        raise ValueError(f"SHA256 wheel не совпадает с PyPI: {info['path'].name}")
    return {"name": info["name"], "version": str(info["version"]), "wheel": info["path"].name,
            "url": file["url"], "sha256": digest, "sha256_source": url, "license": info["license"]}


def safe_zip_path(item: zipfile.ZipInfo) -> PurePosixPath:
    name = item.filename.rstrip("/")
    parts = name.split("/")
    if (not name or name.startswith("/") or "\\" in name or ":" in name
            or any(part in {"", ".", ".."} for part in parts)
            or stat.S_IFMT(item.external_attr >> 16) == stat.S_IFLNK):
        raise ValueError(f"Небезопасный путь ZIP: {item.filename}")
    return PurePosixPath(name)


def wheel_destination(member: PurePosixPath) -> PurePosixPath:
    parts = member.parts
    if not parts[0].endswith(".data"):
        return PurePosixPath("site-packages") / member
    if len(parts) < 3:
        raise ValueError(f"Недопустимая wheel data entry: {member}")
    scheme, tail = parts[1], PurePosixPath(*parts[2:])
    prefixes = {"purelib": "site-packages", "platlib": "site-packages", "data": ".",
                "scripts": "runtime/Scripts", "headers": "runtime/Include"}
    if scheme not in prefixes:
        raise ValueError(f"Неподдерживаемая wheel data scheme: {scheme}")
    return PurePosixPath(prefixes[scheme]) / tail


def extract_archive(archive_path: Path, stage: Path, *, wheel: bool = False) -> None:
    with zipfile.ZipFile(archive_path) as archive:
        entries = [(item, safe_zip_path(item)) for item in archive.infolist()]
        seen = {}
        for item, member in entries:
            if item.is_dir():
                continue
            relative = wheel_destination(member) if wheel else PurePosixPath("runtime") / member
            key = str(relative).casefold()
            if key in seen and seen[key] != str(relative):
                raise ValueError(f"Case-insensitive collision ZIP: {relative}")
            seen[key] = str(relative)
            destination = stage.joinpath(*relative.parts)
            content = archive.read(item)
            if destination.exists():
                if not destination.is_file() or destination.read_bytes() != content:
                    raise ValueError(f"Конфликт файлов runtime: {relative}")
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)


def _collect_licenses(info: dict, stage: Path) -> list[str]:
    paths = []
    with zipfile.ZipFile(info["path"]) as archive:
        for item in archive.infolist():
            member = safe_zip_path(item)
            if item.is_dir() or not any(token in member.name.casefold() for token in ("license", "copying", "notice")):
                continue
            relative = PurePosixPath("licenses") / f"{info['name']}-{info['version']}" / member
            destination = stage.joinpath(*relative.parts)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(item))
            paths.append(str(relative))
    return paths


def download_upstream_licenses(wheel_records: list[dict], cache_dir: Path, *, offline: bool = False) -> list[dict]:
    licenses = []
    for record in wheel_records:
        name, version = record["name"], record["version"]
        specification = UPSTREAM_LICENSES.get((name, version))
        if specification is None:
            continue
        url = (f"https://raw.githubusercontent.com/{specification['repository']}/"
               f"{specification['commit']}/{specification['filename']}")
        path = cache_dir / "upstream-licenses" / f"{name}-{version}-{specification['filename']}"
        _fetch(url, path, offline=offline)
        if sha256(path) != specification["sha256"]:
            raise ValueError(f"SHA256 upstream license изменён: {name}")
        licenses.append({"name": name, "version": version, "url": url, "path": path, **specification})
    return licenses


def add_upstream_licenses(stage: Path, wheel_records: list[dict], licenses: list[dict]) -> list[str]:
    paths = []
    for license in licenses:
        record = next(item for item in wheel_records
                      if (item["name"], item["version"]) == (license["name"], license["version"]))
        relative = f"licenses/{license['name']}-{license['version']}/UPSTREAM-{license['filename']}"
        destination = stage / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(license["path"], destination)
        record.setdefault("license_files", []).append(relative)
        record.setdefault("license_provenance", []).append({
            **{key: value for key, value in license.items() if key not in {"name", "version", "path"}},
            "path": relative,
        })
        paths.append(relative)
    return paths


def prune_foreign_payloads(stage: Path) -> list[str]:
    removed = []
    for relative in FOREIGN_PAYLOADS:
        path = stage / relative
        if path.is_symlink():
            raise ValueError(f"Symlink не допускается в payload: {relative}")
        if path.is_dir():
            shutil.rmtree(path)
            removed.append(relative)
        elif path.is_file():
            path.unlink()
            removed.append(relative)
    # pywebview 6.1 probes all architecture directories while importing its
    # Windows renderer. Keep inert directories, without foreign DLLs, in NSIS/ZIP.
    if (stage / "site-packages/webview/lib/runtimes/win-x64/native").is_dir():
        for relative in ARCHITECTURE_MARKERS:
            path = stage / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("CSBS includes only x64 WebView2Loader.dll.\n", encoding="utf-8")
    return removed


def write_manifest(stage: Path, manifest: dict) -> dict:
    files = []
    for path in sorted(stage.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"Symlink не допускается в Windows payload: {path}")
        if path.is_file() and path.name not in {"build-manifest.json", "SHA256SUMS"}:
            files.append({"path": path.relative_to(stage).as_posix(), "size": path.stat().st_size,
                          "sha256": sha256(path)})
    manifest["files"] = files
    manifest_path = stage / "build-manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    sums = [f"{item['sha256']}  {item['path']}" for item in files]
    sums.append(f"{sha256(manifest_path)}  build-manifest.json")
    (stage / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")
    return manifest


def finalize_stage(stage: Path) -> dict:
    if stage.is_symlink() or not stage.is_dir():
        raise ValueError("Finalize требует существующий staging directory")
    manifest = json.loads((stage / "build-manifest.json").read_text(encoding="utf-8"))
    if manifest.get("target") != "Windows x64" or manifest.get("launcher_module") != "desktop.portable_bootstrap":
        raise ValueError("Finalize принимает только ранее собранный Windows payload CSBS")
    return write_manifest(stage, manifest)


def stage_application(root: Path, stage: Path, python_zip: Path, python_record: dict,
                      wheels: list[dict], wheel_records: list[dict], upstream_licenses: list[dict] | None = None) -> dict:
    if stage.exists() or stage.is_symlink():
        raise ValueError(f"Staging path уже существует; выберите новый, данные не удалены: {stage}")
    source_paths = [root / name for name in ("desktop", "services", "shared", "tis_camera",
                                            "frontend/dist", "data/calibration/default",
                                            "data/calibration/default_1x1", "data/calibration/default_2x2",
                                            "data/calibration/stage/CE5FB902E1A4F7.json", "calib.json")]
    for source in source_paths:
        if not source.exists():
            raise ValueError(f"Отсутствует source/resource сборки: {source}")
        if stage.resolve().is_relative_to(source.resolve()):
            raise ValueError("Staging path не должен находиться внутри исходных ресурсов")
    stage.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".csbs-stage-", dir=stage.parent))
    try:
        extract_archive(python_zip, temporary)
        for info in wheels:
            extract_archive(info["path"], temporary, wheel=True)
        excluded_foreign_payloads = prune_foreign_payloads(temporary)
        for source in source_paths:
            destination = temporary / "app" / source.relative_to(root)
            if source.is_dir():
                shutil.copytree(source, destination, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
        runtime = temporary / "runtime"
        for required in ("python.exe", "pythonw.exe", "python310.dll", "python310.zip"):
            if not (runtime / required).is_file():
                raise ValueError(f"В embedded Python отсутствует {required}")
        (runtime / "python310._pth").write_text("python310.zip\n.\n../site-packages\n../app\nimport site\n", encoding="utf-8")
        bootstrap = temporary / "app" / "desktop" / "portable_bootstrap.py"
        bootstrap.write_text(
            '"""Start CSBS with its application-local encoder."""\n'
            'from pathlib import Path\nimport os\nimport multiprocessing\n\n'
            'if __name__ == "__main__":\n'
            '    multiprocessing.freeze_support()\n'
            '    root = Path(__file__).resolve().parents[2]\n'
            '    encoders = list((root / "site-packages" / "imageio_ffmpeg" / "binaries").glob("*.exe"))\n'
            '    if len(encoders) != 1:\n'
            '        raise RuntimeError("Included FFmpeg is missing or ambiguous")\n'
            '    os.environ["IMAGEIO_FFMPEG_EXE"] = str(encoders[0])\n'
            '    from desktop.main import main\n'
            '    raise SystemExit(main())\n', encoding="utf-8")
        license_paths = []
        for info, record in zip(wheels, wheel_records):
            record["license_files"] = _collect_licenses(info, temporary)
            license_paths.extend(record["license_files"])
        license_paths.extend(add_upstream_licenses(temporary, wheel_records, upstream_licenses or []))
        python_license = runtime / "LICENSE.txt"
        if python_license.is_file():
            destination = temporary / "licenses" / "CPython" / "LICENSE.txt"
            destination.parent.mkdir(parents=True)
            shutil.copy2(python_license, destination)
            license_paths.append("licenses/CPython/LICENSE.txt")
        icon = root / "build" / "windows" / "CSBS.ico"
        if icon.is_file():
            shutil.copy2(icon, temporary / "CSBS.ico")
        manifest = {"target": "Windows x64", "python": python_record, "wheels": wheel_records,
                    "native_execution_verified": False, "launcher_module": "desktop.portable_bootstrap",
                    "license_files": license_paths, "excluded_foreign_payloads": excluded_foreign_payloads,
                    "architecture_directory_markers": [path for path in ARCHITECTURE_MARKERS if (temporary / path).is_file()]}
        write_manifest(temporary, manifest)
        # Never replace an existing build or user directory.
        if stage.exists() or stage.is_symlink():
            raise ValueError(f"Staging path появился во время сборки; сохранён без изменений: {stage}")
        temporary.rename(stage)
        return manifest
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requirements", type=Path, default=ROOT / "requirements-windows.txt")
    parser.add_argument("--wheel-dir", type=Path, default=ROOT / "build/windows-portable/wheels")
    parser.add_argument("--cache-dir", type=Path, default=ROOT / "build/windows-portable/downloads")
    parser.add_argument("--stage", type=Path, default=ROOT / "dist/windows-portable/CSBS")
    parser.add_argument("--offline", action="store_true", help="Require previously hash-checked download cache")
    parser.add_argument("--download-only", action="store_true")
    parser.add_argument("--finalize", action="store_true", help="Recompute manifest and hashes after adding the launcher")
    args = parser.parse_args()
    try:
        if args.finalize:
            manifest = finalize_stage(args.stage)
            print(f"Finalized {len(manifest['files'])} payload files: {args.stage}")
            return 0
        archive, python_record = python_archive(args.cache_dir, offline=args.offline)
        wheels = resolve_wheels(read_requirements(args.requirements), args.wheel_dir, offline=args.offline)
        records = [verify_wheel(item, args.cache_dir, offline=args.offline) for item in wheels]
        licenses = download_upstream_licenses(records, args.cache_dir, offline=args.offline)
        if not args.download_only:
            manifest = stage_application(ROOT, args.stage, archive, python_record, wheels, records, licenses)
            print(f"Staged {len(wheels)} Windows wheels, {len(manifest['files'])} files: {args.stage}")
        else:
            print(f"Verified {len(wheels)} Windows wheels and CPython {PYTHON_VERSION}")
        return 0
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        print(f"Windows staging failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
