from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock, Thread
from typing import Callable

from services.hsi.fw_monitor_hs import HsiLibraryNotAvailableError, require_hs_library
from shared.schemas.hsi import BuildJobStatus, BuildParams, HsiInfo
from tis_camera.build_metadata import build_metadata_path_for_source
from tis_camera.spectral_calibration import load_spectral_calibration


def _override_build_roi_y(build_params, y_start: int | None, y_end: int | None) -> None:
    """Override the build ROI's Y range in captured-frame coordinates.

    The build ROI crops each (already oriented) frame to the spectral strip;
    its Y axis = the captured frame's rows. X (spatial width) is preserved from
    the calibration ROI, or spans the full width when none is set.
    """
    if y_start is None and y_end is None:
        return

    from hs.build_hsi.builder_params import ROI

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


def _spectral_geometry(metadata_path: Path) -> dict | None:
    try:
        with metadata_path.open(encoding="utf-8") as file:
            payload = json.load(file)
    except (OSError, ValueError):
        return None
    geometry = payload.get("spectral_geometry")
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

    fw_monitor_hs reads ``flip_wavelengths`` but does not act on it; the -1
    diffraction order puts long wavelengths on the first frame rows.
    """
    if not getattr(build_params.hyper_device_params, "flip_wavelengths", False):
        return
    if hsi.data is not None:
        hsi.data = hsi.data[:, :, ::-1].copy()
    if hsi.wavelengths:
        hsi.wavelengths = list(hsi.wavelengths)[::-1]


def _build_cube(source_path: Path, source_data_type: str, build_params):
    """Run HSBuilder and return the assembled HSImage."""
    from hs.build_hsi.hsi_builder import HSBuilder

    builder = HSBuilder(
        path_to_hs_source=str(source_path),
        source_data_type=source_data_type,
        build_params=build_params,
    )
    builder.build_hsi()
    return builder.get_hsi()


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


def _reference_mean(path: Path, build_params, *, kind: str):
    """Mean (samples, bands) frame of a reference recording built like the scan.

    The reference is run through the same build pipeline (orientation, ROI,
    rotation), so its per-line shape matches the main cube.
    """
    import numpy as np

    path = prefer_frames_folder(path)
    if not path.exists():
        raise FileNotFoundError(f"{kind} recording not found: {path}")
    reference = _build_cube(path, _detect_source_data_type(path), build_params)
    if reference.data is None or reference.data.shape[0] == 0:
        raise ValueError(f"{kind} recording produced no frames: {path}")
    return reference.data.astype(np.float32).mean(axis=0)


def _check_reference_shape(reference, hsi, kind: str) -> None:
    if reference.shape != hsi.data.shape[1:]:
        raise ValueError(
            f"{kind} frame shape {reference.shape} does not match cube line shape "
            f"{hsi.data.shape[1:]}. Record it with the same ROI, binning and "
            "build parameters as the scan."
        )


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


def _guard_cube_median(path: Path, build_params, rows: tuple[int, int]):
    """(lines, samples) median over the guard rows, built with the scan's pipeline."""
    import copy

    import numpy as np

    params = copy.deepcopy(build_params)
    _override_build_roi_y(params, rows[0], rows[1])
    params.hyper_device_params.flip_wavelengths = False
    params.hyper_device_params.wavelengths = [float(i) for i in range(rows[1] - rows[0])]
    guard = _build_cube(path, _detect_source_data_type(path), params)
    return np.median(guard.data.astype(np.float32), axis=2)


def subtract_stray_light(hsi, source_path: Path, dark_path: Path, build_params, spectral_geometry):
    """Remove the scattered-light floor measured on the guard rows of every line."""
    import numpy as np
    from scipy.ndimage import uniform_filter1d

    rows = stray_guard_rows(spectral_geometry)
    if rows is None:
        return None
    stray = _guard_cube_median(source_path, build_params, rows)
    dark_floor = _guard_cube_median(prefer_frames_folder(dark_path), build_params, rows).mean(axis=0)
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
    import numpy as np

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
    from scipy.ndimage import binary_erosion

    white = (_scene_ratio(data, dark) > WHITE_LINE_RATIO).mean(axis=1) >= WHITE_LINE_FRACTION
    if WHITE_LINE_MARGIN:
        white = binary_erosion(white, iterations=WHITE_LINE_MARGIN, border_value=1)
    return white


