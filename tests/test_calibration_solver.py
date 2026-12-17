import copy
import json
from pathlib import Path

import numpy as np
import pytest

from services.calibration.solver import solve_calibration


def references():
    wavelengths = np.linspace(400, 1000, 204)
    continuum = (0.25 + 1.3 * np.exp(-((wavelengths - 510) / 56) ** 2)
                 + 0.8 * np.exp(-((wavelengths - 710) / 85) ** 2)
                 + 0.45 * np.exp(-((wavelengths - 915) / 32) ** 2))
    laser = 0.05 + 2 * np.exp(-((wavelengths - 735) / 14) ** 2)
    return [{"id": name, "wavelengths_nm": wavelengths.tolist(), "intensity": intensity.tolist()}
            for name, intensity in (("white", continuum), ("laser", laser))]


def measurements(row0=180.4, row1=300.8, gains=(75, 190), offsets=(17, 30)):
    refs = references()
    height = 500
    wavelengths = 400 + (np.arange(height) - row0) / (row1 - row0) * 600
    broad_start = max(0, int(min(row0, row1)) - 8)
    broad_end = min(height, int(max(row0, row1)) + 10)
    samples = []
    for index, reference in enumerate(refs):
        intensity = offsets[index] + gains[index] * np.interp(
            wavelengths, reference["wavelengths_nm"], reference["intensity"], left=0, right=0)
        peak_row = row0 + (735 - 400) / 600 * (row1 - row0)
        start, end = ((broad_start, broad_end) if index == 0
                      else (int(peak_row) - 6, int(peak_row) + 7))
        samples.append({"object_id": reference["id"], "measurement_id": f"sample_{index}",
                        "frame_width": 100, "frame_height": height,
                        "settings": {"mode": "100x500", "binning": {"horizontal": 1, "vertical": 1}, "roi": None},
                        "region": {"x_start": 0, "x_end": 100, "y_start": start, "y_end": end},
                        "intensity": intensity.tolist(), "saturated_fraction": 0})
    return samples


@pytest.mark.parametrize("row0,row1", [(180.4, 300.8), (300.8, 180.4)])
def test_recovers_known_affine_map_both_directions_and_gain_offset(row0, row1):
    samples = measurements(row0, row1)
    before = copy.deepcopy(samples)
    result = solve_calibration(samples, references(), 400, 1000, 101)
    assert samples == before
    assert result["mapping"]["row_at_reference_min"] == pytest.approx(row0, abs=0.7)
    assert result["mapping"]["row_at_reference_max"] == pytest.approx(row1, abs=0.7)
    assert result["normalized_rmse"] < 0.025
    assert result["method"] == "affine_normalized" and not result["estimated"]
    assert np.all(np.diff(result["wavelengths_nm"]) > 0)
    assert np.all(np.diff(result["spectral_sampling_rows"]) * (row1 - row0) > 0)
    assert min(result["spectral_sampling_rows"]) >= result["roi_y_start"]
    assert max(result["spectral_sampling_rows"]) <= result["roi_y_end"] - 1
    for fit in result["object_fits"]:
        assert fit["correlation"] > 0.99 and fit["gain"] > 0
        assert len(fit["wavelengths_nm"]) == len(fit["reference_normalized"]) == len(fit["measured_normalized"])


def test_scale_offset_and_repeated_measurements_do_not_change_object_weights():
    samples = measurements(gains=(0.4, 18000), offsets=(-100, 5000))
    repeated = [samples[0]] * 3 + [samples[1]]
    result = solve_calibration(repeated, references(), 410, 980, 204)
    assert result["mapping"]["row_at_reference_min"] == pytest.approx(180.4, abs=0.7)
    assert result["mapping"]["row_at_reference_max"] == pytest.approx(300.8, abs=0.7)
    assert result["normalized_rmse"] < 0.025
    assert any("интерполирована" in warning for warning in result["warnings"])


def test_laser_outside_requested_range_still_anchors_fit():
    result = solve_calibration(measurements(), references(), 400, 600, 41)
    assert result["mapping"]["row_at_reference_max"] == pytest.approx(300.8, abs=0.7)
    assert result["wavelengths_nm"][-1] == 600
    laser = next(fit for fit in result["object_fits"] if fit["object_id"] == "laser")
    assert laser["wavelengths_nm"][-1] > 950
    assert laser["correlation"] > 0.99


