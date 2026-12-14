import json
from pathlib import Path

import numpy as np
import pytest

from services.calibration.direction import infer_order_direction


def gaussian(rows, center, sigma, amplitude):
    return amplitude * np.exp(-0.5 * ((rows - center) / sigma) ** 2)


def scene(direction="increasing", *, mirror=True, higher=True, common=True, noise=0):
    rows = np.arange(256, dtype=float)
    selected = 160 if direction == "increasing" else 40
    broad = 2 + gaussian(rows, selected, 13, 50)
    laser = np.full(256, 2.0)
    if common:
        broad += gaussian(rows, 100, 0.9, 150)
        laser += gaussian(rows, 100, 0.9, 30)
    laser += gaussian(rows, selected, 1.5, 80)
    if mirror:
        laser += gaussian(rows, 200 - selected, 1.5, 75)
    if higher:
        laser += gaussian(rows, 220, 1.2, 10)
    if noise:
        generator = np.random.default_rng(42)
        broad += generator.normal(0, noise, len(rows))
        laser += generator.normal(0, noise, len(rows))
    return [{"measured": broad, "region": (selected - 30, selected + 30), "narrow": False},
            {"measured": laser, "region": (selected - 8, selected + 8), "narrow": True}]


@pytest.mark.parametrize("direction", ["increasing", "decreasing"])
@pytest.mark.parametrize("noise", [0, 0.15])
def test_infers_both_branches_from_common_sharp_band_and_repeated_orders(direction, noise):
    result = infer_order_direction(scene(direction, noise=noise))
    assert result["direction"] == direction
    assert result["zero_order_row"] == pytest.approx(100, abs=0.3)
    assert result["selected_line_row"] == pytest.approx(160 if direction == "increasing" else 40, abs=0.3)
    assert result["mirror_line_row"] == pytest.approx(40 if direction == "increasing" else 160, abs=0.3)
    assert result["order_spacing_pixels"] == pytest.approx(60, abs=0.3)
    assert result["supporting_order_rows"] == pytest.approx([220], abs=0.3)
    # Evidence is compact and can be persisted in a profile without NumPy objects.
    json.dumps(result, allow_nan=False)


def test_clipped_common_band_center_is_not_the_first_argmax():
    rows = np.arange(256, dtype=float)
    zero, selected = 100.7, 160.7
    broad = 2 + gaussian(rows, selected, 13, 50) + gaussian(rows, zero, 1.5, 500)
    broad = np.minimum(broad, 200)
    laser = (2 + gaussian(rows, zero, 1.7, 30) + gaussian(rows, selected, 1.5, 80)
             + gaussian(rows, 40.7, 1.5, 75) + gaussian(rows, 220.7, 1.2, 10))
    result = infer_order_direction([{"measured": broad, "region": (130, 190), "narrow": False},
                                    {"measured": laser, "region": (153, 169), "narrow": True}])
    assert result is not None
    assert result["zero_order_row"] == pytest.approx(zero, abs=0.35)
    assert abs(result["zero_order_row"] - np.argmax(broad)) > 1


@pytest.mark.parametrize("missing", ["mirror", "higher", "common"])
def test_incomplete_order_evidence_is_not_used(missing):
    assert infer_order_direction(scene(**{missing: False})) is None


def test_hot_detector_row_does_not_identify_common_order():
    prepared = scene(common=False)
    prepared[0]["measured"][100] += 200
    prepared[1]["measured"][100] += 100
    assert infer_order_direction(prepared) is None


def test_single_laser_line_does_not_determine_direction():
    assert infer_order_direction(scene(mirror=False, higher=False)) is None


def test_broad_common_shape_is_not_treated_as_sharp_central_order():
    prepared = scene(common=False)
    rows = np.arange(256, dtype=float)
    prepared[0]["measured"] += gaussian(rows, 100, 12, 150)
    prepared[1]["measured"] += gaussian(rows, 100, 12, 30)
    assert infer_order_direction(prepared) is None


def test_noise_without_contrast_and_mirror_geometry_is_not_confidence():
    random = np.random.default_rng(313)
    prepared = [{"measured": random.normal(20, 1, 256), "region": (130, 190), "narrow": False},
                {"measured": random.normal(20, 1, 256), "region": (150, 170), "narrow": True}]
    assert infer_order_direction(prepared) is None


def test_mirror_must_agree_with_center_to_two_pixels():
    prepared = scene(mirror=False)
    prepared[1]["measured"] += gaussian(np.arange(256), 44, 1.5, 75)
    assert infer_order_direction(prepared) is None


