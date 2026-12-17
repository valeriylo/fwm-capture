from __future__ import annotations

import json
import math
import os
import re
import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import tifffile

from services.hsi.cube import HsiCube


_ENVI_DTYPES = {
    1: np.dtype("uint8"),
    2: np.dtype("int16"),
    3: np.dtype("int32"),
    4: np.dtype("float32"),
    5: np.dtype("float64"),
    6: np.dtype("complex64"),
    9: np.dtype("complex128"),
    12: np.dtype("uint16"),
    13: np.dtype("uint32"),
    14: np.dtype("int64"),
    15: np.dtype("uint64"),
}
_ENVI_CODES = {dtype.name: code for code, dtype in _ENVI_DTYPES.items()}
_TIFF_SUFFIXES = {".tif", ".tiff"}
_RAW_SUFFIXES = {".dat", ".raw"}


def _brace_balance(value: str) -> int:
    depth = 0
    quote = None
    escaped = False
    for char in value:
        if escaped:
            escaped = False
        elif char == "\\" and quote is not None:
            escaped = True
        elif quote is not None:
            if char == quote:
                quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth < 0:
                raise ValueError("Unexpected closing brace in ENVI header")
    return depth


def _read_header(path: Path) -> dict[str, Any]:
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if not lines or lines[0].strip().upper() != "ENVI":
        raise ValueError(f"Not an ENVI header: {path}")
    fields: dict[str, Any] = {}
    pending = ""
    for line in lines[1:]:
        stripped = line.strip()
        if not stripped or stripped.startswith(";"):
            continue
        pending = f"{pending}\n{stripped}" if pending else stripped
        if "=" not in pending:
            raise ValueError(f"Invalid ENVI header field: {pending}")
        key, value = pending.split("=", 1)
        if _brace_balance(value):
            continue
        key = re.sub(r"\s+", "_", key.strip().lower())
        if key in fields:
            raise ValueError(f"Duplicate ENVI header field: {key}")
        value = value.strip()
        fields[key] = value
        pending = ""
    if pending:
        raise ValueError("Unterminated field in ENVI header")
    for key in ("samples", "lines", "bands", "header_offset", "data_type", "byte_order"):
        if key in fields:
            try:
                fields[key] = int(fields[key])
            except ValueError as exc:
                raise ValueError(f"ENVI {key} must be an integer") from exc
    if "wavelength" in fields:
        fields["wavelengths"] = _wavelengths(fields.pop("wavelength"))
    if "csbs_metadata" in fields:
        extra = json.loads(fields.pop("csbs_metadata"))
        if not isinstance(extra, dict):
            raise ValueError("CSBS metadata in ENVI header must be a JSON object")
        # Dimensions and storage fields describe the file and take precedence.
        fields = {**extra, **fields}
    return fields


def _wavelengths(value: Any) -> list[float]:
    if value is None:
        return []
    if isinstance(value, str):
        value = value.strip().strip("{}").strip()
        value = [part.strip() for part in value.split(",")] if value else []
    if not isinstance(value, (list, tuple, np.ndarray)):
        raise ValueError("HSI wavelengths must be a list")
    try:
        return [float(part) for part in value]
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid number in HSI wavelengths") from exc


def _find_metadata(path: Path) -> Path | None:
    candidates = (
        path.with_suffix(".hdr"),
        Path(f"{path}.hdr"),
        path.with_name(f"{path.stem}_metadata.hdr"),
        path.with_name(f"{path.stem}_metadata.json"),
    )
    return next((candidate for candidate in candidates if candidate.is_file()), None)


def _read_metadata(path: Path) -> dict[str, Any]:
    if path.suffix.lower() == ".hdr":
        return _read_header(path)
    if path.suffix.lower() == ".json":
        metadata = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(metadata, dict):
            raise ValueError("HSI metadata JSON must contain an object")
        return metadata
    raise ValueError(f"Unsupported HSI metadata extension: {path.suffix}")


@lru_cache(maxsize=512)
def _session_fields(sidecar: Path, mtime_ns: int, size: int) -> dict[str, str]:
    """Cache only the archive labels. Never retain the telemetry or white mask."""
    acquisition = _read_metadata(sidecar).get("acquisition")
    if not isinstance(acquisition, dict):
        return {}
    return {key: acquisition[key] for key in ("session_id", "camera_start_timestamp")
            if isinstance(acquisition.get(key), str)}


def archive_session(path: Path) -> dict[str, str]:
    """Group built cubes without reading raster data or failing on old/damaged headers."""
    try:
        sidecar = _find_metadata(path)
        if sidecar is not None:
            stat = sidecar.stat()
            if stat.st_size <= 2 * 1024 * 1024:
                return _session_fields(sidecar, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError, RecursionError):
        pass
    return {}


