"""Colour images from HSI cubes: natural colour, chosen wavelengths, presets.

Every mode is the same three steps:

1. **Projection.** Each output channel is a weighted sum of the cube's
   bands, i.e. ``rgb = spectrum @ weights`` with ``weights`` of shape
   (bands, 3). Natural colour uses the CIE 1931 colour-matching functions;
   a wavelength composite averages the bands around each chosen wavelength;
   the legacy index mode picks one band per channel.
2. **Scale.** Reflectance cubes (``reflectance scale factor`` in the header)
   use a fixed scale: reflectance 1.0 is full white, so one object looks the
   same in every scan and dark objects stay dark. Other cubes (raw counts)
   have no absolute level: each channel's 99.5th percentile becomes white
   ("white patch", which also removes the lamp's colour cast).
   ``brightness`` multiplies the result in both cases.
3. **Gamma.** The linear values are encoded with the sRGB curve, as screens
   expect, then clipped to 0..255.

The old per-band min/max stretch made every channel fill 0..255 on its own:
colours depended on the brightest pixel (often a hot or clipped one) and one
scan could not be compared with another. ``services/hsi/color.py`` keeps the
legacy CSBS preview ("simplified") unchanged for compatibility.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

# Lines projected at a time: bounds the float32 workspace to ~35 MB for a
# 1024-sample x 125-band cube instead of converting the whole cube at once.
CHUNK_LINES = 64
WHITE_PATCH_PERCENTILE = 99.5

# CIE 1931 2-degree colour-matching functions, multi-lobe Gaussian fit of
# Wyman, Sloan & Shirley, "Simple Analytic Approximations to the CIE XYZ Color
# Matching Functions", JCGT 2(2), 2013 (error well below the visible effect of
# a 5 nm band). Each lobe: (amplitude, peak nm, sigma below peak, sigma above).
_CMF_LOBES = {
    "x": ((1.056, 599.8, 37.9, 31.0), (0.362, 442.0, 16.0, 26.7), (-0.065, 501.1, 20.4, 26.2)),
    "y": ((0.821, 568.8, 46.9, 40.5), (0.286, 530.9, 16.3, 31.1)),
    "z": ((1.217, 437.0, 11.8, 36.0), (0.681, 459.0, 26.0, 13.8)),
}
# XYZ -> linear sRGB (IEC 61966-2-1).
_XYZ_TO_SRGB = np.array(
    [
        [3.2406, -1.5372, -0.4986],
        [-0.9689, 1.8758, 0.0415],
        [0.0557, -0.2040, 1.0570],
    ]
)
VISIBLE_NM = (380.0, 780.0)


@dataclass(frozen=True)
class RgbPreset:
    id: str
    label: str
    mode: str  # "natural" | "wavelengths"
    wavelengths_nm: tuple[float, float, float] | None = None
    description: str = ""


PRESETS: tuple[RgbPreset, ...] = (
    RgbPreset(
        "natural",
        "Естественный цвет",
        "natural",
        description="Цвет, как его видит глаз: спектр 400–780 нм через кривые CIE 1931. PTFE — белый.",
    ),
    RgbPreset(
        "rgb",
        "RGB 640 / 550 / 460 нм",
        "wavelengths",
        (640.0, 550.0, 460.0),
        "Три узких канала в красном, зелёном и синем. Насыщеннее естественного цвета.",
    ),
    RgbPreset(
        "cir",
        "Ложный цвет ИК 800 / 650 / 550 нм",
        "wavelengths",
        (800.0, 650.0, 550.0),
        "Ближний ИК в красном канале: живая растительность красная, повреждённая — тусклее.",
    ),
    RgbPreset(
        "nir",
        "Ближний ИК 950 / 850 / 750 нм",
        "wavelengths",
        (950.0, 850.0, 750.0),
        "Только ИК-каналы: различия влажности и структуры, невидимые глазу.",
    ),
)


def cie_xyz(wavelengths_nm) -> np.ndarray:
    """(n, 3) CIE 1931 x̄, ȳ, z̄ at the given wavelengths."""

    wavelengths = np.asarray(wavelengths_nm, dtype=np.float64)
    columns = []
    for lobes in _CMF_LOBES.values():
        total = np.zeros_like(wavelengths)
        for amplitude, peak, sigma_low, sigma_high in lobes:
            sigma = np.where(wavelengths < peak, sigma_low, sigma_high)
            total += amplitude * np.exp(-0.5 * ((wavelengths - peak) / sigma) ** 2)
        columns.append(total)
    return np.stack(columns, axis=-1)


def natural_weights(wavelengths_nm) -> np.ndarray:
    """(bands, 3) weights from spectrum to linear sRGB; a flat spectrum of 1 gives (1, 1, 1).

    Reflectance under an equal-energy light, then each sRGB channel scaled so
    the perfect white reflector is neutral (von Kries in sRGB). Bands outside
    380–780 nm get zero weight. Band widths come from the wavelength spacing,
    so an uneven grid is integrated correctly.
    """

    wavelengths = _checked_wavelengths(wavelengths_nm)
    visible = (wavelengths >= VISIBLE_NM[0]) & (wavelengths <= VISIBLE_NM[1])
    if visible.sum() < 3:
        raise ValueError("Для естественного цвета нужны каналы в видимом диапазоне 380–780 нм")
    widths = np.gradient(wavelengths) if len(wavelengths) > 1 else np.ones(1)
    xyz = cie_xyz(wavelengths) * (widths * visible)[:, None]
    weights = xyz @ _XYZ_TO_SRGB.T
    white = weights.sum(axis=0)
    if np.any(white <= 0):
        raise ValueError("Каналы куба не покрывают видимый спектр для естественного цвета")
    return weights / white


def wavelength_weights(wavelengths_nm, targets_nm, window_nm: float = 10.0) -> np.ndarray:
    """(bands, 3) weights: each channel = mean of the bands within ±window/2 of its target.

    With no band inside the window (narrow window, coarse grid) the nearest
    band is used. Targets outside the cube's range are refused.
    """

    wavelengths = _checked_wavelengths(wavelengths_nm)
    low, high = float(wavelengths[0]), float(wavelengths[-1])
    weights = np.zeros((len(wavelengths), 3))
    for channel, target in enumerate(targets_nm):
        target = float(target)
        if not low - window_nm / 2 <= target <= high + window_nm / 2:
            raise ValueError(f"{target:g} нм вне диапазона куба {low:.0f}–{high:.0f} нм")
        inside = np.abs(wavelengths - target) <= window_nm / 2
        if not inside.any():
            inside = np.zeros(len(wavelengths), dtype=bool)
            inside[int(np.argmin(np.abs(wavelengths - target)))] = True
        weights[inside, channel] = 1.0 / inside.sum()
    return weights


def band_weights(bands: int, indices) -> np.ndarray:
    weights = np.zeros((bands, 3))
    for channel, (name, index) in enumerate(zip("rgb", indices)):
        if index is None:
            raise ValueError(f"{name}_band is required for bands mode")
        if not 0 <= index < bands:
            raise IndexError(f"{name}_band out of range: {index}")
        weights[index, channel] = 1.0
    return weights


def render_rgb(data, weights, *, reflectance_scale: float | None, brightness: float = 1.0) -> np.ndarray:
    """(lines, samples, 3) uint8 sRGB image from a (lines, samples, bands) cube."""

    linear = project(data, weights)
    if reflectance_scale:
        linear /= float(reflectance_scale)
    else:
        sample = linear[::4, ::4].reshape(-1, 3)
        white = np.percentile(sample, WHITE_PATCH_PERCENTILE, axis=0)
        linear /= np.where(white > 0, white, 1.0)[None, None, :]
    linear *= brightness
    return srgb_encode(linear)


def project(data, weights) -> np.ndarray:
    """``data @ weights`` in float32, a few lines at a time; unused bands are not read."""

    data = np.asarray(data)
    if data.ndim != 3 or not data.size:
        raise ValueError("HSI data must be a non-empty (lines, samples, bands) array")
    weights = np.asarray(weights, dtype=np.float32)
    if weights.shape != (data.shape[2], 3):
        raise ValueError("Weights must have one row per band and three columns")
    used = np.flatnonzero(np.any(weights != 0, axis=1))
    weights = weights[used]
    out = np.empty(data.shape[:2] + (3,), dtype=np.float32)
    for start in range(0, data.shape[0], CHUNK_LINES):
        block = data[start : start + CHUNK_LINES][:, :, used].astype(np.float32)
        if not np.isfinite(block).all():
            block = np.nan_to_num(block, nan=0.0, posinf=0.0, neginf=0.0)
        out[start : start + CHUNK_LINES] = block @ weights
    return out


def srgb_encode(linear) -> np.ndarray:
    """Linear light 0..1 -> 8-bit sRGB (IEC 61966-2-1 transfer curve)."""

    value = np.clip(linear, 0.0, 1.0)
    encoded = np.where(value <= 0.0031308, 12.92 * value, 1.055 * np.power(value, 1 / 2.4) - 0.055)
    return np.rint(encoded * 255).astype(np.uint8)


def reflectance_scale_of(cube) -> float | None:
    """The header's reflectance scale factor (10000 for this pipeline), or None for raw cubes."""

    metadata = getattr(cube, "metadata", None) or {}
    for key in ("reflectance_scale_factor", "reflectance scale factor"):
        value = metadata.get(key)
        if value in (None, ""):
            continue
        try:
            scale = float(value)
        except (TypeError, ValueError):
            continue
        if scale > 0:
            return scale
    return None


def _checked_wavelengths(wavelengths_nm) -> np.ndarray:
    wavelengths = np.asarray(wavelengths_nm, dtype=np.float64)
    if wavelengths.ndim != 1 or not len(wavelengths):
        raise ValueError("Куб без длин волн: цветосинтез по нм недоступен")
    if not np.isfinite(wavelengths).all() or np.any(np.diff(wavelengths) <= 0):
        raise ValueError("Длины волн куба должны быть конечными и возрастать")
    return wavelengths
