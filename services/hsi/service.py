"""HSI cube build: native push-broom assembly plus scanner corrections.

Order of one build (``HSIBuilderAdapter.build``):

1. Build parameters from the recording sidecar (``*_build_params.json``), or a
   saved calibration profile; an optional build-ROI override relabels bands
   from the recording's laser calibration (``spectral_geometry``).
2. ``build_cube`` (services/hsi/builder.py): frames -> (lines, samples, bands).
3. Dark level: a dark recording (lens cap on) averaged through the same
   pipeline, or a saved dark-current profile interpolated for exposure/gain.
4. Stray light (needs a dark level and a laser calibration): the light floor
   on sensor rows just past the short-wavelength end is subtracted per line.
5. Trim to the lines recorded while the slider moved (slider scans).
6. White reference: a marked rectangle, separate recording, or legacy
   full lines (with optional scene-wide light map). With a white reference
   the cube becomes reflectance x 10000 (uint16); without it, subtract dark.
7. Bands are put in increasing wavelength order (the -1 diffraction order
   puts long wavelengths on the first rows), then the cube is saved.
"""
from __future__ import annotations

import copy
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, Thread
from typing import Callable

import numpy as np

from services.hsi.builder import ROI, build_cube, load_build_metadata, preprocess_frame
from services.hsi.formats import save_cube
from services.hsi.quality import line_runs, raw_clipping, white_mask
from shared.morphology import binary_erosion, uniform_filter1d
from shared.schemas.hsi import BuildJobStatus, BuildParams, HsiInfo, QuicklookInfo
from tis_camera.build_metadata import build_metadata_path_for_source
from tis_camera.spectral_calibration import load_spectral_calibration


DARK_CURRENT_WORKSPACE_BYTES = 16 * 1024 * 1024
BIT_DEPTH_MISMATCH = (
    "Глубина сигнала тёмного кадра отличается от записи. Снимите тёмный ток с той же глубиной сигнала."
)


def _override_build_roi_y(build_params, y_start: int | None, y_end: int | None) -> None:
    """Override the build ROI's Y range in captured-frame coordinates.

    The build ROI crops each (already oriented) frame to the spectral strip;
    its Y axis = the captured frame's rows. X (spatial width) is preserved from
    the calibration ROI, or spans the full width when none is set.
    """
    if y_start is None and y_end is None:
        return

    hd = build_params.hyper_device_params
    roi = getattr(hd, "roi", None)

    if roi is not None and roi.top_left and roi.bottom_right:
        x0, cur_y0 = int(roi.top_left[0]), int(roi.top_left[1])
        x1, cur_y1 = int(roi.bottom_right[0]), int(roi.bottom_right[1])
    else:
        x0, x1 = 0, 100000  # slices clamp to the actual frame width
        cur_y0, cur_y1 = 0, 0

    new_y0 = int(y_start) if y_start is not None else cur_y0
    new_y1 = int(y_end) if y_end is not None else cur_y1
    if new_y1 <= new_y0:
        raise ValueError(
            f"Build ROI Y range is empty: start={new_y0}, end={new_y1} "
            "(end must be greater than start)."
        )

    hd.roi = ROI(top_left=(x0, new_y0), bottom_right=(x1, new_y1))


def _spectral_geometry(build_params) -> dict | None:
    """Laser calibration + capture geometry written into the recording sidecar."""
    geometry = (getattr(build_params, "metadata", None) or {}).get("spectral_geometry")
    return geometry if isinstance(geometry, dict) else None


def _relabel_bands(build_params, spectral_geometry: dict | None) -> None:
    """Wavelength per kept frame row from the recording's spectral calibration.

    Needed when the build ROI is overridden: the profile's static list would
    label the new rows with the wavelengths of other rows.
    """
    if not spectral_geometry:
        return
    from tis_camera.spectral_calibration import CaptureGeometry, SpectralCalibration

    hd = build_params.hyper_device_params
    roi = getattr(hd, "roi", None)
    if roi is None or not roi.top_left or not roi.bottom_right:
        return
    calibration = SpectralCalibration.from_dict(spectral_geometry["calibration"])
    capture = CaptureGeometry(**spectral_geometry["capture"])
    start, end = int(roi.top_left[1]), int(roi.bottom_right[1])
    end = min(end, capture.height)
    hd.wavelengths = calibration.wavelengths_for_frame_rows(capture, start, end)
    hd.flip_wavelengths = calibration.side < 0


def _apply_band_order(hsi, build_params) -> None:
    """Put bands in increasing wavelength order.

    The native builder keeps the legacy behaviour of ignoring
    ``flip_wavelengths``; the -1 diffraction order puts long wavelengths on
    the first frame rows, so the flip is applied here, after all corrections.
    """
    if not getattr(build_params.hyper_device_params, "flip_wavelengths", False):
        return
    if hsi.data is not None:
        hsi.data = np.ascontiguousarray(hsi.data[:, :, ::-1])
    if hsi.wavelengths:
        hsi.wavelengths = list(hsi.wavelengths)[::-1]


def _build_cube(source_path: Path, source_data_type: str, build_params):
    return build_cube(source_path, source_data_type, build_params)


REFLECTANCE_SCALE = 10_000  # reflectance cubes are stored as uint16 = R * 10000
DEFAULT_PTFE_REFLECTANCE = 0.99
# PTFE-only lines of a scan: nearly every sample is at least this fraction of
# the per-sample bright level, kept this many lines away from any object.
WHITE_LINE_RATIO = 0.85
WHITE_LINE_FRACTION = 0.98
WHITE_LINE_MARGIN = 15
MIN_WHITE_LINES = 20


def prefer_frames_folder(path: Path) -> Path:
    """Mono16 recordings keep lossless PNG frames next to the AVI: use those."""
    if path.suffix.lower() == ".avi":
        frames = path.with_name(f"{path.stem}_frames")
        if frames.is_dir():
            return frames
    return path


