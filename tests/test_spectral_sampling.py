from __future__ import annotations

import json

import cv2
import numpy as np
import pytest

from services.hsi.builder import BuilderParams, HyperDevice, ROI, build_cube, load_build_metadata
from tis_camera.build_metadata import CaptureBuildMetadata, resolve_hsi_build_metadata
from tis_camera.roi import SensorRoi
from tis_camera.video_writer import pack_mono16_to_bgr


def _frame(path, dtype, orientation="h"):
    values = np.array([
        [0, 10, 20], [10, 20, 30], [20, 30, 40],
        [30, 40, 50], [40, 50, 60], [50, 60, 70],
    ], dtype=dtype)
    if dtype == np.uint16:
        values *= 500
    if orientation == "v":
        values = values.T.copy()
    assert cv2.imwrite(str(path), values)
    return path


@pytest.mark.parametrize("orientation", ["h", "v"])
@pytest.mark.parametrize("dtype, expected", [
    (np.uint8, [[[32, 45, 60], [42, 55, 70]]]),
    (np.uint16, [[[16250, 22500, 30000], [21250, 27500, 35000]]]),
])
def test_fractional_absolute_rows_after_roi_make_requested_band_count(tmp_path, orientation, dtype, expected):
    path = _frame(tmp_path / "frame.png", dtype, orientation)
    params = BuilderParams(HyperDevice(
        frame_orientation=orientation,
        roi=ROI((1, 2), (3, 6)),
        wavelengths=[400, 500, 600],
        spectral_sampling_rows=[2.25, 3.5, 5.0],
    ))
    cube = build_cube(path, "images", params)
    assert cube.data.shape == (1, 2, 3)  # Four detector rows become three bands.
    assert cube.data.dtype == dtype
    assert cube.data.tolist() == expected
    assert cube.wavelengths == [400.0, 500.0, 600.0]


def test_descending_detector_rows_preserve_ascending_wavelength_order(tmp_path):
    path = _frame(tmp_path / "frame.png", np.uint16)
    params = BuilderParams(HyperDevice(
        roi=ROI((1, 2), (3, 6)), wavelengths=[400, 500, 600],
        spectral_sampling_rows=[5.0, 3.5, 2.25],
    ))
    cube = build_cube(path, "images", params)
    assert cube.data.tolist() == [[[30000, 22500, 16250], [35000, 27500, 21250]]]
    assert cube.wavelengths == [400, 500, 600]


def test_interpolation_can_increase_band_count_and_rounds_to_nearest_even(tmp_path):
    path = tmp_path / "frame.png"
    assert cv2.imwrite(str(path), np.array([[0, 1], [1, 2]], dtype=np.uint8))
    cube = build_cube(path, "images", BuilderParams(HyperDevice(
        wavelengths=[400, 500, 600], spectral_sampling_rows=[0, 0.5, 1],
    )))
    assert cube.data.tolist() == [[[0, 0, 1], [1, 2, 2]]]
    assert cube.data.dtype == np.uint8


def test_exact_last_row_and_single_band_are_valid(tmp_path):
    path = _frame(tmp_path / "frame.png", np.uint16)
    cube = build_cube(path, "images", BuilderParams(HyperDevice(
        roi=ROI((1, 2), (3, 6)), wavelengths=[500], spectral_sampling_rows=[5.0],
    )))
    assert cube.data.tolist() == [[[30000], [35000]]]


def test_existing_rotation_precedes_spectral_resampling(tmp_path):
    path = tmp_path / "frame.png"
    assert cv2.imwrite(str(path), np.array([[1, 2, 3], [4, 5, 6], [7, 8, 9]], dtype=np.uint8))
    cube = build_cube(path, "images", BuilderParams(HyperDevice(
        frame_orientation="v", rotation_angle=90,
        wavelengths=[400, 500], spectral_sampling_rows=[0.5, 1.5],
    )))
    assert cube.data.tolist() == [[[4, 8], [4, 6], [2, 6]]]


@pytest.mark.parametrize("dtype, expected", [
    (np.uint8, [[[32, 45, 60], [42, 55, 70]]]),
    (np.uint16, [[[16250, 22500, 30000], [21250, 27500, 35000]]]),
])
def test_video_decode_then_absolute_row_resampling_preserves_depth(tmp_path, dtype, expected):
    values = np.array([[row * 10 + column * 10 for column in range(4)] for row in range(6)], dtype=dtype)
    if dtype == np.uint16:
        values *= 500
    bgr = pack_mono16_to_bgr(values) if dtype == np.uint16 else cv2.cvtColor(values, cv2.COLOR_GRAY2BGR)
    path = tmp_path / "capture.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"FFV1"), 25, (4, 6), True)
    assert writer.isOpened()
    writer.write(bgr)
    writer.release()
    params = BuilderParams(
        HyperDevice(roi=ROI((1, 2), (3, 6)), wavelengths=[400, 500, 600], spectral_sampling_rows=[2.25, 3.5, 5.0]),
        capture_settings={"bits_per_pixel": 16 if dtype == np.uint16 else 8, "video_width": 4, "video_height": 6},
    )
    cube = build_cube(path, "video", params)
    assert cube.data.tolist() == expected
    assert cube.data.dtype == dtype


