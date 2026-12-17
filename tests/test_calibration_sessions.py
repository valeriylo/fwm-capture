from __future__ import annotations

import copy
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType
from unittest.mock import Mock

import numpy as np
import pytest

from services.calibration.service import CalibrationService


@pytest.fixture
def session(tmp_path):
    path = tmp_path / "calib.json"
    path.write_text(json.dumps({
        "Spectralon": {"wavelengths": [400, 500, 600, 700, 800, 900, 1000], "intensity": [1, 2, 4, 3, 2, 1, 2]},
        "red_laser": {"wavelengths": [400, 500, 600, 700, 800, 900, 1000], "intensity": [0, 0, 3, 6, 1, 0, 0]},
    }))
    return CalibrationService(path, tmp_path / "profiles")


def raw_measurement(**changes):
    payload = {
        "intensity": [10, 20, 30, 80, 100, 70, 30, 10],
        "frame_width": 8, "frame_height": 8, "bit_depth": 16, "frame_count": 8,
        "region": {"x_start": 2, "x_end": 6, "y_start": 1, "y_end": 7},
        "settings": {"mode": "16x16@60", "pixel_format": "mono16",
                     "binning": {"horizontal": 2, "vertical": 2},
                     "roi": {"offset_x": 0, "offset_y": 0, "width": 8, "height": 8},
                     "exposure_us": 15000, "gain_db": 3},
        "saturated_fraction": 0.0, "sampled_at": "2026-10-08T12:00:00+00:00",
        "camera_serial": "02524135", "camera_model": "DMM 37UX252-ML",
    }
    payload.update(changes)
    return payload


def add(session, raw=None, object_id="Spectralon"):
    return session.add_measurement(object_id, session.references()["revision"], raw_measurement() if raw is None else raw)


def fit_result(measurements, _references, minimum, maximum, channels, direction="auto", *, model="auto", use_derivative=True):
    first = measurements[0]
    return {
        "frame_width": first["frame_width"], "frame_height": first["frame_height"],
        "roi_y_start": 1, "roi_y_end": first["frame_height"] - 1,
        "wavelengths_nm": np.linspace(minimum, maximum, channels).tolist(),
        "spectral_sampling_rows": np.linspace(1, first["frame_height"] - 2, channels).tolist(),
        "geometry": copy.deepcopy(first["settings"]), "method": "test-linear",
        "warnings": [], "normalized_rmse": 0.01, "object_fits": [],
    }


@pytest.fixture
def fake_solver(monkeypatch):
    # Isolate session integrity from the independently tested numeric fit.
    module = ModuleType("services.calibration.solver")
    solver = Mock(side_effect=fit_result)
    module.solve_calibration = solver
    monkeypatch.setitem(sys.modules, "services.calibration.solver", module)
    return solver


def test_measurement_copies_raw_arrays_and_nested_settings(session, fake_solver):
    raw = raw_measurement(intensity=np.array([10, 20, 30, 80, 100, 70, 30, 10], dtype=np.uint16))
    original = copy.deepcopy(raw)
    returned = add(session, raw)
    raw["intensity"][:] = 65535
    raw["settings"]["roi"]["offset_x"] = 100
    raw["region"]["x_start"] = 7
    returned["intensity"][:] = 0
    returned["settings"]["binning"]["vertical"] = 1

    result = session.solve([returned["measurement_id"]], 400, 1000, 3)
    snapshot = result["provenance"]["measurements"][0]
    np.testing.assert_array_equal(snapshot["intensity"], original["intensity"])
    assert snapshot["settings"] == original["settings"]
    assert snapshot["region"] == original["region"]


def test_fit_snapshot_survives_concurrent_client_mutation_and_measurement_removal(session, fake_solver):
    raw = raw_measurement()
    returned = add(session, raw)
    started = threading.Event()
    release = threading.Event()
    observed = []

    def blocked_fit(measurements, references, minimum, maximum, channels, direction="auto", *, model="auto", use_derivative=True):
        started.set()
        assert release.wait(2)
        observed.extend(copy.deepcopy(measurements))
        return fit_result(measurements, references, minimum, maximum, channels)

    fake_solver.side_effect = blocked_fit
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(session.solve, [returned["measurement_id"]], 400, 1000, 3)
        assert started.wait(1)
        raw["intensity"][3] = 99999
        returned["settings"]["binning"]["vertical"] = 1
        session.remove_measurement(returned["measurement_id"])
        release.set()
        result = future.result(timeout=1)
    assert observed[0]["intensity"][3] == 80
    assert observed[0]["settings"]["binning"]["vertical"] == 2
    assert result["provenance"]["measurements"][0] == observed[0]