def _reference_build_params(path: Path, build_params):
    """Scan build parameters adapted to decode a separate reference recording.

    Cropping, rotation and spectral sampling stay the scan's (same detector
    mapping); the storage layout (bit depth, packing, frame count) comes from
    the reference's own sidecar. Scan timing (motion window) never applies.
    The bit depth is checked before any frame is decoded.
    """
    params = copy.deepcopy(build_params)
    for key in ("motion_interval_ns", "zifon_scan", "frame_count"):
        params.capture_settings.pop(key, None)
    metadata_path = build_metadata_path_for_source(path)
    if metadata_path.is_file():
        reference = load_build_metadata(metadata_path)
        scan_bits = build_params.capture_settings.get("bits_per_pixel")
        reference_bits = reference.capture_settings.get("bits_per_pixel")
        if scan_bits is not None and reference_bits is not None and scan_bits != reference_bits:
            raise ValueError(BIT_DEPTH_MISMATCH)
        params.capture_settings = reference.capture_settings
    return params


def _reference_mean(path: Path, build_params, *, kind: str, scan_dtype=None):
    """Mean (samples, bands) frame of a reference recording built like the scan."""
    path = prefer_frames_folder(Path(path))
    if not path.exists():
        raise FileNotFoundError(f"{kind} recording not found: {path}")
    source_data_type = _detect_source_data_type(path)
    params = _reference_build_params(path, build_params)
    reference = _build_cube(path, source_data_type, params)
    if reference.data is None or reference.data.shape[0] == 0:
        raise ValueError(f"{kind} recording produced no frames: {path}")
    if (
        scan_dtype is not None
        and (source_data_type == "raw" or path.suffix.lower() == ".mkv")
        and reference.data.dtype != scan_dtype
    ):
        raise ValueError(BIT_DEPTH_MISMATCH)
    return reference.data.astype(np.float32).mean(axis=0)


def _check_reference_shape(reference, hsi, kind: str) -> None:
    if reference.shape != hsi.data.shape[1:]:
        raise ValueError(
            f"{kind} frame shape {reference.shape} does not match cube line shape "
            f"{hsi.data.shape[1:]}. Record it with the same ROI, binning and "
            "build parameters as the scan."
        )