def _poly_terms(u, v, degree: int):
    import numpy as np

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
    import numpy as np
    from scipy.ndimage import binary_erosion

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
    import numpy as np

    index = np.arange(bands, dtype=np.float64)
    upper = np.clip(np.searchsorted(centers, index), 1, len(centers) - 1)
    lower = upper - 1
    weight = np.clip((index - centers[lower]) / (centers[upper] - centers[lower]), 0.0, 1.0).astype(np.float32)
    chunk = fields[:, l0:l1]  # groups, lines, samples
    return chunk[lower].transpose(1, 2, 0) * (1 - weight) + chunk[upper].transpose(1, 2, 0) * weight


def _white_mean(data, lines_mask, dark=None, illumination=None):
    """Per (sample, band) median over the selected lines.

    With ``illumination`` (centers, fields) each line is first scaled to the
    reference light level of the white lines.
    """
    import numpy as np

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
    import numpy as np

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
    if source_path.suffix.lower() in {".avi", ".mp4"}:
        return "video"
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


def _patch_envi_hdr_data_file(hdr_path: Path, data_filename: str) -> None:
    lines = hdr_path.read_text(encoding="utf-8").splitlines()
    updated: list[str] = []
    found = False
    for line in lines:
        if line.lower().startswith("data file"):
            updated.append(f"data file = {data_filename}")
            found = True
        else:
            updated.append(line)
    if not found:
        updated.insert(1, f"data file = {data_filename}")
    hdr_path.write_text("\n".join(updated) + "\n", encoding="utf-8")


def _augment_envi_hdr_wavelengths(hdr_path: Path, wavelengths: list) -> None:
    text = hdr_path.read_text(encoding="utf-8")
    if "wavelength" in text.lower():
        return
    wls_s = ", ".join(str(value) for value in wavelengths)
    if not text.endswith("\n"):
        text += "\n"
    text += f"wavelength units = nanometers\nwavelength = {{{wls_s}}}\n"
    hdr_path.write_text(text, encoding="utf-8")


_ENVI_DTYPE_CODES = {
    "uint8": 1,
    "int16": 2,
    "int32": 3,
    "float32": 4,
    "float64": 5,
    "uint16": 12,
    "uint32": 13,
    "int64": 14,
    "uint64": 15,
}


def _write_tiff_hdr(hdr_path: Path, hsi, data_filename: str, reflectance_scale: float | None = None) -> None:
    """Write an ENVI-style .hdr sidecar describing the saved TIFF cube.

    The cube array is (lines, samples, bands) which maps to ENVI BIP order.
    Replaces the library's default JSON metadata sidecar.
    """
    import numpy as np

    data = hsi.data
    lines, samples, bands = (int(data.shape[0]), int(data.shape[1]), int(data.shape[2]))
    dtype_code = _ENVI_DTYPE_CODES.get(str(np.asarray(data).dtype), 4)
    wavelengths = list(hsi.wavelengths or [])

    out = [
        "ENVI",
        "description = {Scan-Capture HSI cube}",
        f"data file = {data_filename}",
        f"samples = {samples}",
        f"lines = {lines}",
        f"bands = {bands}",
        "header offset = 0",
        "file type = TIFF",
        f"data type = {dtype_code}",
        "interleave = bip",
        "byte order = 0",
    ]
    if reflectance_scale:
        out.append(f"reflectance scale factor = {reflectance_scale:g}")
    if wavelengths:
        wls_s = ", ".join(str(value) for value in wavelengths)
        out.append("wavelength units = nanometers")
        out.append(f"wavelength = {{{wls_s}}}")
    hdr_path.write_text("\n".join(out) + "\n", encoding="utf-8")


def _append_reflectance_scale(hdr_path: Path, scale: float | None) -> None:
    """Record the uint16 reflectance scale in an ENVI header (value / factor = R)."""
    if not scale:
        return
    text = hdr_path.read_text(encoding="utf-8")
    if "reflectance scale factor" not in text:
        hdr_path.write_text(text.rstrip("\n") + f"\nreflectance scale factor = {scale}\n", encoding="utf-8")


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


