"""One-archive export of a cube and everything it was made from (milestone 5).

``GET /hsi/{id}/export`` describes the parts and their sizes (``export_plan``);
``GET /hsi/{id}/export.zip`` streams the archive (``stream_zip``). Parts:

- ``cube``: the cube as built, and/or converted to the other format (TIFF or
  ENVI). Conversion writes into a temporary folder under ``data/exports`` that
  is removed when the download ends.
- ``raw``: the scan recording (the lossless frame folder when there is one,
  otherwise the recording file) with its sidecars. With these the cube can be
  built again.
- ``dark``: the dark recording with its sidecars.
- ``images``: the cube in natural colour and the scan's quick look, PNG.
- ``report``: one JSON with the review checks, capture and build parameters,
  the cube header and the session.

The archive is written as it is sent (ZIP, stored without compression: the
data does not compress well and the download starts at once). Nothing large
is held in memory: files go out in 1 MiB pieces.
"""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from services.hsi.formats import save_cube
from services.hsi.service import prefer_frames_folder
from shared.schemas.hsi import ExportPart, ExportPlan
from tis_camera.build_metadata import build_metadata_path_for_source

CHUNK_BYTES = 1 << 20
EXPORT_PARTS = ("cube", "raw", "dark", "images", "report")
_EXTENSION = {"tiff": ".tiff", "envi": ".dat"}


@dataclass
class ExportSources:
    """Files on disk that an export of one cube can draw on."""

    hsi_id: str
    cube_path: Path
    native_format: str  # "tiff" | "envi"
    cube_files: list[Path]
    converted_bytes: int  # estimated size of the cube in the other format
    raw: list[tuple[str, Path]] = field(default_factory=list)
    dark: list[tuple[str, Path]] = field(default_factory=list)
    quicklook: Path | None = None


def recording_files(source: str | Path | None) -> list[tuple[str, Path]]:
    """The files of one recording as (name inside the archive folder, path).

    Mono16 recordings keep lossless PNG frames next to the AVI; the build uses
    those (``prefer_frames_folder``), so they are what is exported.
    """

    if not source:
        return []
    data = prefer_frames_folder(Path(source))
    files: list[tuple[str, Path]] = []
    if data.is_dir():
        files += [(f"{data.name}/{item.relative_to(data).as_posix()}", item) for item in sorted(data.rglob("*")) if item.is_file()]
        stem = data.name.removesuffix("_frames")
    elif data.is_file():
        files.append((data.name, data))
        stem = data.stem
    else:
        return []
    for sidecar in (build_metadata_path_for_source(data), data.parent / f"{stem}_frame_times.json"):
        if sidecar.is_file():
            files.append((sidecar.name, sidecar))
    return files


def export_sources(hsi_id: str, path: Path, cube, *, job: dict | None, quicklook_job: dict | None) -> ExportSources:
    """Find the recording, dark and images behind a cube.

    The cube header's ``processing`` (written since milestone 5) is preferred;
    for older cubes the saved build job supplies the same paths.
    """

    metadata = cube.metadata or {}
    processing = metadata.get("processing") or {}
    params = (job or {}).get("params") or {}
    capture = metadata.get("capture_settings") or {}
    native = "envi" if path.suffix.lower() == ".dat" else "tiff"
    hdr = path.with_suffix(".hdr")
    cube_files = [path, *([hdr] if hdr.is_file() else [])]
    source = (processing.get("source_path") or params.get("source_path")
              or capture.get("hsi_source_path") or capture.get("source_video_path"))
    dark = (processing.get("dark") or {}).get("path") or params.get("dark_current_path")
    quicklook = None
    if quicklook_job and (quicklook_job.get("quicklook") or {}).get("image_path"):
        candidate = Path(quicklook_job["quicklook"]["image_path"])
        quicklook = candidate if candidate.is_file() else None
    data = getattr(cube, "data", None)
    converted = int(data.nbytes) if data is not None else sum(item.stat().st_size for item in cube_files)
    return ExportSources(
        hsi_id=hsi_id,
        cube_path=path,
        native_format=native,
        cube_files=cube_files,
        converted_bytes=converted + (hdr.stat().st_size if hdr.is_file() else 0),
        raw=recording_files(source),
        dark=recording_files(dark),
        quicklook=quicklook,
    )


def _total(files: list[tuple[str, Path]]) -> int:
    return sum(item.stat().st_size for _, item in files)


def export_plan(sources: ExportSources) -> ExportPlan:
    native_size = sum(item.stat().st_size for item in sources.cube_files)
    other = "tiff" if sources.native_format == "envi" else "envi"
    return ExportPlan(
        hsi_id=sources.hsi_id,
        native_format=sources.native_format,
        cube_sizes={sources.native_format: native_size, other: sources.converted_bytes},
        parts=[
            ExportPart(id="cube", available=True, size_bytes=native_size, files=len(sources.cube_files)),
            ExportPart(id="raw", available=bool(sources.raw), size_bytes=_total(sources.raw) if sources.raw else None,
                       files=len(sources.raw), reason=None if sources.raw else "запись скана не найдена"),
            ExportPart(id="dark", available=bool(sources.dark), size_bytes=_total(sources.dark) if sources.dark else None,
                       files=len(sources.dark), reason=None if sources.dark else "куб собран без тёмного кадра"),
            ExportPart(id="images", available=True, size_bytes=None, files=1 + (sources.quicklook is not None)),
            ExportPart(id="report", available=True, size_bytes=None, files=1),
        ],
    )


