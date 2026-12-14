"""Exercise saved/embedded calibration against actual cube files."""
from __future__ import annotations

import json

import cv2
import numpy as np
import pytest

from services.hsi.formats import load_cube
from services.hsi.builder import load_build_metadata
from services.hsi.cube import HsiCube
from services.hsi.service import HSIBuilderAdapter, _apply_dark_current
from shared.schemas.hsi import BuildParams


def _recording(tmp_path, settings_update=None, device_update=None):
    directory = tmp_path / "scan_frames"
    directory.mkdir()
    frame = np.array([
        [0, 500, 1000, 1500], [5000, 5500, 6000, 6500],
        [10000, 10500, 11000, 11500], [15000, 15500, 16000, 16500],
        [20000, 20500, 21000, 21500], [25000, 25500, 26000, 26500],
    ], dtype=np.uint16)
    assert cv2.imwrite(str(directory / "000001.png"), frame)
    device = {
        "frame_orientation": "h",
        "roi": {"top_left": [0, 0], "bottom_right": [2048, 120]},
        "wavelengths": list(range(400, 520)),
    }
    if device_update:
        device.update(device_update)
    settings = {
        "mode": "8x12@60", "binning": {"horizontal": 2, "vertical": 2},
        "video_width": 4, "video_height": 6, "bits_per_pixel": 16,
        "pixel_layout": "mono16_png",
    }
    if settings_update:
        settings.update(settings_update)
    metadata = tmp_path / "scan_build_params.json"
    metadata.write_text(json.dumps({"hyper_device_params": device, "capture_settings": settings}))
    return directory, metadata


def _profile(tmp_path):
    calibration_dir = tmp_path / "calibration"
    directory = calibration_dir / "manual-fit"
    directory.mkdir(parents=True)
    device = {
        "frame_orientation": "h",
        "roi": {"top_left": [0, 2], "bottom_right": [4, 6]},
        "spectral_sampling_rows": [2.25, 3.5, 5.0],
        "wavelengths": [450, 550, 650],
    }
    profile = {
        "version": 1, "name": "manual-fit", "display_name": "Test calibration",
        "result": {
            "frame_width": 4, "frame_height": 6,
            "geometry": {
                "mode": "8x12@30", "binning": {"horizontal": 2, "vertical": 2},
                "roi": {"offset_x": 0, "offset_y": 0, "width": 4, "height": 6},
            },
        },
    }
    (directory / "profile.json").write_text(json.dumps(profile))
    (directory / "build_params.json").write_text(json.dumps({"hyper_device_params": device}))
    return calibration_dir


@pytest.mark.parametrize("output_format", ["tiff", "envi"])
def test_named_profile_reapplies_to_existing_full_frame_and_interpolates_real_pixels(tmp_path, output_format):
    source, metadata = _recording(tmp_path)
    adapter = HSIBuilderAdapter(calibration_dir=_profile(tmp_path))
    result = adapter.build(BuildParams(
        source_path=str(source), metadata_path=str(metadata),
        calibration_profile="manual-fit", output_format=output_format,
    ), tmp_path / f"calibrated_{output_format}")
    cube = load_cube(result.hsi_path)
    assert cube.data.tolist() == [[
        [11250, 17500, 25000], [11750, 18000, 25500],
        [12250, 18500, 26000], [12750, 19000, 26500],
    ]]
    assert cube.data.dtype == np.uint16
    assert result.wavelengths_nm == cube.wavelengths == [450, 550, 650]
    assert (result.height, result.width, result.bands) == (1, 4, 3)


@pytest.mark.parametrize("output_format", ["tiff", "envi"])
def test_recorded_grid_preserves_embedded_row_order_without_external_profile(tmp_path, output_format):
    source, metadata = _recording(tmp_path, device_update={
        "roi": {"top_left": [0, 2], "bottom_right": [4, 6]},
        "spectral_sampling_rows": [5.0, 3.5, 2.25], "wavelengths": [450, 550, 650],
    })
    result = HSIBuilderAdapter().build(BuildParams(
        source_path=str(source), metadata_path=str(metadata), calibration_profile="recorded",
        output_format=output_format,
    ), tmp_path / f"recorded_{output_format}")
    cube = load_cube(result.hsi_path)
    assert cube.data.tolist() == [[
        [25000, 17500, 11250], [25500, 18000, 11750],
        [26000, 18500, 12250], [26500, 19000, 12750],
    ]]
    assert cube.wavelengths == [450, 550, 650]


@pytest.mark.parametrize("settings", [
    {"binning": {"horizontal": 1, "vertical": 1},
     "sensor_roi": {"offset_x": 0, "offset_y": 0, "width": 4, "height": 6}},
    {"sensor_roi": {"offset_x": 1, "offset_y": 0, "width": 4, "height": 6}},
    {"sensor_roi": {"offset_x": 0, "offset_y": 2, "width": 4, "height": 6}},
])
def test_named_profile_rejects_incompatible_binning_and_sensor_offsets(tmp_path, settings):
    source, metadata = _recording(tmp_path, settings_update=settings)
    adapter = HSIBuilderAdapter(calibration_dir=_profile(tmp_path))
    with pytest.raises(ValueError, match="Геометрия кадра"):
        adapter.build(BuildParams(
            source_path=str(source), metadata_path=str(metadata), calibration_profile="manual-fit",
        ), tmp_path / "rejected")
    assert not (tmp_path / "rejected.tiff").exists()


