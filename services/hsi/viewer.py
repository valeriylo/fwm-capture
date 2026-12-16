from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from PIL import Image

from services.hsi import rgb as rgb_synthesis
from services.hsi.color import synthesize_rgb
from services.hsi.formats import load_cube
from shared.paths import HSI_DIR
from shared.schemas.hsi import HsiInfo, RgbSynthesisRequest


class HsiNotFoundError(FileNotFoundError):
    pass


_cache: dict[str, tuple[str, object]] = {}


def _companions(path: Path) -> list[Path]:
    """Files whose change alters what the cube reads as (header, legacy metadata)."""

    return [path.with_suffix(".hdr"), path.with_name(f"{path.stem}_metadata.json")]


def cube_revision(path: Path) -> str:
    """Changes whenever the cube's data or one of its companion files is rewritten.

    A rebuild under the same name keeps the path; the review, images, point
    spectra and the client's caches are tied to this value instead.
    """

    parts = []
    for item in [path, *_companions(path)]:
        try:
            stat = item.stat()
        except OSError:
            continue
        parts.append(f"{stat.st_mtime_ns:x}.{stat.st_size:x}")
    return "-".join(parts)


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
    revision = cube_revision(path)
    key = str(path.resolve())
    cached = _cache.get(key)
    if cached and cached[0] == revision:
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

    _cache[key] = (revision, hsi)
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
        revision=cube_revision(path),
        output_format="envi" if path.suffix.lower() == ".dat" else "tiff",
        bands=int(hsi.data.shape[2]) if hsi.data is not None else 0,
        width=int(hsi.data.shape[1]) if hsi.data is not None else 0,
        height=int(hsi.data.shape[0]) if hsi.data is not None else 0,
        wavelengths_nm=wavelengths,
        reflectance_scale_factor=rgb_synthesis.reflectance_scale_of(hsi),
    )


# Single-band view: linear stretch between these percentiles. Min/max let one
# hot or clipped pixel (65535) squeeze the whole band into a few grey levels.
BAND_STRETCH_PERCENTILES = (1.0, 99.0)


def _normalize_band(band: np.ndarray) -> np.ndarray:
    band = np.nan_to_num(band.astype(np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    lo, hi = (float(value) for value in np.percentile(band, BAND_STRETCH_PERCENTILES))
    if hi <= lo:
        lo, hi = float(band.min()), float(band.max())
    if hi <= lo:
        return np.zeros_like(band, dtype=np.uint8)
    return (np.clip((band - lo) / (hi - lo), 0, 1) * 255).astype(np.uint8)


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
        if request.mode == "natural":
            weights = rgb_synthesis.natural_weights(hsi.wavelengths or [])
        elif request.mode == "wavelengths":
            if not request.wavelengths_nm:
                raise ValueError("wavelengths_nm (R, G, B в нм) обязательны для режима wavelengths")
            weights = rgb_synthesis.wavelength_weights(hsi.wavelengths or [], request.wavelengths_nm, request.window_nm)
        else:
            weights = rgb_synthesis.band_weights(hsi.data.shape[2], (request.r_band, request.g_band, request.b_band))
        rgb8 = rgb_synthesis.render_rgb(
            hsi.data,
            weights,
            reflectance_scale=rgb_synthesis.reflectance_scale_of(hsi),
            brightness=request.brightness,
        )

    buffer = io.BytesIO()
    Image.fromarray(rgb8, mode="RGB").save(buffer, format="PNG")
    return buffer.getvalue()
