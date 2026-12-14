"""Build actual RAW captures through the same calibrated pipeline as PNG."""
from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from services.hsi.builder import BuilderParams, HyperDevice, ROI, build_cube, load_build_metadata
from services.hsi.formats import load_cube
from services.hsi.service import HSIBuilderAdapter, HsiBuildService, _detect_source_data_type
from shared.schemas.hsi import BuildParams
from tis_camera.build_metadata import build_metadata_path_for_source
from tis_camera.raw_stream import RawStreamWriter


def _frames(dtype):
    base = np.array([[row * 10 + column for column in range(4)] for row in range(6)], dtype=dtype)
    scale = 1000 if dtype == np.uint16 else 1
    first = base * scale
    return [first, first + 2 * scale]


def _raw(path: Path, frames: list[np.ndarray]) -> Path:
    height, width = frames[0].shape
    writer = RawStreamWriter(path, width, height, frames[0].dtype.itemsize * 8, 10, 1000)
    try:
        for index, frame in enumerate(frames):
            writer.write_frame_raw(frame, width, height, frame.strides[0],
                                   frame_number=100 + index, timestamp_ns=1000 + index)
        result = writer.close()
    except BaseException:
        writer.abort()
        raise
    assert result.source_data_type == "raw"
    return path


def _png(directory: Path, frames: list[np.ndarray]) -> Path:
    directory.mkdir()
    for index, frame in enumerate(frames):
        assert cv2.imwrite(str(directory / f"{index:06}.png"), frame)
    return directory


def _metadata(source: Path, frame: np.ndarray, *, rows=None, include_bits=True) -> Path:
    device = {
        "frame_orientation": "h", "roi": {"top_left": [1, 2], "bottom_right": [4, 6]},
        "wavelengths": [450, 550, 650],
        "spectral_sampling_rows": [2.25, 3.5, 5.0] if rows is None else rows,
    }
    settings = {
        "video_width": frame.shape[1], "video_height": frame.shape[0], "mode": "4x6@10",
        "binning": {"horizontal": 1, "vertical": 1},
        "pixel_layout": "mono8" if frame.dtype == np.uint8 else "mono16_le",
    }
    if include_bits:
        settings["bits_per_pixel"] = frame.dtype.itemsize * 8
    path = build_metadata_path_for_source(source)
    path.write_text(json.dumps({"hyper_device_params": device, "capture_settings": settings}))
    return path


