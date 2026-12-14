from __future__ import annotations

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest

from services.acquisition.pixel_aspect import (
    ID1_CARD_MM,
    PixelAspectError,
    measure_object,
    pick_root,
    solve_aspect_from_moments,
)
from services.hsi.service import (
    REFLECTANCE_SCALE,
    apply_reflectance,
    scene_white_lines,
    trim_to_motion,
)


def _card_scene(k: float, px_per_mm: float, *, angle_deg: float = 0.0, lines: int = 900, cols: int = 1400):
    """PTFE (1000) with a dark ID-1 card (long side along the scan) and a dark ellipse (fruit)."""

    yy, xx = np.mgrid[0:lines, 0:cols].astype(np.float64)
    # object-space millimetres: across = x / px_per_mm, along = y * k / px_per_mm
    x_mm = (xx - 900) / px_per_mm
    y_mm = (yy - 520) * k / px_per_mm
    t = math.radians(angle_deg)
    u = x_mm * math.cos(t) + y_mm * math.sin(t)
    v = -x_mm * math.sin(t) + y_mm * math.cos(t)
    card = (np.abs(u) <= ID1_CARD_MM[1] / 2) & (np.abs(v) <= ID1_CARD_MM[0] / 2)
    fruit = ((xx - 300) / 120) ** 2 + ((yy - 200) / 60) ** 2 <= 1
    image = np.full((lines, cols), 1000.0)
    image[card] = 150.0
    image[fruit] = 300.0
    from scipy.ndimage import gaussian_filter

    return gaussian_filter(image, 2.0)


def test_moment_solver_recovers_stretch_of_rotated_card():
    rng = np.random.default_rng(1)
    points = rng.uniform(-0.5, 0.5, (100_000, 2)) * [85.6, 53.98]
    t = math.radians(25)
    rotation = np.array([[math.cos(t), -math.sin(t)], [math.sin(t), math.cos(t)]])
    q = points @ rotation.T * 12.0
    x, y = q[:, 0], q[:, 1] / 2.5
    roots = solve_aspect_from_moments(x.var(), y.var(), float(np.cov(x, y)[0, 1]), long_mm=85.6, short_mm=53.98)
    root = pick_root(roots, "across")
    assert root.aspect == pytest.approx(2.5, rel=0.01)
    assert root.scale_px_per_mm == pytest.approx(12.0, rel=0.01)


def test_card_measurement_axis_aligned_uses_edges():
    image = _card_scene(k=3.0, px_per_mm=14.0)
    m = measure_object(image, kind="rectangle", size_mm=ID1_CARD_MM, long_side="along")
    assert m.method == "edges"
    assert m.aspect == pytest.approx(3.0, rel=0.01)
    assert m.px_per_mm == pytest.approx(14.0, rel=0.01)


def test_card_measurement_rotated_uses_moments():
    image = _card_scene(k=2.0, px_per_mm=10.0, angle_deg=20.0)
    m = measure_object(image, kind="rectangle", size_mm=ID1_CARD_MM, long_side="along")
    assert m.method == "moments"
    assert m.aspect == pytest.approx(2.0, rel=0.03)


def test_card_cut_by_the_frame_is_rejected():
    image = _card_scene(k=1.0, px_per_mm=14.0)  # card taller than the scan
    with pytest.raises(PixelAspectError):
        measure_object(image, kind="rectangle", size_mm=ID1_CARD_MM, long_side="along")