def test_fit_selection_is_copied_before_concurrent_caller_changes(session, fake_solver):
    measurement = add(session)
    ids = [measurement["measurement_id"]]
    started = threading.Event()
    release = threading.Event()

    def blocked_fit(measurements, references, minimum, maximum, channels, direction="auto", *, model="auto", use_derivative=True):
        started.set()
        assert release.wait(2)
        return fit_result(measurements, references, minimum, maximum, channels)

    fake_solver.side_effect = blocked_fit
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(session.solve, ids, 400, 1000, 3)
        assert started.wait(1)
        ids[:] = ["unrelated-measurement"]
        release.set()
        result = future.result(timeout=1)
    assert result["measurement_ids"] == [measurement["measurement_id"]]
    saved = session.save("Точное происхождение", result["result_id"])
    assert saved["result"]["measurement_ids"] == [measurement["measurement_id"]]
    assert saved["provenance"]["measurements"][0]["measurement_id"] == measurement["measurement_id"]


def test_saved_profile_uses_cached_immutable_result_and_measurement_provenance(session, fake_solver):
    original = raw_measurement()
    returned = add(session, original)
    result = session.solve([returned["measurement_id"]], 400, 1000, 3)
    expected_fit = copy.deepcopy(result)
    result["wavelengths_nm"][0] = -9999
    result["spectral_sampling_rows"][0] = -1
    result["provenance"]["measurements"][0]["intensity"][3] = 0
    result["geometry"]["binning"]["vertical"] = 1
    returned["intensity"][3] = 12345
    original["settings"]["roi"]["offset_x"] = 25
    session.remove_measurement(returned["measurement_id"])

    profile = session.save("Неизменный снимок", result["result_id"])
    directory = session.calibration_dir / profile["name"]
    saved = json.loads((directory / "profile.json").read_text(encoding="utf-8"))
    build = json.loads((directory / "build_params.json").read_text())
    assert saved["result"] == expected_fit
    assert saved["provenance"] == expected_fit["provenance"]
    assert build["hyper_device_params"]["wavelengths"] == [400, 700, 1000]
    assert build["hyper_device_params"]["spectral_sampling_rows"] == [1, 3.5, 6]
    assert not (directory / ".incomplete").exists()


@pytest.mark.parametrize("change", ["width", "height", "mode", "binning", "roi", "camera"])
def test_mixed_detector_geometry_and_camera_are_rejected_before_fit(session, fake_solver, change):
    first = add(session)
    other = raw_measurement()
    if change == "width":
        other["frame_width"] = 10
    elif change == "height":
        other["frame_height"] = 10
        other["intensity"] += [1, 2]
    elif change == "mode":
        other["settings"]["mode"] = "20x16@60"
    elif change == "binning":
        other["settings"]["binning"]["horizontal"] = 1
    elif change == "roi":
        other["settings"]["roi"]["offset_y"] = 10
    else:
        other["camera_serial"] = "different-camera"
    second = add(session, other, object_id="red_laser")
    with pytest.raises(ValueError, match="геометрией|камерами"):
        session.solve([first["measurement_id"], second["measurement_id"]], 400, 1000, 3)
    fake_solver.assert_not_called()


def test_amplitude_and_frame_rate_changes_do_not_change_detector_coordinates(session, fake_solver):
    first = add(session)
    other = raw_measurement(bit_depth=8)
    other["settings"].update(mode="16x16@30", exposure_us=5000, gain_db=10, pixel_format="mono8")
    second = add(session, other, object_id="red_laser")
    result = session.solve([first["measurement_id"], second["measurement_id"]], 400, 1000, 3)
    assert result["measurement_ids"] == [first["measurement_id"], second["measurement_id"]]
    fake_solver.assert_called_once()


def test_direction_choice_reaches_solver(session, fake_solver):
    measurement = add(session)
    session.solve([measurement["measurement_id"]], 400, 1000, 3, "decreasing")
    assert fake_solver.call_args.args[-1] == "decreasing"
    assert fake_solver.call_args.kwargs == {"model": "auto", "use_derivative": True}


