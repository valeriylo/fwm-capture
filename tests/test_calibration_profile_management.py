import copy
import json
from pathlib import Path

import pytest

from services.calibration.geometry import profile_path, read_profile
from services.calibration.profiles import delete_profile, list_profiles, rename_profile, save_profile
from tis_camera.build_metadata import resolve_hsi_build_metadata


@pytest.fixture
def calibrated_result():
    return {"roi_y_start": 10, "roi_y_end": 21, "wavelengths_nm": [400, 550, 700],
            "spectral_sampling_rows": [10.0, 15.25, 20.0], "frame_width": 100, "frame_height": 80,
            "geometry": {"mode": "100x80@30", "binning": {"horizontal": 1, "vertical": 1}, "roi": None},
            "method": "affine_normalized", "normalized_rmse": 0.02, "warnings": [],
            "provenance": {"reference_revision": "test", "measurements": [{"intensity": [1, 2, 3]}]}}


def test_rename_changes_only_label_and_retains_geometry_id_and_sidecars(tmp_path, calibrated_result):
    saved = save_profile(tmp_path, "Original", calibrated_result)
    directory = tmp_path / saved["name"]
    other_files = {path.name: path.read_bytes() for path in directory.iterdir() if path.name != "profile.json"}
    before_metadata = resolve_hsi_build_metadata(directory)
    renamed = rename_profile(tmp_path, saved["name"], "  Новый эталон  ")
    expected = copy.deepcopy(saved)
    expected["display_name"] = "Новый эталон"
    assert renamed == expected
    assert list_profiles(tmp_path) == [expected]
    assert profile_path(tmp_path, saved["name"]) == directory
    assert read_profile(directory) == expected
    assert resolve_hsi_build_metadata(directory) == before_metadata
    assert {path.name: path.read_bytes() for path in directory.iterdir() if path.name != "profile.json"} == other_files
    assert sorted(path.name for path in tmp_path.iterdir()) == [saved["name"]]


def test_default_rename_retains_legacy_semantics_but_delete_is_protected(tmp_path):
    directory = tmp_path / "default"
    directory.mkdir()
    legacy = {"name": "default", "description": "Placeholder", "roi": "roi.json", "coefficients_dir": "coefficients/"}
    (directory / "profile.json").write_text(json.dumps(legacy))
    renamed = rename_profile(tmp_path, "default", "Базовая калибровка")
    assert renamed == {**legacy, "display_name": "Базовая калибровка"}
    assert read_profile(directory) is None
    with pytest.raises(ValueError, match="default"):
        delete_profile(tmp_path, "default")
    assert list_profiles(tmp_path) == [renamed]


def test_build_parameters_only_legacy_profile_can_be_renamed_and_deleted(tmp_path):
    directory = tmp_path / "legacy"
    directory.mkdir()
    parameters = b'{"hyper_device_params":{"frame_orientation":"v","wavelengths":[400,500,600]}}'
    (directory / "build_params.json").write_bytes(parameters)
    before = resolve_hsi_build_metadata(directory)
    renamed = rename_profile(tmp_path, "legacy", "Legacy label")
    assert renamed == {"name": "legacy", "display_name": "Legacy label"}
    assert read_profile(directory) is None
    assert resolve_hsi_build_metadata(directory) == before
    assert (directory / "build_params.json").read_bytes() == parameters
    delete_profile(tmp_path, "legacy")
    assert not directory.exists()


def test_delete_is_scoped_to_profile_and_preserves_recordings_cubes_and_references(tmp_path, calibrated_result):
    repository = tmp_path / "calibration"
    recording = tmp_path / "recording.raw"
    cube = tmp_path / "cube.tiff"
    recording.write_bytes(b"original frames")
    cube.write_bytes(b"original cube")
    calibrated_result["provenance"].update(source_recording=str(recording), source_cube=str(cube))
    saved = save_profile(repository, "Delete", calibrated_result)
    retained = save_profile(repository, "Keep", calibrated_result)
    references = repository / "reference_objects"
    references.mkdir()
    (references / "reference.json").write_text("{}")
    directory = repository / saved["name"]
    (directory / "coefficients").mkdir()
    (directory / "coefficients" / "legacy.dat").write_bytes(b"profile-owned coefficients")
    delete_profile(repository, saved["name"])
    assert not directory.exists()
    assert recording.read_bytes() == b"original frames"
    assert cube.read_bytes() == b"original cube"
    assert (references / "reference.json").read_text() == "{}"
    assert list_profiles(repository) == [retained]


