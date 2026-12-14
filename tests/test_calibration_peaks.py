"""Independent peak-position and hard search-bound regression cases."""
import copy
import json

import numpy as np
import pytest

from services.calibration.solver import _local_maxima, _match_peaks, solve_calibration


def scene(*, decreasing=False, skew=0.0, duplicate=False):
    wavelengths = np.linspace(400, 1000, 601)
    centers_widths = [(485, 30), (690, 50), (910, 30)]
    peaks = [np.exp(-((wavelengths - center) / width) ** 2) for center, width in centers_widths]
    reference = {"id": "target", "wavelengths_nm": wavelengths.tolist(),
                 "intensity": (.1 + sum(peaks)).tolist()}
    # Asymmetric wings with zero derivative at the same known peak centers.
    observed = .1 + sum(peak * (1 + skew * np.tanh((wavelengths - center) / width) ** 3)
                         for peak, (center, width) in zip(peaks, centers_widths))
    row0, row1 = (350.8, 150.4) if decreasing else (150.4, 350.8)
    rows = np.arange(500)
    signal = 10 + 80 * np.interp(400 + (rows - row0) / (row1 - row0) * 600, wavelengths, observed)
    if duplicate:
        signal += 160 * np.interp(400 + (rows - 10) / 110 * 600, wavelengths,
                                 np.asarray(reference["intensity"]) - .1, left=0, right=0)
    sample = {"object_id": "target", "frame_width": 100, "frame_height": 500,
              "measurement_id": "sample", "region": {"x_start": 12, "x_end": 24, "y_start": 140, "y_end": 361},
              "intensity": signal.tolist()}
    return [sample], [reference], row0, row1


def fit(samples, references, **options):
    return solve_calibration(samples, references, 400, 1000, 120, model="linear",
                             search_region={"y_start": 140, "y_end": 361}, **options)


@pytest.mark.parametrize("decreasing", [False, True])
def test_matches_all_reference_maxima_in_both_directions_with_hard_y_bounds(decreasing):
    samples, references, row0, row1 = scene(decreasing=decreasing, duplicate=True)
    before = copy.deepcopy((samples, references))
    result = fit(samples, references)
    assert (samples, references) == before
    assert result["search_region"] == {"y_start": 140, "y_end": 361}
    assert result["matched_peak_count"] == 3
    assert result["use_peaks"] and result["peak_weight"] > 1
    assert result["mapping"]["row_at_reference_min"] == pytest.approx(row0, abs=.7)
    assert result["mapping"]["row_at_reference_max"] == pytest.approx(row1, abs=.7)
    assert result["roi_y_start"] >= 140 and result["roi_y_end"] <= 361
    for peak in result["object_fits"][0]["peak_matches"]:
        known_row = row0 + (peak["wavelength_nm"] - 400) / 600 * (row1 - row0)
        assert peak["measured_row"] == pytest.approx(known_row, abs=.5)
        assert abs(peak["residual_rows"]) < .7
        assert 140 <= peak["measured_row"] < 361
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("decreasing", [False, True])
def test_peak_positions_improve_known_scale_when_spectral_wings_differ(decreasing):
    samples, references, row0, row1 = scene(decreasing=decreasing, skew=1.0)
    direction = "decreasing" if decreasing else "increasing"
    baseline = fit(samples, references, direction=direction, use_peaks=False)
    anchored = fit(samples, references, direction=direction)
    truth = row0 + (np.asarray(anchored["wavelengths_nm"]) - 400) / 600 * (row1 - row0)
    old_error = np.max(np.abs(np.asarray(baseline["spectral_sampling_rows"]) - truth))
    new_error = np.max(np.abs(np.asarray(anchored["spectral_sampling_rows"]) - truth))
    assert old_error > 1.3
    assert new_error < old_error * .7
    assert new_error < 1.0
    assert anchored["matched_peak_count"] == 3
    assert baseline["matched_peak_count"] == 0 and baseline["peak_rmse"] is None


@pytest.mark.parametrize("bounds", [
    {"y_start": -1, "y_end": 361}, {"y_start": 140, "y_end": 501},
    {"y_start": 140, "y_end": 156}, {"y_start": True, "y_end": 361},
    {"y_start": 140., "y_end": 361}, {"y_start": 361, "y_end": 140}, {}, "140:361",
])
def test_invalid_explicit_search_bounds_are_rejected(bounds):
    samples, references, *_ = scene()
    with pytest.raises(ValueError, match="по Y"):
        solve_calibration(samples, references, 400, 1000, 120, search_region=bounds)


def test_measurements_from_different_y_searches_require_remeasurement():
    samples, references, *_ = scene()
    samples[0]["region"]["y_end"] = 360
    with pytest.raises(ValueError, match="Повторите измерения"):
        fit(samples, references)


def test_one_observed_maximum_cannot_anchor_two_reference_maxima():
    indices, matched, loss = _match_peaks(np.array([[101., 102.]]), np.array([101.1]), np.array([3.]))
    assert indices.tolist() == [[0, 0]]
    assert matched.tolist() == [[True, False]]
    assert loss[0, 1] == 1


@pytest.mark.parametrize("expected", [[101., 102.], [102., 101.]])
def test_close_peaks_keep_distinct_correspondences_in_spectral_order(expected):
    indices, matched, _ = _match_peaks(np.array([expected]), np.array([101.1, 103.]), np.array([3.]))
    assert matched.tolist() == [[True, True]]
    assert indices.tolist() == ([[0, 1]] if expected[0] < expected[1] else [[1, 0]])


def test_flat_maxima_use_their_center_and_small_ripples_are_not_independent():
    x = np.arange(12, dtype=float)
    values = np.array([0, 1, 2, 5, 5, 5, 5, 4.9, 4.95, 3, 1, 0])
    peaks = _local_maxima(x, values)
    assert len(peaks) == 1 and peaks[0][0] == 4.5
    assert _local_maxima(x, np.ones(12)) == []
    assert _local_maxima(x, np.arange(12)) == []


def test_monotonic_reference_falls_back_to_spectral_shape_without_fake_peaks():
    samples, references, row0, row1 = scene()
    w = np.asarray(references[0]["wavelengths_nm"])
    references[0]["intensity"] = ((w - 400) / 600).tolist()
    samples[0]["intensity"] = (10 + 80 * np.interp(
        400 + (np.arange(500) - row0) / (row1 - row0) * 600, w, references[0]["intensity"])).tolist()
    result = fit(samples, references, direction="increasing")
    assert result["peak_rmse"] is None and result["matched_peak_count"] == 0
    assert result["object_fits"][0]["peak_matches"] == []
    assert any("нет выраженных локальных максимумов" in warning for warning in result["warnings"])
