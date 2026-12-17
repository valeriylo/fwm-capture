"""Quality numbers for a built cube: the review screen (milestone 5).

Pure NumPy, no file access: ``services/hsi/review.py`` gathers the inputs and
turns the numbers into checks, ``services/hsi/service.py`` records clipping at
build time (only the raw scan can show it).

Cube layout everywhere: ``data[line, sample, band]``. Lines run along the
slider pass, samples across the slit.
"""

from __future__ import annotations

import base64
import math
from collections.abc import Sequence

import numpy as np

from shared.schemas.hsi import RawClipping, WhiteRoi

# Same rule as the preview's raw_near_clipped_pixels (services/capture/preview.py):
# at or above 99 % of the sample type's full scale. The camera writes 12-bit
# values left-aligned into 16 bit, so its true maximum (65520) is above this.
RAW_CLIP_LEVEL = 0.99

# Lines per block when scanning a raw cube, to keep the boolean mask small
# (128 lines x 1024 samples x 125 bands = 16 MB).
_BLOCK_LINES = 128

# PTFE evenness is judged where the halogen lamp gives enough light; below
# ~430 nm the signal is weak and the white reference noisy (see
# docs/SCANNER_PIPELINE_RU.md, «Что ещё не сделано»).
PTFE_WINDOW_NM = (450.0, 950.0)


def raw_clipping(data: np.ndarray | None, wavelengths: Sequence[float] | None = None) -> RawClipping | None:
    """Clipped detector samples of a raw (not dark-subtracted) cube.

    Returns None for float data, where full scale is unknown.
    """

    if data is None or data.ndim != 3 or data.size == 0 or data.dtype.kind != "u":
        return None
    full_scale = int(np.iinfo(data.dtype).max)
    threshold = int(math.ceil(RAW_CLIP_LEVEL * full_scale))
    peak = 0
    clipped_pixels = 0
    band_hit = np.zeros(data.shape[2], dtype=bool)
    for start in range(0, data.shape[0], _BLOCK_LINES):
        block = data[start : start + _BLOCK_LINES]
        peak = max(peak, int(block.max()))
        if peak < threshold:
            continue
        hit = block >= threshold
        clipped_pixels += int(np.count_nonzero(hit.any(axis=2)))
        band_hit |= hit.any(axis=(0, 1))
    clipped_range = None
    if wavelengths is not None and len(wavelengths) == data.shape[2] and band_hit.any():
        clipped_nm = [float(wavelengths[index]) for index in np.flatnonzero(band_hit)]
        clipped_range = [min(clipped_nm), max(clipped_nm)]
    return RawClipping(
        peak=peak,
        full_scale=full_scale,
        threshold=threshold,
        clipped_pixels=clipped_pixels,
        pixels=int(data.shape[0] * data.shape[1]),
        clipped_range_nm=clipped_range,
    )


def line_runs(mask: Sequence[bool] | np.ndarray) -> list[list[int]]:
    """Runs of True as [start, end) pairs."""

    runs: list[list[int]] = []
    start = None
    for index, value in enumerate([*map(bool, mask), False]):
        if value and start is None:
            start = index
        elif not value and start is not None:
            runs.append([start, index])
            start = None
    return runs


def white_mask(roi: WhiteRoi) -> np.ndarray | None:
    """Exact preview selection, independent of later stray-light correction."""
    if roi.mask is None:
        return None
    packed = np.frombuffer(base64.b64decode(roi.mask, validate=True), dtype=np.uint8)
    return np.unpackbits(packed, count=roi.height * roi.width).view(bool).reshape(roi.height, roi.width)


def ptfe_profile(
    data: np.ndarray,
    runs: Sequence[Sequence[int]],
    wavelengths: Sequence[float],
    scale: float | None,
    mask: np.ndarray | None = None,
) -> dict | None:
    """How even the white panel came out in a reflectance cube.

    ``runs`` are the white-reference lines ([start, end), cube numbering).
    Returns the panel's mean reflectance per band (for the spectrum chart),
    and, within ``PTFE_WINDOW_NM``, the 5th-95th percentile spread of the
    per-sample mean (across the slit) and of the per-line mean (along the
    pass). A perfect build gives the panel reflectance (0.99) everywhere.
    """

    blocks = [data[max(0, int(a)) : min(int(b), data.shape[0])] for a, b in runs]
    blocks = [block for block in blocks if block.shape[0]]
    if not blocks:
        return None
    panel = blocks[0] if len(blocks) == 1 else np.concatenate(blocks, axis=0)
    if mask is not None and (mask.shape != panel.shape[:2] or not mask.any(axis=0).all()):
        return None
    selection = True if mask is None else mask
    divisor = float(scale) if scale else 1.0
    spectrum = panel.mean(axis=(0, 1), dtype=np.float64, where=True if mask is None else mask[:, :, None]) / divisor
    bands = np.asarray(wavelengths, dtype=float)
    window = (bands >= PTFE_WINDOW_NM[0]) & (bands <= PTFE_WINDOW_NM[1]) if len(bands) == data.shape[2] else None
    if window is None or not window.any():
        window = np.ones(data.shape[2], dtype=bool)
    pixels = panel.mean(axis=2, dtype=np.float64, where=window[None, None, :]) / divisor
    across = pixels.mean(axis=0, where=selection)
    if mask is None:
        along = pixels.mean(axis=1)
    else:
        # A whole line may contain no reference pixels.
        rows = mask.any(axis=1)
        along = pixels[rows].mean(axis=1, where=mask[rows])
    return {
        "lines": int(along.size),
        "mean": float(pixels.mean(where=selection)),
        "across": [float(value) for value in np.percentile(across, [5, 95])],
        "along": [float(value) for value in np.percentile(along, [5, 95])],
        "window_nm": [float(bands[window].min()), float(bands[window].max())] if len(bands) == data.shape[2] else None,
        "spectrum": [float(value) for value in spectrum],
    }


def point_spectrum(data: np.ndarray, x: int, y: int, radius: int, scale: float | None) -> tuple[np.ndarray, np.ndarray, int]:
    """Mean and standard deviation per band in a square window around (x, y)."""

    lines, samples = data.shape[:2]
    if not (0 <= x < samples and 0 <= y < lines):
        raise IndexError(f"Точка ({x}, {y}) вне куба {samples} × {lines}")
    window = data[max(0, y - radius) : y + radius + 1, max(0, x - radius) : x + radius + 1]
    values = window.reshape(-1, data.shape[2]).astype(np.float64)
    divisor = float(scale) if scale else 1.0
    return values.mean(axis=0) / divisor, values.std(axis=0) / divisor, int(values.shape[0])