def test_selected_lower_order_cannot_jump_to_identical_upper_order():
    lower = measurements(350.4, 470.8)[0]
    upper = measurements(110.4, 230.8)[0]
    lower["intensity"] = (np.maximum(lower["intensity"], upper["intensity"])).tolist()
    result = solve_calibration([lower], references(), 400, 1000, 101)
    assert result["mapping"]["row_at_reference_min"] == pytest.approx(350.4, abs=1)
    assert result["mapping"]["row_at_reference_max"] == pytest.approx(470.8, abs=1)


def test_single_narrow_laser_is_explicitly_estimated():
    result = solve_calibration(measurements()[1:], references(), 400, 1000, 101)
    assert result["estimated"]
    assert any("наклон" in warning for warning in result["warnings"])


def test_single_broadband_reference_is_explicitly_estimated():
    result = solve_calibration(measurements()[:1], references(), 400, 1000, 101)
    assert result["estimated"]
    assert any("эталон" in warning.lower() for warning in result["warnings"])


@pytest.mark.parametrize("direction,row0,row1", [
    ("increasing", 180.4, 300.8), ("decreasing", 300.8, 180.4),
])
def test_explicit_direction_constrains_native_row_mapping(direction, row0, row1):
    result = solve_calibration(measurements(row0, row1), references(), 400, 1000, 101, direction)
    assert result["direction"] == direction
    assert result["direction_source"] == "manual"
    assert result["mapping"]["row_at_reference_min"] == pytest.approx(row0, abs=0.7)
    assert result["mapping"]["row_at_reference_max"] == pytest.approx(row1, abs=0.7)


def test_automatic_direction_uses_independent_order_geometry(monkeypatch):
    from services.calibration import direction

    check = {"direction": "increasing", "zero_order_row": 100.0,
             "selected_line_row": 247.6, "mirror_line_row":  -47.6}
    monkeypatch.setattr(direction, "infer_order_direction", lambda prepared: check)
    result = solve_calibration(measurements(), references(), 400, 1000, 101)
    assert result["direction"] == "increasing"
    assert result["direction_source"] == "diffraction_orders"
    assert result["direction_check"] == check
    assert result["estimated"]
    assert any("дифракционным" in warning for warning in result["warnings"])


def test_manual_direction_keeps_user_choice_and_reports_geometry_conflict(monkeypatch):
    from services.calibration import direction

    monkeypatch.setattr(direction, "infer_order_direction", lambda prepared: {
        "direction": "decreasing", "zero_order_row": 350.0,
        "selected_line_row": 247.6, "mirror_line_row": 452.4,
    })
    result = solve_calibration(measurements(), references(), 400, 1000, 101, "increasing")
    assert result["direction"] == "increasing" and result["direction_source"] == "manual"
    assert result["estimated"]
    assert any("расходится" in warning for warning in result["warnings"])


def test_saturated_laser_keeps_fit_explicitly_estimated():
    samples = measurements()
    samples[1]["saturated_fraction"] = 0.08
    result = solve_calibration(samples, references(), 400, 1000, 101)
    assert result["estimated"]
    assert any("насыщена" in warning for warning in result["warnings"])


@pytest.mark.parametrize("direction", ["up", True, None, []])
def test_invalid_direction_is_rejected(direction):
    with pytest.raises(ValueError, match="Направление"):
        solve_calibration(measurements(), references(), 400, 1000, 101, direction)


