"""End-to-end reflectance build on the native engine with synthetic frames.

Covers the order in HSIBuilderAdapter.build: stray light (guard rows) ->
motion trim -> PTFE lines of the scene -> reflectance -> band flip -> save.
"""
from __future__ import annotations

import json

import cv2
import numpy as np
import pytest

from services.hsi.formats import load_cube
from services.hsi.service import REFLECTANCE_SCALE, HSIBuilderAdapter
from shared.schemas.hsi import BuildParams

ROWS, SAMPLES, LINES = 40, 64, 120
BAND_ROWS = (5, 30)  # frame rows that carry 1000..400 nm (long wavelengths first)
DARK, STRAY = 100, 50
OBJECT_LINES, OBJECT_SAMPLES = slice(50, 80), slice(10, 40)


def _sidecar(path, frame_count, extra=None):
    bands = BAND_ROWS[1] - BAND_ROWS[0]
    payload = {
        "hyper_device_params": {
            "roi": {"top_left": [0, BAND_ROWS[0]], "bottom_right": [SAMPLES, BAND_ROWS[1]]},
            "wavelengths": list(np.linspace(1000, 400, bands)),
            "flip_wavelengths": True,
            "frame_orientation": "h",
        },
        "capture_settings": {
            "bits_per_pixel": 16, "video_width": SAMPLES, "video_height": ROWS, "frame_count": frame_count,
        },
        "spectral_geometry": {
            "calibration": {"zero_order_row": 100.0, "side": -1, "coefficients": [2.4, 0.0]},
            "capture": {"offset_y": 0, "binning_vertical": 1, "height": ROWS},
            "band_rows": list(BAND_ROWS),
        },
    }
    payload.update(extra or {})
    path.write_text(json.dumps(payload), encoding="utf-8")


def _write_frames(folder, frames):
    folder.mkdir()
    for index, frame in enumerate(frames):
        assert cv2.imwrite(str(folder / f"frame_{index:05d}.png"), frame)


@pytest.fixture
def recordings(tmp_path):
    # Panel signal per (row, sample): brighter toward long wavelengths and the centre.
    rows = np.arange(ROWS)[:, None]
    cols = np.arange(SAMPLES)[None, :]
    panel = 2000 + 40 * (ROWS - rows) + 600 * np.exp(-((cols - 32) / 30) ** 2)
    scan = []
    for line in range(LINES):
        frame = np.full((ROWS, SAMPLES), DARK + STRAY, np.float64)
        signal = panel.copy()
        if OBJECT_LINES.start <= line < OBJECT_LINES.stop:
            signal[:, OBJECT_SAMPLES] *= 0.3 / 0.99  # PTFE reflects 0.99
        frame[BAND_ROWS[0]:BAND_ROWS[1]] += signal[BAND_ROWS[0]:BAND_ROWS[1]]
        scan.append(np.rint(frame).astype(np.uint16))
    _write_frames(tmp_path / "scan_frames", scan)
    _sidecar(tmp_path / "scan_build_params.json", LINES,
             {"acquisition": {"motion_frame_start": 2, "motion_frame_end": LINES - 3}})
    _write_frames(tmp_path / "dark_frames", [np.full((ROWS, SAMPLES), DARK, np.uint16)] * 6)
    _sidecar(tmp_path / "dark_build_params.json", 6)
    return tmp_path


@pytest.mark.parametrize("illumination", [False, True])
def test_reflectance_cube_from_scene_ptfe(recordings, illumination):
    params = BuildParams(
        source_path=str(recordings / "scan_frames"),
        dark_current_path=str(recordings / "dark_frames"),
        white_from_scene=True,
        illumination_field=illumination,
        output_format="envi",
    )
    info = HSIBuilderAdapter().build(params, recordings / "out" / "scan")

    assert info.reflectance_scale_factor == REFLECTANCE_SCALE
    assert info.motion_frames == [2, LINES - 3]
    assert info.stray_light_floor == pytest.approx(STRAY, abs=1)
    assert "reflectance scale factor = 10000" in open(info.hdr_path).read()

    cube = load_cube(info.hsi_path)
    assert cube.data.dtype == np.uint16
    assert cube.data.shape == (LINES - 4, SAMPLES, BAND_ROWS[1] - BAND_ROWS[0])
    assert cube.wavelengths == sorted(cube.wavelengths)  # flipped to 400 -> 1000 nm
    trimmed = slice(OBJECT_LINES.start - 2, OBJECT_LINES.stop - 2)
    obj = cube.data[trimmed, OBJECT_SAMPLES.start + 3:OBJECT_SAMPLES.stop - 3]
    assert np.median(obj) == pytest.approx(0.3 * REFLECTANCE_SCALE, rel=0.01)
    assert np.median(cube.data[:20]) == pytest.approx(0.99 * REFLECTANCE_SCALE, rel=0.01)


def test_dark_only_build_subtracts_dark_and_stray(recordings):
    params = BuildParams(
        source_path=str(recordings / "scan_frames"),
        dark_current_path=str(recordings / "dark_frames"),
        trim_to_motion=False,
        output_format="tiff",
    )
    info = HSIBuilderAdapter().build(params, recordings / "out" / "raw")
    assert info.reflectance_scale_factor is None
    cube = load_cube(info.hsi_path)
    assert cube.data.shape[0] == LINES
    # Raw counts minus dark and stray: the first PTFE line equals the panel signal.
    assert cube.data[0].min() >= 2000