def test_scene_white_lines_and_reflectance():
    lines, samples, bands = 200, 64, 8
    dark = np.full((samples, bands), 240.0, np.float32)
    white_level = 240 + np.linspace(1000, 3000, samples)[:, None] * np.linspace(0.5, 1.0, bands)[None, :]
    cube = np.repeat(white_level[None], lines, axis=0).astype(np.float32)
    # object (reflectance 0.3) on lines 80-140, columns 10-50
    cube[80:140, 10:50] = 240 + 0.3 * (white_level[10:50] - 240)
    mask = scene_white_lines(cube.astype(np.uint16), dark)
    assert not mask[70:150].any()  # object plus margin excluded
    assert mask[:60].all() and mask[165:].all()

    hsi = SimpleNamespace(data=cube.astype(np.uint16))
    white = white_level.astype(np.float32)
    apply_reflectance(hsi, dark, white, panel_reflectance=1.0)
    assert hsi.data.dtype == np.uint16
    assert np.median(hsi.data[100, 20:40]) == pytest.approx(0.3 * REFLECTANCE_SCALE, rel=0.01)
    assert np.median(hsi.data[10]) == pytest.approx(REFLECTANCE_SCALE, rel=0.01)


def test_trim_to_motion(tmp_path):
    meta = tmp_path / "scan_build_params.json"
    meta.write_text(json.dumps({"acquisition": {"motion_frame_start": 3, "motion_frame_end": 7}}))
    hsi = SimpleNamespace(data=np.arange(10)[:, None, None])
    assert trim_to_motion(hsi, meta) == (3, 7)
    assert hsi.data[:, 0, 0].tolist() == [3, 4, 5, 6, 7]


def test_stray_guard_rows_sit_between_band_end_and_zero_order():
    from services.hsi.service import stray_guard_rows

    geometry = {
        "band_rows": [10, 260],
        "capture": {"offset_y": 780, "binning_vertical": 1, "height": 272},
        "calibration": {"zero_order_row": 1206.8},
    }
    assert stray_guard_rows(geometry) == (262, 270)
    # zero order above the band rows: guard before the first band row
    geometry["calibration"]["zero_order_row"] = 500.0
    geometry["band_rows"] = [30, 260]
    assert stray_guard_rows(geometry) == (20, 28)
    geometry["band_rows"] = [3, 260]
    assert stray_guard_rows(geometry) is None


def test_illumination_field_flattens_a_lamp_gradient():
    from services.hsi.service import illumination_field, _field_for_bands

    lines, samples, bands = 240, 120, 6
    li = np.linspace(-1, 1, lines)[:, None]
    si = np.linspace(-1, 1, samples)[None, :]
    light = 0.8 + 0.15 * li + 0.05 * si * li  # changes along the pass, not separable
    panel = 1000.0 * np.linspace(0.6, 1.0, bands)
    dark = np.full((samples, bands), 240.0, np.float32)
    cube = 240 + light[:, :, None] * panel[None, None, :]
    cube[100:160, 60:110] = 240 + 0.3 * light[100:160, 60:110, None] * panel  # object
    white_lines = np.zeros(lines, bool)
    white_lines[180:230] = True
    centers, fields, rms = illumination_field(cube.astype(np.float32), dark, white_lines, degree=3, groups=3, step=2)
    assert rms < 0.01
    full = _field_for_bands(centers, fields, 0, lines, bands)
    expected = light / np.median(light[180:230], axis=0)[None, :]
    assert np.allclose(full[:, :, 0], expected, atol=0.01)


def test_reflectance_scale_lands_in_both_headers(tmp_path):
    from services.hsi.service import _append_reflectance_scale, _write_tiff_hdr

    hsi = SimpleNamespace(data=np.zeros((2, 3, 4), np.uint16), wavelengths=[400.0, 500.0, 600.0, 700.0])
    tiff_hdr = tmp_path / "cube.hdr"
    _write_tiff_hdr(tiff_hdr, hsi, "cube.tiff", REFLECTANCE_SCALE)
    assert "reflectance scale factor = 10000" in tiff_hdr.read_text()
    envi_hdr = tmp_path / "envi.hdr"
    envi_hdr.write_text("ENVI\nsamples = 3\n")
    _append_reflectance_scale(envi_hdr, REFLECTANCE_SCALE)
    _append_reflectance_scale(envi_hdr, REFLECTANCE_SCALE)
    assert envi_hdr.read_text().count("reflectance scale factor = 10000") == 1