@pytest.mark.parametrize("model", ["auto", "linear"])
@pytest.mark.parametrize("use_derivative", [True, False])
def test_solver_options_are_forwarded_and_preserved_in_result_provenance(session, fake_solver, model, use_derivative):
    measurement = add(session)
    result = session.solve([measurement["measurement_id"]], 400, 1000, 3, model=model, use_derivative=use_derivative)
    expected = {"model": model, "use_derivative": use_derivative}
    assert fake_solver.call_args.kwargs == expected
    assert result["provenance"]["solver_options"] == {**expected, "use_peaks": True}
    assert session._results[result["result_id"]]["provenance"]["solver_options"] == {**expected, "use_peaks": True}


def update_references(session):
    data = json.loads(session.reference_path.read_text())
    data["Spectralon"]["intensity"][0] += 0.5
    session.reference_path.write_text(json.dumps(data))


def test_reference_revision_change_during_capture_rejects_measurement(session):
    revision = session.references()["revision"]
    update_references(session)
    with pytest.raises(ValueError, match="изменился"):
        session.add_measurement("Spectralon", revision, raw_measurement())
    assert not session._measurements


def test_measurements_from_different_reference_revisions_cannot_be_fitted(session, fake_solver):
    first = add(session)
    update_references(session)
    second = add(session, object_id="red_laser")
    with pytest.raises(ValueError, match="изменились"):
        session.solve([first["measurement_id"], second["measurement_id"]], 400, 1000, 3)
    fake_solver.assert_not_called()


def test_reference_revision_change_after_fit_prevents_saving(session, fake_solver):
    measurement = add(session)
    result = session.solve([measurement["measurement_id"]], 400, 1000, 3)
    update_references(session)
    with pytest.raises(ValueError, match="изменились"):
        session.save("Устаревший результат", result["result_id"])
    assert not session.calibration_dir.exists()


@pytest.mark.parametrize("selection", ["empty", "duplicate", "missing"])
def test_invalid_or_duplicate_measurement_ids_cannot_be_fitted(session, fake_solver, selection):
    measurement = add(session)
    ids = [] if selection == "empty" else [measurement["measurement_id"]] * 2 if selection == "duplicate" else ["missing"]
    with pytest.raises(KeyError if selection == "missing" else ValueError):
        session.solve(ids, 400, 1000, 3)
    fake_solver.assert_not_called()


def test_measurement_limit_is_enforced_and_removal_releases_capacity(session):
    measurements = [add(session) for _ in range(32)]
    with pytest.raises(ValueError, match="32"):
        add(session)
    session.remove_measurement(measurements[0]["measurement_id"])
    replacement = add(session)
    assert replacement["measurement_id"] not in {item["measurement_id"] for item in measurements}
    assert len(session._measurements) == 32


def test_result_limit_evicts_old_fit_and_keeps_latest_saveable(session, fake_solver):
    measurement = add(session)
    results = [session.solve([measurement["measurement_id"]], 400, 1000, 3) for _ in range(17)]
    with pytest.raises(KeyError, match="недоступен"):
        session.save("Старый результат", results[0]["result_id"])
    assert len(session._results) == 16
    profile = session.save("Последний результат", results[-1]["result_id"])
    assert profile["result"]["result_id"] == results[-1]["result_id"]


def test_unknown_reference_is_not_added(session):
    with pytest.raises(KeyError, match="Эталон"):
        add(session, object_id="missing-object")
    assert not session._measurements


def test_search_and_peak_choices_are_preserved_in_saved_provenance(session, monkeypatch):
    from services.calibration import solver

    captured = []

    def fitted(*args, **options):
        captured.append(copy.deepcopy(options))
        return fit_result(*args, model=options["model"], use_derivative=options["use_derivative"])

    monkeypatch.setattr(solver, "solve_calibration", fitted)
    measurement = add(session)
    bounds = {"y_start": 1, "y_end": 20}
    result = session.solve([measurement["measurement_id"]], 400, 1000, 3,
                           search_region=bounds, use_peaks=False)
    expected = {"model": "auto", "use_derivative": True, "search_region": bounds, "use_peaks": False}
    assert captured == [expected]
    assert result["provenance"]["solver_options"] == expected
    bounds["y_end"] = 100
    profile = session.save("Peak settings", result["result_id"])
    assert profile["provenance"]["solver_options"]["search_region"]["y_end"] == 20