def test_named_profile_rejects_legacy_crop_with_unknown_sensor_offset(tmp_path):
    source, metadata = _recording(tmp_path, settings_update={"mode": "16x12@60"})
    adapter = HSIBuilderAdapter(calibration_dir=_profile(tmp_path))
    with pytest.raises(ValueError, match="смещения сенсора"):
        adapter.build(BuildParams(
            source_path=str(source), metadata_path=str(metadata), calibration_profile="manual-fit",
        ), tmp_path / "rejected")


def test_named_profile_rejects_manual_row_override(tmp_path):
    source, metadata = _recording(tmp_path)
    adapter = HSIBuilderAdapter(calibration_dir=_profile(tmp_path))
    with pytest.raises(ValueError, match="ручное переопределение"):
        adapter.build(BuildParams(
            source_path=str(source), metadata_path=str(metadata), calibration_profile="manual-fit",
            roi_y_start=0, roi_y_end=6,
        ), tmp_path / "rejected")


def test_manual_mode_does_not_silently_replace_embedded_sampling_grid(tmp_path):
    source, metadata = _recording(tmp_path, device_update={
        "roi": {"top_left": [0, 2], "bottom_right": [4, 6]},
        "spectral_sampling_rows": [2.25, 3.5, 5.0], "wavelengths": [450, 550, 650],
    })
    with pytest.raises(ValueError, match="спектральную сетку"):
        HSIBuilderAdapter().build(BuildParams(
            source_path=str(source), metadata_path=str(metadata), calibration_profile="default",
            roi_y_start=2, roi_y_end=6,
        ), tmp_path / "rejected")


@pytest.mark.parametrize("profile", ["manual-fit", "recorded"])
def test_actual_frame_size_is_checked_against_metadata_before_sampling(tmp_path, profile):
    source, metadata = _recording(tmp_path, device_update={
        "roi": {"top_left": [0, 2], "bottom_right": [4, 6]},
        "spectral_sampling_rows": [2.25, 3.5, 5.0], "wavelengths": [450, 550, 650],
    })
    # Every sampling coordinate still fits. A mismatched physical frame must
    # fail on captured geometry instead of silently applying the detector grid.
    assert cv2.imwrite(str(source / "000001.png"), np.zeros((7, 4), dtype=np.uint16))
    adapter = HSIBuilderAdapter(calibration_dir=_profile(tmp_path))
    with pytest.raises(ValueError, match="video_height.*differs from capture metadata"):
        adapter.build(BuildParams(
            source_path=str(source), metadata_path=str(metadata), calibration_profile=profile,
        ), tmp_path / "rejected")


def _dark_metadata(tmp_path, bits):
    path = tmp_path / "dark.avi"
    path.touch()
    (tmp_path / "dark_build_params.json").write_text(json.dumps({
        "hyper_device_params": {"frame_orientation": "h"},
        "capture_settings": {
            "bits_per_pixel": bits, "pixel_layout": "dark_own_layout",
            "video_width": 4, "video_height": 6,
        },
    }))
    return path


def test_16bit_scan_rejects_known_8bit_dark_before_decoding(tmp_path, monkeypatch):
    _, metadata = _recording(tmp_path)
    params = load_build_metadata(metadata)
    dark = _dark_metadata(tmp_path, bits=8)
    hsi = HsiCube(np.full((1, 4, 3), 1000, dtype=np.uint16), wavelengths=[450, 550, 650])
    def fail_decode(*_args):
        pytest.fail("Mismatched dark signal depth must be rejected before video decoding")
    monkeypatch.setattr("services.hsi.service._build_cube", fail_decode)
    with pytest.raises(ValueError, match="Глубина сигнала"):
        _apply_dark_current(hsi, dark, params)
    assert np.all(hsi.data == 1000)


def test_dark_uses_own_capture_layout_while_preserving_scan_sampling_grid(tmp_path, monkeypatch):
    _, metadata = _recording(tmp_path)
    capture_settings = load_build_metadata(metadata).capture_settings
    calibration_dir = _profile(tmp_path)
    params = load_build_metadata(calibration_dir / "manual-fit" / "build_params.json")
    params.capture_settings = capture_settings
    dark = _dark_metadata(tmp_path, bits=16)
    hsi = HsiCube(np.full((1, 4, 3), 1000, dtype=np.uint16), wavelengths=[450, 550, 650])
    def decode_own_layout(path, source_data_type, dark_params):
        assert path == dark and source_data_type == "video"
        assert dark_params.capture_settings["pixel_layout"] == "dark_own_layout"
        assert dark_params.hyper_device_params.spectral_sampling_rows == [2.25, 3.5, 5.0]
        assert dark_params.hyper_device_params.wavelengths == [450, 550, 650]
        return HsiCube(np.full((2, 4, 3), 50, dtype=np.uint16), wavelengths=[450, 550, 650])
    monkeypatch.setattr("services.hsi.service._build_cube", decode_own_layout)
    _apply_dark_current(hsi, dark, params)
    assert np.all(hsi.data == 950)
    assert params.capture_settings["pixel_layout"] == "mono16_png"
