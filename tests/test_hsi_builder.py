from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from services.hsi.builder import BuilderParams, HyperDevice, ROI, build_cube, load_build_metadata
from tis_camera.video_writer import pack_mono16_to_bgr


def _image(path: Path, values, dtype=np.uint8) -> Path:
    array = np.array(values, dtype=dtype)
    assert cv2.imwrite(str(path), array)
    return path


def _metadata(path: Path, **device) -> Path:
    path.write_text(json.dumps({"hyper_device_params": device}), encoding="utf-8")
    return path


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_horizontal_orientation_roi_preserves_legacy_axes(tmp_path, dtype):
    path = _image(tmp_path / "frame.png", [[1, 2, 3, 4], [11, 12, 13, 14], [21, 22, 23, 24]], dtype)
    params = BuilderParams(HyperDevice(frame_orientation="h", roi=ROI((1, 1), (4, 3)), wavelengths=[500, 600]))
    cube = build_cube(path, "images", params)
    # h transposes first. X=1..4 is the captured frame's column range;
    # Y=1..3 is the captured frame's row/spectral range.
    expected = np.array([[[12, 22], [13, 23], [14, 24]]], dtype=dtype)
    assert np.array_equal(cube.data, expected)
    assert cube.data.dtype == dtype
    assert cube.wavelengths == [500.0, 600.0]


def test_vertical_orientation_and_roi(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2, 3, 4], [11, 12, 13, 14], [21, 22, 23, 24]])
    cube = build_cube(path, "images", BuilderParams(HyperDevice(frame_orientation="v", roi=ROI((1, 1), (3, 4)))))
    assert cube.data.tolist() == [[[12, 13, 14], [22, 23, 24]]]


def test_flip_flag_preserves_existing_noop(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2], [11, 12], [21, 22]])
    params = BuilderParams(HyperDevice(frame_orientation="h", flip_wavelengths=True, wavelengths=[400, 500, 600]))
    cube = build_cube(path, "images", params)
    assert cube.data.tolist() == [[[1, 11, 21], [2, 12, 22]]]
    assert cube.wavelengths == [400.0, 500.0, 600.0]


def test_rotation_uses_center_and_preserves_uint16(tmp_path):
    path = _image(tmp_path / "frame.png", [[1000, 2000, 3000], [4000, 5000, 6000], [7000, 8000, 9000]], np.uint16)
    cube = build_cube(path, "images", BuilderParams(HyperDevice(frame_orientation="v", rotation_angle=90)))
    assert cube.data.tolist() == [[[3000, 6000, 9000], [2000, 5000, 8000], [1000, 4000, 7000]]]
    assert cube.data.dtype == np.uint16


def test_images_are_sorted_by_filename(tmp_path):
    _image(tmp_path / "000003.png", [[30, 31], [32, 33]], np.uint16)
    _image(tmp_path / "000001.png", [[10, 11], [12, 13]], np.uint16)
    _image(tmp_path / "000002.png", [[20, 21], [22, 23]], np.uint16)
    cube = build_cube(tmp_path, "images", BuilderParams(HyperDevice(frame_orientation="v")))
    assert cube.data[:, 0, 0].tolist() == [10, 20, 30]
    assert cube.data.shape == (3, 2, 2)


def test_natural_frame_sort_ignores_parent_path_digits(tmp_path):
    directory = tmp_path / "session_2026"
    directory.mkdir()
    for name, value in (("10.png", 10), ("2.png", 2), ("1.png", 1)):
        _image(directory / name, [[value, value], [value, value]])
    cube = build_cube(directory, "images", BuilderParams())
    assert cube.data[:, 0, 0].tolist() == [1, 2, 10]


def test_frame_names_without_numbers_are_supported(tmp_path):
    _image(tmp_path / "second.png", [[20, 20], [20, 20]])
    _image(tmp_path / "first.png", [[10, 10], [10, 10]])
    cube = build_cube(tmp_path, "images", BuilderParams())
    assert cube.data[:, 0, 0].tolist() == [10, 20]


def test_roi_end_clamps_to_actual_frame(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2], [11, 12], [21, 22]])
    params = BuilderParams(HyperDevice(frame_orientation="h", roi=ROI((0, 0), (2048, 120))))
    assert build_cube(path, "images", params).data.shape == (1, 2, 3)


