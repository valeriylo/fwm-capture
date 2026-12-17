"""Actual fitting, profile persistence, recording and lossless cube integration."""
from __future__ import annotations

import copy
import json

import numpy as np
import pytest

from services.calibration.profiles import save_profile
from services.calibration.solver import solve_calibration
from services.hsi.formats import load_cube
from services.hsi.service import HSIBuilderAdapter
from shared.schemas.hsi import BuildParams
from tis_camera.modes import CaptureMode
from tis_camera.raw_stream import RawStreamWriter
from tis_camera.roi import SensorRoi
from tis_camera.scan_output import finalize_scan_capture_output
from tis_camera.scan_settings import ScanCaptureSettings


def _scene(direction, nonlinear):
    """Generate known lambda(Y) independently of the optimizer and its helpers."""
    width, height = 4, 240
    row_min, row_max = (53.35, 191.8) if direction == "increasing" else (191.8, 53.35)
    a, b = (0.32, 0.14) if nonlinear else (0.0, 0.0)
    wavelengths = np.linspace(400, 1000, 601)
    broadband = (0.2 + np.exp(-((wavelengths - 470) / 22) ** 2)
                 + 0.65 * np.exp(-((wavelengths - 650) / 36) ** 2)
                 + 0.43 * np.exp(-((wavelengths - 900) / 20) ** 2))
    laser = 0.05 + np.exp(-((wavelengths - 735) / 6) ** 2)
    references = [{"id": object_id, "wavelengths_nm": wavelengths.tolist(), "intensity": values.tolist()}
                  for object_id, values in (("broadband", broadband), ("laser", laser))]
    t = (np.arange(height, dtype=float) - row_min) / (row_max - row_min)
    native_wavelengths = 400 + 600 * (t + a * t * (1 - t) + b * t * (1 - t) * (2 * t - 1))
    dense_t = np.linspace(0, 1, 100001)
    dense_wavelengths = 400 + 600 * (dense_t + a * dense_t * (1 - dense_t)
                                     + b * dense_t * (1 - dense_t) * (2 * dense_t - 1))
    assert np.all(np.diff(dense_wavelengths) > 0)
    dense_rows = row_min + dense_t * (row_max - row_min)
    laser_row = np.interp(735, dense_wavelengths, dense_rows)
    settings = {"mode": "4x240@9", "binning": {"horizontal": 1, "vertical": 1},
                "roi": {"offset_x": 0, "offset_y": 0, "width": width, "height": height}}
    samples = []
    rng = np.random.default_rng(457)
    for index, reference in enumerate(references):
        values = np.asarray(reference["intensity"])
        observed = np.interp(native_wavelengths, wavelengths, values, left=values[0], right=values[-1])
        observed = 17 + 90 * observed + rng.normal(0, 0.025, size=height)
        start, end = (45, 202) if index == 0 else (int(laser_row) - 5, int(laser_row) + 7)
        samples.append({"object_id": reference["id"], "measurement_id": f"measurement_{index}",
                        "frame_width": width, "frame_height": height, "settings": settings,
                        "region": {"x_start": 0, "x_end": width, "y_start": start, "y_end": end},
                        "intensity": observed.tolist(), "saturated_fraction": 0})
    return samples, references, dense_wavelengths, dense_rows


@pytest.fixture(scope="module", params=[("increasing", False), ("decreasing", False),
                                       ("increasing", True), ("decreasing", True)])
def solved_scene(request):
    direction, nonlinear = request.param
    samples, references, truth_wavelengths, truth_rows = _scene(direction, nonlinear)
    before = copy.deepcopy(samples)
    result = solve_calibration(samples, references, 450, 930, 25, direction,
                               model="auto", use_derivative=True)
    assert samples == before
    expected_rows = np.interp(result["wavelengths_nm"], truth_wavelengths, truth_rows)
    np.testing.assert_allclose(result["spectral_sampling_rows"], expected_rows, atol=1.0)
    assert result["direction"] == direction
    assert np.all(np.diff(result["wavelengths_nm"]) > 0)
    delta = np.diff(result["spectral_sampling_rows"])
    assert np.all(delta > 0) if direction == "increasing" else np.all(delta < 0)
    if nonlinear:
        assert result["model"] == "nonlinear"
        assert result["method"] == "monotonic_polynomial_normalized"
        assert np.ptp(delta) > 0.1
    else:
        assert result["model"] == "linear"
        assert result["method"] == "affine_normalized"
        assert np.ptp(delta) < 1e-8
    assert np.any(np.abs(np.asarray(result["spectral_sampling_rows"]) % 1) > 0.1)
    result["provenance"] = {"measurements": before, "reference_objects": copy.deepcopy(references)}
    return result