def _expected(dtype, descending=False):
    values = ([[24, 36, 51], [24, 37, 52], [26, 38, 53]] if dtype == np.uint8 else
              [[23500, 36000, 51000], [24500, 37000, 52000], [25500, 38000, 53000]])
    first = np.array(values, dtype=dtype)
    if descending:
        first = first[:, ::-1]
    return np.stack([first, first + (2000 if dtype == np.uint16 else 2)])


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("orientation", ["h", "v"])
def test_raw_roi_matches_png_and_legacy_orientation(tmp_path, dtype, orientation):
    frames = _frames(dtype)
    raw = _raw(tmp_path / "scan.raw", frames)
    png = _png(tmp_path / "scan_frames", frames)
    roi = ROI((1, 1), (4, 4)) if orientation == "h" else ROI((1, 1), (5, 4))
    params = BuilderParams(HyperDevice(frame_orientation=orientation, roi=roi, wavelengths=[450, 550, 650]))
    actual = build_cube(raw, "raw", params)
    legacy = build_cube(png, "images", params)
    first = ([[11, 21, 31], [12, 22, 32], [13, 23, 33]] if orientation == "h" else
             [[11, 12, 13], [21, 22, 23], [31, 32, 33], [41, 42, 43]])
    scale = 1000 if dtype == np.uint16 else 1
    expected = np.array(first, dtype=dtype) * scale
    np.testing.assert_array_equal(actual.data, np.stack([expected, expected + 2 * scale]))
    np.testing.assert_array_equal(actual.data, legacy.data)
    assert actual.data.dtype == dtype
    assert actual.wavelengths == legacy.wavelengths == [450, 550, 650]


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("descending", [False, True])
def test_raw_fractional_grid_preserves_pixels_precision_and_band_order(tmp_path, dtype, descending):
    frames = _frames(dtype)
    raw = _raw(tmp_path / "scan.raw", frames)
    png = _png(tmp_path / "scan_frames", frames)
    rows = [5.0, 3.5, 2.25] if descending else [2.25, 3.5, 5.0]
    metadata = _metadata(raw, frames[0], rows=rows)
    params = load_build_metadata(metadata)
    actual = build_cube(raw, "raw", params)
    legacy = build_cube(png, "images", params)
    np.testing.assert_array_equal(actual.data, _expected(dtype, descending))
    np.testing.assert_array_equal(actual.data, legacy.data)
    assert actual.data.dtype == dtype
    assert actual.wavelengths == legacy.wavelengths == [450, 550, 650]


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("output_format", ["tiff", "envi"])
def test_raw_is_detected_automatically_and_recorded_grid_matches_image_cube(tmp_path, dtype, output_format):
    frames = _frames(dtype)
    raw = _raw(tmp_path / "scan.raw", frames)
    png = _png(tmp_path / "scan_frames", frames)
    metadata = _metadata(raw, frames[0], rows=[5.0, 3.5, 2.25])
    adapter = HSIBuilderAdapter()
    result = adapter.build(BuildParams(
        source_path=str(raw), calibration_profile="recorded", output_format=output_format,
    ), tmp_path / "raw_cube")
    image_result = adapter.build(BuildParams(
        source_path=str(png), metadata_path=str(metadata), calibration_profile="recorded",
        output_format=output_format,
    ), tmp_path / "image_cube")
    actual, legacy = load_cube(result.hsi_path), load_cube(image_result.hsi_path)
    np.testing.assert_array_equal(actual.data, _expected(dtype, descending=True))
    np.testing.assert_array_equal(actual.data, legacy.data)
    assert actual.data.dtype == dtype
    assert actual.wavelengths == result.wavelengths_nm == legacy.wavelengths == [450, 550, 650]
    assert (result.height, result.width, result.bands) == (2, 3, 3)
    assert Path(result.hdr_path).is_file()


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("output_format", ["tiff", "envi"])
def test_saved_profile_calibrates_existing_full_frame_raw_like_images(tmp_path, dtype, output_format):
    frames = _frames(dtype)
    raw = _raw(tmp_path / "scan.raw", frames)
    png = _png(tmp_path / "scan_frames", frames)
    metadata = _metadata(raw, frames[0], rows=[5.0, 3.5, 2.25])
    captured = json.loads(metadata.read_text())
    profile_dir = tmp_path / "calibration" / "saved-fit"
    profile_dir.mkdir(parents=True)
    (profile_dir / "build_params.json").write_text(json.dumps({
        "hyper_device_params": captured["hyper_device_params"],
    }))
    (profile_dir / "profile.json").write_text(json.dumps({
        "version": 1, "name": "saved-fit", "result": {
            "frame_width": 4, "frame_height": 6, "geometry": {
                "binning": {"horizontal": 1, "vertical": 1},
                "roi": {"offset_x": 0, "offset_y": 0, "width": 4, "height": 6},
            },
        },
    }))
    # The existing recording has no embedded sampling grid. Selecting a saved
    # profile must supply its detector mapping while retaining captured geometry.
    captured["hyper_device_params"] = {
        "frame_orientation": "h", "roi": {"top_left": [0, 0], "bottom_right": [4, 6]},
        "wavelengths": list(range(6)),
    }
    metadata.write_text(json.dumps(captured))
    adapter = HSIBuilderAdapter(calibration_dir=profile_dir.parent)
    raw_result = adapter.build(BuildParams(
        source_path=str(raw), calibration_profile="saved-fit", output_format=output_format,
    ), tmp_path / "raw_fit")
    image_result = adapter.build(BuildParams(
        source_path=str(png), metadata_path=str(metadata), calibration_profile="saved-fit",
        output_format=output_format,
    ), tmp_path / "image_fit")
    cube = load_cube(raw_result.hsi_path)
    np.testing.assert_array_equal(cube.data, _expected(dtype, descending=True))
    np.testing.assert_array_equal(cube.data, load_cube(image_result.hsi_path).data)
    assert cube.data.dtype == dtype
    assert cube.wavelengths == [450, 550, 650]


@pytest.mark.parametrize("path, expected", [("scan.raw", "raw"), ("scan.RAW", "raw"), ("scan.avi", "video"), ("scan.mp4", "video")])
def test_source_detection_retains_video_and_supports_raw(path, expected):
    assert _detect_source_data_type(Path(path)) == expected


def test_native_job_builds_a_raw_recording(tmp_path):
    frames = _frames(np.uint16)
    raw = _raw(tmp_path / "scan.raw", frames)
    _metadata(raw, frames[0])
    service = HsiBuildService(tmp_path / "hsi", tmp_path / "jobs")
    job = service.start_build(BuildParams(source_path=str(raw), calibration_profile="recorded"))
    service.wait_for_jobs()
    assert service.get_job_status(job).status == "completed"
    np.testing.assert_array_equal(load_cube(service.get_job_result(job).hsi_path).data, _expected(np.uint16))


