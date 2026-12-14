"""Independent known-map checks; no camera, solver helpers, or new packages."""
from __future__ import annotations

import copy
from pathlib import Path

import numpy as np
import pytest

from services.calibration.solver import solve_calibration
from services.calibration.catalog import load_catalog


def _reference_objects():
    wavelengths = np.linspace(400, 1000, 204)

    def peak(center, width):
        return np.exp(-((wavelengths - center) / width) ** 2)

    signals = (
        .12 + 1.2 * peak(490, 38) + .85 * peak(690, 55) + .65 * peak(925, 35),
        .08 + .8 * peak(535, 35) + 1.25 * peak(795, 42) + .7 * peak(965, 24),
        .06 + 1.05 * peak(445, 22) + .9 * peak(625, 26) + 1.1 * peak(868, 28),
    )
    return [{"id": f"object_{index}", "wavelengths_nm": wavelengths.tolist(),
             "intensity": signal.tolist()}
            for index, signal in enumerate(signals)]


def _known_coefficients(a, b):
    # Expanded polynomial rather than the implementation's factored warp.
    return np.asarray([0., 1 + a - b, -a + 3 * b, -2 * b])


def _known_rows(wavelengths, row0, row1, coefficients):
    rows = []
    for wavelength in wavelengths:
        polynomial = coefficients[::-1].copy()
        polynomial[-1] -= (wavelength - 400) / 600
        roots = np.roots(np.trim_zeros(polynomial, "f"))
        candidates = [root.real for root in roots
                      if abs(root.imag) < 1e-8 and -1e-8 <= root.real <= 1 + 1e-8]
        assert len(candidates) == 1, "synthetic ground-truth map must be invertible"
        rows.append(row0 + (row1 - row0) * np.clip(candidates[0], 0, 1))
    return np.asarray(rows)


def _case(*, decreasing=False, a=.36, b=-.16, noise=0.,
          gains=(80., 8000., .6), offsets=(31., 15000., 3.), references=None):
    refs = _reference_objects() if references is None else references
    row0, row1 = (320.8, 180.4) if decreasing else (180.4, 320.8)
    coefficients = _known_coefficients(a, b)
    native_rows = np.arange(540, dtype=np.float64)
    t = (native_rows - row0) / (row1 - row0)
    relative = np.polynomial.polynomial.polyval(t, coefficients)
    # Extend linearly outside the reference interval to avoid introducing
    # synthetic duplicate orders through cubic extrapolation.
    derivative = np.polynomial.polynomial.polyder(coefficients)
    relative = np.where(t < 0, t * np.polynomial.polynomial.polyval(0, derivative), relative)
    relative = np.where(t > 1, 1 + (t - 1) * np.polynomial.polynomial.polyval(1, derivative), relative)
    native_wavelengths = 400 + 600 * relative
    rng = np.random.default_rng(20261009)
    samples = []
    for index, reference in enumerate(refs):
        signal = np.interp(native_wavelengths, reference["wavelengths_nm"], reference["intensity"])
        observed = offsets[index] + gains[index] * signal
        observed += rng.normal(0, noise * gains[index] * np.ptp(reference["intensity"]), len(native_rows))
        samples.append({
            "object_id": reference["id"], "measurement_id": f"measurement_{index}",
            "frame_width": 100, "frame_height": len(native_rows), "intensity": observed.tolist(),
            "settings": {"mode": "100x540", "binning": {"horizontal": 1, "vertical": 1}, "roi": None},
            "region": {"x_start": 0, "x_end": 100, "y_start": 170, "y_end": 331},
            "saturated_fraction": 0,
        })
    return samples, refs, row0, row1, coefficients


def _assert_geometry(result, row0, row1, coefficients, *, tolerance):
    wavelengths = np.asarray(result["wavelengths_nm"])
    rows = np.asarray(result["spectral_sampling_rows"])
    expected = _known_rows(wavelengths, row0, row1, coefficients)
    assert np.max(np.abs(rows - expected)) < tolerance
    assert wavelengths[0] == 400 and wavelengths[-1] == 1000
    assert np.all(np.diff(wavelengths) > 0)
    assert np.all(np.diff(rows) * (row1 - row0) > 0)
    assert rows.min() >= result["roi_y_start"]
    assert rows.max() <= result["roi_y_end"] - 1
    mapping = result["mapping"]
    assert mapping["row_at_reference_min"] == pytest.approx(row0, abs=tolerance)
    assert mapping["row_at_reference_max"] == pytest.approx(row1, abs=tolerance)
    a, b = mapping["curvature"]
    assert abs(a) + abs(b) <= .75 + 1e-9
    returned = np.asarray(mapping["polynomial_coefficients"])
    assert np.polynomial.polynomial.polyval(0, returned) == pytest.approx(0, abs=1e-12)
    assert np.polynomial.polynomial.polyval(1, returned) == pytest.approx(1, abs=1e-12)
    slope = np.polynomial.polynomial.polyval(np.linspace(0, 1, 10001),
                                           np.polynomial.polynomial.polyder(returned))
    assert slope.min() >= .2 - 1e-9
    assert mapping["minimum_normalized_slope"] == pytest.approx(float(slope.min()), abs=2e-7)