def _validate_shape(data: np.ndarray, metadata: dict[str, Any]) -> None:
    for axis, key in enumerate(("lines", "samples", "bands")):
        if key in metadata and int(metadata[key]) != data.shape[axis]:
            raise ValueError(f"HSI {key} in metadata does not match the image dimensions")


def _load_tiff(path: Path) -> tuple[np.ndarray, dict[str, Any]]:
    with tifffile.TiffFile(path) as image:
        if len(image.series) != 1:
            raise ValueError("HSI TIFF must contain one image series")
        series = image.series[0]
        axes = series.axes
        if len(axes) not in {2, 3} or axes.count("Y") != 1 or axes.count("X") != 1:
            raise ValueError(f"Unsupported HSI TIFF axes: {axes}")
        bands_axes = [axis for axis in axes if axis not in "YX"]
        if bands_axes and bands_axes[0] not in {"S", "C", "I", "Q", "B"}:
            raise ValueError(f"Unsupported HSI TIFF band axis: {axes}")
        data = series.asarray()
        if len(axes) == 2:
            data = np.transpose(data, (axes.index("Y"), axes.index("X")))[:, :, None]
        else:
            band_axis = next(index for index, axis in enumerate(axes) if axis not in "YX")
            data = np.transpose(data, (axes.index("Y"), axes.index("X"), band_axis))
        embedded: dict[str, Any] = {}
        description = image.pages[0].description
        if description and description.lstrip().startswith("{"):
            try:
                parsed = json.loads(description)
            except json.JSONDecodeError:
                parsed = None
            if isinstance(parsed, dict):
                extra = parsed.get("csbs_metadata", {})
                if not isinstance(extra, dict):
                    raise ValueError("Embedded HSI metadata must be a JSON object")
                embedded = dict(extra)
                if "wavelengths" in parsed:
                    embedded["wavelengths"] = parsed["wavelengths"]
    return data, embedded


def _load_envi(path: Path, metadata: dict[str, Any]) -> np.ndarray:
    try:
        shape = tuple(int(metadata[key]) for key in ("lines", "samples", "bands"))
        code = int(metadata["data_type"])
    except KeyError as exc:
        raise ValueError(f"Missing required ENVI field: {exc.args[0]}") from exc
    if any(size <= 0 for size in shape):
        raise ValueError("ENVI dimensions must be positive")
    if code not in _ENVI_DTYPES:
        raise ValueError(f"Unsupported ENVI data type: {code}")
    byte_order = int(metadata.get("byte_order", 0))
    if byte_order not in {0, 1}:
        raise ValueError("ENVI byte order must be 0 (little-endian) or 1 (big-endian)")
    offset = int(metadata.get("header_offset", 0))
    if offset < 0:
        raise ValueError("ENVI header offset cannot be negative")
    interleave = str(metadata.get("interleave", "bsq")).strip().lower()
    if interleave not in {"bsq", "bil", "bip"}:
        raise ValueError(f"Unsupported ENVI interleave: {interleave}")
    dtype = _ENVI_DTYPES[code].newbyteorder(">" if byte_order else "<")
    count = math.prod(shape)
    expected_size = offset + count * dtype.itemsize
    if path.stat().st_size != expected_size:
        raise ValueError(f"ENVI file size does not match header: expected {expected_size} bytes")
    raw = np.fromfile(path, dtype=dtype, count=count, offset=offset)
    lines, samples, bands = shape
    if interleave == "bsq":
        data = raw.reshape(bands, lines, samples).transpose(1, 2, 0)
    elif interleave == "bil":
        data = raw.reshape(lines, bands, samples).transpose(0, 2, 1)
    else:
        data = raw.reshape(shape)
    return data.astype(dtype.newbyteorder("="), copy=False)