def restorable_profile(session, fake_solver):
    sample = raw_measurement(frame_height=32, intensity=[10, 20, 30, 80, 100, 70, 30, 10] * 4,
                             region={"x_start": 2, "x_end": 6, "y_start": 1, "y_end": 31})
    sample["settings"]["roi"]["height"] = 32
    measurement = add(session, sample)
    fake_solver.side_effect = lambda *args, **options: fit_result(
        *args, model=options["model"], use_derivative=options["use_derivative"])
    result = session.solve([measurement["measurement_id"]], 400, 1000, 3,
                           search_region={"y_start": 1, "y_end": 31}, use_derivative=False)
    return session.save("Reusable measurements", result["result_id"]), measurement


def test_restore_keeps_native_signals_and_options_with_new_session_ids(session, fake_solver):
    profile, original = restorable_profile(session, fake_solver)
    session.rename_reference("Spectralon", "New display name")
    restored = session.restore_profile_measurements(profile["name"])
    sample = restored["measurements"][0]
    assert sample["measurement_id"] != original["measurement_id"]
    assert sample["intensity"] == original["intensity"]
    assert sample["region"] == original["region"]
    assert sample["settings"] == original["settings"]
    assert sample["label"] == "New display name"
    assert restored["search_region"] == {"y_start": 1, "y_end": 31}
    assert restored["minimum_nm"] == 400 and restored["maximum_nm"] == 1000
    assert restored["channels"] == 3 and restored["use_derivative"] is False
    sample["intensity"][0] = -99
    assert session._measurements[sample["measurement_id"]]["intensity"][0] == 10


def test_restore_rejects_changed_reference_without_partial_registration(session, fake_solver):
    profile, _ = restorable_profile(session, fake_solver)
    before = copy.deepcopy(session._measurements)
    update_references(session)
    with pytest.raises(ValueError, match="изменились"):
        session.restore_profile_measurements(profile["name"])
    assert session._measurements == before


@pytest.mark.parametrize("corruption", ["nan", "region", "settings", "frame_count", "object_id", "exposure", "direction"])
def test_restore_validates_archived_measurements_before_registration(session, fake_solver, corruption):
    profile, _ = restorable_profile(session, fake_solver)
    path = session.calibration_dir / profile["name"] / "profile.json"
    stored = json.loads(path.read_text(encoding="utf-8"))
    sample = stored["provenance"]["measurements"][0]
    if corruption == "nan": sample["intensity"][5] = float("nan")
    elif corruption == "region": sample["region"]["x_end"] = 100
    elif corruption == "settings": sample["settings"]["binning"] = None
    elif corruption == "frame_count": sample["frame_count"] = 0
    elif corruption == "exposure": sample["settings"]["exposure_us"] = float("inf")
    elif corruption == "direction": stored["result"].update(direction_source="manual", direction="sideways")
    else: sample["object_id"] = []
    path.write_text(json.dumps(stored))
    before = copy.deepcopy(session._measurements)
    with pytest.raises(ValueError):
        session.restore_profile_measurements(profile["name"])
    assert session._measurements == before


def test_restore_preserves_session_limit_atomically(session, fake_solver):
    profile, _ = restorable_profile(session, fake_solver)
    for _ in range(31): add(session)
    before = copy.deepcopy(session._measurements)
    with pytest.raises(ValueError, match="32 измерений"):
        session.restore_profile_measurements(profile["name"])
    assert session._measurements == before


def test_failed_calculation_archives_reproducible_inputs(session, fake_solver):
    original = add(session)
    fake_solver.side_effect = ValueError("Spectrum mismatch")
    with pytest.raises(ValueError, match="Spectrum mismatch"):
        session.solve([original["measurement_id"]], 400, 1000, 3)
    path, = (session.calibration_dir / "diagnostics").glob("failed-*.json")
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert stored["error"] == "Spectrum mismatch"
    assert stored["measurements"] == [original]
    assert stored["reference_objects"][0]["id"] == original["object_id"]
    assert stored["solver_options"]["minimum_nm"] == 400
    assert stored["solver_options"]["channels"] == 3
    assert stored["solver_options"]["use_peaks"] is True


def test_failed_diagnostics_do_not_follow_symlinks_or_hide_original_error(session, fake_solver, tmp_path):
    original = add(session)
    outside = tmp_path / "outside"
    outside.mkdir()
    session.calibration_dir.mkdir()
    (session.calibration_dir / "diagnostics").symlink_to(outside, target_is_directory=True)
    fake_solver.side_effect = ValueError("Spectrum mismatch")
    with pytest.raises(ValueError, match="Spectrum mismatch"):
        session.solve([original["measurement_id"]], 400, 1000, 3)
    assert not list(outside.iterdir())
