from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse

from services.hsi.formats import archive_session
from shared.paths import HSI_DIR, RECORDINGS_DIR
from tis_camera.raw_stream import read_raw_metadata

router = APIRouter()


def _output_dirs(request: Request | None) -> tuple[Path, Path]:
    settings = getattr(request.app.state, "output_settings", None) if request else None
    return (settings.recordings_dir, settings.hsi_dir) if settings else (RECORDINGS_DIR, HSI_DIR)


def _safe_data_path(path: str, request: Request | None = None) -> Path:
    candidate = Path(path).resolve()
    data_root = RECORDINGS_DIR.parent.resolve()
    roots = (data_root, *_output_dirs(request))
    if not any(candidate.is_relative_to(root.resolve()) for root in roots):
        raise HTTPException(status_code=400, detail="Path outside data directory")
    if not candidate.exists():
        raise HTTPException(status_code=404, detail="File not found")
    return candidate


@router.get("/recordings")
def list_recording_files(request: Request):
    recordings_dir, _ = _output_dirs(request)
    files = []
    if recordings_dir.is_dir():
        for path in sorted(recordings_dir.iterdir()):
            suffix = path.suffix.lower()
            is_raw = suffix == ".raw"
            is_mkv = suffix == ".mkv" and path.is_file() and path.stat().st_size > 0
            if is_raw:
                try:
                    read_raw_metadata(path)
                except (OSError, ValueError):
                    continue
            if is_raw or is_mkv:
                # The capture publishes its build parameters after closing the recording.
                if not path.with_name(f"{path.stem}_build_params.json").is_file():
                    continue
            if is_raw or is_mkv or suffix in {".avi", ".mp4"} or path.name.endswith("_frames"):
                files.append(
                    {
                        "name": path.name,
                        "path": str(path),
                        "size_bytes": path.stat().st_size if path.is_file() else None,
                    }
                )
    return {"files": files}


def _modified_at(path: Path) -> str:
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat()


@router.get("/hsi")
def list_hsi_files(request: Request):
    _, hsi_dir = _output_dirs(request)
    files = []
    seen_ids: set[str] = set()
    if not hsi_dir.is_dir():
        return {"files": files}

    for path in sorted(hsi_dir.iterdir()):
        if not path.is_file():
            continue

        suffix = path.suffix.lower()
        if suffix in {".tiff", ".tif", ".npy", ".mat"}:
            files.append(
                {
                    "name": path.name,
                    "path": str(path),
                    "hsi_id": path.stem,
                    "format": "tiff" if suffix in {".tiff", ".tif"} else suffix.lstrip("."),
                    "hdr_path": None,
                    **archive_session(path),
                    "size_bytes": path.stat().st_size,
                    "modified_at": _modified_at(path),
                }
            )
            seen_ids.add(path.stem)
        elif suffix == ".dat":
            hdr_path = path.with_suffix(".hdr")
            hsi_id = path.stem
            if hsi_id in seen_ids:
                continue
            files.append(
                {
                    "name": f"{path.name} + {hdr_path.name}" if hdr_path.is_file() else path.name,
                    "path": str(path),
                    "hsi_id": hsi_id,
                    "format": "envi",
                    "hdr_path": str(hdr_path) if hdr_path.is_file() else None,
                    **archive_session(path),
                    "size_bytes": path.stat().st_size,
                    "modified_at": _modified_at(path),
                }
            )
            seen_ids.add(hsi_id)

    return {"files": files}


@router.get("/download")
def download_file(path: str, request: Request):
    file_path = _safe_data_path(path, request)
    return FileResponse(file_path, filename=file_path.name)
