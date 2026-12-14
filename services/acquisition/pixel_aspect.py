"""Square-pixel calibration from a scan of a round object.

Across the slit a pixel covers a fixed width on the object (optics); along
the scan a line covers ``units_per_line`` of slider travel.  A circle scanned
with the wrong step comes out as an axis-aligned ellipse, and the ratio of its
axes is exactly the correction for the step:

    square_step = scan_step * height_lines / width_px

A dark round object (lens cap, black disc) on the white PTFE is found in a
near-infrared image, where fruit and plant tissue stay bright.  With its real
diameter the same fit also gives millimetres per pixel and per slider unit.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np

from tis_camera.build_metadata import build_metadata_path_for_source
from tis_camera.spectral_calibration import recording_frame_source, to_12bit

DEFAULT_BAND_NM = (550.0, 750.0)
# Object pixels: darker than this fraction of the per-column PTFE level.
DARK_FRACTION = 0.5
MIN_AREA_PX = 2000
MIN_RECTANGULARITY = 0.9  # area / min-area bounding rectangle
MIN_ELLIPSE_FILL = 0.9  # area / area of the moment ellipse
EDGE_REFINE_MAX_TILT_DEG = 3.0

ID1_CARD_MM = (85.60, 53.98)  # bank / ID card (ISO/IEC 7810 ID-1)


class PixelAspectError(RuntimeError):
    pass


@dataclass
class ShapeAspect:
    """Line stretch that makes a blob's second moments match a known shape."""

    aspect: float  # one line spans this many pixels (k)
    scale_px_per_mm: float
    long_axis_deg: float  # orientation of the long side in corrected space (0 = across)


def solve_aspect_from_moments(
    sxx: float, syy: float, sxy: float, *, long_mm: float, short_mm: float, shape: str = "rectangle"
) -> list[ShapeAspect]:
    """Find k with eig(C'(k)) ratio = (long/short)^2, C'(k) = cov of (x, k*y).

    Works at any rotation.  For a near-axis-aligned shape there are two roots
    (long side across or along the scan); the one with the major axis closer
    to the across-track direction is returned first, so place the long side
    across the slit line, or pass the ambiguity on to the caller.
    """

    target = (long_mm / short_mm) ** 2
    factor = 12.0 if shape == "rectangle" else 16.0

    def eig(k: float) -> tuple[float, float, float]:
        a, b, c = sxx, k * k * syy, k * sxy
        mean = 0.5 * (a + b)
        diff = math.sqrt(max(0.0, 0.25 * (a - b) ** 2 + c * c))
        angle = 0.5 * math.degrees(math.atan2(2 * c, a - b))
        return mean + diff, mean - diff, angle

    ks = np.exp(np.linspace(math.log(0.1), math.log(10.0), 4001))
    values = []
    for k in ks:
        l1, l2, _ = eig(float(k))
        values.append(math.log(l1 / max(l2, 1e-12)) - math.log(target))
    values = np.array(values)
    roots: list[float] = []
    for i in np.flatnonzero(np.sign(values[:-1]) != np.sign(values[1:])):
        lo, hi = float(ks[i]), float(ks[i + 1])
        for _ in range(60):
            mid = math.sqrt(lo * hi)
            l1, l2, _ = eig(mid)
            f = math.log(l1 / max(l2, 1e-12)) - math.log(target)
            if (f > 0) == (values[i] > 0):
                lo = mid
            else:
                hi = mid
        roots.append(math.sqrt(lo * hi))
    if not roots and abs(target - 1.0) < 1e-9:
        roots = [math.sqrt(sxx / syy)]
    if not roots:
        raise PixelAspectError("Форма предмета не согласуется с заданными размерами")
    results = []
    for k in roots:
        l1, l2, angle = eig(k)
        results.append(ShapeAspect(k, math.sqrt(factor * l1) / long_mm, angle))
    results.sort(key=lambda r: abs(r.long_axis_deg))
    return results