def test_packaged_calibration_pipeline_builds_named_profile_mono16_cube(tmp_path):
    from desktop.self_test import check_calibration_pipeline

    report = check_calibration_pipeline(tmp_path, Path(__file__).resolve().parents[1] / "calib.json")
    assert report["shape"] == [3, 8, 120]
    assert report["dtype"] == "uint16"
    assert report["wavelengths_nm"] == [400, 1000]
    assert report["fractional_interpolation"]
    assert report["reference_objects"] == 2 and report["reference_objects_after_import"] == 3
    assert report["json_reference_import"] and report["reference_import_restart_persistence"]
    assert report["unchanged_fit_saved_after_import"] and report["bundled_references_unchanged"]
    assert report["imported_reference_profile_mono16"]
    imported = next((tmp_path / "calibration").glob("offline-imported-reference-*/profile.json"))
    provenance = json.loads(imported.read_text(encoding="utf-8"))["provenance"]
    assert {item["object_id"] for item in provenance["measurements"]} == {
        "red_laser", report["imported_reference_id"],
    }
    imported_reference = next(item for item in provenance["reference_objects"]
                              if item["id"] == report["imported_reference_id"])
    seed = json.loads((Path(__file__).resolve().parents[1] / "calib.json").read_text())["Spectralon"]
    assert imported_reference["wavelengths_nm"] == seed["wavelengths"]
    assert imported_reference["intensity"] == seed["intensity"]
    assert imported_reference["revision"] == provenance["object_reference_revisions"][report["imported_reference_id"]]


@pytest.mark.parametrize("row0,row1", [(539.4, 659.8), (659.8, 539.4)])
def test_native_row_fit_recovers_narrow_user_laser_without_double_interpolation(row0, row1):
    from services.calibration.catalog import load_catalog

    refs = load_catalog(Path(__file__).resolve().parents[1] / "calib.json")["objects"]
    samples = []
    for index, reference in enumerate(refs):
        wavelengths = np.asarray(reference["wavelengths_nm"])
        intensity = np.asarray(reference["intensity"])
        native_wavelengths = wavelengths[0] + (np.arange(768) - row0) / (row1 - row0) * (wavelengths[-1] - wavelengths[0])
        native_signal = np.rint(1200 + (8 if index == 0 else 5) * np.interp(
            native_wavelengths, wavelengths, intensity, left=intensity.min(), right=intensity.min()))
        peak_row = row0 + (wavelengths[np.argmax(intensity)] - wavelengths[0]) / (
            wavelengths[-1] - wavelengths[0]) * (row1 - row0)
        start, end = (530, 670) if reference["id"] == "Spectralon" else (int(peak_row) - 5, int(peak_row) + 7)
        samples.append({"object_id": reference["id"], "measurement_id": str(index),
                        "frame_width": 8, "frame_height": 768, "intensity": native_signal.tolist(),
                        "settings": {"binning": {"horizontal": 2, "vertical": 2}, "roi": None},
                        "region": {"y_start": start, "y_end": end}})
    result = solve_calibration(samples, refs, 400, 1000, 120)
    mapping = result["mapping"]
    assert mapping["row_at_reference_min"] == pytest.approx(row0, abs=0.5)
    assert mapping["row_at_reference_max"] == pytest.approx(row1, abs=0.5)
    assert result["normalized_rmse"] < 0.001
    assert result["normalized_rmse"] == pytest.approx(np.sqrt(np.mean([fit["rmse"] ** 2 for fit in result["object_fits"]])))
    for fit in result["object_fits"]:
        native_rows = mapping["row_at_reference_min"] + (np.asarray(fit["wavelengths_nm"]) - mapping["reference_min_nm"]) / (
            mapping["reference_max_nm"] - mapping["reference_min_nm"]) * (mapping["row_at_reference_max"] - mapping["row_at_reference_min"])
        assert np.allclose(native_rows, np.rint(native_rows), atol=1e-9)
        assert np.all(np.diff(fit["wavelengths_nm"]) > 0)


@pytest.mark.parametrize("bad", ["flat", "random", "nan"])
def test_flat_noise_and_nonfinite_measurements_are_rejected(bad):
    samples = measurements()
    if bad == "flat":
        samples[0]["intensity"] = [12] * 500
    elif bad == "random":
        samples[0]["intensity"] = np.random.default_rng(8).normal(100, 5, 500).tolist()
    else:
        samples[0]["intensity"][180] = float("nan")
    with pytest.raises(ValueError):
        solve_calibration(samples, references(), 400, 1000, 101)


def test_flat_reference_and_outside_reference_range_are_rejected():
    refs = references()
    refs[0]["intensity"] = [1] * 204
    with pytest.raises(ValueError, match="эталона"):
        solve_calibration(measurements(), refs, 400, 1000, 101)
    with pytest.raises(ValueError, match="диапазон"):
        solve_calibration(measurements(), references(), 350, 1000, 101)
