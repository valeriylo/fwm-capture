from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from services.acquisition.auto_setup import plan_auto_parameters, spectral_metering_window
from services.hsi.service import _apply_band_order, _relabel_bands
from shared.schemas.acquisition import AutoSetupRequest, LightMeasurement, SamplingMode
from shared.schemas.hsi import Binning, Roi
from shared.schemas.recording import RecordingConfig
from tis_camera.build_metadata import resolve_hsi_build_metadata
from tis_camera.light_probe import LightAccumulator
from tis_camera.roi import SensorRoi
from tis_camera.spectral_calibration import (
    CaptureGeometry,
    SpectralCalibration,
    _baseline,
    _column_baseline,
    calibrate_from_laser,
    fit_dispersion,
    frames_from_arrays,
)

# Values measured on the DMM 37UX252-ML rig with a 532 nm laser.
RIG = SpectralCalibration(
    zero_order_row=1206.8,
    side=-1,
    coefficients=(2.3904, 7.23e-6),
)


def test_model_round_trip_and_range():
    for wavelength in (400.0, 532.0, 700.0, 1000.0):
        assert RIG.wavelength_at(RIG.sensor_row_for(wavelength)) == pytest.approx(wavelength, abs=1e-6)
    first, last = RIG.sensor_rows_for_range()
    assert first == pytest.approx(789.0, abs=1.0)
    assert last == pytest.approx(1039.6, abs=1.0)
    # -1 order: longer wavelengths sit further up the sensor.
    assert RIG.sensor_row_for(1000) < RIG.sensor_row_for(400)


def test_recommended_roi_covers_range_on_binning_grid():
    for binning in (1, 2):
        roi = RIG.recommended_capture_roi(binning_vertical=binning)
        first, last = RIG.sensor_rows_for_range()
        assert roi.offset_y <= first and roi.offset_y + roi.height >= last + 1
        assert roi.offset_y % 4 == 0 and roi.height % (2 * binning) == 0
        assert roi.width == 2048


