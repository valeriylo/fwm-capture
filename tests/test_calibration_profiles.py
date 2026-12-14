import copy
import json

import pytest

from services.calibration.profiles import list_profiles, save_profile
from tis_camera.build_metadata import resolve_hsi_build_metadata


def result():
    return {"roi_y_start": 10, "roi_y_end": 21, "wavelengths_nm": [400, 550, 700],
            "spectral_sampling_rows": [10.0, 15.25, 20.0], "frame_width": 100, "frame_height": 80,
            "geometry": {"mode": "100x80@30", "binning": {"horizontal": 1, "vertical": 1}, "roi": None},
            "method": "affine_normalized", "normalized_rmse": 0.02, "warnings": [],
            "provenance": {"reference_revision": "test", "measurements": [{"intensity": [1, 2, 3]}]}}


def test_profile_loads_through_existing_capture_metadata_and_preserves_result(tmp_path):
    original = result()
    before = copy.deepcopy(original)
    profile = save_profile(tmp_path, "Белый эталон", original)
    directory = tmp_path / profile["name"]
    assert original == before
    assert profile["display_name"] == "Белый эталон" and profile["version"] == 1
    metadata = resolve_hsi_build_metadata(directory)
    assert metadata.frame_orientation == "h"
    assert metadata.roi.to_fw_monitor_roi() == {"top_left": [0, 10], "bottom_right": [100, 21]}
    assert metadata.wavelengths_nm == [400, 550, 700]
    params = json.loads((directory / "build_params.json").read_text())
    assert params["hyper_device_params"]["spectral_sampling_rows"] == [10, 15.25, 20]
    assert profile["provenance"] == original["provenance"]
    assert list_profiles(tmp_path) == [profile]
    assert len(list(directory.iterdir())) == 4


def test_same_display_name_never_overwrites_default_or_existing_profile(tmp_path):
    default = tmp_path / "default"
    default.mkdir()
    (default / "profile.json").write_text('{"name":"default","description":"original"}')
    first = save_profile(tmp_path, "default", result())
    second = save_profile(tmp_path, "default", result())
    assert first["name"] != second["name"] != "default"
    assert json.loads((default / "profile.json").read_text())["description"] == "original"
    assert {item["name"] for item in list_profiles(tmp_path)} == {"default", first["name"], second["name"]}


def test_descending_detector_rows_are_valid_for_inverted_spectra(tmp_path):
    calibrated = result()
    calibrated["spectral_sampling_rows"] = [20, 15.25, 10]
    assert save_profile(tmp_path, "inverse", calibrated)["result"]["spectral_sampling_rows"] == [20, 15.25, 10]


@pytest.mark.parametrize("update", [
    {"roi_y_start": -1}, {"roi_y_end": 90}, {"wavelengths_nm": [700, 550, 400]},
    {"wavelengths_nm": [400, 500]}, {"spectral_sampling_rows": [10, 20, 15]},
    {"spectral_sampling_rows": [10, 15, 21]}, {"spectral_sampling_rows": [10, float("nan"), 20]},
    {"spectral_sampling_rows": [10, 15, 20.7]},
    {"frame_width": 0}, {"frame_height": 1}, {"normalized_rmse": float("inf")},
])
def test_invalid_results_leave_no_partial_profile(tmp_path, update):
    calibrated = result()
    calibrated.update(update)
    with pytest.raises(ValueError):
        save_profile(tmp_path, "invalid", calibrated)
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("name", ["", "../outside", "a/b", "a\\b", "..", "bad\x00name"])
def test_profile_names_cannot_escape_repository(tmp_path, name):
    with pytest.raises(ValueError):
        save_profile(tmp_path, name, result())
    assert list(tmp_path.iterdir()) == []


def test_repository_and_profile_symlink_escapes_are_blocked(tmp_path):
    external = tmp_path / "outside"
    external.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="ссылкой"):
        save_profile(link, "bad", result())
    repository = tmp_path / "profiles"
    repository.mkdir()
    (repository / "escaped").symlink_to(external, target_is_directory=True)
    assert list_profiles(repository) == []
    assert list(external.iterdir()) == []


def test_save_failure_removes_partial_directory(tmp_path, monkeypatch):
    from services.calibration import profiles

    original = profiles._write_json
    def fail_on_header(directory, name, payload):
        if name == "profile.json":
            assert list_profiles(tmp_path) == []
            raise OSError("disk full")
        return original(directory, name, payload)
    monkeypatch.setattr(profiles, "_write_json", fail_on_header)
    with pytest.raises(OSError, match="disk full"):
        save_profile(tmp_path, "failed", result())
    assert list(tmp_path.iterdir()) == []
