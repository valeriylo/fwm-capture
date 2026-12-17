"""End-to-end reflectance build on the native engine with synthetic frames.

Covers the order in HSIBuilderAdapter.build: stray light (guard rows) ->
motion trim -> PTFE lines of the scene -> reflectance -> band flip -> save.
"""
from __future__ import annotations

import base64
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from services.hsi.formats import load_cube
from services.hsi.review import build_review
from services.hsi.service import REFLECTANCE_SCALE, HSIBuilderAdapter
from shared.schemas.acquisition import SessionBuildRequest
from shared.schemas.hsi import BuildParams, WhiteRoi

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


def test_quicklook_marks_the_ptfe_lines_the_reflectance_build_uses(recordings):
    """Two-stage build: the quicklook's suggested lines give the same reflectance."""

    source = dict(
        source_path=str(recordings / "scan_frames"),
        dark_current_path=str(recordings / "dark_frames"),
    )
    quicklook = HSIBuilderAdapter().quicklook(BuildParams(**source), recordings / "ql" / "scan.png")

    lines = LINES - 4  # motion trim 2..LINES-3
    assert (quicklook.lines, quicklook.samples) == (lines, SAMPLES)
    assert quicklook.dark_subtracted and quicklook.motion_frames == [2, LINES - 3]
    assert len(quicklook.white_fraction) == lines
    # PTFE-only runs are [0, 48) and [78, 116) in trimmed lines; the 15-line
    # margin by the object leaves [0, 33) as the longest clean strip.
    assert quicklook.suggested_white_lines == [0, 33]
    object_line = OBJECT_LINES.start - 2 + 5
    assert quicklook.white_fraction[object_line] < quicklook.white_fraction_threshold <= quicklook.white_fraction[0]

    image = cv2.imread(quicklook.image_path, cv2.IMREAD_UNCHANGED)
    assert image.shape == (lines, SAMPLES) and image.dtype == np.uint8
    assert image[object_line, 20] < image[5, 20]  # the object is darker than the panel

    info = HSIBuilderAdapter().build(
        BuildParams(**source, white_lines=tuple(quicklook.suggested_white_lines), output_format="envi"),
        recordings / "out" / "scan",
    )
    assert info.white_reference_lines == 33
    cube = load_cube(info.hsi_path)
    obj = cube.data[OBJECT_LINES.start - 2:OBJECT_LINES.stop - 2, OBJECT_SAMPLES.start + 3:OBJECT_SAMPLES.stop - 3]
    assert np.median(obj) == pytest.approx(0.3 * REFLECTANCE_SCALE, rel=0.01)


def test_quicklook_without_dark_shows_raw_counts(recordings):
    quicklook = HSIBuilderAdapter().quicklook(
        BuildParams(source_path=str(recordings / "scan_frames"), trim_to_motion=False),
        recordings / "ql" / "raw.png",
    )
    assert not quicklook.dark_subtracted
    assert quicklook.lines == LINES and quicklook.motion_frames is None


@pytest.mark.parametrize("output_format", ["tiff", "envi"])
def test_white_roi_keeps_only_covered_samples_and_mask_survives_review(recordings, output_format):
    # 21 clear rows, then 30 rows with a dark object. Without the mask the
    # object would dominate the reference median and calibrate to white.
    mask = np.ones((51, 41), bool)
    mask[21:, :25] = False
    mask[-1] = False  # empty row must not dilute the reference spectrum
    roi = WhiteRoi(x=15, y=27, width=41, height=51, threshold=120,
                   mask=base64.b64encode(np.packbits(mask)).decode("ascii"))
    params = BuildParams(
        source_path=str(recordings / "scan_frames"),
        dark_current_path=str(recordings / "dark_frames"),
        white_roi=roi, output_format=output_format, white_reflectance=0.96,
    )
    info = HSIBuilderAdapter().build(params, recordings / "out" / "masked")
    cube = load_cube(info.hsi_path)
    assert (info.width, info.height, info.white_reference_lines) == (41, LINES - 4, 50)
    assert info.illumination_range is None
    assert info.white_roi == roi and info.white_reflectance == 0.96
    white = cube.metadata["processing"]["white"]
    assert white["roi"] == roi.model_dump() and white["original_samples"] == SAMPLES
    assert white["runs"] is None and white["source"] == "roi"
    assert np.median(cube.data[48:78, :25]) == pytest.approx(0.3 * 0.96 / 0.99 * REFLECTANCE_SCALE, rel=0.01)
    assert np.median(cube.data[48:78, 25:]) == pytest.approx(0.96 * REFLECTANCE_SCALE, rel=0.01)
    review = build_review("masked", Path(info.hsi_path), cube, info)
    assert review.ptfe_lines is None and review.white_roi == roi
    assert review.ptfe_spectrum == pytest.approx([0.96] * info.bands, abs=0.001)
    assert any(fact.value == "41 из 64 точек по щели"
               for section in review.sections for fact in section.facts)


def test_white_roi_full_width_without_threshold_preserves_geometry(recordings):
    roi = WhiteRoi(x=0, y=5, width=SAMPLES, height=20)
    info = HSIBuilderAdapter().build(BuildParams(
        source_path=str(recordings / "scan_frames"), dark_current_path=str(recordings / "dark_frames"), white_roi=roi,
    ), recordings / "out" / "full")
    assert info.width == SAMPLES and info.height == LINES - 4
    cube = load_cube(info.hsi_path)
    assert cube.metadata["processing"]["white"]["runs"] == [[5, 25]]
    assert np.median(cube.data[48:78, 10:40]) == pytest.approx(0.3 * REFLECTANCE_SCALE, rel=0.01)


def test_white_roi_rejects_missing_support_instead_of_extrapolating(recordings):
    mask = np.ones((20, 4), bool)
    mask[0, 1] = False
    source = dict(source_path=str(recordings / "scan_frames"), dark_current_path=str(recordings / "dark_frames"))
    roi = WhiteRoi(x=2, y=30, width=4, height=20, mask=base64.b64encode(np.packbits(mask)).decode())
    with pytest.raises(ValueError, match="каждом столбце"):
        HSIBuilderAdapter().build(BuildParams(**source, white_roi=roi), recordings / "out" / "bad")
    for x, y in [(SAMPLES - 3, 0), (0, LINES - 21)]:
        invalid = WhiteRoi(x=x, y=y, width=4, height=20)
        with pytest.raises(ValueError, match="границы"):
            HSIBuilderAdapter().build(BuildParams(**source, white_roi=invalid), recordings / "out" / "bad")
    with pytest.raises(ValueError, match="Размер маски"):
        WhiteRoi(x=0, y=0, width=4, height=20, mask="AA==")
    with pytest.raises(ValueError, match="маску"):
        WhiteRoi(x=0, y=0, width=4, height=20, threshold=10)
    with pytest.raises(ValueError, match="область"):
        SessionBuildRequest(white_roi=roi, white_lines=(0, 20))
    with pytest.raises(ValueError, match="совмещать"):
        BuildParams(**source, white_roi=roi, white_from_scene=True)