def load_cube(path: str | Path, path_to_metadata: str | Path | None = None) -> HsiCube:
    """Read TIFF or ENVI, preserving values and normalizing axes to H,W,B."""
    path = Path(path)
    metadata_path = Path(path_to_metadata) if path_to_metadata is not None else None
    if path.suffix.lower() == ".hdr":
        metadata_path = path
        header = _read_header(path)
        filename = header.get("data_file")
        if filename:
            path = path.parent / str(filename).strip().strip("{}\"'")
        else:
            candidates = (path.with_suffix(".dat"), path.with_suffix(".raw"), path.with_suffix(""))
            path = next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
    if not path.is_file():
        raise FileNotFoundError(path)
    if metadata_path is None:
        metadata_path = _find_metadata(path)
    metadata = _read_metadata(metadata_path) if metadata_path is not None else {}
    if path.suffix.lower() in _TIFF_SUFFIXES or str(metadata.get("file_type", "")).lower() == "tiff":
        data, embedded = _load_tiff(path)
        metadata = {**embedded, **metadata}
    elif path.suffix.lower() in _RAW_SUFFIXES or metadata_path is not None and metadata_path.suffix.lower() == ".hdr":
        if metadata_path is None or metadata_path.suffix.lower() != ".hdr":
            raise ValueError("ENVI data requires an .hdr file")
        data = _load_envi(path, metadata)
    else:
        raise ValueError(f"Unsupported HSI file extension: {path.suffix}")
    _validate_shape(data, metadata)
    wavelengths = _wavelengths(metadata.get("wavelengths", metadata.get("wavelength")))
    return HsiCube(data=data, wavelengths=wavelengths, metadata=metadata)


def _json_value(value: Any) -> Any:
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"HSI metadata value is not JSON serializable: {type(value).__name__}")


def _header(path: Path, cube: HsiCube, file_type: str, interleave: str) -> str:
    dtype_code = _ENVI_CODES.get(cube.data.dtype.name)
    if dtype_code is None:
        raise ValueError(f"Unsupported HSI save dtype: {cube.data.dtype}")
    metadata_json = json.dumps(cube.metadata, default=_json_value, ensure_ascii=True, allow_nan=False)
    lines, samples, bands = cube.data.shape
    fields = [
        "ENVI",
        "description = {Scan-Capture HSI cube}",
        f"data file = {path.name}",
        f"samples = {samples}",
        f"lines = {lines}",
        f"bands = {bands}",
        "header offset = 0",
        f"file type = {file_type}",
        f"data type = {dtype_code}",
        f"interleave = {interleave}",
        "byte order = 0",
    ]
    if cube.wavelengths:
        fields.extend(("wavelength units = nanometers", "wavelength = {" + ", ".join(str(value) for value in cube.wavelengths) + "}"))
    scale = cube.metadata.get("reflectance_scale_factor") if cube.metadata else None
    if scale:
        # ENVI standard field: stored value / factor = reflectance.
        fields.append(f"reflectance scale factor = {float(scale):g}")
    if cube.metadata:
        fields.append(f"csbs metadata = {metadata_json}")
    return "\n".join(fields) + "\n"


def save_cube(path: str | Path, cube: HsiCube) -> tuple[Path, Path]:
    """Write a TIFF+.hdr or a standard little-endian ENVI BIP .dat+.hdr pair."""
    path = Path(path)
    # Validate mutable cubes again before writing anything to disk.
    cube = HsiCube(cube.data, cube.wavelengths, cube.metadata)
    suffix = path.suffix.lower()
    if suffix == ".hdr":
        path = path.with_suffix(".dat")
        suffix = ".dat"
    if suffix not in _TIFF_SUFFIXES | _RAW_SUFFIXES:
        raise ValueError(f"Unsupported HSI save extension: {path.suffix}")
    is_tiff = suffix in _TIFF_SUFFIXES
    hdr_path = path.with_suffix(".hdr")
    header = _header(path, cube, "TIFF" if is_tiff else "ENVI Standard", "bsq" if is_tiff else "bip")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: list[Path] = []
    try:
        for destination in (path, hdr_path):
            descriptor, name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp", dir=path.parent)
            os.close(descriptor)
            temporary.append(Path(name))
        data_temp, header_temp = temporary
        if is_tiff:
            bands = cube.data.shape[2]
            tiff_metadata = {"axes": "SYX" if bands > 1 else "YX", "wavelengths": cube.wavelengths, "csbs_metadata": cube.metadata}
            # Encoding before writing detects invalid metadata without creating a partial cube.
            tiff_metadata = json.loads(json.dumps(tiff_metadata, default=_json_value, allow_nan=False))
            tifffile.imwrite(
                data_temp,
                np.moveaxis(cube.data, 2, 0) if bands > 1 else cube.data[:, :, 0],
                photometric="minisblack",
                planarconfig="separate" if bands > 1 else None,
                metadata=tiff_metadata,
                byteorder="<",
                bigtiff=cube.data.nbytes >= (2**32 - 2**25),
            )
        else:
            cube.data.astype(cube.data.dtype.newbyteorder("<"), copy=False).tofile(data_temp)
        header_temp.write_text(header, encoding="utf-8")
        os.replace(data_temp, path)
        os.replace(header_temp, hdr_path)
    finally:
        for item in temporary:
            item.unlink(missing_ok=True)
    return path, hdr_path