@pytest.mark.parametrize("decreasing", [False, True])
@pytest.mark.parametrize("a,b,degree", [(.32, 0., 2), (.36, -.16, 3)])
@pytest.mark.parametrize("noise", [0., .003])
def test_recovers_known_monotonic_curves_with_independent_amplitudes_and_noise(decreasing, a, b, degree, noise):
    samples, refs, row0, row1, coefficients = _case(decreasing=decreasing, a=a, b=b, noise=noise)
    before = copy.deepcopy((samples, refs))
    direction = "decreasing" if decreasing else "increasing"
    result = solve_calibration(samples, refs, 400, 1000, 120, direction, model="auto", use_derivative=True)
    assert (samples, refs) == before
    assert result["model"] == "nonlinear" and result["requested_model"] == "auto"
    assert result["method"] == "monotonic_polynomial_normalized"
    assert result["mapping"]["degree"] == degree
    _assert_geometry(result, row0, row1, coefficients, tolerance=1.4 if noise else .7)
    assert result["normalized_rmse"] < .02
    assert np.isfinite(result["derivative_rmse"]) and result["derivative_rmse"] >= 0
    assert result["normalized_rmse"] == pytest.approx(
        np.sqrt(np.mean([fit["rmse"] ** 2 for fit in result["object_fits"]])), abs=1e-12)
    for fit in result["object_fits"]:
        wavelengths = np.asarray(fit["wavelengths_nm"])
        assert np.all(np.diff(wavelengths) > 0)
        assert fit["gain"] > 0 and fit["correlation"] > .99
        for key in ("reference_derivative", "measured_derivative"):
            derivative = np.asarray(fit[key])
            assert derivative.shape == wavelengths.shape
            assert np.isfinite(derivative).all()


@pytest.mark.parametrize("decreasing", [False, True])
def test_nonlinear_fit_materially_improves_intensity_match_over_forced_linear(decreasing):
    samples, refs, row0, row1, coefficients = _case(decreasing=decreasing)
    direction = "decreasing" if decreasing else "increasing"
    nonlinear = solve_calibration(samples, refs, 400, 1000, 120, direction, model="auto", use_derivative=True)
    linear = solve_calibration(samples, refs, 400, 1000, 120, direction, model="linear", use_derivative=True)
    assert linear["model"] == "linear" and linear["requested_model"] == "linear"
    assert linear["method"] == "affine_normalized" and linear["mapping"]["degree"] == 1
    assert nonlinear["normalized_rmse"] < linear["normalized_rmse"] * .35
    expected = _known_rows(nonlinear["wavelengths_nm"], row0, row1, coefficients)
    nonlinear_error = np.max(np.abs(np.asarray(nonlinear["spectral_sampling_rows"]) - expected))
    linear_error = np.max(np.abs(np.asarray(linear["spectral_sampling_rows"]) - expected))
    assert nonlinear_error < linear_error * .35


@pytest.mark.parametrize("decreasing", [False, True])
def test_automatic_direction_recovers_unique_curved_order(decreasing):
    samples, refs, row0, row1, coefficients = _case(decreasing=decreasing)
    result = solve_calibration(samples, refs, 400, 1000, 120,
                               model="auto", use_derivative=True)
    assert result["direction"] == ("decreasing" if decreasing else "increasing")
    assert result["model"] == "nonlinear"
    _assert_geometry(result, row0, row1, coefficients, tolerance=.7)


@pytest.mark.parametrize("decreasing", [False, True])
@pytest.mark.parametrize("noise", [0., .003])
def test_true_linear_data_does_not_acquire_spurious_curvature(decreasing, noise):
    samples, refs, row0, row1, coefficients = _case(decreasing=decreasing, a=0, b=0, noise=noise)
    result = solve_calibration(samples, refs, 400, 1000, 120,
                               "decreasing" if decreasing else "increasing",
                               model="auto", use_derivative=True)
    assert result["model"] == "linear"
    assert result["method"] == "affine_normalized"
    assert result["mapping"]["degree"] == 1
    assert result["mapping"]["curvature"] == pytest.approx([0, 0], abs=1e-12)
    _assert_geometry(result, row0, row1, coefficients, tolerance=.7)


