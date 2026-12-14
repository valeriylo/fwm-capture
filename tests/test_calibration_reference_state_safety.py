import copy
import json
from pathlib import Path
import threading

import pytest

from services.calibration.service import CalibrationService


@pytest.fixture
def service(tmp_path):
    source = tmp_path / "calib.json"
    source.write_text(json.dumps({
        "one": {"wavelengths": [400, 600, 800], "intensity": [1, 5, 2]},
        "two": {"wavelengths": [400, 600, 800], "intensity": [2, 7, 1]},
    }))
    return CalibrationService(source, tmp_path / "calibration")


def test_capture_insert_and_reference_deletion_cannot_leave_unreachable_measurement(service):
    reference, revision = service.reference("one")
    copying = threading.Event()
    release_copy = threading.Event()
    delete_started = threading.Event()
    delete_finished = threading.Event()
    errors = []

    class PausedSample(dict):
        def __deepcopy__(self, memo):
            copying.set()
            if not release_copy.wait(5):
                raise RuntimeError("Test sample was not released")
            return {"settings": {}}

    def capture():
        try:
            service.add_measurement("one", revision, PausedSample(), reference["revision"])
        except BaseException as exc:
            errors.append(exc)

    def delete():
        delete_started.set()
        try:
            service.delete_reference("one")
        except BaseException as exc:
            errors.append(exc)
        finally:
            delete_finished.set()

    capture_thread = threading.Thread(target=capture)
    delete_thread = threading.Thread(target=delete)
    capture_thread.start()
    try:
        assert copying.wait(5)
        delete_thread.start()
        assert delete_started.wait(5)
        assert not delete_finished.wait(0.1)
    finally:
        release_copy.set()
        capture_thread.join(5)
        if delete_thread.ident is not None:
            delete_thread.join(5)
    assert not capture_thread.is_alive() and not delete_thread.is_alive()
    assert errors == []
    assert [item["id"] for item in service.references()["objects"]] == ["two"]
    assert service._measurements == {}


def test_delete_at_valid_tombstone_boundary_prunes_history_and_survives_restart(service):
    service.calibration_dir.mkdir()
    state_path = service.calibration_dir / ".reference-overrides.json"
    state_path.write_text(json.dumps({"version": 1, "labels": {},
                                      "deleted_builtin_ids": [f"historical_{index}" for index in range(128)]}))
    source_before = service.reference_path.read_bytes()
    assert len(service.references()["objects"]) == 2
    catalog = service.delete_reference("one")
    assert json.loads(state_path.read_text()) == {"version": 1, "labels": {}, "deleted_builtin_ids": ["one"]}
    restarted = CalibrationService(service.reference_path, service.calibration_dir)
    assert restarted.references() == catalog
    assert [item["id"] for item in catalog["objects"]] == ["two"]
    assert service.reference_path.read_bytes() == source_before


def test_state_normalization_deduplicates_current_tombstones_without_mutating_input(service):
    state = {"version": 1, "labels": {"two": "  Second  "},
             "deleted_builtin_ids": ["one", "historical", "one"]}
    before = copy.deepcopy(state)
    service._save_reference_state(state)
    assert state == before
    assert service._reference_state() == {"version": 1, "labels": {"two": "Second"}, "deleted_builtin_ids": ["one"]}


@pytest.mark.parametrize("change", [
    {"version": True}, {"version": 2}, {"labels": []}, {"deleted_builtin_ids": {}},
    {"labels": {"one": "bad\x00name"}}, {"labels": {"one": "x" * 201}},
    {"labels": {f"item_{index}": "Label" for index in range(257)}},
    {"deleted_builtin_ids": [True]}, {"deleted_builtin_ids": [" "]},
    {"deleted_builtin_ids": ["x" * 129]}, {"deleted_builtin_ids": ["one"] * 257},
])
def test_invalid_state_is_rejected_before_directory_creation_or_publication(service, change, monkeypatch):
    state = {"version": 1, "labels": {}, "deleted_builtin_ids": []}
    state.update(change)
    writes = []
    monkeypatch.setattr(service, "_replace_json", lambda *args: writes.append(args))
    with pytest.raises(ValueError):
        service._save_reference_state(state)
    assert writes == []
    assert not service.calibration_dir.exists()


def test_invalid_state_preserves_existing_override_bytes(service):
    service.rename_reference("one", "First")
    path = service.calibration_dir / ".reference-overrides.json"
    before = path.read_bytes()
    state = service._reference_state()
    state["labels"]["one"] = ""
    with pytest.raises(ValueError):
        service._save_reference_state(state)
    assert path.read_bytes() == before
    assert service.reference("one")[0]["label"] == "First"


@pytest.mark.parametrize("entry", ["calibration-root", "reference-objects"])
def test_direct_directory_alias_is_rejected_without_deleting_external_records(service, tmp_path, monkeypatch, entry):
    external = tmp_path / "external"
    external.mkdir()
    if entry == "calibration-root":
        records = external / "reference_objects"
        records.mkdir()
        alias = service.calibration_dir
        alias.symlink_to(external, target_is_directory=True)
    else:
        service.calibration_dir.mkdir()
        records = external
        alias = service.calibration_dir / "reference_objects"
        alias.symlink_to(external, target_is_directory=True)
    imported = records / "import.json"
    imported.write_text(json.dumps({"version": 1, "objects": {
        "custom": {"wavelengths": [400, 600, 800], "intensity": [1, 5, 2]},
    }}))
    before = imported.read_bytes()
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path: False if path == alias else original(path))
    with pytest.raises(ValueError, match="ссылкой"):
        service.delete_reference("custom")
    with pytest.raises(ValueError, match="ссылкой"):
        service.import_references(json.dumps({"new": {"wavelengths": [400, 600, 800], "intensity": [1, 5, 2]}}).encode(), "new.json")
    assert imported.read_bytes() == before
    assert not (external / ".reference-overrides.json").exists()


def test_parent_directory_alias_remains_supported(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    alias = tmp_path / "parent-alias"
    alias.symlink_to(parent, target_is_directory=True)
    source = tmp_path / "calib.json"
    source.write_text(json.dumps({"one": {"wavelengths": [400, 600, 800], "intensity": [1, 5, 2]}}))
    service = CalibrationService(source, alias / "calibration")
    service.rename_reference("one", "Renamed")
    assert (parent / "calibration" / ".reference-overrides.json").is_file()
    assert service.reference("one")[0]["label"] == "Renamed"