def pick_root(roots: list[ShapeAspect], long_side: str) -> ShapeAspect:
    if long_side == "across":
        candidates = [r for r in roots if abs(r.long_axis_deg) <= 45]
    elif long_side == "along":
        candidates = [r for r in roots if abs(r.long_axis_deg) > 45]
    else:
        candidates = roots if len(roots) == 1 else []
        if not candidates:
            raise PixelAspectError(
                "Ориентация неоднозначна: укажите, лежит ли длинная сторона вдоль хода слайдера или поперёк"
            )
    if not candidates:
        raise PixelAspectError("Нет решения для заданной ориентации длинной стороны")
    return candidates[0]


@dataclass
class RoundObjectFit:
    center_line: float
    center_column: float
    width_px: float  # across-track diameter
    height_lines: float  # along-track diameter
    tilt_deg: float  # orientation of the major axis against the image axes
    fill: float
    area_px: int
    aspect: float  # width_px / height_lines: one line spans this many pixels

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PixelAspectResult:
    fit: RoundObjectFit
    scan_units_per_line: float
    binning_horizontal: int
    square_units_per_line: float  # for the scan's horizontal binning
    square_units_per_line_1x: float  # for horizontal binning 1 (stored in the profile)
    mm_per_pixel_1x: float | None = None
    mm_per_unit: float | None = None
    lines_analyzed: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["fit"] = self.fit.to_dict()
        return payload


@dataclass
class ObjectMeasurement:
    kind: str
    center_line: float
    center_column: float
    area_px: int
    rectangularity: float
    ellipse_fill: float
    aspect_moments: float
    aspect: float  # one line spans this many pixels (k)
    method: str
    width_px: float | None = None  # edge-to-edge across the slit (axis-aligned rectangles)
    height_lines: float | None = None  # edge-to-edge along the scan
    long_axis_deg: float = 0.0
    px_per_mm: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class PixelAspectResult:
    measurement: ObjectMeasurement
    scan_units_per_line: float
    binning_horizontal: int
    square_units_per_line: float  # for the scan's horizontal binning
    square_units_per_line_1x: float  # for horizontal binning 1 (stored in the profile)
    mm_per_pixel_1x: float
    mm_per_unit: float
    lines_analyzed: int = 0
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["measurement"] = self.measurement.to_dict()
        return payload


def _ratio_image(image: np.ndarray, black_level: float) -> np.ndarray:
    """Signal relative to the per-column panel level (flat-field by the scan itself)."""

    signal = np.asarray(image, dtype=np.float64) - black_level
    reference = np.percentile(signal, 90, axis=0)
    reference = np.where(reference > 1e-6, reference, np.nan)
    return np.nan_to_num(signal / reference[None, :], nan=1.0)


def _object_mask(ratio: np.ndarray) -> np.ndarray:
    from scipy import ndimage

    mask = ndimage.binary_opening(ratio < DARK_FRACTION, structure=np.ones((3, 3)))
    return ndimage.binary_fill_holes(mask)