def test_derivative_charts_have_inverse_wavelength_units_and_scale_invariant_objective():
    samples, refs, *_ = _case()
    baseline = solve_calibration(samples, refs, 400, 1000, 120, "increasing",
                                 model="auto", use_derivative=True)
    scaled_refs = copy.deepcopy(refs)
    for reference in scaled_refs:
        reference["wavelengths_nm"] = (np.asarray(reference["wavelengths_nm"]) * 10).tolist()
    scaled = solve_calibration(samples, scaled_refs, 4000, 10000, 120, "increasing",
                               model="auto", use_derivative=True)
    assert np.allclose(scaled["spectral_sampling_rows"], baseline["spectral_sampling_rows"], atol=.2)
    assert scaled["derivative_rmse"] == pytest.approx(baseline["derivative_rmse"], abs=.002)
    for normal, enlarged in zip(baseline["object_fits"], scaled["object_fits"]):
        assert np.allclose(np.asarray(enlarged["wavelengths_nm"]) / 10, normal["wavelengths_nm"], atol=.1)
        for key in ("reference_derivative", "measured_derivative"):
            assert np.allclose(np.asarray(enlarged[key]) * 10, normal[key], rtol=.02, atol=1e-5)


def test_derivative_is_optional_without_losing_known_curve_intensity_fit():
    samples, refs, row0, row1, coefficients = _case()
    result = solve_calibration(samples, refs, 400, 1000, 120, "increasing",
                               model="auto", use_derivative=False)
    assert result["model"] == "nonlinear"
    _assert_geometry(result, row0, row1, coefficients, tolerance=.8)
    assert result["normalized_rmse"] < .01
    assert result["derivative_rmse"] is None
    for fit in result["object_fits"]:
        assert fit["derivative_rmse"] is None
        assert fit["reference_derivative"] == []
        assert fit["measured_derivative"] == []


def test_repeated_measurements_do_not_give_one_object_extra_model_weight():
    samples, refs, row0, row1, coefficients = _case(noise=.003)
    baseline = solve_calibration(samples, refs, 400, 1000, 120, "increasing",
                                 model="auto", use_derivative=True)
    result = solve_calibration([samples[0]] * 5 + samples[1:], refs, 400, 1000, 120,
                               "increasing", model="auto", use_derivative=True)
    _assert_geometry(result, row0, row1, coefficients, tolerance=1.4)
    assert result["model"] == "nonlinear"
    assert np.allclose(result["spectral_sampling_rows"], baseline["spectral_sampling_rows"], atol=.05)
    assert result["normalized_rmse"] == pytest.approx(baseline["normalized_rmse"], abs=1e-6)


@pytest.mark.parametrize("bad", ["flat", "noise"])
def test_derivative_objective_does_not_make_featureless_measurements_identifiable(bad):
    samples, refs, *_ = _case()
    rng = np.random.default_rng(5)
    for sample in samples:
        sample["intensity"] = ([100.] * 540 if bad == "flat" else rng.normal(100, 1, 540).tolist())
    with pytest.raises(ValueError):
        solve_calibration(samples, refs, 400, 1000, 120, model="auto", use_derivative=True)


def test_single_unresolved_line_cannot_identify_curvature():
    wavelengths = np.linspace(400, 1000, 204)
    reference = {"id": "line", "wavelengths_nm": wavelengths.tolist(),
                 "intensity": (.03 + np.exp(-((wavelengths - 735) / 8) ** 2)).tolist()}
    rows = np.arange(540)
    signal = 20 + 120 * np.interp(400 + (rows - 180.4) / 140.4 * 600,
                                 reference["wavelengths_nm"], reference["intensity"])
    sample = {"object_id": "line", "measurement_id": "only_line", "frame_width": 100,
              "frame_height": 540, "intensity": signal.tolist(),
              "settings": {"binning": {"horizontal": 1, "vertical": 1}, "roi": None},
              "region": {"y_start": 250, "y_end": 270}}
    result = solve_calibration([sample], [reference], 400, 1000, 120, "increasing",
                               model="auto", use_derivative=True)
    assert result["estimated"]
    assert result["model"] == "linear" and result["mapping"]["degree"] == 1
    assert result["warnings"]


def test_two_feature_builtin_nonlinear_solution_remains_estimated():
    refs = load_catalog(Path(__file__).resolve().parents[1] / "calib.json")["objects"]
    samples, refs, *_ = _case(a=.25, b=0, references=refs,
                              gains=(3.4, 1.8), offsets=(2500., 1900.))
    result = solve_calibration(samples, refs, 400, 1000, 120, "increasing",
                               model="auto", use_derivative=True)
    assert result["spectral_features"] == 2
    assert result["model"] == "nonlinear" and result["mapping"]["degree"] == 2
    assert result["estimated"]
    assert any("Более сложная форма шкалы не проверена" in warning for warning in result["warnings"])