# --- streaming ZIP -----------------------------------------------------------


class _Sink(io.RawIOBase):
    """Write-only stream that collects what ``zipfile`` writes until taken.

    It does not seek, so ``zipfile`` writes each entry's sizes after its data
    (data descriptors), which is what lets the archive be sent while written.
    """

    def __init__(self) -> None:
        self._parts: list[bytes] = []
        self._offset = 0

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        chunk = bytes(data)
        self._parts.append(chunk)
        self._offset += len(chunk)
        return len(chunk)

    def tell(self) -> int:
        return self._offset

    def take(self) -> bytes:
        data = b"".join(self._parts)
        self._parts.clear()
        return data


@dataclass
class ZipEntry:
    name: str
    path: Path | None = None
    data: bytes | None = None


def _readme(sources: ExportSources, parts: set[str], formats: list[str], now: datetime) -> str:
    lines = [f"Куб {sources.hsi_id}, выгружен {now.strftime('%d.%m.%Y %H:%M')}.", ""]
    if "cube" in parts:
        for fmt in formats:
            if fmt == "envi":
                lines.append("cube_envi/   куб ENVI: .dat (BIP, little-endian) и .hdr с длинами волн")
            else:
                lines.append("cube_tiff/   куб TIFF (каналы по страницам) и .hdr с длинами волн")
        lines.append("             оценка КСЯ хранится как uint16 = R × 10 000 (поле «reflectance scale factor» в .hdr)")
    if "raw" in parts and sources.raw:
        lines.append("raw/         запись скана и её параметры (*_build_params.json, *_frame_times.json):")
        lines.append("             по ним куб можно собрать заново")
    if "dark" in parts and sources.dark:
        lines.append("dark/        тёмный кадр (крышка на объективе) с теми же настройками")
    if "images" in parts:
        lines.append("images/      куб в естественном цвете и быстрый просмотр скана, PNG")
    if "report" in parts:
        lines.append("report.json  проверки, параметры съёмки и сборки, заголовок куба, сессия")
    return "\n".join(lines) + "\n"


def _entries(
    sources: ExportSources,
    parts: set[str],
    cube_format: str,
    *,
    load_cube: Callable[[], object],
    render_rgb: Callable[[], bytes],
    report: Callable[[], dict],
    workdir: Path,
) -> Iterator[ZipEntry]:
    root = sources.hsi_id
    formats = ["tiff", "envi"] if cube_format == "both" else [cube_format]
    now = datetime.now().astimezone()
    yield ZipEntry(f"{root}/README.txt", data=_readme(sources, parts, formats, now).encode("utf-8"))
    if "report" in parts:
        text = json.dumps(report(), ensure_ascii=False, indent=2, default=str)
        yield ZipEntry(f"{root}/report.json", data=text.encode("utf-8"))
    if "images" in parts:
        yield ZipEntry(f"{root}/images/{sources.hsi_id}_natural.png", data=render_rgb())
        if sources.quicklook is not None:
            yield ZipEntry(f"{root}/images/{sources.quicklook.name}", path=sources.quicklook)
    if "cube" in parts:
        for fmt in formats:
            if fmt == sources.native_format:
                for item in sources.cube_files:
                    yield ZipEntry(f"{root}/cube_{fmt}/{item.name}", path=item)
            else:
                written = save_cube(workdir / f"{sources.hsi_id}{_EXTENSION[fmt]}", load_cube())
                for item in written:
                    yield ZipEntry(f"{root}/cube_{fmt}/{item.name}", path=item)
    if "raw" in parts:
        for name, item in sources.raw:
            yield ZipEntry(f"{root}/raw/{name}", path=item)
    if "dark" in parts:
        for name, item in sources.dark:
            yield ZipEntry(f"{root}/dark/{name}", path=item)


def stream_zip(
    sources: ExportSources,
    parts: set[str],
    cube_format: str,
    *,
    load_cube: Callable[[], object],
    render_rgb: Callable[[], bytes],
    report: Callable[[], dict],
    temp_root: Path,
) -> Iterator[bytes]:
    """Yield the archive piece by piece. Generated content is made when reached."""

    temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="export_", dir=temp_root, ignore_cleanup_errors=True) as workdir:
        sink = _Sink()
        with zipfile.ZipFile(sink, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
            for entry in _entries(sources, parts, cube_format, load_cube=load_cube, render_rgb=render_rgb,
                                  report=report, workdir=Path(workdir)):
                if entry.path is not None:
                    info = zipfile.ZipInfo.from_file(entry.path, entry.name)
                    info.compress_type = zipfile.ZIP_STORED
                    with entry.path.open("rb") as source, archive.open(info, "w") as target:
                        while chunk := source.read(CHUNK_BYTES):
                            target.write(chunk)
                            yield sink.take()
                else:
                    info = zipfile.ZipInfo(entry.name, date_time=datetime.now().timetuple()[:6])
                    archive.writestr(info, entry.data or b"")
                yield sink.take()
        yield sink.take()