@pytest.mark.parametrize("damage", ["magic", "truncated_payload", "trailing_payload", "missing_json", "missing_frames", "incomplete_json", "truncated_frames"])
def test_malformed_raw_fails_before_saving_cube(tmp_path, damage):
    frames = _frames(np.uint16)
    raw = _raw(tmp_path / "scan.raw", frames)
    _metadata(raw, frames[0])
    if damage == "magic":
        raw.write_bytes(b"INVALID!" + raw.read_bytes()[8:])
    elif damage == "truncated_payload":
        raw.write_bytes(raw.read_bytes()[:-1])
    elif damage == "trailing_payload":
        raw.write_bytes(raw.read_bytes() + b"x")
    elif damage == "missing_json":
        raw.with_suffix(".raw.json").unlink()
    elif damage == "missing_frames":
        raw.with_suffix(".raw.frames").unlink()
    elif damage == "incomplete_json":
        sidecar = raw.with_suffix(".raw.json")
        metadata = json.loads(sidecar.read_text())
        metadata["complete"] = False
        sidecar.write_text(json.dumps(metadata))
    else:
        sidecar = raw.with_suffix(".raw.frames")
        sidecar.write_bytes(sidecar.read_bytes()[:-1])
    with pytest.raises(ValueError, match="RAW"):
        HSIBuilderAdapter().build(BuildParams(source_path=str(raw), calibration_profile="recorded"), tmp_path / "invalid")
    assert not (tmp_path / "invalid.tiff").exists()
    assert not (tmp_path / "invalid.hdr").exists()


@pytest.mark.parametrize("update, message", [({"video_width": 5}, "video_width"), ({"video_height": 7}, "video_height"), ({"bits_per_pixel": 8}, "bits_per_pixel")])
def test_raw_capture_metadata_mismatch_is_rejected(tmp_path, update, message):
    frames = _frames(np.uint16)
    raw = _raw(tmp_path / "scan.raw", frames)
    metadata = _metadata(raw, frames[0])
    payload = json.loads(metadata.read_text())
    payload["capture_settings"].update(update)
    metadata.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match=message + ".*differs from capture metadata"):
        build_cube(raw, "raw", load_build_metadata(metadata))


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("output_format", ["tiff", "envi"])
def test_dark_raw_uses_scan_fractional_grid_and_preserves_signal_precision(tmp_path, dtype, output_format):
    scale = 1000 if dtype == np.uint16 else 1
    frames = [frame + 10 * scale for frame in _frames(dtype)]
    raw = _raw(tmp_path / "scan.raw", frames)
    _metadata(raw, frames[0], rows=[5.0, 3.5, 2.25])
    dark = _raw(tmp_path / "dark.raw", [np.full((6, 4), level * scale, dtype=dtype) for level in (5, 7)])
    # The dark file's own build grid is deliberately different: its storage
    # metadata is used, but the scan's detector-to-wavelength mapping wins.
    _metadata(dark, frames[0], rows=[2.0, 3.0, 4.0])
    result = HSIBuilderAdapter().build(BuildParams(
        source_path=str(raw), calibration_profile="recorded", dark_current_path=str(dark),
        output_format=output_format,
    ), tmp_path / "corrected")
    cube = load_cube(result.hsi_path)
    np.testing.assert_array_equal(cube.data, _expected(dtype, descending=True) + 4 * scale)
    assert cube.data.dtype == dtype
    assert cube.wavelengths == [450, 550, 650]


def test_dark_raw_actual_depth_mismatch_without_build_bits_is_rejected(tmp_path):
    frames = _frames(np.uint16)
    raw = _raw(tmp_path / "scan.raw", frames)
    _metadata(raw, frames[0], include_bits=False)
    dark = _raw(tmp_path / "dark.raw", [np.full((6, 4), 5, dtype=np.uint8)])
    with pytest.raises(ValueError, match="Глубина сигнала"):
        HSIBuilderAdapter().build(BuildParams(
            source_path=str(raw), calibration_profile="recorded", dark_current_path=str(dark),
        ), tmp_path / "invalid_depth")
    assert not (tmp_path / "invalid_depth.tiff").exists()


def test_nonuniform_dark_raw_uses_the_scan_mapping_instead_of_its_own_grid(tmp_path):
    frames = [frame + 10000 for frame in _frames(np.uint16)]
    raw = _raw(tmp_path / "scan.raw", frames)
    _metadata(raw, frames[0], rows=[5.0, 3.5, 2.25])
    dark_frame = np.repeat(np.arange(6, dtype=np.uint16)[:, None] * 1000, 4, axis=1)
    dark = _raw(tmp_path / "dark.raw", [dark_frame, dark_frame + 2000])
    _metadata(dark, dark_frame, rows=[2.0, 3.0, 4.0])
    result = HSIBuilderAdapter().build(BuildParams(
        source_path=str(raw), calibration_profile="recorded", dark_current_path=str(dark),
    ), tmp_path / "corrected")
    first = np.array([[55000, 41500, 30250], [56000, 42500, 31250],
                      [57000, 43500, 32250]], dtype=np.uint16)
    np.testing.assert_array_equal(load_cube(result.hsi_path).data, np.stack([first, first + 2000]))
