from __future__ import annotations

import cv2
import numpy as np
import pytest
from pydantic import ValidationError

from services.dark_current.store import DarkCurrentStore
from services.hsi.formats import load_cube
from services.hsi.service import HSIBuilderAdapter, HsiBuildService
from shared.schemas.hsi import BuildParams
from tis_camera.build_metadata import CaptureBuildMetadata
from tis_camera.raw_stream import RawStreamWriter
from tis_camera.roi import SensorRoi


def _settings(bits, exposure=100, gain=0):
    return {"camera_serial": "real-serial", "mode": "6x8@10", "video_width": 6,
            "video_height": 8, "bits_per_pixel": bits, "binning": {"horizontal": 1, "vertical": 1},
            "sensor_roi": None, "exposure_us": exposure, "gain_db": gain,
            "parameter_readback": {"exposure_us": True, "gain_db": True}}


def _transform(frame, orientation, roi, rows, rotation, *, integer):
    # Independent matrix, indexing and interpolation; never use builder helpers.
    transformed = frame.T if orientation == "h" else frame
    x0, y0, x1, y1 = roi
    transformed = transformed[x0:x1, y0:y1]
    if rotation:
        height, width = transformed.shape
        matrix = cv2.getRotationMatrix2D((width // 2, height // 2), rotation, 1)
        transformed = cv2.warpAffine(transformed, matrix, (width, height))
    positions = np.asarray(rows) - y0
    expected = np.stack([np.interp(positions, np.arange(transformed.shape[1]), row)
                         for row in transformed])
    return np.rint(expected).astype(frame.dtype) if integer else expected.astype(np.float32)


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("orientation,rotation", [("h", 0), ("v", 7)])
def test_native_profile_raw_fractional_grid_rotation_and_final_depth(tmp_path, dtype, descending, orientation, rotation):
    bits = np.dtype(dtype).itemsize * 8
    settings = _settings(bits, exposure=150, gain=1)
    y, x = np.indices((8, 6))
    frames = [(y * 10 + x * 3 + 30).astype(dtype) * (400 if bits == 16 else 1)]
    frames[0][1, :] = 0
    frames[0][:, 1] = 0
    frames.append(frames[0] + (2 if bits == 8 else 100))
    source = tmp_path / "scan.raw"
    writer = RawStreamWriter(source, 6, 8, bits, 10, 150)
    for frame in frames:
        writer.write_frame_raw(frame, 6, 8, frame.strides[0])
    writer.close()

    roi = (1, 1, 5, 7) if orientation == "h" else (1, 1, 7, 5)
    rows = [1.125, 3.4, 6] if orientation == "h" else [1.125, 2.4, 4]
    if descending:
        rows.reverse()
    CaptureBuildMetadata(
        roi=SensorRoi.from_xywh(roi[0], roi[1], roi[2]-roi[0], roi[3]-roi[1]),
        wavelengths_nm=[450, 600, 900], spectral_sampling_rows=rows,
        frame_orientation=orientation, rotation_angle=rotation,
    ).write_json(tmp_path / "scan_build_params.json", capture_settings=settings)

    store = DarkCurrentStore(tmp_path / "dark")
    profile_id = store.create("Dark profile", "real-serial", "Camera", {})
    base = (y * .375 + x * .125 + (600 if bits == 16 else 1)).astype(np.float32)
    for exposure, gain in ((100, 0), (100, 4), (300, 0), (300, 4)):
        store.add_entry(profile_id, base + exposure / 100 + gain / 4,
                        _settings(bits, exposure, gain), 8)
    store.complete(profile_id, [])

    adapter = HSIBuilderAdapter(dark_current_dir=tmp_path / "dark")
    params = BuildParams(source_path=str(source), calibration_profile="recorded",
                         dark_current_profile=profile_id, output_format="envi" if descending else "tiff")
    info = adapter.build(params, tmp_path / "corrected")
    cube = load_cube(info.hsi_path)
    dark = _transform(base + 1.75, orientation, roi, rows, rotation, integer=False)
    signal = np.stack([_transform(frame, orientation, roi, rows, rotation, integer=True) for frame in frames])
    expected = np.clip(signal.astype(np.float32) - dark, 0, np.iinfo(dtype).max).astype(dtype)
    np.testing.assert_array_equal(cube.data, expected)
    assert cube.data.dtype == dtype
    assert cube.wavelengths == [450, 600, 900]
    assert cube.metadata["dark_current"]["method"] == "bilinear"
    assert cube.metadata["dark_current"]["profile_id"] == profile_id
    assert len(cube.metadata["dark_current"]["entries"]) == 4
    assert all(entry["parameter_readback"] == {"exposure_us": True, "gain_db": True}
               and len(entry["sha256"]) == 64 for entry in cube.metadata["dark_current"]["entries"])
    # Averaged dark pixels must survive fractional-row resampling unchanged.
    rounded_dark = np.rint(dark)
    rounded_wrong = np.clip(signal.astype(np.float32) - rounded_dark, 0, np.iinfo(dtype).max).astype(dtype)
    assert np.any(expected != rounded_wrong)
    assert np.any(expected == 0)


def test_profile_and_legacy_dark_path_are_exclusive():
    with pytest.raises(ValidationError, match="либо"):
        BuildParams(source_path="source.raw", dark_current_profile="profile", dark_current_path="dark.raw")


def test_build_service_forwards_optional_store_and_legacy_default(tmp_path):
    service = HsiBuildService(tmp_path / "hsi", tmp_path / "jobs", dark_current_dir=tmp_path / "dark")
    assert service._adapter().dark_current_dir == tmp_path / "dark"
    assert HsiBuildService(tmp_path / "hsi", tmp_path / "jobs")._adapter().dark_current_dir is None


def test_float_preprocess_keeps_subpixel_mean_while_integer_rule_unchanged():
    from services.hsi.builder import HyperDevice, ROI, preprocess_frame
    device = HyperDevice(roi=ROI((0, 0), (2, 3)), wavelengths=[450, 650],
                         spectral_sampling_rows=[.25, 1.5], frame_orientation="h")
    frame = np.array([[.125, .375], [.625, .875], [1.125, 1.375]], np.float32)
    expected = np.array([[.25, .875], [.5, 1.125]], np.float32)
    np.testing.assert_array_equal(preprocess_frame(frame, device), expected)
    integer = (frame * 8).astype(np.uint16)
    np.testing.assert_array_equal(preprocess_frame(integer, device), np.rint(expected * 8).astype(np.uint16))


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
@pytest.mark.parametrize("workspace_bytes", [160, 44])
def test_bounded_dark_subtraction_crosses_line_and_wide_strip_boundaries(monkeypatch, dtype, workspace_bytes):
    from services.hsi import service

    # 5 lines x 20 cells: 160 bytes crosses line chunks; 44 bytes also forces
    # splitting a single strip. Last chunks are shorter on both axes.
    data = (np.arange(100).reshape(5, 4, 5) * (500 if dtype == np.uint16 else 1)).astype(dtype)
    dark = (np.arange(20).reshape(4, 5) * 2 + .375).astype(np.float32)
    original = data
    pointer = data.__array_interface__["data"][0]
    expected = np.clip(data.astype(np.float32) - dark[None, :, :], 0, np.iinfo(dtype).max).astype(dtype)
    allocations = []
    empty = np.empty
    def bounded_empty(shape, *args, **kwargs):
        result = empty(shape, *args, **kwargs)
        allocations.append(result.nbytes)
        assert result.nbytes <= workspace_bytes
        return result
    monkeypatch.setattr(service, "DARK_CURRENT_WORKSPACE_BYTES", workspace_bytes)
    monkeypatch.setattr(np, "empty", bounded_empty)
    service._subtract_dark_profile(data, dark)
    np.testing.assert_array_equal(data, expected)
    assert data is original and data.__array_interface__["data"][0] == pointer
    assert data.dtype == dtype and len(allocations) == 1
