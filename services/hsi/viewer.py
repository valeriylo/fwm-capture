from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from PIL import Image

from services.hsi.color import synthesize_rgb
from services.hsi.formats import load_cube
from shared.paths import HSI_DIR
from shared.schemas.hsi import HsiInfo, RgbSynthesisRequest


class HsiNotFoundError(FileNotFoundError):
    pass


_cache: dict[str, tuple[float, object]] = {}


def resolve_hsi_path(hsi_id: str, hsi_dir: Path | None = None) -> Path:
    root = hsi_dir or HSI_DIR
    candidates = [
        root / f"{hsi_id}.tiff",
        root / f"{hsi_id}.tif",
        root / f"{hsi_id}.dat",
        root / hsi_id,
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise HsiNotFoundError(f"HSI not found: {hsi_id}")


def load_hsi_cube(path: Path):
    mtime = path.stat().st_mtime
    key = str(path.resolve())
    cached = _cache.get(key)
    if cached and cached[0] == mtime:
        return cached[1]

    if path.suffix.lower() == ".dat":
        hdr = path.with_suffix(".hdr")
        if not hdr.is_file():
            raise FileNotFoundError(f"ENVI header not found: {hdr}")
        hsi = load_cube(path, path_to_metadata=hdr)
    else:
        hsi = load_cube(path)
        # Wavelengths are stored in a sidecar. Prefer the ENVI .hdr written at
        # build time; fall back to the legacy "{stem}_metadata.json".
        hdr_sidecar = path.with_suffix(".hdr")
        meta_sidecar = path.with_name(f"{path.stem}_metadata.json")
        if hdr_sidecar.is_file():
            wavelengths = _read_hdr_wavelengths(hdr_sidecar)
            if wavelengths:
                hsi.wavelengths = wavelengths
        elif meta_sidecar.is_file():
            hsi = load_cube(path, path_to_metadata=meta_sidecar)

    _cache[key] = (mtime, hsi)
    return hsi


def _read_hdr_wavelengths(hdr_path: Path) -> list[float]:
    """Parse the 'wavelength = {...}' block from an ENVI .hdr file."""
    import math
    import re

    text = hdr_path.read_text(encoding="utf-8")
    match = re.search(r"wavelength\s*=\s*\{([^}]*)\}", text, flags=re.IGNORECASE | re.DOTALL)
    if not match:
        return []
    values: list[float] = []
    for token in match.group(1).split(","):
        token = token.strip()
        if not token:
            continue
        try:
            value = float(token)
            if math.isfinite(value):
                values.append(value)
        except ValueError:
            continue
    return values


def hsi_to_info(hsi_id: str, path: Path, hsi) -> HsiInfo:
    hdr_path = path.with_suffix(".hdr") if path.suffix.lower() == ".dat" else None
    wavelengths = [float(w) for w in (hsi.wavelengths or [])]
    return HsiInfo(
        hsi_id=hsi_id,
        hsi_path=str(path),
        hdr_path=str(hdr_path) if hdr_path and hdr_path.is_file() else None,
        output_format="envi" if path.suffix.lower() == ".dat" else "tiff",
        bands=int(hsi.data.shape[2]) if hsi.data is not None else 0,
        width=int(hsi.data.shape[1]) if hsi.data is not None else 0,
        height=int(hsi.data.shape[0]) if hsi.data is not None else 0,
        wavelengths_nm=wavelengths,
    )


def _normalize_band(band: np.ndarray) -> np.ndarray:
    band = band.astype(np.float64)
    lo, hi = float(band.min()), float(band.max())
    if hi <= lo:
        return np.zeros_like(band, dtype=np.uint8)
    return ((band - lo) / (hi - lo) * 255).astype(np.uint8)


def band_to_png(hsi, band_index: int) -> bytes:
    if hsi.data is None:
        raise ValueError("HSI has no data")
    bands = hsi.data.shape[2]
    if band_index < 0 or band_index >= bands:
        raise IndexError(f"Band index out of range: {band_index} (bands={bands})")
    band8 = _normalize_band(hsi.data[:, :, band_index])
    buffer = io.BytesIO()
    Image.fromarray(band8, mode="L").save(buffer, format="PNG")
    return buffer.getvalue()


def synthesize_rgb_png(hsi, request: RgbSynthesisRequest) -> bytes:
    if hsi.data is None:
        raise ValueError("HSI has no data")

    if request.mode == "simplified":
        rgb8 = synthesize_rgb(hsi)
    else:
        bands = hsi.data.shape[2]
        for name, idx in ("r", request.r_band), ("g", request.g_band), ("b", request.b_band):
            if idx is None:
                raise ValueError(f"{name}_band is required for bands mode")
            if idx < 0 or idx >= bands:
                raise IndexError(f"{name}_band out of range: {idx}")
        r = _normalize_band(hsi.data[:, :, request.r_band])
        g = _normalize_band(hsi.data[:, :, request.g_band])
        b = _normalize_band(hsi.data[:, :, request.b_band])
        rgb8 = np.dstack([r, g, b])

    buffer = io.BytesIO()
    Image.fromarray(rgb8, mode="RGB").save(buffer, format="PNG")
    return buffer.getvalue()