def test_extra_group_must_have_correct_spacing():
    prepared = scene(higher=False)
    prepared[1]["measured"] += gaussian(np.arange(256), 224, 1.2, 10)
    assert infer_order_direction(prepared) is None


def test_two_possible_central_orders_return_ambiguity():
    prepared = scene()
    rows = np.arange(256)
    prepared[0]["measured"] += gaussian(rows, 140, 0.9, 150)
    prepared[1]["measured"] += (gaussian(rows, 140, 0.9, 30)
                               + gaussian(rows, 120, 1.5, 75) + gaussian(rows, 180, 1.2, 10))
    assert infer_order_direction(prepared) is None


def test_conflicting_selected_branches_return_ambiguity():
    prepared = scene()
    extra = scene("decreasing")
    assert infer_order_direction(prepared + extra) is None


@pytest.mark.parametrize("prepared", [[], [{"measured": np.arange(100), "region": (20, 60), "narrow": False}],
                                      [{"measured": np.arange(100), "region": (20, 60), "narrow": True}],
                                      [{"measured": np.zeros(10), "region": (1, 9), "narrow": False}],
                                      [{"measured": np.zeros(100), "region": (-1, 50), "narrow": False}]])
def test_missing_or_invalid_inputs_return_no_inference(prepared):
    assert infer_order_direction(prepared) is None


def realistic_binned_scene():
    # Approximate the recorded geometry, without depending on private user data.
    rows = np.arange(768, dtype=float)
    broad = (18 + gaussian(rows, 318, 21, 107) + gaussian(rows, 599, 22, 97)
             + gaussian(rows, 458.8, 1.5, 500))
    broad = np.minimum(broad, 255)
    laser = (14.5 + gaussian(rows, 57.98, 2.7, 20) + gaussian(rows, 190.79, 1.2, 9)
             + gaussian(rows, 325.10, 1.9, 205) + gaussian(rows, 458.92, 1.8, 27)
             + gaussian(rows, 592.46, 2.4, 183) + gaussian(rows, 726.41, 2.8, 2.6))
    return [{"measured": broad, "region": (568, 654), "narrow": False},
            {"measured": laser, "region": (583, 602), "narrow": True}]


def test_realistic_binned_clipped_white_band_and_laser_orders():
    result = infer_order_direction(realistic_binned_scene())
    assert result["direction"] == "increasing"
    assert result["zero_order_row"] == pytest.approx(458.8, abs=0.5)
    assert result["selected_line_row"] == pytest.approx(592.46, abs=0.5)
    assert result["mirror_line_row"] == pytest.approx(325.10, abs=0.5)
    assert len(result["supporting_order_rows"]) >= 2


def test_solver_geometry_prevents_shape_only_inversion_of_binned_orders(monkeypatch):
    from services.calibration import direction
    from services.calibration.catalog import load_catalog
    from services.calibration.solver import solve_calibration

    settings = {"mode": "2048x1536@60", "pixel_format": "mono8",
                "binning": {"horizontal": 2, "vertical": 2},
                "roi": {"offset_x": 0, "offset_y": 0, "width": 1024, "height": 768},
                "exposure_us": 15000, "gain_db": 20}
    measurements = []
    for object_id, item in zip(("Spectralon", "red_laser"), realistic_binned_scene()):
        start, end = item["region"]
        measurements.append({
            "object_id": object_id, "measurement_id": f"synthetic_{object_id}",
            "intensity": item["measured"].tolist(), "frame_width": 1024, "frame_height": 768,
            "settings": settings,
            "region": {"x_start": 753, "x_end": 1019, "y_start": start, "y_end": end},
            "saturated_fraction": 0,
        })
    references = load_catalog(Path(__file__).resolve().parents[1] / "calib.json")["objects"]
    result = solve_calibration(measurements, references, 400, 1000, 120)
    assert result["direction"] == "increasing"
    assert result["direction_source"] == "diffraction_orders"
    assert result["direction_check"]["zero_order_row"] == pytest.approx(458.8, abs=0.5)
    assert np.all(np.diff(result["wavelengths_nm"]) > 0)
    assert np.all(np.diff(result["spectral_sampling_rows"]) > 0)
    assert result["estimated"] is True

    # An asymmetric response mismatch gives a better shape score to the wrong
    # branch. Removing the independent geometry check reproduces that failure.
    monkeypatch.setattr(direction, "infer_order_direction", lambda prepared: None)
    shape_only = solve_calibration(measurements, references, 400, 1000, 120)
    assert shape_only["direction"] == "decreasing"
    assert shape_only["direction_source"] == "spectrum_fit"
    assert np.all(np.diff(shape_only["spectral_sampling_rows"]) < 0)
    assert shape_only["normalized_rmse"] < result["normalized_rmse"]