def _save_hsi_cube(
    hsi, output_path: Path, output_format: str, reflectance_scale: float | None = None
) -> HsiInfo:
    output_format = output_format.lower()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if output_format == "envi":
        from hs import save_hsi

        base = output_path.with_suffix("") if output_path.suffix else output_path
        dat_path = base.with_suffix(".dat")
        if hsi.wavelengths:
            hsi.metadata = dict(hsi.metadata or {})
            hsi.metadata["wavelengths"] = list(hsi.wavelengths)
        save_hsi(str(dat_path), hsi, metadata_ext="hdr")

        hdr_path = Path(f"{dat_path.with_suffix('')}_metadata.hdr")
        if not hdr_path.is_file():
            raise RuntimeError(f"ENVI header was not created: {hdr_path}")

        if hsi.wavelengths:
            _augment_envi_hdr_wavelengths(hdr_path, list(hsi.wavelengths))
        _append_reflectance_scale(hdr_path, reflectance_scale)

        _patch_envi_hdr_data_file(hdr_path, dat_path.name)
        # Keep legacy {stem}.hdr name for viewer/tools that expect it.
        legacy_hdr = base.with_suffix(".hdr")
        if legacy_hdr != hdr_path:
            legacy_hdr.write_text(hdr_path.read_text(encoding="utf-8"), encoding="utf-8")
            hdr_path = legacy_hdr

        return _hsi_info_from_cube(
            hsi,
            hsi_id=base.name,
            hsi_path=dat_path,
            output_format="envi",
            hdr_path=hdr_path,
        )

    tiff_path = output_path if output_path.suffix.lower() in {".tiff", ".tif"} else output_path.with_suffix(".tiff")
    hsi.save(str(tiff_path))

    # save_hsi() writes a "{stem}_metadata.json" sidecar; replace it with a
    # proper ENVI-style .hdr describing the TIFF cube.
    json_sidecar = tiff_path.with_name(f"{tiff_path.stem}_metadata.json")
    try:
        json_sidecar.unlink(missing_ok=True)
    except Exception:
        pass

    hdr_path = tiff_path.with_suffix(".hdr")
    _write_tiff_hdr(hdr_path, hsi, tiff_path.name, reflectance_scale)

    return _hsi_info_from_cube(
        hsi,
        hsi_id=tiff_path.stem,
        hsi_path=tiff_path,
        output_format="tiff",
        hdr_path=hdr_path,
    )