def _subtract_dark_profile(data, dark_mean) -> None:
    """Correct the owned cube in place with one bounded float32 workspace."""
    if not data.flags.c_contiguous or not data.flags.writeable:
        raise ValueError("Куб для коррекции тёмного тока должен быть непрерывным и доступным для записи")
    values_per_line = int(data.shape[1]) * int(data.shape[2])
    capacity = DARK_CURRENT_WORKSPACE_BYTES // np.dtype(np.float32).itemsize
    columns_per_chunk = min(values_per_line, max(1, capacity))
    lines_per_chunk = min(data.shape[0], max(1, capacity // columns_per_chunk))
    work = np.empty((lines_per_chunk, columns_per_chunk), dtype=np.float32)
    pixels = data.reshape(data.shape[0], values_per_line)
    dark = dark_mean.reshape(values_per_line)
    maximum = np.iinfo(data.dtype).max if np.issubdtype(data.dtype, np.integer) else None
    # Usually each chunk covers full scan lines. A detector strip larger than
    # the budget is also split along its flattened spatial/spectral axis.
    for column in range(0, values_per_line, columns_per_chunk):
        end_column = min(column + columns_per_chunk, values_per_line)
        for line in range(0, data.shape[0], lines_per_chunk):
            end_line = min(line + lines_per_chunk, data.shape[0])
            chunk = work[:end_line-line, :end_column-column]
            np.subtract(pixels[line:end_line, column:end_column], dark[None, column:end_column],
                        out=chunk, dtype=np.float32)
            if maximum is not None:
                np.clip(chunk, 0, maximum, out=chunk)
            pixels[line:end_line, column:end_column] = chunk


def _subtract_dark(hsi, dark_mean) -> None:
    hsi.data = np.ascontiguousarray(hsi.data)
    if not hsi.data.flags.writeable:
        hsi.data = hsi.data.copy()
    _subtract_dark_profile(hsi.data, dark_mean)


def _apply_dark_current(hsi, dark_path: Path, build_params) -> None:
    """Subtract the mean dark-current frame from every line of the cube.

    The dark recording is run through the exact same build pipeline
    (orientation, ROI, rotation, spectral resampling), so its per-line shape
    matches the main cube.
    """
    dark_mean = _reference_mean(Path(dark_path), build_params, kind="Dark-current", scan_dtype=hsi.data.dtype)
    if dark_mean.shape != hsi.data.shape[1:]:
        raise ValueError(
            "Dark-current frame shape "
            f"{dark_mean.shape} does not match cube line shape "
            f"{hsi.data.shape[1:]}. Use a dark source with the same resolution "
            "and build parameters as the scan."
        )
    _subtract_dark(hsi, dark_mean)


STRAY_GUARD_ROWS = 8
STRAY_SMOOTH_SAMPLES = 31


def stray_guard_rows(spectral_geometry: dict | None) -> tuple[int, int] | None:
    """Frame rows just past the short-wavelength end (toward the zero order).

    No first-order light from the lamp reaches them, so they measure light
    scattered inside the spectrograph, which sits as a flat floor under every
    band (it dominates the weak blue end).
    """
    if not spectral_geometry or not spectral_geometry.get("band_rows"):
        return None
    start, end = (int(v) for v in spectral_geometry["band_rows"])
    height = int(spectral_geometry["capture"]["height"])
    calibration = spectral_geometry["calibration"]
    capture = spectral_geometry["capture"]
    offset, binning = int(capture["offset_y"]), int(capture.get("binning_vertical", 1))
    zero_row_frame = (float(calibration["zero_order_row"]) - offset + 0.5) / binning - 0.5
    if zero_row_frame > end:
        rows = (end + 2, min(height, end + 2 + STRAY_GUARD_ROWS))
    else:
        rows = (max(0, start - 2 - STRAY_GUARD_ROWS), start - 2)
    return rows if rows[1] - rows[0] >= 4 else None


def _guard_build_params(build_params, rows: tuple[int, int]):
    """Build parameters that keep only the guard rows, unresampled."""
    params = copy.deepcopy(build_params)
    _override_build_roi_y(params, rows[0], rows[1])
    device = params.hyper_device_params
    device.flip_wavelengths = False
    device.spectral_sampling_rows = None
    device.wavelengths = [float(i) for i in range(rows[1] - rows[0])]
    params.calibration_roi = copy.deepcopy(device.roi)
    return params


def _guard_cube_median(path: Path, source_data_type: str, guard_params):
    """(lines, samples) median over the guard rows."""
    guard = _build_cube(path, source_data_type, guard_params)
    return np.median(guard.data.astype(np.float32), axis=2)


def subtract_stray_light(
    hsi,
    source_path: Path,
    source_data_type: str,
    build_params,
    spectral_geometry,
    *,
    dark_path: Path | None = None,
    dark_native=None,
):
    """Remove the scattered-light floor measured on the guard rows of every line.

    The dark floor on the same rows comes from the dark recording or, for a
    saved dark-current profile, from its native mean frame.
    """
    rows = stray_guard_rows(spectral_geometry)
    if rows is None:
        return None
    guard_params = _guard_build_params(build_params, rows)
    stray = _guard_cube_median(source_path, source_data_type, guard_params)
    if dark_path is not None:
        dark_source = prefer_frames_folder(Path(dark_path))
        dark_params = _reference_build_params(dark_source, guard_params)
        dark_floor = _guard_cube_median(dark_source, _detect_source_data_type(dark_source), dark_params).mean(axis=0)
    elif dark_native is not None:
        guard_frame = preprocess_frame(np.asarray(dark_native), guard_params.hyper_device_params)
        dark_floor = np.median(guard_frame.astype(np.float32), axis=1)
    else:
        return None
    stray = uniform_filter1d(np.clip(stray - dark_floor[None, :], 0, None), STRAY_SMOOTH_SAMPLES, axis=1)
    if stray.shape != hsi.data.shape[:2]:
        return None
    data = hsi.data
    for l0 in range(0, data.shape[0], 64):
        chunk = data[l0 : l0 + 64].astype(np.float32) - stray[l0 : l0 + 64, :, None]
        if np.issubdtype(data.dtype, np.integer):
            np.clip(chunk, 0, np.iinfo(data.dtype).max, out=chunk)
        data[l0 : l0 + 64] = chunk.astype(data.dtype)
    return float(np.median(stray))


def trim_to_motion(hsi, metadata_path: Path) -> tuple[int, int] | None:
    """Drop pre/post-roll lines recorded while the stage was not moving."""
    try:
        payload = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    acquisition = payload.get("acquisition") or {}
    start, end = acquisition.get("motion_frame_start"), acquisition.get("motion_frame_end")
    if start is None or end is None or hsi.data is None:
        return None
    start = max(0, int(start))
    end = min(int(end), hsi.data.shape[0] - 1)
    if end <= start:
        return None
    hsi.data = hsi.data[start : end + 1]
    return start, end


def _scene_ratio(data, dark):
    """Brightness relative to the white panel, per (line, sample).

    Each line is normalized by its own bright level first, so a lamp that
    lights the start of the pass less than its middle does not hide the panel.
    """
    step = max(1, data.shape[2] // 32)
    brightness = data[:, :, ::step].astype(np.float32).mean(axis=2)
    brightness -= dark[:, ::step].mean(axis=1)[None, :]
    profile = np.percentile(brightness, 95, axis=0)
    relative = brightness / np.where(profile > 1e-6, profile, np.inf)[None, :]
    line_level = np.percentile(relative, 90, axis=1)
    return relative / np.where(line_level > 1e-6, line_level, np.inf)[:, None]


def scene_white_lines(data, dark):
    """Boolean mask of cube lines that show only the white panel (PTFE).

    ``data`` is (lines, samples, bands) raw; ``dark`` is (samples, bands).
    A line qualifies when nearly every sample is close to the panel level;
    lines near objects (edges, shadows) are dropped.
    """
    white = (_scene_ratio(data, dark) > WHITE_LINE_RATIO).mean(axis=1) >= WHITE_LINE_FRACTION
    if WHITE_LINE_MARGIN:
        white = binary_erosion(white, iterations=WHITE_LINE_MARGIN, border_value=1)
    return white


def _poly_terms(u, v, degree: int):
    return np.stack([u**i * v**j for i in range(degree + 1) for j in range(degree + 1 - i)], axis=-1)


def illumination_field(data, dark, lines_mask, *, degree: int = 4, groups: int = 10, step: int = 6):
    """Smooth light map (band groups, lines, samples) fitted to every PTFE pixel.

    With the lamp fixed and the camera moving, the panel is lit differently at
    each slider position and the across-line profile changes along the pass, so
    one white line cannot correct the scan.  Every pixel that shows only PTFE
    (the strip beside the objects, gaps between them) is a sample of the light;
    a low-order 2-D polynomial per band group fills in under the objects.
    The map is 1 on the white-reference lines.
    Returns (band centers, fields, rms of the fit on PTFE pixels).
    """
    lines, samples, bands = data.shape
    panel = _scene_ratio(data, dark) > WHITE_LINE_RATIO
    panel = binary_erosion(panel, iterations=WHITE_LINE_MARGIN, border_value=1)
    li = np.arange(0, lines, step)
    si = np.arange(0, samples, step)
    grid_panel = panel[np.ix_(li, si)]
    u_all = (li[:, None] / max(lines - 1, 1)) * 2 - 1
    v_all = (si[None, :] / max(samples - 1, 1)) * 2 - 1
    uu, vv = np.broadcast_arrays(u_all, v_all)
    terms = _poly_terms(uu[grid_panel], vv[grid_panel], degree)
    selected = np.flatnonzero(lines_mask)
    edges = np.linspace(0, bands, groups + 1).astype(int)
    centers, fields, rms = [], [], []
    u_full = (np.arange(lines)[:, None] / max(lines - 1, 1)) * 2 - 1
    v_full = (np.arange(samples)[None, :] / max(samples - 1, 1)) * 2 - 1
    for g0, g1 in zip(edges[:-1], edges[1:]):
        block = data[:, :, g0:g1].astype(np.float32).mean(axis=2) - dark[:, g0:g1].mean(axis=1)[None, :]
        reference = np.median(block[selected], axis=0)
        reference = np.where(reference > 1.0, reference, np.nan)
        target = (block[np.ix_(li, si)] / reference[si][None, :])[grid_panel]
        ok = np.isfinite(target)
        coefficients = None
        for _ in range(3):  # drop PTFE scratches and specks
            coefficients, *_ = np.linalg.lstsq(terms[ok], target[ok], rcond=None)
            residual = target - terms @ coefficients
            sigma = np.nanstd(residual[ok])
            ok = ok & (np.abs(residual) < 3 * sigma)
        field = np.zeros((lines, samples), dtype=np.float32)
        k = 0
        for i in range(degree + 1):
            for j in range(degree + 1 - i):
                field += np.float32(coefficients[k]) * (u_full**i * v_full**j).astype(np.float32)
                k += 1
        field /= np.median(field[selected], axis=0)[None, :]
        centers.append(0.5 * (g0 + g1 - 1))
        fields.append(field)
        rms.append(float(np.std((target - terms @ coefficients)[ok])))
    return np.array(centers), np.stack(fields), float(np.median(rms))


def _field_for_bands(centers, fields, l0: int, l1: int, bands: int):
    """Linear interpolation of the band-group light maps onto every band (lines l0:l1)."""
    index = np.arange(bands, dtype=np.float64)
    upper = np.clip(np.searchsorted(centers, index), 1, len(centers) - 1)
    lower = upper - 1
    weight = np.clip((index - centers[lower]) / (centers[upper] - centers[lower]), 0.0, 1.0).astype(np.float32)
    chunk = fields[:, l0:l1]  # groups, lines, samples
    return chunk[lower].transpose(1, 2, 0) * (1 - weight) + chunk[upper].transpose(1, 2, 0) * weight


def _masked_white(data, selected):
    """Median per sample and band, in bounded memory even for large ROIs."""
    if selected.shape != data.shape[:2] or np.any(selected.sum(axis=0) < MIN_WHITE_LINES):
        raise ValueError(f"Нужно не менее {MIN_WHITE_LINES} пикселей эталона в каждом столбце выделенной области")
    out = np.empty(data.shape[1:], dtype=np.float32)
    for x in range(data.shape[1]):
        out[x] = np.median(data[selected[:, x], x, :], axis=0)
    return out


def _white_mean(data, lines_mask, dark=None, illumination=None):
    """Per (sample, band) median over the selected lines.

    With ``illumination`` (centers, fields) each line is first scaled to the
    reference light level of the white lines.
    """
    selected = np.flatnonzero(lines_mask)
    if illumination is None or dark is None:
        out = np.empty(data.shape[1:], dtype=np.float32)
        for b0 in range(0, data.shape[2], 32):
            out[:, b0 : b0 + 32] = np.median(data[selected, :, b0 : b0 + 32], axis=0)
        return out
    centers, fields = illumination
    rows = []
    for line in selected:
        light = _field_for_bands(centers, fields, line, line + 1, data.shape[2])[0]
        rows.append((data[line].astype(np.float32) - dark) / np.maximum(light, 1e-3) + dark)
    return np.median(np.stack(rows), axis=0)


def apply_reflectance(
    hsi, dark, white, *, panel_reflectance: float = DEFAULT_PTFE_REFLECTANCE, illumination=None
):
    """R = (raw - dark) / ((white - dark) * light) * panel_reflectance, uint16 * 10000.

    ``illumination`` = (band centers, light maps) from ``illumination_field``.
    """
    denominator = white.astype(np.float32) - dark.astype(np.float32)
    weak = denominator < 1.0
    denominator = np.where(weak, np.inf, denominator)
    gain = (panel_reflectance * REFLECTANCE_SCALE) / denominator
    data = hsi.data
    out = np.empty(data.shape, dtype=np.uint16)
    for l0 in range(0, data.shape[0], 64):
        chunk = (data[l0 : l0 + 64].astype(np.float32) - dark[None]) * gain[None]
        if illumination is not None:
            light = _field_for_bands(illumination[0], illumination[1], l0, l0 + chunk.shape[0], chunk.shape[2])
            chunk /= np.maximum(light, 1e-3)
        np.clip(chunk, 0, 65535, out=chunk)
        out[l0 : l0 + 64] = np.rint(chunk).astype(np.uint16)
    hsi.data = out
    return int(weak.sum())


def _detect_source_data_type(source_path: Path) -> str:
    if source_path.is_dir():
        return "images"
    if source_path.suffix.lower() in {".avi", ".mp4", ".mkv"}:
        return "video"
    if source_path.suffix.lower() == ".raw":
        return "raw"
    raise ValueError(f"Unsupported HSI source path: {source_path}")


def _resolve_build_metadata(source_path: Path, explicit: Path | None) -> Path:
    if explicit and explicit.is_file():
        return explicit
    candidate = build_metadata_path_for_source(source_path)
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(
        f"Build metadata not found for {source_path}. "
        f"Expected {candidate}"
    )


def _hsi_info_from_cube(
    hsi,
    *,
    hsi_id: str,
    hsi_path: Path,
    output_format: str,
    hdr_path: Path | None = None,
) -> HsiInfo:
    wavelengths = list(hsi.wavelengths or [])
    return HsiInfo(
        hsi_id=hsi_id,
        hsi_path=str(hsi_path),
        hdr_path=str(hdr_path) if hdr_path else None,
        output_format=output_format,
        bands=int(hsi.data.shape[2]) if hsi.data is not None else 0,
        width=int(hsi.data.shape[1]) if hsi.data is not None else 0,
        height=int(hsi.data.shape[0]) if hsi.data is not None else 0,
        wavelengths_nm=[float(value) for value in wavelengths],
    )


def _save_hsi_cube(hsi, output_path: Path, output_format: str) -> HsiInfo:
    """Save TIFF+.hdr or ENVI .dat+.hdr; a reflectance cube carries its scale
    as ``reflectance_scale_factor`` in metadata, written to the header."""
    output_format = output_format.lower()
    if output_format == "envi":
        base = output_path.with_suffix("") if output_path.suffix else output_path
        path = base.with_suffix(".dat")
    elif output_format == "tiff":
        path = output_path if output_path.suffix.lower() in {".tiff", ".tif"} else output_path.with_suffix(".tiff")
    else:
        raise ValueError(f"Unsupported HSI output format: {output_format}")
    data_path, hdr_path = save_cube(path, hsi)
    return _hsi_info_from_cube(
        hsi, hsi_id=data_path.stem, hsi_path=data_path,
        output_format=output_format, hdr_path=hdr_path,
    )


class HSIBuilderAdapter:
    def __init__(self, calibration_dir: Path | None = None, dark_current_dir: Path | None = None) -> None:
        self.calibration_dir = calibration_dir
        self.dark_current_dir = dark_current_dir

    def _select_calibration(self, params: BuildParams, build_params, spectral_geometry):
        """Apply the requested calibration; returns (build_params, spectral_geometry, profile).

        * "default"/"recorded": the sidecar's own grid. A build-ROI override is
          allowed only without a resampling grid, and relabels the bands from
          the recording's laser calibration.
        * a saved profile (reference-spectrum solver): replaces the grid; the
          laser geometry no longer describes the kept rows, so stray-light
          correction is off for that build.
        """
        if params.calibration_profile not in {"default", "recorded"}:
            from services.calibration.geometry import profile_path, read_profile, validate_recorded_geometry

            if self.calibration_dir is None:
                raise ValueError("Каталог калибровок недоступен")
            selected_dir = profile_path(self.calibration_dir, params.calibration_profile)
            profile = read_profile(selected_dir)
            if profile is None:
                raise ValueError("Этот профиль не содержит рассчитанную спектральную сетку")
            validate_recorded_geometry(profile, build_params.capture_settings)
            if build_params.hyper_device_params.frame_orientation != "h":
                raise ValueError("Калибровка по строкам Y требует горизонтальной ориентации записи")
            selected = load_build_metadata(selected_dir / "build_params.json")
            selected.capture_settings = build_params.capture_settings
            selected.metadata = {
                **build_params.metadata,
                "hyper_device_params": selected.metadata["hyper_device_params"],
                "calibration_profile": profile["name"],
            }
            if params.roi_y_start is not None or params.roi_y_end is not None:
                raise ValueError("Сохранённая калибровка задаёт Y и сетку целиком. Уберите ручное переопределение Y.")
            return selected, None, profile
        if params.calibration_profile != "recorded":
            if getattr(build_params.hyper_device_params, "spectral_sampling_rows", None) is not None:
                if params.roi_y_start is not None or params.roi_y_end is not None:
                    raise ValueError("Запись содержит спектральную сетку. Выберите «Из записи» или сохранённый профиль.")
            _override_build_roi_y(build_params, params.roi_y_start, params.roi_y_end)
            if params.roi_y_start is not None or params.roi_y_end is not None:
                _relabel_bands(build_params, spectral_geometry)
        return build_params, spectral_geometry, None

    def _load(self, params: BuildParams, progress: Callable[[float, str], None]) -> "_LoadedScan":
        """Steps 1-3 shared by the full build and the quicklook: source, cube, dark."""

        # 1. Source and build parameters.
        requested_source = Path(params.source_path)
        source_path = prefer_frames_folder(requested_source)
        metadata_path = _resolve_build_metadata(
            source_path,
            Path(params.metadata_path) if params.metadata_path else None,
        )
        explicit_type = params.data_source if source_path == requested_source else None
        source_data_type = explicit_type or _detect_source_data_type(source_path)
        build_params = load_build_metadata(metadata_path)
        build_params, spectral_geometry, profile = self._select_calibration(
            params, build_params, _spectral_geometry(build_params),
        )

        # 2. Frames -> cube.
        progress(0.05, "loading source")
        progress(0.1, "building HSI")
        hsi = _build_cube(source_path, source_data_type, build_params)

        # 3. Dark level: (samples, bands) float32, not yet subtracted.
        dark = None
        dark_native = None
        dark_path = Path(params.dark_current_path) if params.dark_current_path else None
        if params.dark_current_profile is not None:
            from services.dark_current.store import DarkCurrentStore

            if self.dark_current_dir is None:
                raise ValueError("Каталог профилей тёмного тока недоступен")
            progress(0.6, "dark current")
            dark_native, diagnostics = DarkCurrentStore(self.dark_current_dir).lookup(
                params.dark_current_profile, build_params.capture_settings)
            dark = preprocess_frame(dark_native, build_params.hyper_device_params).astype(np.float32)
            if dark.shape != hsi.data.shape[1:]:
                raise ValueError("Геометрия среднего тёмного кадра отличается от строки куба")
            hsi.metadata["dark_current"] = diagnostics
        elif dark_path is not None:
            if not prefer_frames_folder(dark_path).exists():
                raise FileNotFoundError(f"Dark-current source not found: {dark_path}")
            if profile is not None:
                from services.calibration.geometry import validate_recorded_geometry

                dark_metadata = load_build_metadata(_resolve_build_metadata(prefer_frames_folder(dark_path), None))
                validate_recorded_geometry(profile, dark_metadata.capture_settings)
            progress(0.6, "dark current")
            dark = _reference_mean(dark_path, build_params, kind="Dark-current", scan_dtype=hsi.data.dtype)
            _check_reference_shape(dark, hsi, "Dark-current")
        return _LoadedScan(
            source_path=source_path,
            source_data_type=source_data_type,
            metadata_path=metadata_path,
            build_params=build_params,
            spectral_geometry=spectral_geometry,
            hsi=hsi,
            dark=dark,
            dark_native=dark_native,
            dark_path=dark_path,
        )

    def build(
        self,
        params: BuildParams,
        output_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> HsiInfo:
        def progress(value: float, message: str) -> None:
            if on_progress:
                on_progress(value, message)

        loaded = self._load(params, progress)
        source_path, source_data_type = loaded.source_path, loaded.source_data_type
        metadata_path, build_params = loaded.metadata_path, loaded.build_params
        spectral_geometry, hsi = loaded.spectral_geometry, loaded.hsi
        dark, dark_native, dark_path = loaded.dark, loaded.dark_native, loaded.dark_path

        # Clipped detector samples: only the raw scan shows them, so count now,
        # before any correction changes the values (all recorded lines).
        clipping = raw_clipping(hsi.data, hsi.wavelengths)

        # 4. Stray light, on the full pass (before the motion trim).
        stray_floor = None
        if dark is not None and params.stray_light_correction:
            progress(0.65, "stray light")
            stray_floor = subtract_stray_light(
                hsi, source_path, source_data_type, build_params, spectral_geometry,
                dark_path=dark_path if dark_native is None else None, dark_native=dark_native,
            )

        # 5. Slider scans: keep only the lines recorded while moving.
        motion = trim_to_motion(hsi, metadata_path) if params.trim_to_motion else None

        # 6. White reference -> reflectance, or plain dark subtraction.
        white = None
        white_lines = None
        white_runs = None
        illumination = None
        fit_rms = None
        roi = params.white_roi
        selected = None
        original_samples = hsi.data.shape[1]
        if params.white_reference_path:
            progress(0.75, "white reference")
            white = _reference_mean(Path(params.white_reference_path), build_params, kind="White-reference")
            _check_reference_shape(white, hsi, "White-reference")
        elif roi is not None or params.white_lines is not None or params.white_from_scene:
            if roi is not None:
                if roi.x + roi.width > original_samples or roi.y + roi.height > hsi.data.shape[0]:
                    raise ValueError("Область белого эталона выходит за границы скана после обрезки по движению")
                # Each slit sample has its own spectral response. Only use
                # samples seen on the reference, retaining the whole pass.
                columns = slice(roi.x, roi.x + roi.width)
                hsi.data = hsi.data[:, columns, :]
                if dark is not None:
                    dark = dark[columns]
                mask = np.zeros(hsi.data.shape[0], dtype=bool)
                mask[roi.y : roi.y + roi.height] = True
                selected = white_mask(roi)
            elif params.white_lines is not None:
                start, end = params.white_lines
                mask = np.zeros(hsi.data.shape[0], dtype=bool)
                mask[max(0, start) : min(end, hsi.data.shape[0])] = True
            else:
                base = dark if dark is not None else np.zeros(hsi.data.shape[1:], np.float32)
                mask = scene_white_lines(hsi.data, base)
            white_lines = int(mask.sum())
            white_runs = line_runs(mask)
            if white_lines < MIN_WHITE_LINES:
                raise ValueError(
                    f"Белый эталон занимает {white_lines} строк. Нужно не менее {MIN_WHITE_LINES} вдоль прохода."
                )
            # The scene-wide fit would silently use bright objects outside
            # the marked reference. Restrict it to legacy line-based builds.
            if roi is None and params.illumination_field and dark is not None:
                progress(0.75, "illumination map")
                centers, fields, fit_rms = illumination_field(hsi.data, dark, mask)
                illumination = (centers, fields)
            if selected is not None:
                white = _masked_white(hsi.data[roi.y : roi.y + roi.height], selected)
                white_lines = int(selected.any(axis=1).sum())
            else:
                white = _white_mean(hsi.data, mask, dark, illumination)
            if roi is not None and dark is not None and np.any(np.all(white - dark < 1, axis=1)):
                raise ValueError("В выделенной области есть столбцы без сигнала выше тёмного уровня. Проверьте эталон.")

        if white is not None:
            if dark is None:
                raise ValueError("Для расчёта КСЯ нужен тёмный кадр (запись с крышкой)")
            progress(0.8, "reflectance")
            apply_reflectance(
                hsi, dark, white, panel_reflectance=params.white_reflectance, illumination=illumination
            )
            hsi.metadata["reflectance_scale_factor"] = REFLECTANCE_SCALE
        elif dark is not None:
            progress(0.8, "subtracting dark current")
            _subtract_dark(hsi, dark)

        # 7. Increasing wavelength order, then save. The cube header keeps how
        # it was made, so an exported cube explains itself without the job file
        # (read back by services/hsi/review.py).
        _apply_band_order(hsi, build_params)
        white_source = "file" if params.white_reference_path else "lines" if white_runs else None
        hsi.metadata["processing"] = {
            "built_at": datetime.now(timezone.utc).isoformat(),
            "source_path": str(source_path),
            "calibration_profile": params.calibration_profile,
            "dark": {
                "path": str(dark_path) if dark_path is not None else None,
                "profile": params.dark_current_profile,
            },
            "white": {
                "source": "roi" if roi else white_source,
                **({"roi": roi.model_dump(), "original_samples": original_samples} if roi else {}),
                "path": params.white_reference_path,
                "runs": white_runs if selected is None else None,
                "lines": white_lines,
                "panel_reflectance": params.white_reflectance if white is not None else None,
            },
            "stray_light_floor": float(stray_floor) if stray_floor is not None else None,
            "illumination_range": (
                [float(illumination[1].min()), float(illumination[1].max())] if illumination is not None else None
            ),
            "illumination_fit_rms": float(fit_rms) if fit_rms is not None else None,
            "motion_frames": [int(value) for value in motion] if motion else None,
            "raw_clipping": clipping.model_dump() if clipping is not None else None,
        }
        progress(0.9, "saving HSI")
        info = _save_hsi_cube(hsi, output_path, params.output_format or "tiff")
        info.reflectance_scale_factor = REFLECTANCE_SCALE if white is not None else None
        info.white_reference_lines = white_lines
        info.white_roi = roi
        info.white_reflectance = params.white_reflectance if white is not None else None
        info.motion_frames = list(motion) if motion else None
        info.stray_light_floor = stray_floor
        info.raw_clipping = clipping
        if illumination is not None:
            info.illumination_range = [float(illumination[1].min()), float(illumination[1].max())]
            info.illumination_fit_rms = fit_rms
        return info


    def quicklook(
        self,
        params: BuildParams,
        image_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> QuicklookInfo:
        """Stage 1 of the two-stage build: raw minus dark, nothing saved but a PNG.

        Shows the scan quickly so the user can check it and mark the PTFE
        lines before the reflectance build (stage 2). Stray light, the white
        reference and the band reordering are skipped; they change values,
        not where things are. ``white_fraction`` is the share of each line's
        samples at the panel level; ``scene_white_lines`` (the same test the
        reflectance build uses with ``white_from_scene``) gives the suggestion.
        """

        def progress(value: float, message: str) -> None:
            if on_progress:
                on_progress(value, message)

        loaded = self._load(params, progress)
        hsi = loaded.hsi
        clipping = raw_clipping(hsi.data, hsi.wavelengths)
        motion = trim_to_motion(hsi, loaded.metadata_path) if params.trim_to_motion else None
        progress(0.8, "quicklook")
        base = loaded.dark if loaded.dark is not None else np.zeros(hsi.data.shape[1:], np.float32)
        ratio = _scene_ratio(hsi.data, base)
        white_fraction = (ratio > WHITE_LINE_RATIO).mean(axis=1)
        suggested = _longest_run(scene_white_lines(hsi.data, base))
        if suggested is not None and suggested[1] - suggested[0] < MIN_WHITE_LINES:
            suggested = None

        image = _quicklook_image(hsi.data, base)
        image_path.parent.mkdir(parents=True, exist_ok=True)
        import cv2

        if not cv2.imwrite(str(image_path), image):
            raise OSError(f"Не удалось сохранить изображение предпросмотра: {image_path}")
        wavelengths = [float(value) for value in (hsi.wavelengths or [])]
        return QuicklookInfo(
            source_path=str(params.source_path),
            image_path=str(image_path),
            lines=int(hsi.data.shape[0]),
            samples=int(hsi.data.shape[1]),
            bands=int(hsi.data.shape[2]),
            wavelength_range_nm=[min(wavelengths), max(wavelengths)] if wavelengths else None,
            dark_subtracted=loaded.dark is not None,
            motion_frames=list(motion) if motion else None,
            white_fraction=[round(float(value), 4) for value in white_fraction],
            white_fraction_threshold=WHITE_LINE_FRACTION,
            min_white_lines=MIN_WHITE_LINES,
            suggested_white_lines=list(suggested) if suggested is not None else None,
            raw_clipping=clipping,
        )


@dataclass
class _LoadedScan:
    source_path: Path
    source_data_type: str
    metadata_path: Path
    build_params: object
    spectral_geometry: object
    hsi: object
    dark: np.ndarray | None
    dark_native: np.ndarray | None
    dark_path: Path | None


def _longest_run(mask) -> tuple[int, int] | None:
    """Longest run of True as [start, end), or None."""

    best = None
    start = None
    for index, value in enumerate([*map(bool, mask), False]):
        if value and start is None:
            start = index
        elif not value and start is not None:
            if best is None or index - start > best[1] - best[0]:
                best = (start, index)
            start = None
    return best


def _quicklook_image(data, dark) -> np.ndarray:
    """8-bit (lines, samples) brightness: mean over bands minus dark, 0.5-99.5 % stretch."""

    step = max(1, data.shape[2] // 32)
    brightness = data[:, :, ::step].astype(np.float32).mean(axis=2)
    brightness -= dark[:, ::step].mean(axis=1)[None, :]
    low, high = np.percentile(brightness, [0.5, 99.5])
    scaled = (brightness - low) / max(float(high - low), 1e-6)
    return (np.clip(scaled, 0, 1) * 255).astype(np.uint8)


class MockHSIBuilderAdapter(HSIBuilderAdapter):
    def build(
        self,
        params: BuildParams,
        output_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> HsiInfo:
        import time

        for step in range(11):
            if on_progress:
                on_progress(step / 10, f"mock step {step}")
            time.sleep(0.05)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_format = params.output_format or "tiff"
        if output_format == "envi":
            base = output_path.with_suffix("") if output_path.suffix else output_path
            dat_path = base.with_suffix(".dat")
            hdr_path = base.with_suffix(".hdr")
            dat_path.write_bytes(b"mock-envi-data")
            hdr_path.write_text(
                "ENVI\nsamples = 1\nlines = 1\nbands = 1\ninterleave = bsq\ndata type = 4\n",
                encoding="utf-8",
            )
            return HsiInfo(
                hsi_id=base.name,
                hsi_path=str(dat_path),
                hdr_path=str(hdr_path),
                output_format="envi",
                bands=0,
                width=0,
                height=0,
                wavelengths_nm=params.wavelengths_nm or [],
            )

        tiff_path = output_path if output_path.suffix.lower() in {".tiff", ".tif"} else output_path.with_suffix(".tiff")
        tiff_path.write_text("mock-hsi", encoding="utf-8")
        return HsiInfo(
            hsi_id=tiff_path.stem,
            hsi_path=str(tiff_path),
            output_format="tiff",
            bands=0,
            width=0,
            height=0,
            wavelengths_nm=params.wavelengths_nm or [],
        )

    def quicklook(
        self,
        params: BuildParams,
        image_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> QuicklookInfo:
        import cv2

        if on_progress:
            on_progress(0.5, "mock quicklook")
        image_path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(image_path), np.zeros((4, 4), np.uint8))
        return QuicklookInfo(
            source_path=str(params.source_path),
            image_path=str(image_path),
            lines=4,
            samples=4,
            bands=1,
            dark_subtracted=bool(params.dark_current_path),
            white_fraction=[0.0] * 4,
            white_fraction_threshold=WHITE_LINE_FRACTION,
            min_white_lines=MIN_WHITE_LINES,
        )


@dataclass
class _BuildJob:
    job_id: str
    params: BuildParams
    status: str = "queued"
    progress: float = 0.0
    stage: str | None = None
    message: str | None = None
    error: str | None = None
    result: HsiInfo | None = None
    thread: Thread | None = None
    output_dir: Path | None = None
    kind: str = "cube"  # "cube" | "quicklook"
    quicklook: QuicklookInfo | None = None


@dataclass
class HsiBuildService:
    hsi_dir: Path
    jobs_dir: Path
    backend: str = "native"
    calibration_dir: Path | None = None
    dark_current_dir: Path | None = None
    # Live job progress for /ws/events (shared/events.py); None in tests.
    events: object | None = None
    _jobs: dict[str, _BuildJob] = field(default_factory=dict)
    _lock: Lock = field(default_factory=Lock, repr=False)

    def _adapter(self) -> HSIBuilderAdapter:
        if self.backend in {"mock"}:
            return MockHSIBuilderAdapter()
        return HSIBuilderAdapter(self.calibration_dir, self.dark_current_dir)

    def has_active_jobs(self) -> bool:
        with self._lock:
            return any(job.status in {"queued", "running"} for job in self._jobs.values())

    def wait_for_jobs(self) -> None:
        with self._lock:
            threads = [job.thread for job in self._jobs.values() if job.thread is not None]
        for thread in threads:
            thread.join()

    def start_build(self, params: BuildParams) -> str:
        return self._start(params, kind="cube")

    def start_quicklook(self, params: BuildParams) -> str:
        """Stage 1 of the two-stage build; the PNG goes to ``<hsi_dir>/quicklook``."""

        return self._start(params, kind="quicklook")

    def _start(self, params: BuildParams, *, kind: str) -> str:
        job_id = f"build_{uuid.uuid4().hex[:12]}"
        job = _BuildJob(job_id=job_id, params=params, kind=kind)
        job.thread = Thread(target=self._run_build, args=(job,), daemon=True)
        with self._lock:
            job.output_dir = self.hsi_dir
            self._jobs[job_id] = job
        self._persist_job(job)
        job.thread.start()
        return job_id

    def latest_job_record(self, kind: str, matches: Callable[[dict], bool]) -> dict | None:
        """Newest saved job record of ``kind`` that ``matches`` (the review and
        export screens use it to find how a cube was built).

        Reads the job files in ``jobs_dir``: they outlive the server, while
        ``_jobs`` holds only this run's jobs. Unreadable files are skipped.
        """

        newest: dict | None = None
        if not self.jobs_dir.is_dir():
            return None
        for path in self.jobs_dir.glob("build_*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if record.get("kind", "cube") != kind or record.get("status") != "completed":
                continue
            if not matches(record):
                continue
            if newest is None or str(record.get("updated_at", "")) > str(newest.get("updated_at", "")):
                newest = record
        return newest

    def get_job_status(self, job_id: str) -> BuildJobStatus:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                job = self._load_job(job_id)
        return BuildJobStatus(
            job_id=job.job_id,
            status=job.status,
            progress=job.progress,
            stage=job.stage,
            message=job.message,
            error=job.error,
            kind=job.kind,
        )

    def get_quicklook(self, job_id: str) -> QuicklookInfo:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                job = self._load_job(job_id)
        if job.kind != "quicklook":
            raise KeyError(job_id)
        if job.quicklook is None:
            raise RuntimeError(job.error or "Предпросмотр ещё не готов")
        return job.quicklook

    def get_job_result(self, job_id: str) -> HsiInfo:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                job = self._load_job(job_id)
        if job.result is None:
            raise RuntimeError("Build result is not ready")
        return job.result

    def list_calibration_profiles(self, calibration_dir: Path) -> list[dict]:
        """Saved profiles; a laser calibration in a profile is listed under "spectral"."""
        from services.calibration.profiles import list_profiles

        profiles = list_profiles(calibration_dir)
        for profile in profiles:
            spectral = load_spectral_calibration(Path(calibration_dir) / profile["name"])
            if spectral is not None:
                profile["spectral"] = spectral.to_dict()
        return profiles

    def _run_build(self, job: _BuildJob) -> None:
        source = Path(job.params.source_path)
        source_name = source.name.removesuffix("_frames") if source.name.endswith("_frames") else source.stem
        output_name = job.params.output_name or source_name
        output_format = job.params.output_format or "tiff"
        output_dir = job.output_dir or self.hsi_dir
        if output_format == "envi":
            output_path = output_dir / output_name
        else:
            output_path = output_dir / f"{output_name}.tiff"

        def on_progress(progress: float, message: str) -> None:
            with self._lock:
                job.progress = progress
                job.stage = "building"
                job.message = message
                job.status = "running"
            self._persist_job(job)

        try:
            with self._lock:
                job.status = "running"
            if job.kind == "quicklook":
                image_path = output_dir / "quicklook" / f"{output_name}.png"
                quicklook = self._adapter().quicklook(job.params, image_path, on_progress=on_progress)
                with self._lock:
                    job.status = "completed"
                    job.progress = 1.0
                    job.quicklook = quicklook
            else:
                result = self._adapter().build(job.params, output_path, on_progress=on_progress)
                with self._lock:
                    job.status = "completed"
                    job.progress = 1.0
                    job.result = result
        except Exception as exc:
            with self._lock:
                job.status = "failed"
                job.error = str(exc)
        self._persist_job(job)

    def _persist_job(self, job: _BuildJob) -> None:
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        payload = {
            "job_id": job.job_id,
            "status": job.status,
            "progress": job.progress,
            "stage": job.stage,
            "message": job.message,
            "error": job.error,
            "output_dir": str(job.output_dir) if job.output_dir else None,
            "params": job.params.model_dump(),
            "result": job.result.model_dump() if job.result else None,
            "kind": job.kind,
            "quicklook": job.quicklook.model_dump() if job.quicklook else None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        path = self.jobs_dir / f"{job.job_id}.json"
        with path.open("w", encoding="utf-8") as file:
            json.dump(payload, file, indent=2)
        if self.events is not None:
            # Same fields as GET /hsi/build/{job_id}; runs on the build thread.
            self.events.publish("build", job.job_id, {
                key: payload[key] for key in ("job_id", "status", "progress", "stage", "message", "error", "kind")
            })

    def _load_job(self, job_id: str) -> _BuildJob:
        path = self.jobs_dir / f"{job_id}.json"
        if not path.is_file():
            raise KeyError(job_id)
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
        params = BuildParams.model_validate(data["params"])
        job = _BuildJob(job_id=job_id, params=params, status=data.get("status", "unknown"))
        job.output_dir = Path(data["output_dir"]) if data.get("output_dir") else None
        job.progress = float(data.get("progress", 0))
        job.stage = data.get("stage")
        job.message = data.get("message")
        job.error = data.get("error")
        if data.get("result"):
            job.result = HsiInfo.model_validate(data["result"])
        job.kind = data.get("kind") or "cube"
        if data.get("quicklook"):
            job.quicklook = QuicklookInfo.model_validate(data["quicklook"])
        return job
