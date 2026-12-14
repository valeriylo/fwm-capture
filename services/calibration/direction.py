"""Infer the sign of a selected diffraction branch from shared camera bands.

This is a geometric consistency check. It does not identify an absolute
wavelength scale or treat the central band as a measured zero-nanometer line.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class _Peak:
    row: float
    width: float
    prominence: float


def _noise(spectrum: np.ndarray) -> float:
    return float(np.median(np.abs(np.diff(spectrum))) / 0.9539)


def _half_width(spectrum: np.ndarray, index: int, baseline: float) -> float:
    half = baseline + (spectrum[index] - baseline) / 2
    left = right = index
    while left > 0 and spectrum[left] >= half:
        left -= 1
    while right < len(spectrum) - 1 and spectrum[right] >= half:
        right += 1
    if spectrum[left] >= half or spectrum[right] >= half:
        return math.inf
    left_crossing = left + (half - spectrum[left]) / (spectrum[left + 1] - spectrum[left])
    right_crossing = right - (half - spectrum[right]) / (spectrum[right - 1] - spectrum[right])
    return float(right_crossing - left_crossing)


def _peaks(spectrum: np.ndarray, contrast: float, maximum_width: float) -> list[_Peak]:
    # The trailing edge selects one member of a saturated flat maximum.
    maxima = np.flatnonzero((spectrum[1:-1] >= spectrum[:-2]) & (spectrum[1:-1] > spectrum[2:])) + 1
    result = []
    for index in maxima:
        if index < 8 or index >= len(spectrum) - 8:
            continue
        background = np.r_[spectrum[index - 8:index - 3], spectrum[index + 4:index + 9]]
        baseline = float(np.median(background))
        prominence = float(spectrum[index] - baseline)
        if prominence < contrast:
            continue
        width = _half_width(spectrum, int(index), baseline)
        # An isolated bad detector row has FWHM=1, regardless of its amplitude.
        if not 1.3 <= width <= maximum_width:
            continue
        radius = max(3, int(math.ceil(width * 1.5)))
        start, end = max(0, index - radius), min(len(spectrum), index + radius + 1)
        weights = np.maximum(spectrum[start:end] - baseline, 0)
        row = float(np.dot(np.arange(start, end), weights) / weights.sum())
        if any(abs(row - previous.row) < 2 for previous in result):
            continue
        result.append(_Peak(row, width, prominence))
    return result


def _matching_peak(peaks: list[_Peak], row: float, contrast: float, maximum_width: float = 12) -> _Peak | None:
    found = [peak for peak in peaks if abs(peak.row - row) <= 2
             and peak.prominence >= contrast and peak.width <= maximum_width]
    return found[0] if len(found) == 1 else None


def _broadband_candidates(item: dict) -> list[_Peak]:
    spectrum = item["measured"]
    start, end = item["region"]
    index = start + int(np.argmax(spectrum[start:end]))
    baseline = float(np.percentile(spectrum, 20))
    band_width = _half_width(spectrum, index, baseline)
    if not math.isfinite(band_width) or band_width < 16:
        return []
    contrast = max(8 * _noise(spectrum), float(np.ptp(spectrum)) * 0.08, 1e-8)
    return [peak for peak in _peaks(spectrum, contrast, maximum_width=6)
            if not start <= peak.row < end and band_width >= peak.width * 4]


def infer_order_direction(prepared: list[dict]) -> dict | None:
    """Return a conservative branch-sign inference, or None without unique evidence.

    A sharp common band outside the broadband object's selected region must
    have a selected laser line, its mirror and an additional equally spaced
    group. The common band is only a candidate central diffraction order.
    """
    usable = []
    for item in prepared:
        try:
            spectrum = np.asarray(item["measured"], dtype=np.float64)
            start, end = item["region"]
        except (KeyError, TypeError, ValueError):
            return None
        if (spectrum.ndim != 1 or len(spectrum) < 32 or not np.isfinite(spectrum).all()
                or not isinstance(start, (int, np.integer)) or not isinstance(end, (int, np.integer))
                or not 0 <= start < end <= len(spectrum)):
            return None
        usable.append({**item, "measured": spectrum, "region": (int(start), int(end))})
    broad = [item for item in usable if not item.get("narrow")]
    narrow = [item for item in usable if item.get("narrow")]
    if not broad or not narrow or len({len(item["measured"]) for item in usable}) != 1:
        return None
    evidence = []
    for broadband in broad:
        for candidate in _broadband_candidates(broadband):
            for laser in narrow:
                spectrum = laser["measured"]
                noise = _noise(spectrum)
                peaks = _peaks(spectrum, max(6 * noise, np.ptp(spectrum) * 0.01, 1e-8), maximum_width=12)
                start, end = laser["region"]
                selected = [peak for peak in peaks if start <= peak.row < end]
                if not selected:
                    continue
                selected.sort(key=lambda peak: peak.prominence, reverse=True)
                line = selected[0]
                if len(selected) > 1 and selected[1].prominence >= line.prominence * 0.5:
                    continue
                common = _matching_peak(peaks, candidate.row, max(8 * noise, line.prominence * 0.05), maximum_width=6)
                if common is None or start <= common.row < end:
                    continue
                zero = (candidate.row + common.row) / 2
                spacing = abs(line.row - zero)
                if spacing < max(16, 3 * (line.width + common.width)):
                    continue
                mirror = _matching_peak(peaks, 2 * zero - line.row, max(8 * noise, line.prominence * 0.15))
                if mirror is None:
                    continue
                # The mirrored pair refines the center of a clipped central band.
                zero = float(np.median([candidate.row, common.row, (line.row + mirror.row) / 2]))
                spacing = abs(line.row - mirror.row) / 2
                extra_contrast = max(6 * noise, min(line.prominence, mirror.prominence) * 0.015)
                extra = []
                for order in (-3, -2, 2, 3):
                    peak = _matching_peak(peaks, zero + order * spacing, extra_contrast)
                    if peak is not None:
                        extra.append(peak.row)
                if not extra:
                    continue
                evidence.append({
                    "direction": "increasing" if line.row > zero else "decreasing",
                    "zero_order_row": zero, "selected_line_row": line.row,
                    "mirror_line_row": mirror.row, "order_spacing_pixels": spacing,
                    "supporting_order_rows": sorted(extra),
                    "shared_band_width_pixels": candidate.width,
                    "symmetry_error_pixels": abs(line.row + mirror.row - 2 * zero),
                    "inference": "shared_sharp_band_and_symmetric_orders",
                })
    if not evidence:
        return None
    if len({item["direction"] for item in evidence}) != 1:
        return None
    centers = [item["zero_order_row"] for item in evidence]
    if max(centers) - min(centers) > 2:
        return None
    # All compatible observations agree; report the one with most support.
    return max(evidence, key=lambda item: len(item["supporting_order_rows"]))
