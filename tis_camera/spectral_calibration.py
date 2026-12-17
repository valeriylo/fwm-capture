"""Spectral geometry of the push-broom spectrograph (transmission grating).

Along the sensor rows the camera sees the undispersed zero order (a sharp,
bright image of the slit, every wavelength at once) and the -1 / +1
diffraction orders on either side of it.  Wavelength grows with the distance
from the zero order, so the zero order is the 0 nm anchor and a single laser
line fixes the scale.  The second order of the same laser lands exactly where
twice its wavelength would be in the first order (532 nm -> 1064 nm), which
fixes the curvature of the dispersion as well.

Model, with ``d`` = distance from the zero order in sensor rows, measured
towards the calibrated order::

    wavelength(d) = c1 * d + c2 * d**2

All rows here are full-sensor, unbinned rows.  :class:`CaptureGeometry`
converts rows of a captured (ROI-cropped, binned) frame.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .roi import SensorRoi

SENSOR_WIDTH = 2048
SENSOR_HEIGHT = 1536
DEFAULT_RANGE_NM: tuple[float, float] = (400.0, 1000.0)
CALIBRATION_FILE = "spectral_calibration.json"
SENSOR_BITS = 12
SATURATED_DN = (1 << SENSOR_BITS) - 8

# Rows closer than this to the zero order belong to its wings, not to a line.
MIN_ORDER_DISTANCE_ROWS = 40
# Laser and zero-order lines are a few rows wide; the lamp spectrum spans
# hundreds.  The baseline window separates the two.
BASELINE_WINDOW_ROWS = 41
MAX_LINE_FWHM_ROWS = 30
SECOND_ORDER_TOLERANCE = 0.03
SYMMETRY_TOLERANCE_ROWS = 3.0


class SpectralCalibrationError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Geometry of a captured frame
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CaptureGeometry:
    """Where the rows of a captured frame sit on the sensor."""

    offset_y: int = 0  # first sensor row (unbinned) of the frame
    binning_vertical: int = 1
    height: int = SENSOR_HEIGHT  # frame rows (binned)

    def sensor_row(self, frame_row: float) -> float:
        """Centre of a frame row in sensor rows."""

        return self.offset_y + (frame_row + 0.5) * self.binning_vertical - 0.5

    def frame_row(self, sensor_row: float) -> float:
        return (sensor_row + 0.5 - self.offset_y) / self.binning_vertical - 0.5

    @classmethod
    def from_applied_roi(cls, applied_roi: SensorRoi, binning_vertical: int) -> CaptureGeometry:
        """``applied_roi`` as the camera reports it: offset in sensor rows, height in output rows."""

        bv = max(1, int(binning_vertical))
        return cls(offset_y=int(applied_roi.offset_y), binning_vertical=bv, height=int(applied_roi.height))

    @classmethod
    def from_requested(
        cls,
        roi: SensorRoi | None,
        binning_vertical: int,
        frame_height: int | None = None,
    ) -> CaptureGeometry:
        """Best guess from the requested ROI (sensor coordinates) when the applied one is unknown."""

        bv = max(1, int(binning_vertical))
        offset = 0 if roi is None else int(roi.offset_y) - int(roi.offset_y) % bv
        if frame_height is None:
            rows = SENSOR_HEIGHT - offset if roi is None else int(roi.height)
            frame_height = max(1, rows // bv)
        return cls(offset_y=offset, binning_vertical=bv, height=int(frame_height))

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class BandLayout:
    """Which rows of a captured frame become HSI bands, and their wavelengths."""

    row_start: int  # frame rows, end exclusive
    row_end: int
    wavelengths_nm: list[float]  # one per frame row, in frame-row order
    flip: bool  # True when the wavelength decreases with the frame row
    coverage_nm: tuple[float, float]
    complete: bool  # the frame covers the whole requested range

    @property
    def bands(self) -> int:
        return self.row_end - self.row_start


# ---------------------------------------------------------------------------
# Calibration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SpectralLine:
    sensor_row: float
    label: str
    wavelength_nm: float | None = None  # known wavelength, None when unidentified
    order: int = 1  # diffraction order (0 = zero order); negative on the other side
    used_in_fit: bool = False
    predicted_nm: float | None = None  # what the fitted model says about this row
    peak_dn: float | None = None
    fwhm_rows: float | None = None


@dataclass(frozen=True)
class SpectralCalibration:
    zero_order_row: float
    side: int  # -1: calibrated order lies at smaller rows than the zero order
    coefficients: tuple[float, ...]  # wavelength = sum(c[k] * d**(k + 1))
    range_nm: tuple[float, float] = DEFAULT_RANGE_NM
    lines: tuple[SpectralLine, ...] = ()
    tilt_rows_per_column: float = 0.0
    method: str = "laser"
    source: str | None = None
    created_at: str | None = None
    notes: tuple[str, ...] = ()
    # Camera the calibration was measured on. The grating/sensor mapping is
    # specific to one camera; profiles of another camera must not use it.
    camera_serial: str | None = None

    # --- model ---------------------------------------------------------------

    def distance(self, sensor_row: float) -> float:
        return self.side * (sensor_row - self.zero_order_row)

    def wavelength_at(self, sensor_row: float) -> float:
        d = self.distance(sensor_row)
        return float(sum(c * d ** (k + 1) for k, c in enumerate(self.coefficients)))

    def sensor_row_for(self, wavelength_nm: float) -> float:
        c1 = self.coefficients[0]
        d = wavelength_nm / c1
        for _ in range(20):
            value = sum(c * d ** (k + 1) for k, c in enumerate(self.coefficients)) - wavelength_nm
            slope = sum((k + 1) * c * d**k for k, c in enumerate(self.coefficients))
            step = value / slope
            d -= step
            if abs(step) < 1e-6:
                break
        return float(self.zero_order_row + self.side * d)

    def nm_per_row(self, wavelength_nm: float) -> float:
        d = self.distance(self.sensor_row_for(wavelength_nm))
        return float(sum((k + 1) * c * d**k for k, c in enumerate(self.coefficients)))

    def sensor_rows_for_range(self, range_nm: tuple[float, float] | None = None) -> tuple[float, float]:
        lo, hi = range_nm or self.range_nm
        a, b = self.sensor_row_for(lo), self.sensor_row_for(hi)
        return (min(a, b), max(a, b))

    # --- capture ----------------------------------------------------------------

    def recommended_capture_roi(
        self,
        *,
        binning_vertical: int = 1,
        margin_rows: int = 8,
        align: int = 4,
        sensor_width: int = SENSOR_WIDTH,
        sensor_height: int = SENSOR_HEIGHT,
    ) -> SensorRoi:
        """Full-width sensor ROI that covers ``range_nm`` (plus a margin)."""

        first, last = self.sensor_rows_for_range()
        step = max(align, 2 * max(1, int(binning_vertical)))
        top = max(0, int(math.floor(first)) - margin_rows)
        top -= top % step
        bottom = min(sensor_height, int(math.ceil(last)) + 1 + margin_rows)
        height = bottom - top
        height += (-height) % step
        if top + height > sensor_height:
            height -= step * math.ceil((top + height - sensor_height) / step)
        return SensorRoi.from_xywh(0, top, sensor_width, height)

    def band_layout(
        self,
        geometry: CaptureGeometry,
        range_nm: tuple[float, float] | None = None,
    ) -> BandLayout | None:
        """Frame rows inside the spectral range; None when the frame misses it entirely."""

        lo, hi = range_nm or self.range_nm
        rows: list[int] = []
        wavelengths: list[float] = []
        for row in range(geometry.height):
            wavelength = self.wavelength_at(geometry.sensor_row(row))
            if lo - 1e-6 <= wavelength <= hi + 1e-6:
                rows.append(row)
                wavelengths.append(round(wavelength, 2))
        if not rows:
            return None
        start, end = rows[0], rows[-1] + 1
        # Rows inside the range are contiguous: wavelength is monotonic in row.
        flip = self.side < 0
        # The outermost row centre may sit up to one row step inside the range.
        step = max(self.nm_per_row(lo), self.nm_per_row(hi)) * geometry.binning_vertical
        covered = (min(wavelengths), max(wavelengths))
        complete = covered[0] <= lo + step + 1e-6 and covered[1] >= hi - step - 1e-6
        return BandLayout(
            row_start=start,
            row_end=end,
            wavelengths_nm=wavelengths,
            flip=flip,
            coverage_nm=covered,
            complete=complete,
        )

    def wavelengths_for_frame_rows(self, geometry: CaptureGeometry, start: int, end: int) -> list[float]:
        return [round(self.wavelength_at(geometry.sensor_row(row)), 2) for row in range(start, end)]

    # --- persistence ----------------------------------------------------------

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["coefficients"] = list(self.coefficients)
        payload["range_nm"] = list(self.range_nm)
        payload["lines"] = [asdict(line) for line in self.lines]
        payload["notes"] = list(self.notes)
        payload["derived"] = {
            "rows_for_range": list(self.sensor_rows_for_range()),
            "nm_per_row_at_center": self.nm_per_row(sum(self.range_nm) / 2),
            "recommended_capture_roi": _roi_dict(self.recommended_capture_roi()),
        }
        return payload

    @classmethod
    def from_dict(cls, data: dict) -> SpectralCalibration:
        lines = tuple(SpectralLine(**line) for line in data.get("lines", []))
        return cls(
            zero_order_row=float(data["zero_order_row"]),
            side=int(data["side"]),
            coefficients=tuple(float(c) for c in data["coefficients"]),
            range_nm=tuple(float(v) for v in data.get("range_nm", DEFAULT_RANGE_NM)),  # type: ignore[arg-type]
            lines=lines,
            tilt_rows_per_column=float(data.get("tilt_rows_per_column", 0.0)),
            method=str(data.get("method", "laser")),
            source=data.get("source"),
            created_at=data.get("created_at"),
            notes=tuple(data.get("notes", [])),
            camera_serial=data.get("camera_serial"),
        )

    def save(self, calibration_dir: Path) -> Path:
        path = Path(calibration_dir) / CALIBRATION_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        temporary.replace(path)
        return path


def load_spectral_calibration(calibration_dir: Path | None) -> SpectralCalibration | None:
    if calibration_dir is None:
        return None
    path = Path(calibration_dir) / CALIBRATION_FILE
    if not path.is_file():
        return None
    try:
        return SpectralCalibration.from_dict(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _roi_dict(roi: SensorRoi) -> dict:
    return {"x": roi.offset_x, "y": roi.offset_y, "width": roi.width, "height": roi.height}


def fit_dispersion(zero_order_row: float, side: int, points: list[tuple[float, float]]) -> tuple[float, ...]:
    """Least-squares fit through the origin: one point -> linear, two or more -> quadratic."""

    if not points:
        raise SpectralCalibrationError("Нет опорных линий для калибровки")
    d = np.array([side * (row - zero_order_row) for row, _ in points], dtype=float)
    wavelength = np.array([value for _, value in points], dtype=float)
    if np.any(d <= 0):
        raise SpectralCalibrationError("Опорная линия лежит не по ту сторону нулевого порядка")
    if len(points) == 1:
        return (float(wavelength[0] / d[0]),)
    design = np.stack([d, d**2], axis=1)
    coefficients, *_ = np.linalg.lstsq(design, wavelength, rcond=None)
    return (float(coefficients[0]), float(coefficients[1]))


# ---------------------------------------------------------------------------
# Line detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Peak:
    row: float  # frame rows, sub-pixel centroid
    height: float  # above the local baseline
    fwhm: float  # frame rows
    saturated: bool = False


def _baseline(profile: np.ndarray, window: int) -> np.ndarray:
    return _column_baseline(profile[:, None], window)[:, 0]


def _column_baseline(image: np.ndarray, window: int) -> np.ndarray:
    """Median along sensor rows, repeating the nearest row at each edge."""
    result = np.empty_like(image)
    if not image.size:
        return result
    window = max(5, window | 1)
    radius = window // 2
    # Partition copies its input. A full 1536 × 2048 frame with a 41-row
    # window would need almost 1 GiB, so process up to 16 MiB of windows at once.
    height, width = image.shape
    columns = max(1, (16 * 1024**2) // (height * window * image.itemsize))
    for start in range(0, width, columns):
        block = slice(start, start + columns)
        padded = np.pad(image[:, block], ((radius, radius), (0, 0)), mode="edge")
        windows = np.lib.stride_tricks.sliding_window_view(padded, window, axis=0)
        result[:, block] = np.partition(windows, radius, axis=-1)[..., radius]
    return result


def find_narrow_peaks(
    profile: np.ndarray,
    *,
    window: int = BASELINE_WINDOW_ROWS,
    max_fwhm: float = MAX_LINE_FWHM_ROWS,
    min_snr: float = 8.0,
    min_fraction: float = 0.01,
    saturated_rows: np.ndarray | None = None,
) -> list[Peak]:
    """Narrow peaks of a row profile above a broad (lamp) baseline."""

    profile = np.asarray(profile, dtype=np.float64)
    if profile.size < 7:
        return []
    high = profile - _baseline(profile, window)
    noise = 1.4826 * float(np.median(np.abs(high - np.median(high)))) or 1e-6
    threshold = max(min_snr * noise, min_fraction * float(high.max()))
    peaks: list[Peak] = []
    candidates = np.where(
        (high[1:-1] > threshold) & (high[1:-1] >= high[:-2]) & (high[1:-1] >= high[2:])
    )[0] + 1
    taken = np.zeros(profile.size, dtype=bool)
    for index in sorted(candidates, key=lambda i: -high[i]):
        if taken[index]:
            continue
        top = high[index]
        left = index
        while left > 0 and high[left - 1] > top / 2:
            left -= 1
        right = index
        while right < profile.size - 1 and high[right + 1] > top / 2:
            right += 1
        fwhm = float(right - left + 1)
        lo, hi = max(0, left - 2), min(profile.size, right + 3)
        taken[max(0, left - 3) : min(profile.size, right + 4)] = True
        if fwhm > max_fwhm:
            continue
        weights = np.clip(high[lo:hi], 0, None)
        if weights.sum() <= 0:
            continue
        centroid = float((np.arange(lo, hi) * weights).sum() / weights.sum())
        saturated = bool(saturated_rows is not None and saturated_rows[lo:hi].any())
        peaks.append(Peak(row=centroid, height=float(top), fwhm=fwhm, saturated=saturated))
    return sorted(peaks, key=lambda peak: peak.row)


def to_12bit(frame: np.ndarray) -> np.ndarray:
    """Camera frames as 12-bit floats: Mono16 carries 12 bits in the upper bits, Mono8 the top 8."""

    if frame.dtype == np.uint8:
        return frame.astype(np.float32) * 16.0
    if frame.dtype == np.uint16:
        return (frame >> (16 - SENSOR_BITS)).astype(np.float32)
    return frame.astype(np.float32)


@dataclass
class LaserFit:
    calibration: SpectralCalibration
    laser_frames: int
    frames_total: int
    lamp_zero_order_row: float | None
    symmetry_error_rows: float | None
    warnings: list[str] = field(default_factory=list)


FrameSource = Callable[[], Iterator[np.ndarray]]


def calibrate_from_laser(
    frames: FrameSource,
    geometry: CaptureGeometry,
    *,
    laser_nm: float = 532.0,
    range_nm: tuple[float, float] = DEFAULT_RANGE_NM,
    source: str | None = None,
) -> LaserFit:
    """Find the zero order and the laser lines in a recording and fit the dispersion.

    Works for a laser held still in the slit's view (every frame) and for a
    pass where the slit sweeps over the laser spot (some frames).
    """

    warnings: list[str] = []
    mean: np.ndarray | None = None
    peak: np.ndarray | None = None
    count = 0
    for frame in frames():
        values = to_12bit(frame)
        if mean is None:
            mean = np.zeros_like(values, dtype=np.float64)
            peak = values.copy()
        mean += values
        np.maximum(peak, values, out=peak)
        count += 1
    if mean is None or peak is None or count == 0:
        raise SpectralCalibrationError("В записи нет кадров")
    mean /= count
    height, width = mean.shape
    if height != geometry.height:
        geometry = replace(geometry, height=height)
    window = max(9, BASELINE_WINDOW_ROWS // geometry.binning_vertical)
    max_fwhm = max(6.0, MAX_LINE_FWHM_ROWS / geometry.binning_vertical)

    # --- zero order from the whole width (lamp light, or the laser itself) ------
    full_profile = mean.mean(axis=1)
    full_peaks = find_narrow_peaks(full_profile, window=window, max_fwhm=max_fwhm)
    lamp_zero = max(full_peaks, key=lambda p: p.height) if full_peaks else None

    # Rows near the zero order change with the scene in every column; keep
    # them out of the laser search.
    keep = np.ones(height, dtype=bool)
    if lamp_zero is not None:
        reach = MIN_ORDER_DISTANCE_ROWS / geometry.binning_vertical
        keep[max(0, int(lamp_zero.row - reach)) : int(lamp_zero.row + reach) + 1] = False

    # --- columns lit by the laser -------------------------------------------------
    # A pass sweeps the slit over the spot: the laser shows up in some frames
    # only, so max - mean isolates it (broad scene changes are removed by the
    # row high-pass).  A laser held still shows up in the mean itself.
    transient = peak - mean
    transient = transient - _column_baseline(transient, window)
    column_signal = _smooth(np.where(keep[:, None], transient, 0.0).max(axis=0), 9)
    moving = count >= 5 and float(column_signal.max()) > 5.0 * max(float(np.median(column_signal)), 1.0)
    if not moving:
        high = mean - _column_baseline(mean, window)
        column_signal = _smooth(np.where(keep[:, None], high, 0.0).max(axis=0), 9)
    top = float(column_signal.max())
    if top <= 0:
        raise SpectralCalibrationError("Лазерная линия не найдена")
    centre = int(np.argmax(column_signal))
    c0, c1 = _contiguous_span(column_signal > 0.3 * top, centre)
    c0, c1 = max(0, c0 - 2), min(width, c1 + 3)

    # --- line positions: per laser frame (moving) or from the mean (static) -------
    profiles: list[tuple[np.ndarray, np.ndarray]] = []
    laser_frames = 0
    if moving:
        reference = mean[:, c0:c1].sum(axis=1)
        scores: list[float] = []
        for frame in frames():
            excess = to_12bit(frame)[:, c0:c1].sum(axis=1) - reference
            excess = excess - _baseline(excess, window)
            scores.append(float(excess[keep].max()) if keep.any() else float(excess.max()))
        threshold = 0.1 * max(scores)
        for score, frame in zip(scores, frames()):
            if score < threshold:
                continue
            block = to_12bit(frame)[:, c0:c1]
            profiles.append((block.sum(axis=1) - reference, (block >= SATURATED_DN).any(axis=1)))
            laser_frames += 1
        # The zero order of the lamp is subtracted with the mean; measure it on the mean.
        profiles.append((mean[:, c0:c1].sum(axis=1), np.zeros(height, dtype=bool)))
    else:
        block = mean[:, c0:c1]
        profiles.append((block.sum(axis=1), (peak[:, c0:c1] >= SATURATED_DN).any(axis=1)))
        laser_frames = count

    observations: dict[int, list[Peak]] = {}
    for profile, saturated in profiles:
        for found in find_narrow_peaks(profile, window=window, max_fwhm=max_fwhm, saturated_rows=saturated):
            key = int(round(found.row / 3.0))
            observations.setdefault(key, []).append(found)
    merged = _merge_observations(observations, len(profiles))
    if not merged:
        raise SpectralCalibrationError("В столбцах лазера нет узких линий")

    # --- identify ---------------------------------------------------------------------
    zero = _pick_zero_order(merged, lamp_zero)
    z_frame = zero.row
    sensor = geometry.sensor_row
    z = sensor(z_frame)
    others = [p for p in merged if abs(sensor(p.row) - z) >= MIN_ORDER_DISTANCE_ROWS]
    if not others:
        raise SpectralCalibrationError("Найден только нулевой порядок, линии лазера в кадре нет")
    first = max(others, key=lambda p: p.height)
    d1 = abs(sensor(first.row) - z)
    side_first = 1 if sensor(first.row) > z else -1
    mirror = [p for p in others if (1 if sensor(p.row) > z else -1) != side_first and abs(abs(sensor(p.row) - z) - d1) <= max(SYMMETRY_TOLERANCE_ROWS, 0.02 * d1)]
    symmetry_error = None
    if mirror:
        partner = min(mirror, key=lambda p: abs(abs(sensor(p.row) - z) - d1))
        symmetry_error = abs(sensor(partner.row) - z) - d1
    else:
        warnings.append("Симметричная линия в другом порядке не видна — нулевой порядок не подтверждён")

    # Which order to calibrate: the side where the whole range fits on the sensor.
    k_linear = laser_nm / d1
    candidates_side = []
    for side in (-1, 1):
        far = z + side * range_nm[1] / k_linear
        near = z + side * range_nm[0] / k_linear
        if 0 <= min(far, near) and max(far, near) <= SENSOR_HEIGHT - 1:
            candidates_side.append(side)
    if side_first in candidates_side or not candidates_side:
        side = side_first
    else:
        side = candidates_side[0]
    if not candidates_side:
        warnings.append("Диапазон не помещается на сенсор целиком ни в одном порядке")

    def on_side(p: Peak) -> bool:
        return side * (sensor(p.row) - z) > 0

    first_lines = [p for p in others if on_side(p) and abs(abs(sensor(p.row) - z) - d1) <= max(SYMMETRY_TOLERANCE_ROWS, 0.02 * d1)]
    if not first_lines:
        raise SpectralCalibrationError("Линия лазера в выбранном порядке не найдена")
    first_line = max(first_lines, key=lambda p: p.height)
    points = [(sensor(first_line.row), laser_nm)]
    second_line = None
    for p in others:
        if p is first_line or not on_side(p):
            continue
        ratio = abs(sensor(p.row) - z) / abs(sensor(first_line.row) - z)
        if abs(ratio - 2.0) <= 2.0 * SECOND_ORDER_TOLERANCE:
            if second_line is None or p.height > second_line.height:
                second_line = p
    if second_line is not None:
        points.append((sensor(second_line.row), 2.0 * laser_nm))
    else:
        warnings.append("Второй порядок лазера не найден — дисперсия линейная (точность хуже на краях)")

    coefficients = fit_dispersion(z, side, points)
    model = SpectralCalibration(zero_order_row=z, side=side, coefficients=coefficients, range_nm=range_nm)

    lines: list[SpectralLine] = [
        SpectralLine(sensor_row=z, label="нулевой порядок", wavelength_nm=0.0, order=0, peak_dn=zero.height, fwhm_rows=zero.fwhm * geometry.binning_vertical)
    ]
    for p in merged:
        if p is zero:
            continue
        row = sensor(p.row)
        distance = row - z
        if abs(distance) < MIN_ORDER_DISTANCE_ROWS:
            continue
        same_side = side * distance > 0
        predicted = model.wavelength_at(row) if same_side else SpectralCalibration(z, -side, coefficients).wavelength_at(row)
        if p is first_line:
            label, known, order, used = f"лазер {laser_nm:g} нм, 1-й порядок", laser_nm, side, True
        elif p is second_line:
            label, known, order, used = f"лазер {laser_nm:g} нм, 2-й порядок (= {2 * laser_nm:g} нм)", 2 * laser_nm, 2 * side, True
        elif not same_side and abs(abs(distance) - d1) <= max(SYMMETRY_TOLERANCE_ROWS, 0.02 * d1):
            label, known, order, used = f"лазер {laser_nm:g} нм, 1-й порядок (другая сторона)", laser_nm, -side, False
        else:
            label, known, order, used = f"≈{predicted:.0f} нм", None, side if same_side else -side, False
        lines.append(
            SpectralLine(
                sensor_row=round(row, 2),
                label=label,
                wavelength_nm=known,
                order=order,
                used_in_fit=used,
                predicted_nm=round(predicted, 2),
                peak_dn=round(p.height, 1),
                fwhm_rows=round(p.fwhm * geometry.binning_vertical, 1),
            )
        )

    tilt = _zero_order_tilt(mean, lamp_zero, window, max_fwhm, geometry) if lamp_zero else 0.0
    notes = tuple(warnings)
    calibration = SpectralCalibration(
        zero_order_row=round(z, 3),
        side=side,
        coefficients=coefficients,
        range_nm=range_nm,
        lines=tuple(lines),
        tilt_rows_per_column=tilt,
        method="laser_2nd_order" if second_line is not None else "laser_linear",
        source=source,
        created_at=datetime.now(timezone.utc).isoformat(),
        notes=notes,
    )
    for line in lines:
        if line.wavelength_nm is not None and line.order != 0 and line.predicted_nm is not None and line.used_in_fit:
            if abs(line.predicted_nm - line.wavelength_nm) > 2.0:
                warnings.append(f"Невязка {line.label}: {line.predicted_nm - line.wavelength_nm:+.1f} нм")
    return LaserFit(
        calibration=calibration,
        laser_frames=laser_frames,
        frames_total=count,
        lamp_zero_order_row=sensor(lamp_zero.row) if lamp_zero else None,
        symmetry_error_rows=None if symmetry_error is None else round(float(symmetry_error) * 1.0, 2),
        warnings=warnings,
    )


def _smooth(values: np.ndarray, width: int) -> np.ndarray:
    kernel = np.ones(width) / width
    return np.convolve(values, kernel, mode="same")


def _contiguous_span(mask: np.ndarray, index: int) -> tuple[int, int]:
    left = index
    while left > 0 and mask[left - 1]:
        left -= 1
    right = index
    while right < mask.size - 1 and mask[right + 1]:
        right += 1
    return left, right + 1


def _merge_observations(observations: dict[int, list[Peak]], frames: int) -> list[Peak]:
    """One peak per line: unsaturated observations preferred, median position."""

    groups: list[list[Peak]] = []
    for key in sorted(observations):
        items = observations[key]
        if groups and abs(np.median([p.row for p in groups[-1]]) - np.median([p.row for p in items])) < 4:
            groups[-1].extend(items)
        else:
            groups.append(list(items))
    merged: list[Peak] = []
    minimum = max(1, int(0.1 * frames)) if frames > 3 else 1
    for items in groups:
        if len(items) < minimum:
            continue
        clean = [p for p in items if not p.saturated] or items
        merged.append(
            Peak(
                row=float(np.median([p.row for p in clean])),
                height=float(max(p.height for p in items)),
                fwhm=float(np.median([p.fwhm for p in clean])),
                saturated=all(p.saturated for p in items),
            )
        )
    return merged


def _pick_zero_order(peaks: list[Peak], lamp_zero: Peak | None) -> Peak:
    if lamp_zero is not None:
        near = [p for p in peaks if abs(p.row - lamp_zero.row) <= 6]
        if near:
            return max(near, key=lambda p: p.height)
        return lamp_zero
    # Without lamp light the zero order is the line with symmetric partners;
    # fall back to the brightest one.
    best, best_pairs = None, -1
    for candidate in peaks:
        pairs = 0
        for other in peaks:
            d = other.row - candidate.row
            if d <= 0:
                continue
            if any(abs((candidate.row - mirror.row) - d) <= SYMMETRY_TOLERANCE_ROWS for mirror in peaks if mirror.row < candidate.row):
                pairs += 1
        if pairs > best_pairs or (pairs == best_pairs and best is not None and candidate.height > best.height):
            best, best_pairs = candidate, pairs
    return best or max(peaks, key=lambda p: p.height)


def _zero_order_tilt(
    mean: np.ndarray,
    lamp_zero: Peak,
    window: int,
    max_fwhm: float,
    geometry: CaptureGeometry,
) -> float:
    """Rows the zero order moves per sensor column (0 = perfectly horizontal)."""

    width = mean.shape[1]
    block = max(16, width // 32)
    xs: list[float] = []
    ys: list[float] = []
    lo = max(0, int(lamp_zero.row) - 15)
    hi = min(mean.shape[0], int(lamp_zero.row) + 16)
    for start in range(0, width - block + 1, block):
        profile = mean[lo:hi, start : start + block].mean(axis=1)
        found = find_narrow_peaks(profile, window=min(window, (hi - lo) | 1), max_fwhm=max_fwhm, min_snr=6)
        if not found:
            continue
        best = max(found, key=lambda p: p.height)
        xs.append(start + block / 2)
        ys.append(geometry.sensor_row(lo + best.row))
    if len(xs) < 4:
        return 0.0
    slope = float(np.polyfit(np.array(xs), np.array(ys), 1)[0])
    return round(slope, 6)


# ---------------------------------------------------------------------------
# Recording frame sources
# ---------------------------------------------------------------------------


def recording_frame_source(path: Path, *, max_frames: int = 2000) -> FrameSource:
    """Re-iterable frame source for a recording (PNG folder, packed Mono16 AVI or 8-bit AVI)."""

    path = Path(path)
    if path.is_dir():
        files = sorted(p for p in path.iterdir() if p.suffix.lower() in {".png", ".tif", ".tiff"})
        if not files:
            raise SpectralCalibrationError(f"В папке нет кадров: {path}")
        stride = max(1, math.ceil(len(files) / max_frames))
        chosen = files[::stride]

        def iterate_files() -> Iterator[np.ndarray]:
            import cv2

            for file in chosen:
                image = cv2.imread(str(file), cv2.IMREAD_UNCHANGED)
                if image is not None:
                    yield image if image.ndim == 2 else image[:, :, 0]

        return iterate_files

    if path.suffix.lower() in {".avi", ".mp4"}:

        def iterate_video() -> Iterator[np.ndarray]:
            import cv2

            from .video_writer import unpack_mono16_from_bgr

            capture = cv2.VideoCapture(str(path))
            try:
                produced = 0
                while produced < max_frames:
                    ok, image = capture.read()
                    if not ok:
                        break
                    produced += 1
                    if image.ndim == 3 and not image[:, :, 0].any() and image[:, :, 2].any():
                        yield unpack_mono16_from_bgr(image)
                    elif image.ndim == 3:
                        yield image[:, :, 0]
                    else:
                        yield image
            finally:
                capture.release()

        return iterate_video

    raise SpectralCalibrationError(f"Неподдерживаемый источник кадров: {path}")


def frames_from_arrays(frames: Iterable[np.ndarray]) -> FrameSource:
    stored = list(frames)

    def iterate() -> Iterator[np.ndarray]:
        yield from stored

    return iterate