class HSIBuilderAdapter:
    def build(
        self,
        params: BuildParams,
        output_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> HsiInfo:
        require_hs_library()
        try:
            from hs.build_hsi.builder_params import load_build_metadata
        except ImportError as exc:
            raise HsiLibraryNotAvailableError(
                "fw_monitor_hs is not available. Install the wheel with Python 3.10: "
                "pip install fw_monitor_hs-0.0.6-cp310-cp310-macosx_11_0_arm64.whl "
                f"(import error: {exc})"
            ) from exc

        requested_source = Path(params.source_path)
        source_path = prefer_frames_folder(requested_source)
        metadata_path = _resolve_build_metadata(
            source_path,
            Path(params.metadata_path) if params.metadata_path else None,
        )
        explicit_type = params.data_source if source_path == requested_source else None
        source_data_type = explicit_type or _detect_source_data_type(source_path)
        build_params = load_build_metadata(metadata_path)
        _override_build_roi_y(build_params, params.roi_y_start, params.roi_y_end)
        if params.roi_y_start is not None or params.roi_y_end is not None:
            _relabel_bands(build_params, _spectral_geometry(metadata_path))

        if on_progress:
            on_progress(0.05, "loading source")

        if on_progress:
            on_progress(0.1, "building HSI")

        hsi = _build_cube(source_path, source_data_type, build_params)

        stray_floor = None
        if params.dark_current_path and params.stray_light_correction:
            if on_progress:
                on_progress(0.6, "stray light")
            stray_floor = subtract_stray_light(
                hsi,
                source_path,
                Path(params.dark_current_path),
                build_params,
                _spectral_geometry(metadata_path),
            )
        motion = trim_to_motion(hsi, metadata_path) if params.trim_to_motion else None

        dark = None
        if params.dark_current_path:
            if on_progress:
                on_progress(0.7, "dark current")
            dark = _reference_mean(Path(params.dark_current_path), build_params, kind="Dark-current")
            _check_reference_shape(dark, hsi, "Dark-current")

        white = None
        white_lines = None
        illumination = None
        fit_rms = None
        if params.white_reference_path:
            if on_progress:
                on_progress(0.75, "white reference")
            white = _reference_mean(Path(params.white_reference_path), build_params, kind="White-reference")
            _check_reference_shape(white, hsi, "White-reference")
        elif params.white_lines is not None or params.white_from_scene:
            import numpy as np

            if params.white_lines is not None:
                start, end = params.white_lines
                mask = np.zeros(hsi.data.shape[0], dtype=bool)
                mask[max(0, start) : min(end, hsi.data.shape[0])] = True
            else:
                base = dark if dark is not None else np.zeros(hsi.data.shape[1:], np.float32)
                mask = scene_white_lines(hsi.data, base)
            white_lines = int(mask.sum())
            if white_lines < MIN_WHITE_LINES:
                raise ValueError(
                    f"Белый эталон: найдено {white_lines} строк только с PTFE (нужно ≥ {MIN_WHITE_LINES}). "
                    "Оставьте полосу чистого PTFE по всей ширине линии в начале или конце прохода."
                )
            if params.illumination_field and dark is not None:
                if on_progress:
                    on_progress(0.75, "illumination map")
                centers, fields, fit_rms = illumination_field(hsi.data, dark, mask)
                illumination = (centers, fields)
            white = _white_mean(hsi.data, mask, dark, illumination)

        if white is not None:
            if dark is None:
                raise ValueError("Для коэффициента отражения нужен темновой кадр (запись с крышкой)")
            if on_progress:
                on_progress(0.8, "reflectance")
            apply_reflectance(
                hsi, dark, white, panel_reflectance=params.white_reflectance, illumination=illumination
            )
        elif dark is not None:
            import numpy as np

            corrected = hsi.data.astype(np.float32) - dark[None]
            if np.issubdtype(hsi.data.dtype, np.integer):
                corrected = np.clip(corrected, 0, np.iinfo(hsi.data.dtype).max)
            hsi.data = corrected.astype(hsi.data.dtype)

        _apply_band_order(hsi, build_params)

        if on_progress:
            on_progress(0.9, "saving HSI")

        output_format = params.output_format or "tiff"
        scale = REFLECTANCE_SCALE if white is not None else None
        info = _save_hsi_cube(hsi, output_path, output_format, reflectance_scale=scale)
        info.reflectance_scale_factor = scale
        info.white_reference_lines = white_lines
        info.motion_frames = list(motion) if motion else None
        info.stray_light_floor = stray_floor
        if illumination is not None:
            info.illumination_range = [float(illumination[1].min()), float(illumination[1].max())]
            info.illumination_fit_rms = fit_rms
        return info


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


@dataclass
class HsiBuildService:
    hsi_dir: Path
    jobs_dir: Path
    backend: str = "fw_monitor_hs"
    _jobs: dict[str, _BuildJob] = field(default_factory=dict)
    _lock: Lock = field(default_factory=Lock, repr=False)

    def _adapter(self) -> HSIBuilderAdapter:
        if self.backend in {"mock"}:
            return MockHSIBuilderAdapter()
        return HSIBuilderAdapter()

    def start_build(self, params: BuildParams) -> str:
        job_id = f"build_{uuid.uuid4().hex[:12]}"
        job = _BuildJob(job_id=job_id, params=params)
        job.thread = Thread(target=self._run_build, args=(job,), daemon=True)
        with self._lock:
            self._jobs[job_id] = job
        self._persist_job(job)
        job.thread.start()
        return job_id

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
        )

    def get_job_result(self, job_id: str) -> HsiInfo:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                job = self._load_job(job_id)
        if job.result is None:
            raise RuntimeError("Build result is not ready")
        return job.result

    def list_calibration_profiles(self, calibration_dir: Path) -> list[dict]:
        profiles = []
        if not calibration_dir.is_dir():
            return profiles
        for profile_dir in sorted(calibration_dir.iterdir()):
            # "stage" holds slider velocity profiles (StageProfileStore), not a calibration.
            if not profile_dir.is_dir() or profile_dir.name == "stage":
                continue
            profile_json = profile_dir / "profile.json"
            if profile_json.is_file():
                with profile_json.open(encoding="utf-8") as file:
                    info = json.load(file)
            else:
                info = {"name": profile_dir.name}
            spectral = load_spectral_calibration(profile_dir)
            if spectral is not None:
                info["spectral"] = spectral.to_dict()
            profiles.append(info)
        return profiles

    def _run_build(self, job: _BuildJob) -> None:
        output_name = job.params.output_name or job.job_id
        output_format = job.params.output_format or "tiff"
        if output_format == "envi":
            output_path = self.hsi_dir / output_name
        else:
            output_path = self.hsi_dir / f"{output_name}.tiff"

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
            "params": job.params.model_dump(),
            "result": job.result.model_dump() if job.result else None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        path = self.jobs_dir / f"{job.job_id}.json"
        with path.open("w", encoding="utf-8") as file:
            json.dump(payload, file, indent=2)

    def _load_job(self, job_id: str) -> _BuildJob:
        path = self.jobs_dir / f"{job_id}.json"
        if not path.is_file():
            raise KeyError(job_id)
        with path.open(encoding="utf-8") as file:
            data = json.load(file)
        params = BuildParams.model_validate(data["params"])
        job = _BuildJob(job_id=job_id, params=params, status=data.get("status", "unknown"))
        job.progress = float(data.get("progress", 0))
        job.stage = data.get("stage")
        job.message = data.get("message")
        job.error = data.get("error")
        if data.get("result"):
            job.result = HsiInfo.model_validate(data["result"])
        return job