def test_full_sensor_wavelengths_are_cropped(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2], [11, 12], [21, 22], [31, 32]])
    params = BuilderParams(HyperDevice(frame_orientation="h", roi=ROI((0, 1), (2, 3)), wavelengths=[400, 500, 600, 700]))
    cube = build_cube(path, "images", params)
    assert cube.wavelengths == [500.0, 600.0]
    assert cube.data.tolist() == [[[11, 21], [12, 22]]]


def test_ui_roi_override_slices_calibrated_wavelengths(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2], [11, 12], [21, 22], [31, 32]])
    params = load_build_metadata(_metadata(tmp_path / "build.json", frame_orientation="h", roi={"top_left": [0, 1], "bottom_right": [2, 4]}, wavelengths=[500, 600, 700]))
    params.hyper_device_params.roi = ROI((0, 2), (2, 4))
    cube = build_cube(path, "images", params)
    assert cube.wavelengths == [600.0, 700.0]
    assert cube.data.tolist() == [[[21, 31], [22, 32]]]


def test_ui_shifted_full_spectral_strip_preserves_calibration(tmp_path):
    frame = np.arange(800, dtype=np.uint16).reshape(800, 1).repeat(2, axis=1)
    path = _image(tmp_path / "frame.png", frame, np.uint16)
    wavelengths = [float(400 + index * 5) for index in range(120)]
    params = BuilderParams(HyperDevice(frame_orientation="h", roi=ROI((0, 0), (2048, 120)), wavelengths=wavelengths))
    params.hyper_device_params.roi = ROI((0, 539), (2048, 659))
    cube = build_cube(path, "images", params)
    assert cube.data.shape == (1, 2, 120)
    assert cube.data[0, 0].tolist() == list(range(539, 659))
    assert cube.wavelengths == wavelengths


def test_mismatched_wavelength_count_rejected(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2], [11, 12], [21, 22]])
    params = BuilderParams(HyperDevice(frame_orientation="h", wavelengths=[400, 500]))
    with pytest.raises(ValueError, match="Wavelength count"):
        build_cube(path, "images", params)


@pytest.mark.parametrize("update, message", [
    ({"frame_orientation": "bad"}, "frame_orientation"),
    ({"rotation_angle": float("nan")}, "finite number"),
    ({"flip_wavelengths": "false"}, "boolean"),
    ({"wavelengths": [400, float("inf")]}, "finite number"),
    ({"distortion_coefficients": {"k_0": 0.1}}, "distortion.*unsupported"),
    ({"roi": {"top_left": [-1, 0], "bottom_right": [2, 2]}}, "non-negative integers"),
    ({"roi": {"top_left": [0, 0], "bottom_right": [0, 2]}}, "greater"),
    ({"roi": {"top_left": [0, 0]}}, "two integer"),
])
def test_invalid_device_metadata(tmp_path, update, message):
    with pytest.raises(ValueError, match=message):
        load_build_metadata(_metadata(tmp_path / "build.json", **update))


@pytest.mark.parametrize("unsupported", [
    {"snapshot_params": {"config_path": "calibration.json"}},
    {"config_path": "calibration.json"},
    {"build_uav_params": {"resolution_cm": 2}},
    {"build_uav_type": "knn"},
])
def test_unsupported_assembly_metadata_is_explicit(tmp_path, unsupported):
    path = tmp_path / "build.json"
    path.write_text(json.dumps({"hyper_device_params": {}, **unsupported}), encoding="utf-8")
    with pytest.raises(ValueError, match="unsupported"):
        load_build_metadata(path)


def test_null_and_identity_distortion_metadata_retained(tmp_path):
    path = _metadata(tmp_path / "build.json", pitch=0.3, tangent=0.0, distortion_coefficients={"k_0": 0, "k_1": None})
    params = load_build_metadata(path)
    assert params.hyper_device_params.pitch == 0.3
    assert params.hyper_device_params.distortion_coefficients == {"k_0": 0, "k_1": None}


def test_toml_metadata(tmp_path):
    path = tmp_path / "build.toml"
    path.write_text('[hyper_device_params]\nframe_orientation = "v"\nwavelengths = [400, 500]\n', encoding="utf-8")
    assert load_build_metadata(path).hyper_device_params.wavelengths == [400, 500]