def _assert_profile_recording(tmp_path, source_result, dtype):
    result = copy.deepcopy(source_result)
    root = tmp_path / "calibration"
    profile = save_profile(root, "nonlinear integration", result)
    profile_dir = root / profile["name"]
    persisted = json.loads((profile_dir / "profile.json").read_text(encoding="utf-8"))
    assert persisted["result"]["mapping"] == result["mapping"]
    assert persisted["result"]["method"] == result["method"]
    assert persisted["result"].get("model") == result.get("model")
    saved_device = json.loads((profile_dir / "build_params.json").read_text())["hyper_device_params"]
    assert saved_device["spectral_sampling_rows"] == result["spectral_sampling_rows"]
    assert saved_device["wavelengths"] == result["wavelengths_nm"]

    scale, spatial_scale, frame_offset = (1, 1, 5) if dtype == np.uint8 else (220, 7, 300)
    y = np.arange(240, dtype=np.uint32)[:, None]
    x = np.arange(4, dtype=np.uint32)[None, :]
    frames = [(y * scale + x * spatial_scale + index * frame_offset).astype(dtype) for index in range(2)]
    source = tmp_path / "recording.raw"
    writer = RawStreamWriter(source, 4, 240, np.dtype(dtype).itemsize * 8, 9, 15000)
    for index, frame in enumerate(frames):
        writer.write_frame_raw(frame, 4, 240, frame.strides[0], frame_number=100 + index,
                               timestamp_ns=1_000_000_000 + index * 111_111_111)
    capture, metadata_path = finalize_scan_capture_output(
        writer.close(), avi_path=source,
        settings=ScanCaptureSettings(15000, pixel_format=f"mono{np.dtype(dtype).itemsize * 8}", recording_format="raw"),
        active_mode=CaptureMode(4, 240, 9), calibration_dir=profile_dir,
        applied_roi=SensorRoi(0, 0, 4, 240),
    )
    assert capture.source_data_type == "raw"
    recorded = json.loads(metadata_path.read_text())
    assert recorded["hyper_device_params"]["spectral_sampling_rows"] == result["spectral_sampling_rows"]
    assert recorded["hyper_device_params"]["wavelengths"] == result["wavelengths_nm"]
    assert recorded["capture_settings"]["bits_per_pixel"] == np.dtype(dtype).itemsize * 8
    adapter = HSIBuilderAdapter(calibration_dir=root)
    output = adapter.build(BuildParams(source_path=str(source), calibration_profile="recorded"), tmp_path / "recorded_cube")
    cube = load_cube(output.hsi_path)
    rows = np.asarray(result["spectral_sampling_rows"])
    # Independent one-dimensional interpolation includes detector quantization
    # and fractional band positions; it does not call the builder's sampler.
    expected = np.stack([np.column_stack([
        np.rint(np.interp(rows, np.arange(240), frame[:, column])).astype(dtype)
        for column in range(4)
    ]).T for frame in frames])
    np.testing.assert_array_equal(cube.data, expected)
    assert cube.data.dtype == np.dtype(dtype)
    assert cube.data.shape == (2, 4, 25)
    assert cube.wavelengths == result["wavelengths_nm"]
    saved_output = adapter.build(BuildParams(source_path=str(source), calibration_profile=profile["name"]), tmp_path / "saved_cube")
    np.testing.assert_array_equal(load_cube(saved_output.hsi_path).data, expected)
    if result.get("model") == "nonlinear":
        uniform = np.linspace(rows[0], rows[-1], len(rows))
        uniform_pixels = np.rint(np.interp(uniform, np.arange(240), frames[0][:, 0])).astype(dtype)
        assert not np.array_equal(cube.data[0, 0], uniform_pixels)


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16])
def test_solved_map_survives_profile_recording_raw_and_recorded_cube(tmp_path, solved_scene, dtype):
    _assert_profile_recording(tmp_path, solved_scene, dtype)


def test_legacy_affine_profile_without_new_model_fields_remains_buildable(tmp_path):
    samples, references, _, _ = _scene("decreasing", False)
    result = solve_calibration(samples, references, 450, 930, 25, "decreasing", model="linear", use_derivative=False)
    result.pop("model", None)
    result["mapping"] = {name: result["mapping"][name] for name in (
        "row_at_reference_min", "row_at_reference_max", "reference_min_nm", "reference_max_nm")}
    assert result["method"] == "affine_normalized"
    _assert_profile_recording(tmp_path, result, np.uint16)