@pytest.mark.parametrize("rows", [[1.9, 3.5], [2.0, 5.01], [2.0, 6.0], [-1.0, 3.0]])
def test_sampling_requires_coordinates_within_actual_cropped_row_centers(tmp_path, rows):
    path = _frame(tmp_path / "frame.png", np.uint8)
    params = BuilderParams(HyperDevice(
        roi=ROI((1, 2), (3, 6)), wavelengths=[400, 500], spectral_sampling_rows=rows,
    ))
    with pytest.raises(ValueError, match="outside.*row centers"):
        build_cube(path, "images", params)


def test_sampling_checks_actual_source_bounds_when_roi_end_clamps(tmp_path):
    path = _frame(tmp_path / "frame.png", np.uint8)
    params = BuilderParams(HyperDevice(
        roi=ROI((1, 2), (3, 120)), wavelengths=[400, 500], spectral_sampling_rows=[2.0, 6.0],
    ))
    with pytest.raises(ValueError, match="outside.*row centers"):
        build_cube(path, "images", params)


@pytest.mark.parametrize("rows, wavelengths, error", [
    ([], [], "non-empty array"),
    ("2,3", [400, 500], "non-empty array"),
    ([2, float("nan")], [400, 500], "finite number"),
    ([2, float("inf")], [400, 500], "finite number"),
    ([2, True], [400, 500], "finite number"),
    ([2, 2], [400, 500], "strictly increasing or decreasing"),
    ([2, 4, 3], [400, 500, 600], "strictly increasing or decreasing"),
    ([2, 3], [400], "count must match"),
    ([2, 3], None, "count must match"),
    ([2, 3], [500, 400], "wavelengths must be strictly increasing"),
])
def test_invalid_sampling_metadata_rejected(tmp_path, rows, wavelengths, error):
    metadata = tmp_path / "build.json"
    metadata.write_text(json.dumps({"hyper_device_params": {
        "spectral_sampling_rows": rows, "wavelengths": wavelengths,
    }}))
    with pytest.raises(ValueError, match=error):
        load_build_metadata(metadata)


def test_metadata_without_sampling_retains_integer_crop(tmp_path):
    path = _frame(tmp_path / "frame.png", np.uint8)
    params = BuilderParams(HyperDevice(roi=ROI((1, 2), (3, 6)), wavelengths=[400, 450, 500, 600]))
    cube = build_cube(path, "images", params)
    assert cube.data.tolist() == [[[30, 40, 50, 60], [40, 50, 60, 70]]]
    assert cube.data.dtype == np.uint8


def test_capture_embeds_sampling_profile_as_consistent_contract(tmp_path):
    calibration = tmp_path / "profile"
    calibration.mkdir()
    device = {
        "roi": {"top_left": [1, 2], "bottom_right": [3, 6]},
        "frame_orientation": "h", "wavelengths": [400, 500, 600],
        "spectral_sampling_rows": [2.25, 3.5, 5.0],
    }
    (calibration / "build_params.json").write_text(json.dumps({"hyper_device_params": device}))
    # A sampling profile's combined metadata takes precedence over stale sidecars.
    (calibration / "roi.json").write_text(json.dumps({"top_left": [0, 0], "bottom_right": [1, 2]}))
    (calibration / "wavelengths.json").write_text(json.dumps({"values": [100, 200]}))
    metadata = resolve_hsi_build_metadata(calibration)
    assert metadata.roi == SensorRoi.from_xywh(1, 2, 2, 4)
    assert metadata.wavelengths_nm == [400, 500, 600]
    assert metadata.spectral_sampling_rows == [2.25, 3.5, 5.0]
    target = metadata.write_json(
        tmp_path / "scan_build_params.json",
        capture_settings={"video_width": 3, "video_height": 6, "bits_per_pixel": 16},
    )
    params = load_build_metadata(target)
    assert params.hyper_device_params.spectral_sampling_rows == [2.25, 3.5, 5.0]
    cube = build_cube(_frame(tmp_path / "frame.png", np.uint16), "images", params)
    assert cube.data.tolist() == [[[16250, 22500, 30000], [21250, 27500, 35000]]]


def test_capture_legacy_metadata_has_no_sampling_key():
    metadata = CaptureBuildMetadata(roi=None, wavelengths_nm=[400, 500])
    assert "spectral_sampling_rows" not in metadata.to_build_params_dict()["hyper_device_params"]


def test_capture_sampling_serialization_copies_coordinates():
    metadata = CaptureBuildMetadata(
        roi=SensorRoi.from_xywh(0, 2, 2, 4), wavelengths_nm=[400, 500],
        spectral_sampling_rows=[5.0, 2.25],
    )
    payload = metadata.to_build_params_dict()
    payload["hyper_device_params"]["spectral_sampling_rows"][0] = 99
    assert metadata.spectral_sampling_rows == [5.0, 2.25]
