"""NumPy implementation of CSBS's existing simplified colour synthesis."""
from __future__ import annotations

from bisect import bisect_left

import numpy as np


def synthesize_rgb(cube) -> np.ndarray:
    """Return the legacy preview for an H×W×B cube with wavelengths in nm.

    The existing simplified mode selects the first bands at or above 500,
    550 and 650 nm and applies one global min/max normalization. Its output
    channel order is preserved for compatibility with previously shown cubes;
    this is a three-band preview, not a CIE colourimetric reconstruction.
    """
    if cube.data is None:
        raise ValueError("HSI has no data")
    data = np.asarray(cube.data)
    if data.ndim != 3 or not data.size:
        raise ValueError("HSI data must be a non-empty (lines, samples, bands) array")
    wavelengths = np.asarray(cube.wavelengths, dtype=np.float64)
    if wavelengths.ndim != 1 or len(wavelengths) != data.shape[2]:
        raise ValueError("Simplified RGB requires one wavelength per HSI band")
    if not np.isfinite(wavelengths).all() or np.any(np.diff(wavelengths) < 0):
        raise ValueError("HSI wavelengths must be finite and sorted in ascending order")

    indices = [bisect_left(wavelengths, target) for target in (500, 550, 650)]
    if indices[-1] >= data.shape[2]:
        raise ValueError("Simplified RGB requires wavelengths reaching at least 650 nm")
    rgb = np.stack([data[:, :, index] for index in indices], axis=-1)
    low, high = rgb.min(), rgb.max()
    if not np.isfinite(low) or not np.isfinite(high):
        raise ValueError("Selected HSI bands contain non-finite values")
    if high == low:
        return np.zeros(rgb.shape, dtype=np.uint8)
    return ((rgb - low) / (high - low) * 255).astype(np.uint8)