@pytest.mark.parametrize("profile_id", ["", "../outside", "x/y", "x\\y", "..", "a" * 101, None, 3])
@pytest.mark.parametrize("operation", ["rename", "delete"])
def test_invalid_profile_ids_do_not_touch_other_files(tmp_path, profile_id, operation):
    untouched = tmp_path / "untouched"
    untouched.write_text("preserve")
    with pytest.raises(ValueError):
        if operation == "rename":
            rename_profile(tmp_path, profile_id, "Label")
        else:
            delete_profile(tmp_path, profile_id)
    assert untouched.read_text() == "preserve"


@pytest.mark.parametrize("operation", ["rename", "delete"])
def test_missing_profile_and_unrecognized_directory_are_not_managed(tmp_path, operation):
    (tmp_path / "unknown").mkdir()
    (tmp_path / "unknown" / "user.txt").write_text("preserve")
    for profile_id in ("missing", "unknown"):
        with pytest.raises(KeyError):
            if operation == "rename":
                rename_profile(tmp_path, profile_id, "Label")
            else:
                delete_profile(tmp_path, profile_id)
    assert (tmp_path / "unknown" / "user.txt").read_text() == "preserve"


@pytest.mark.parametrize("profile_id", ["reference_objects", "recorded"])
@pytest.mark.parametrize("operation", ["rename", "delete"])
def test_service_directories_cannot_be_managed_as_profiles(tmp_path, profile_id, operation):
    directory = tmp_path / profile_id
    directory.mkdir()
    (directory / "profile.json").write_text("{}")
    with pytest.raises(ValueError, match="Служебный"):
        if operation == "rename":
            rename_profile(tmp_path, profile_id, "Label")
        else:
            delete_profile(tmp_path, profile_id)
    assert (directory / "profile.json").read_text() == "{}"


@pytest.mark.parametrize("name", ["", " ", "../bad", "a/b", "a\\b", ".", "..", "bad\x00name", "a" * 121, None, 4])
def test_invalid_display_names_preserve_profile(tmp_path, calibrated_result, name):
    saved = save_profile(tmp_path, "Keep", calibrated_result)
    before = (tmp_path / saved["name"] / "profile.json").read_bytes()
    with pytest.raises(ValueError):
        rename_profile(tmp_path, saved["name"], name)
    assert (tmp_path / saved["name"] / "profile.json").read_bytes() == before


@pytest.mark.parametrize("operation", ["rename", "delete"])
def test_repository_and_profile_symlinks_are_rejected_even_if_the_target_is_inside(tmp_path, calibrated_result, operation):
    repository = tmp_path / "repository"
    saved = save_profile(repository, "Keep", calibrated_result)
    link = tmp_path / "linked-repository"
    link.symlink_to(repository, target_is_directory=True)
    (repository / "alias").symlink_to(repository / saved["name"], target_is_directory=True)
    for root, profile_id in ((link, saved["name"]), (repository, "alias")):
        with pytest.raises(ValueError, match="ссылк"):
            if operation == "rename":
                rename_profile(root, profile_id, "Label")
            else:
                delete_profile(root, profile_id)
    assert list_profiles(repository) == [saved]