@pytest.mark.parametrize("contents", ["[]", "{}", '{"hyper_device_params": []}'])
def test_invalid_metadata_object(tmp_path, contents):
    path = tmp_path / "build.json"
    path.write_text(contents)
    with pytest.raises(ValueError, match="object"):
        load_build_metadata(path)


@pytest.mark.parametrize("settings", [[], "", 0, {"video_width": -1}, {"video_height": True}])
def test_invalid_capture_metadata(tmp_path, settings):
    path = tmp_path / "build.json"
    path.write_text(json.dumps({"hyper_device_params": {}, "capture_settings": settings}))
    with pytest.raises(ValueError, match="capture_settings"):
        load_build_metadata(path)


def test_corrupt_image_rejected(tmp_path):
    path = tmp_path / "frame.png"
    path.write_bytes(b"not a PNG")
    with pytest.raises(ValueError, match="Cannot decode"):
        build_cube(path, "images", BuilderParams())


def test_inconsistent_frame_size_rejected(tmp_path):
    _image(tmp_path / "000001.png", [[1, 2], [3, 4]])
    _image(tmp_path / "000002.png", [[1, 2, 3], [4, 5, 6]])
    with pytest.raises(ValueError, match="size/dtype"):
        build_cube(tmp_path, "images", BuilderParams())


def test_capture_metadata_size_checked(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2], [3, 4]])
    params = BuilderParams(capture_settings={"video_width": 3, "video_height": 2})
    with pytest.raises(ValueError, match="differs from capture metadata"):
        build_cube(path, "images", params)


def test_roi_outside_source_rejected(tmp_path):
    path = _image(tmp_path / "frame.png", [[1, 2], [3, 4]])
    with pytest.raises(ValueError, match="does not intersect"):
        build_cube(path, "images", BuilderParams(HyperDevice(roi=ROI((5, 5), (6, 6)))))


def _lossless_video(path: Path, frames: list[np.ndarray]) -> Path:
    height, width = frames[0].shape[:2]
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"FFV1"), 25, (width, height), True)
    assert writer.isOpened()
    try:
        for frame in frames:
            writer.write(frame)
    finally:
        writer.release()
    return path


def test_gray8_video_preserves_pixel_values_and_frame_order(tmp_path):
    first = np.array([[10, 20, 30, 40], [50, 60, 70, 80]], dtype=np.uint8)
    second = first + 1
    path = _lossless_video(tmp_path / "mono8.avi", [cv2.cvtColor(item, cv2.COLOR_GRAY2BGR) for item in (first, second)])
    params = BuilderParams(HyperDevice(frame_orientation="h"), capture_settings={"bits_per_pixel": 8})
    cube = build_cube(path, "video", params)
    assert cube.data.dtype == np.uint8
    assert cube.data.tolist() == [
        [[10, 50], [20, 60], [30, 70], [40, 80]],
        [[11, 51], [21, 61], [31, 71], [41, 81]],
    ]


@pytest.mark.parametrize("capture_settings", [{"bits_per_pixel": 16, "pixel_layout": "packed_mono16_bgr"}, {}])
def test_packed_mono16_video_is_decoded_before_orientation(tmp_path, capture_settings):
    first = np.array([[0, 255, 256, 65535], [1000, 2000, 3000, 4000]], dtype=np.uint16)
    second = np.array([[1, 2, 3, 4], [10001, 20002, 30003, 40004]], dtype=np.uint16)
    path = _lossless_video(tmp_path / "mono16.avi", [pack_mono16_to_bgr(item) for item in (first, second)])
    cube = build_cube(path, "video", BuilderParams(HyperDevice(frame_orientation="h"), capture_settings=capture_settings))
    assert cube.data.dtype == np.uint16
    assert cube.data.tolist() == [
        [[0, 1000], [255, 2000], [256, 3000], [65535, 4000]],
        [[1, 10001], [2, 20002], [3, 30003], [4, 40004]],
    ]


def test_empty_images_directory_rejected(tmp_path):
    with pytest.raises(ValueError, match="No supported source files"):
        build_cube(tmp_path, "images", BuilderParams())


def test_empty_video_rejected(tmp_path):
    path = tmp_path / "empty.avi"
    path.write_bytes(b"")
    with pytest.raises(ValueError, match="Cannot open source video"):
        build_cube(path, "video", BuilderParams())