def test_band_layout_binned_roi_is_flipped_and_complete():
    roi = RIG.recommended_capture_roi(binning_vertical=2)
    geometry = CaptureGeometry(offset_y=roi.offset_y, binning_vertical=2, height=roi.height // 2)
    layout = RIG.band_layout(geometry)
    assert layout is not None
    assert layout.flip is True and layout.complete is True
    assert layout.wavelengths_nm[0] > layout.wavelengths_nm[-1]
    assert 120 <= layout.bands <= 128
    assert layout.coverage_nm[0] == pytest.approx(400, abs=5) and layout.coverage_nm[1] == pytest.approx(1000, abs=5)


def test_band_layout_old_default_roi_misses_spectrum():
    # The previous default ROI (y=1054, h=240) sat on the zero order: < 400 nm only.
    assert RIG.band_layout(CaptureGeometry(offset_y=1054, binning_vertical=2, height=120)) is None
    partial = RIG.band_layout(CaptureGeometry(offset_y=900, binning_vertical=1, height=240))
    assert partial is not None and not partial.complete
    assert partial.coverage_nm[0] == pytest.approx(400, abs=3)
    assert partial.coverage_nm[1] < 800


def test_fit_dispersion_linear_and_quadratic():
    (k,) = fit_dispersion(1000.0, -1, [(800.0, 500.0)])
    assert k == pytest.approx(2.5)
    c1, c2 = fit_dispersion(1206.8, -1, [(RIG.sensor_row_for(532), 532.0), (RIG.sensor_row_for(1064), 1064.0)])
    assert c1 == pytest.approx(RIG.coefficients[0], rel=1e-6)
    assert c2 == pytest.approx(RIG.coefficients[1], rel=1e-4)


@pytest.mark.parametrize("dtype", [np.uint16, np.float32, np.float64])
@pytest.mark.parametrize("window", [2, 20, 41])
def test_laser_baseline_matches_nearest_median(dtype, window):
    ndimage = pytest.importorskip("scipy.ndimage")
    # Non-contiguous columns, a profile shorter than the window and, for
    # float64 with 41 rows, a frame large enough to cross a block boundary.
    image = np.random.default_rng(4).integers(0, 4096, size=(128, 850)).astype(dtype)[:, ::2]
    profile = image[:7, 0]
    size = max(5, window | 1)
    for actual, expected in (
        (_baseline(profile, window), ndimage.median_filter(profile, size=size, mode="nearest")),
        (_column_baseline(image, window), ndimage.median_filter(image, size=(size, 1), mode="nearest")),
    ):
        assert actual.dtype == expected.dtype
        np.testing.assert_array_equal(actual, expected)


def _synthetic_frames(*, moving: bool, frames: int = 30, seed: int = 1):
    """Lamp-lit spectrograph frames with a 532 nm laser on columns 60-75."""

    rng = np.random.default_rng(seed)
    offset, height, width = 700, 836, 128
    rows = offset + np.arange(height)[:, None].astype(float)
    black = 240.0
    z = RIG.zero_order_row

    def gaussian(center, sigma, amplitude):
        return amplitude * np.exp(-0.5 * ((rows - center) / sigma) ** 2)

    lamp = (
        gaussian(z, 2.0, 1500.0)
        + gaussian(RIG.sensor_row_for(700), 60.0, 300.0)
        + gaussian(z + (z - RIG.sensor_row_for(700)), 60.0, 250.0)
    ) * np.ones((1, width))
    laser = (
        gaussian(z, 3.0, 900.0)
        + gaussian(RIG.sensor_row_for(532), 3.0, 1200.0)
        + gaussian(RIG.sensor_row_for(1064), 3.0, 250.0)
        + gaussian(z + (z - RIG.sensor_row_for(532)), 3.0, 1000.0)
    )
    columns = np.zeros((1, width))
    columns[0, 60:76] = 1.0
    output = []
    for index in range(frames):
        lit = (not moving) or (12 <= index < 18)
        frame = black + lamp * (0.8 + 0.4 * rng.random()) + (laser * columns if lit else 0.0)
        frame = frame + rng.normal(0, 3.0, frame.shape)
        output.append(np.clip(frame, 0, 4095).astype(np.float32))
    return output, CaptureGeometry(offset_y=offset, binning_vertical=1, height=height)


@pytest.mark.parametrize("moving", [False, True])
def test_calibrate_from_laser_recovers_rig(moving, monkeypatch):
    # The packaged desktop runtime deliberately excludes SciPy.
    monkeypatch.setitem(sys.modules, "scipy.ndimage", None)
    frames, geometry = _synthetic_frames(moving=moving)
    fit = calibrate_from_laser(frames_from_arrays(frames), geometry, laser_nm=532.0)
    calibration = fit.calibration
    assert calibration.side == -1
    assert calibration.method == "laser_2nd_order"
    assert calibration.zero_order_row == pytest.approx(RIG.zero_order_row, abs=0.3)
    for wavelength in (400.0, 532.0, 806.0, 1000.0):
        row = RIG.sensor_row_for(wavelength)
        assert calibration.wavelength_at(row) == pytest.approx(wavelength, abs=1.5)
    assert fit.symmetry_error_rows is not None and abs(fit.symmetry_error_rows) < 1.0
    if moving:
        assert 0 < fit.laser_frames < len(frames)
    labels = [line.label for line in calibration.lines]
    assert any("2-й порядок" in label for label in labels)


def test_calibration_persists(tmp_path: Path):
    path = RIG.save(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["derived"]["recommended_capture_roi"]["width"] == 2048
    loaded = SpectralCalibration.from_dict(data)
    assert loaded.wavelength_at(984.4) == pytest.approx(RIG.wavelength_at(984.4))


def test_build_metadata_uses_spectral_calibration(tmp_path: Path):
    RIG.save(tmp_path)
    roi = RIG.recommended_capture_roi()
    geometry = CaptureGeometry(offset_y=roi.offset_y, binning_vertical=1, height=roi.height)
    meta = resolve_hsi_build_metadata(tmp_path, frame_orientation="h", capture_geometry=geometry, frame_width=2048)
    assert meta.flip_wavelengths is True
    assert meta.roi is not None
    assert len(meta.wavelengths_nm) == meta.roi.height
    assert meta.wavelengths_nm[0] == pytest.approx(1000, abs=3)
    assert meta.wavelengths_nm[-1] == pytest.approx(400, abs=3)
    payload = meta.to_build_params_dict()
    assert payload["spectral_geometry"]["band_rows"] == [meta.roi.offset_y, meta.roi.bottom_right_y]
    # Without a geometry the static profile files still apply.
    legacy = resolve_hsi_build_metadata(tmp_path, frame_orientation="h")
    assert legacy.spectral_geometry is None


def test_build_relabels_overridden_rows_and_flips_bands():
    geometry = CaptureGeometry(offset_y=780, binning_vertical=1, height=272)
    hd = SimpleNamespace(
        roi=SimpleNamespace(top_left=(0, 100), bottom_right=(2048, 110)),
        wavelengths=[0.0] * 10,
        flip_wavelengths=False,
    )
    params = SimpleNamespace(hyper_device_params=hd)
    spectral = {
        "calibration": {"zero_order_row": RIG.zero_order_row, "side": -1, "coefficients": list(RIG.coefficients)},
        "capture": geometry.to_dict(),
    }
    _relabel_bands(params, spectral)
    assert hd.flip_wavelengths is True
    assert hd.wavelengths[0] == pytest.approx(RIG.wavelength_at(880), abs=0.01)
    assert hd.wavelengths[0] > hd.wavelengths[-1]

    cube = SimpleNamespace(data=np.arange(2 * 3 * 10).reshape(2, 3, 10), wavelengths=list(hd.wavelengths))
    _apply_band_order(cube, params)
    assert cube.wavelengths == sorted(cube.wavelengths)
    assert cube.data[0, 0, 0] == 9


def test_metering_window_follows_roi(tmp_path: Path):
    no_calibration = spectral_metering_window(tmp_path, None, Binning(horizontal=1, vertical=1))
    assert no_calibration.rows is None and no_calibration.warnings

    RIG.save(tmp_path)
    full = spectral_metering_window(tmp_path, None, Binning(horizontal=2, vertical=2))
    assert full.rows is not None and not full.warnings
    start, end = full.rows
    # Binned full frame: the -1 order sits around rows 394..520.
    assert 390 <= start <= 400 and 515 <= end <= 525

    old_default = spectral_metering_window(tmp_path, Roi(x=0, y=1054, width=2048, height=240), Binning(horizontal=2, vertical=2))
    assert old_default.warnings


def test_light_accumulator_meters_only_selected_rows():
    frame = np.full((40, 16), 300 << 4, dtype=np.uint16)
    frame[0:5] = 4000 << 4  # zero-order-like bright rows outside the window
    frame[20:30] = 1500 << 4
    accumulator = LightAccumulator("h", (10, 35))
    accumulator.add(frame)
    assert accumulator.histogram[4000] == 0
    assert accumulator.histogram[1500] == 160
    assert accumulator.shape == (25, 16)


def test_plan_defaults_to_lossless_mono16():
    request = AutoSetupRequest(
        camera_settings=RecordingConfig(exposure_us=1000, pixel_format="mono8"),
        sampling_mode=SamplingMode.LINES,
        lines=500,
    )
    light = LightMeasurement(
        pass_index=0,
        probe="static",
        exposure_us=1000,
        gain_db=0,
        requested_fps=100,
        black_level=240,
        p999=1240,
        frame_width=2048,
        verdict="ok",
    )
    plan = plan_auto_parameters(request, light, distance_units=10_000)
    assert plan.pixel_format == "mono16"
    assert plan.scan_request.camera_settings.pixel_format == "mono16"
    keep = request.model_copy(update={"pixel_format": None})
    assert plan_auto_parameters(keep, light, distance_units=10_000).pixel_format == "mono8"


def test_capture_geometry_from_applied_roi():
    geometry = CaptureGeometry.from_applied_roi(SensorRoi.from_xywh(0, 780, 1024, 136), 2)
    assert geometry.offset_y == 780 and geometry.height == 136
    assert geometry.sensor_row(0) == pytest.approx(780.5)
    assert geometry.frame_row(geometry.sensor_row(17)) == pytest.approx(17)