@pytest.mark.parametrize("name", ["profile.json", "build_params.json", "wavelengths.json", "roi.json"])
@pytest.mark.parametrize("operation", ["rename", "delete"])
def test_linked_profile_files_are_rejected_before_mutation(tmp_path, calibrated_result, name, operation):
    repository = tmp_path / "repository"
    saved = save_profile(repository, "Keep", calibrated_result)
    directory = repository / saved["name"]
    original_profile = (directory / "profile.json").read_bytes()
    external = tmp_path / "external.json"
    external.write_bytes((directory / name).read_bytes())
    (directory / name).unlink()
    (directory / name).symlink_to(external)
    with pytest.raises(ValueError, match="ссылк"):
        if operation == "rename":
            rename_profile(repository, saved["name"], "Label")
        else:
            delete_profile(repository, saved["name"])
    assert directory.exists()
    assert (directory / "profile.json").read_bytes() == original_profile
    assert external.exists()


def test_nested_symlink_blocks_deletion_without_deleting_any_profile_files(tmp_path, calibrated_result):
    repository = tmp_path / "repository"
    saved = save_profile(repository, "Keep", calibrated_result)
    directory = repository / saved["name"]
    external = tmp_path / "recording.raw"
    external.write_bytes(b"frames")
    nested = directory / "coefficients"
    nested.mkdir()
    (nested / "linked-recording").symlink_to(external)
    with pytest.raises(ValueError, match="ссылк"):
        delete_profile(repository, saved["name"])
    assert (directory / "profile.json").exists()
    assert external.read_bytes() == b"frames"


def test_directory_alias_is_rejected_even_when_not_reported_as_a_posix_symlink(tmp_path, calibrated_result, monkeypatch):
    saved = save_profile(tmp_path, "Keep", calibrated_result)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path / saved["name"], target_is_directory=True)
    original = Path.is_symlink
    # Windows directory junctions can resolve elsewhere without is_symlink().
    monkeypatch.setattr(Path, "is_symlink", lambda path: False if path == alias else original(path))
    for operation in (lambda: rename_profile(tmp_path, "alias", "Changed"), lambda: delete_profile(tmp_path, "alias")):
        with pytest.raises(ValueError, match="ссылк"):
            operation()
    assert json.loads((tmp_path / saved["name"] / "profile.json").read_text(encoding="utf-8")) == saved


@pytest.mark.parametrize("operation", ["rename", "delete"])
def test_repository_alias_is_rejected_even_when_not_reported_as_a_symlink(tmp_path, calibrated_result, monkeypatch, operation):
    external = tmp_path / "external"
    saved = save_profile(external, "Keep", calibrated_result)
    directory = external / saved["name"]
    before = {path.name: path.read_bytes() for path in directory.iterdir()}
    alias = tmp_path / "repository-alias"
    alias.symlink_to(external, target_is_directory=True)
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: False if path == alias else original(path))
    with pytest.raises(ValueError, match="ссылкой"):
        if operation == "rename":
            rename_profile(alias, saved["name"], "Changed")
        else:
            delete_profile(alias, saved["name"])
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before


def test_profile_management_supports_alias_in_repository_parent(tmp_path, calibrated_result):
    parent = tmp_path / "parent"
    parent.mkdir()
    alias = tmp_path / "parent-alias"
    alias.symlink_to(parent, target_is_directory=True)
    repository = alias / "calibration"
    saved = save_profile(repository, "Original", calibrated_result)
    renamed = rename_profile(repository, saved["name"], "Changed")
    assert renamed["name"] == saved["name"]
    assert renamed["display_name"] == "Changed"
    assert read_profile(parent / "calibration" / saved["name"]) == renamed
    delete_profile(repository, saved["name"])
    assert not (parent / "calibration" / saved["name"]).exists()


def test_rename_write_failure_leaves_original_label_and_no_temporary_files(tmp_path, calibrated_result, monkeypatch):
    from services.calibration import profiles

    saved = save_profile(tmp_path, "Keep", calibrated_result)
    directory = tmp_path / saved["name"]
    before = {path.name: path.read_bytes() for path in directory.iterdir()}

    def fail_replace(*args):
        raise OSError("disk full")

    monkeypatch.setattr(profiles.os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk full"):
        rename_profile(tmp_path, saved["name"], "Changed")
    assert {path.name: path.read_bytes() for path in directory.iterdir()} == before