def _edge_extent(ratio: np.ndarray, blob: np.ndarray, background: np.ndarray, axis: int) -> float | None:
    """Median edge-to-edge size (50 % crossings) through the middle of a blob.

    ``axis=1``: width across columns on the central lines; ``axis=0``: height
    along lines on the central columns.  Crossings are searched only next to
    the blob's own border, so neighbouring objects do not disturb them.
    """

    if axis == 0:
        ratio, blob, background = ratio.T, blob.T, background.T
    rows = np.flatnonzero(blob.any(axis=1))
    lo, hi = np.percentile(rows, [25, 75]).astype(int)
    window = 25
    sizes = []
    for r in range(lo, hi + 1, 2):
        inside_idx = np.flatnonzero(blob[r])
        if inside_idx.size < 20:
            continue
        b0, b1 = inside_idx[0], inside_idx[-1]
        profile = ratio[r]
        core = profile[b0 + (b1 - b0) // 3 : b1 - (b1 - b0) // 3]
        out_vals = profile[background[r]]
        if core.size == 0 or out_vals.size < 20:
            continue
        level = 0.5 * (np.median(core) + np.median(out_vals))

        def crossing(center: int, rising: bool) -> float | None:
            a, b = max(1, center - window), min(profile.size - 1, center + window)
            seg = profile[a:b]
            hit = np.flatnonzero((seg[:-1] - level) * (seg[1:] - level) <= 0)
            if hit.size == 0:
                return None
            i = hit[np.argmin(abs(hit + a - center))]
            y0, y1 = seg[i], seg[i + 1]
            return a + i + (0.0 if y1 == y0 else (level - y0) / (y1 - y0))

        left, right = crossing(b0, False), crossing(b1, True)
        if left is not None and right is not None:
            sizes.append(right - left)
    return float(np.median(sizes)) if len(sizes) >= 5 else None


def measure_object(
    image: np.ndarray,
    *,
    kind: str = "rectangle",
    size_mm: tuple[float, float] = ID1_CARD_MM,
    long_side: str = "along",
    black_level: float = 0.0,
) -> ObjectMeasurement:
    """Find a flat object of known size on the white panel and solve the line stretch."""

    import cv2
    from scipy import ndimage

    from scipy.ndimage import binary_dilation

    long_mm, short_mm = max(size_mm), min(size_mm)
    ratio = _ratio_image(image, black_level)
    mask = _object_mask(ratio)
    background = ~binary_dilation(ratio < 0.9, iterations=30)
    labels, _ = ndimage.label(mask)
    lines, columns = mask.shape
    best = None
    for index, region in enumerate(ndimage.find_objects(labels), start=1):
        if region is None:
            continue
        if region[0].start == 0 or region[1].start == 0 or region[0].stop >= lines or region[1].stop >= columns:
            continue  # cut by the frame
        blob = labels[region] == index
        ys, xs = np.nonzero(blob)
        if ys.size < MIN_AREA_PX:
            continue
        y = ys + region[0].start
        x = xs + region[1].start
        # A rectangle stays a parallelogram after the along-scan stretch: test for
        # a 4-corner outline that the blob fills, not for right angles.
        contours, _ = cv2.findContours(blob.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        hull = cv2.convexHull(max(contours, key=cv2.contourArea))
        quad = cv2.approxPolyDP(hull, 0.02 * cv2.arcLength(hull, True), True)
        quad_area = cv2.contourArea(quad)
        rectangularity = ys.size / quad_area if len(quad) == 4 and quad_area > 0 else 0.0
        sxx, syy = float(x.var()), float(y.var())
        sxy = float(((x - x.mean()) * (y - y.mean())).mean())
        eigen = np.linalg.eigvalsh(np.array([[sxx, sxy], [sxy, syy]]))
        ellipse_fill = ys.size / (4 * math.pi * math.sqrt(max(eigen[0] * eigen[1], 1e-12)))
        if kind == "round":
            if ellipse_fill < MIN_ELLIPSE_FILL or rectangularity > 0.85:
                continue
        elif rectangularity < MIN_RECTANGULARITY:
            continue
        if best is None or ys.size > best[0]:
            best = (ys.size, index, region, x, y, sxx, syy, sxy, rectangularity, ellipse_fill)
    if best is None:
        what = "круглый предмет" if kind == "round" else "прямоугольник (карта)"
        raise PixelAspectError(f"На PTFE не найден {what} целиком внутри скана")
    area, index, region, x, y, sxx, syy, sxy, rectangularity, ellipse_fill = best
    shape = "round" if kind == "round" else "rectangle"
    roots = solve_aspect_from_moments(sxx, syy, sxy, long_mm=long_mm, short_mm=short_mm, shape=shape)
    root = roots[0] if shape == "round" else pick_root(roots, long_side)
    measurement = ObjectMeasurement(
        kind=kind,
        center_line=float(y.mean()),
        center_column=float(x.mean()),
        area_px=int(area),
        rectangularity=float(rectangularity),
        ellipse_fill=float(ellipse_fill),
        aspect_moments=root.aspect,
        aspect=root.aspect,
        method="moments",
        long_axis_deg=root.long_axis_deg,
        px_per_mm=root.scale_px_per_mm,
    )
    tilt = min(abs(root.long_axis_deg), abs(abs(root.long_axis_deg) - 90.0))
    if tilt <= EDGE_REFINE_MAX_TILT_DEG:
        blob_mask = labels == index
        width = _edge_extent(ratio, blob_mask, background, axis=1)
        height = _edge_extent(ratio, blob_mask, background, axis=0)
        if width and height:
            across_mm, along_mm = (short_mm, long_mm) if abs(root.long_axis_deg) > 45 else (long_mm, short_mm)
            measurement.width_px, measurement.height_lines = width, height
            measurement.px_per_mm = width / across_mm
            measurement.aspect = (width / across_mm) / (height / along_mm)
            measurement.method = "edges"
    return measurement


def broadband_image_from_recording(
    source: Path,
    *,
    band_nm: tuple[float, float] = DEFAULT_BAND_NM,
) -> tuple[np.ndarray, dict]:
    """(lines x columns) mean over the frame rows inside ``band_nm``, motion frames only."""

    meta_path = build_metadata_path_for_source(source)
    if not meta_path.is_file():
        raise PixelAspectError(f"Нет метаданных записи: {meta_path}")
    metadata = json.loads(meta_path.read_text(encoding="utf-8"))
    device = metadata.get("hyper_device_params") or {}
    wavelengths = device.get("wavelengths") or []
    roi = device.get("roi") or {}
    if not wavelengths or not roi:
        raise PixelAspectError("В метаданных записи нет длин волн каналов")
    first_row = int(roi["top_left"][1])
    rows = [first_row + i for i, w in enumerate(wavelengths) if band_nm[0] <= float(w) <= band_nm[1]]
    if not rows:
        raise PixelAspectError(f"Нет каналов в диапазоне {band_nm[0]:.0f}–{band_nm[1]:.0f} нм")
    acquisition = metadata.get("acquisition") or {}
    start = acquisition.get("motion_frame_start")
    end = acquisition.get("motion_frame_end")
    lines: list[np.ndarray] = []
    for index, frame in enumerate(recording_frame_source(source, max_frames=100_000)()):
        if start is not None and index < start:
            continue
        if end is not None and index > end:
            break
        lines.append(to_12bit(frame)[rows].mean(axis=0))
    if not lines:
        raise PixelAspectError("В записи нет кадров движения")
    return np.stack(lines), metadata


def calibrate_from_recording(
    source: Path,
    *,
    kind: str = "rectangle",
    size_mm: tuple[float, float] = ID1_CARD_MM,
    long_side: str = "along",
    band_nm: tuple[float, float] = DEFAULT_BAND_NM,
    black_level: float = 240.0,
) -> PixelAspectResult:
    source = Path(source)
    if source.suffix.lower() == ".avi" and source.with_name(f"{source.stem}_frames").is_dir():
        source = source.with_name(f"{source.stem}_frames")
    image, metadata = broadband_image_from_recording(source, band_nm=band_nm)
    acquisition = metadata.get("acquisition") or {}
    scan_step = acquisition.get("units_per_line")
    if not scan_step:
        raise PixelAspectError("Запись не из автоматического прохода: неизвестен шаг (ед./строку)")
    capture = metadata.get("capture_settings") or {}
    binning = max(1, int((capture.get("binning") or {}).get("horizontal", 1)))
    measurement = measure_object(image, kind=kind, size_mm=size_mm, long_side=long_side, black_level=black_level)
    k = measurement.aspect
    warnings: list[str] = []
    if measurement.method == "moments":
        warnings.append("Предмет повёрнут: оценка по моментам формы (точнее — положить стороной вдоль хода)")
    if abs(measurement.aspect - measurement.aspect_moments) / measurement.aspect > 0.05:
        warnings.append(
            f"Края и моменты формы расходятся: {measurement.aspect:.3f} против {measurement.aspect_moments:.3f}"
        )
    mm_per_pixel = 1.0 / measurement.px_per_mm
    mm_per_line = k * mm_per_pixel
    return PixelAspectResult(
        measurement=measurement,
        scan_units_per_line=float(scan_step),
        binning_horizontal=binning,
        square_units_per_line=float(scan_step) / k,
        square_units_per_line_1x=float(scan_step) / k / binning,
        mm_per_pixel_1x=mm_per_pixel / binning,
        mm_per_unit=mm_per_line / float(scan_step),
        lines_analyzed=int(image.shape[0]),
        warnings=warnings,
    )
