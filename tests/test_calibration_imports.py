from __future__ import annotations

import copy
import json
import sys
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
from types import ModuleType

import pytest

from services.calibration.catalog import MAX_REFERENCE_POINTS, MAX_REFERENCE_UPLOAD_BYTES
from services.calibration.service import CalibrationService


def spectrum(**changes):
    value = {"wavelengths": [400, 500, 600], "intensity": [10, 20, 15]}
    value.update(changes)
    return value


def encoded(objects):
    return json.dumps(objects, ensure_ascii=False).encode("utf-8")


@pytest.fixture
def service(tmp_path):
    path = tmp_path / "calib.json"
    path.write_bytes(encoded({"Spectralon": spectrum(), "other": spectrum(intensity=[1, 3, 2])}))
    return CalibrationService(path, tmp_path / "calibration")


def measurement():
    return {"intensity": [10, 20, 30, 80, 100, 70, 30, 10],
            "frame_width": 8, "frame_height": 8, "bit_depth": 16, "frame_count": 8,
            "region": {"x_start": 2, "x_end": 6, "y_start": 1, "y_end": 7},
            "settings": {"mode": "16x16@60", "pixel_format": "mono16",
                         "binning": {"horizontal": 2, "vertical": 2}, "roi": None,
                         "exposure_us": 15000, "gain_db": 3},
            "saturated_fraction": 0.0, "sampled_at": "2026-10-09T12:00:00+00:00",
            "camera_serial": "02524135"}


@pytest.fixture
def deterministic_fit(monkeypatch):
    # These tests cover reference/session integrity; numerical fits have their own suite.
    module = ModuleType("services.calibration.solver")

    def solve(measurements, references, minimum, maximum, channels, direction="auto", *, model="auto", use_derivative=True):
        assert {item["object_id"] for item in measurements} <= {item["id"] for item in references}
        return {"frame_width": 8, "frame_height": 8, "roi_y_start": 1, "roi_y_end": 7,
                "wavelengths_nm": [400, 500, 600], "spectral_sampling_rows": [1, 3.5, 6],
                "geometry": copy.deepcopy(measurements[0]["settings"]), "method": "test-linear",
                "warnings": [], "object_fits": []}

    module.solve_calibration = solve
    monkeypatch.setitem(sys.modules, "services.calibration.solver", module)


def add(service, object_id="Spectralon"):
    reference, revision = service.reference(object_id)
    return service.add_measurement(object_id, revision, measurement(),
                                   object_reference_revision=reference["revision"])


def test_multiple_utf8_objects_persist_without_modifying_builtin_file(service):
    original = service.reference_path.read_bytes()
    before = service.references()
    payload = {"мой объект": spectrum(label="Мой эталон"), "another": spectrum(intensity=[1, 3, 2])}
    imported = service.import_references(encoded(payload), "мои эталоны.json")
    assert imported["revision"] != before["revision"]
    assert imported["imported_ids"] == ["мой объект", "another"]
    assert {item["id"] for item in imported["objects"]} == {"Spectralon", "other", *payload}
    assert service.reference_path.read_bytes() == original
    recreated = CalibrationService(service.reference_path, service.calibration_dir)
    assert recreated.references() == {key: imported[key] for key in ("revision", "objects")}
    reference, revision = recreated.reference("мой объект")
    assert revision == imported["revision"]
    assert reference["label"] == "Мой эталон"
    assert reference["source_filename"] == "мои эталоны.json"
    assert reference["wavelengths_nm"] == [400, 500, 600]


def test_filename_is_only_display_metadata_and_id_is_not_a_path(service):
    service.import_references(encoded({"../../custom": spectrum()}), "../../outside.json")
    directory = service.calibration_dir / "reference_objects"
    paths = list(directory.iterdir())
    assert len(paths) == 1 and paths[0].suffix == ".json" and len(paths[0].stem) == 32
    assert not (service.reference_path.parent / "outside.json").exists()
    assert service.reference("../../custom")[0]["source_filename"] == "outside.json"


def test_windows_utf8_bom_json_is_accepted(service):
    payload = b"\xef\xbb\xbf" + encoded({"new": spectrum(label="Новый эталон")})
    assert service.import_references(payload, "windows.json")["imported_ids"] == ["new"]


def test_malformed_json_reports_line_in_russian(service):
    with pytest.raises(ValueError, match="Некорректный JSON, строка 2"):
        service.import_references(b'{\n"new": }', "malformed.json")


@pytest.mark.parametrize("existing", ["Spectralon", "imported"])
def test_conflict_rejects_entire_import(service, existing):
    if existing == "imported":
        service.import_references(encoded({existing: spectrum()}), "first.json")
    before = service.references()
    directory = service.calibration_dir / "reference_objects"
    files = set(directory.glob("*.json"))
    with pytest.raises(ValueError, match="уже существует"):
        service.import_references(encoded({"new": spectrum(), existing: spectrum()}), "conflict.json")
    assert service.references() == before
    assert set(directory.glob("*.json")) == files


@pytest.mark.parametrize("content", [
    b"", b"\xff", b"{", b"[]", b"{}", b"null", b"{\"x\":[]}",
    b'{"x":{"wavelengths":[400,500,600],"intensity":[1,2,3]},"x":{}}',
    b'{"x":{"wavelengths":[400,500,600],"intensity":[1,2,3],"intensity":[3,2,1]}}',
    encoded({"": spectrum()}), encoded({"x" * 129: spectrum()}),
    encoded({"x": spectrum(label=False)}), encoded({"x": spectrum(label=" ")}),
    encoded({"x": spectrum(label="x" * 201)}),
    encoded({"x": spectrum(wavelengths=[0, 500, 600])}),
    encoded({"x": spectrum(wavelengths=[-1, 500, 600])}),
    encoded({"x": spectrum(wavelengths=[400, 500, 100001])}),
    encoded({"x": spectrum(wavelengths=[400, 400, 600])}),
    encoded({"x": spectrum(wavelengths=[600, 500, 400])}),
    encoded({"x": spectrum(wavelengths=[400, 500])}),
    encoded({"x": spectrum(intensity=[1, 2])}),
    encoded({"x": spectrum(intensity=[1, 1, 1])}),
    encoded({"x": spectrum(intensity=[1, True, 3])}),
    encoded({"x": spectrum(intensity=[1, float("nan"), 3])}),
    encoded({"x": spectrum(intensity=[1, float("inf"), 3])}),
    encoded({"x": spectrum(wavelengths=[400, float("nan"), 600])}),
    encoded({"x": spectrum(intensity=[1, 10 ** 400, 3])}),
    b"[" * 2000 + b"0" + b"]" * 2000,
    b" " * (MAX_REFERENCE_UPLOAD_BYTES + 1),
    encoded({str(index): spectrum() for index in range(65)}),
    encoded({"x": spectrum(wavelengths=list(range(1, MAX_REFERENCE_POINTS + 2)),
                           intensity=list(range(MAX_REFERENCE_POINTS + 1)))}),
])
def test_invalid_import_has_no_side_effects(service, content):
    before = service.references()
    with pytest.raises(ValueError):
        service.import_references(content, "bad.json")
    assert service.references() == before
    assert not service.calibration_dir.exists()


def test_bad_object_in_multiobject_import_prevents_all_records(service):
    with pytest.raises(ValueError):
        service.import_references(encoded({"valid": spectrum(), "invalid": spectrum(intensity=[0, 0, 0])}), "bad.json")
    assert {item["id"] for item in service.references()["objects"]} == {"Spectralon", "other"}
    assert not service.calibration_dir.exists()


def test_total_points_per_import_is_bounded_before_persistence(service):
    dense = spectrum(wavelengths=list(range(1, 14001)), intensity=list(range(14000)))
    with pytest.raises(ValueError, match="спектральных точек"):
        service.import_references(encoded({str(index): dense for index in range(5)}), "too-many-points.json")
    assert not service.calibration_dir.exists()


def test_merged_catalog_limit_rejects_whole_addition(service):
    service.import_references(encoded({f"first-{index}": spectrum() for index in range(64)}), "first.json")
    service.import_references(encoded({f"second-{index}": spectrum() for index in range(62)}), "second.json")
    before = service.references()
    assert len(before["objects"]) == 128
    with pytest.raises(ValueError, match="предел каталога"):
        service.import_references(encoded({"too-many": spectrum()}), "too-many.json")
    assert service.references() == before
    assert len(list((service.calibration_dir / "reference_objects").glob("*.json"))) == 2


def test_reference_storage_symlink_is_rejected(service, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    service.calibration_dir.mkdir()
    (service.calibration_dir / "reference_objects").symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(ValueError, match="символической ссылкой"):
        service.import_references(encoded({"new": spectrum()}), "new.json")
    assert not list(elsewhere.iterdir())


def test_atomic_publish_failure_cleans_temporary_and_preserves_catalog(service, monkeypatch):
    before = service.references()

    def fail(*args):
        raise OSError("disk error")

    monkeypatch.setattr("services.calibration.service.os.link", fail)
    with pytest.raises(OSError, match="disk error"):
        service.import_references(encoded({"new": spectrum()}), "new.json")
    assert service.references() == before
    assert not list((service.calibration_dir / "reference_objects").iterdir())


def test_generated_storage_name_collision_never_overwrites_record(service, monkeypatch):
    monkeypatch.setattr("services.calibration.service.uuid.uuid4", lambda: SimpleNamespace(hex="a" * 32))
    first = service.import_references(encoded({"first": spectrum()}), "first.json")
    path = service.calibration_dir / "reference_objects" / ("a" * 32 + ".json")
    before = path.read_bytes()
    with pytest.raises(ValueError, match="уникальный файл"):
        service.import_references(encoded({"second": spectrum()}), "second.json")
    assert path.read_bytes() == before
    assert service.references() == {key: first[key] for key in ("revision", "objects")}
    assert list(path.parent.iterdir()) == [path]


def test_concurrent_conflicting_imports_publish_one_complete_file(service):
    def import_batch(unique):
        try:
            return service.import_references(encoded({"shared": spectrum(), unique: spectrum()}), "batch.json")
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(import_batch, ["first", "second"]))
    assert sum(item is not None for item in outcomes) == 1
    ids = {item["id"] for item in service.references()["objects"]}
    assert "shared" in ids and len(ids) == 4
    assert ("first" in ids) != ("second" in ids)
    assert len(list((service.calibration_dir / "reference_objects").glob("*.json"))) == 1


def test_additive_import_keeps_existing_measurement_fit_and_save_valid(service, deterministic_fit):
    measured = add(service)
    fitted = service.solve([measured["measurement_id"]], 400, 600, 3)
    reference = service.reference("Spectralon")[0]
    service.import_references(encoded({"new": spectrum()}), "new.json")
    assert service.references()["revision"] != measured["reference_revision"]
    solved = service.solve([measured["measurement_id"]], 400, 600, 3)
    assert solved["object_reference_revisions"] == {"Spectralon": reference["revision"]}
    profile = service.save("Снимок до импорта", fitted["result_id"])
    assert profile["provenance"]["reference_objects"] == [reference]
    assert profile["provenance"]["object_reference_revisions"] == {"Spectralon": reference["revision"]}


def test_per_object_capture_revision_allows_additive_import_but_legacy_revision_rejects(service):
    reference, revision = service.reference("Spectralon")
    service.import_references(encoded({"new": spectrum()}), "new.json")
    captured = service.add_measurement("Spectralon", revision, measurement(), reference["revision"])
    assert captured["object_reference_revision"] == reference["revision"]
    with pytest.raises(ValueError, match="изменился"):
        service.add_measurement("Spectralon", revision, measurement())


def test_imported_reference_is_usable_after_restart(service, deterministic_fit):
    service.import_references(encoded({"new": spectrum(label="Новый")}), "new.json")
    recreated = CalibrationService(service.reference_path, service.calibration_dir)
    measured = add(recreated, "new")
    result = recreated.solve([measured["measurement_id"]], 400, 600, 3)
    assert result["provenance"]["reference_objects"][0]["id"] == "new"
    assert recreated.save("Импортированный эталон", result["result_id"])["result"]["measurement_ids"] == [measured["measurement_id"]]


@pytest.mark.parametrize("storage", ["builtin", "imported"])
def test_actual_selected_reference_change_rejects_capture_solve_and_save(service, deterministic_fit, storage):
    if storage == "imported":
        service.import_references(encoded({"new": spectrum()}), "new.json")
    object_id = "new" if storage == "imported" else "Spectralon"
    reference, revision = service.reference(object_id)
    measured = add(service, object_id)
    result = service.solve([measured["measurement_id"]], 400, 600, 3)
    path = next((service.calibration_dir / "reference_objects").glob("*.json")) if storage == "imported" else service.reference_path
    payload = json.loads(path.read_text(encoding="utf-8"))
    objects = payload["objects"] if storage == "imported" else payload
    objects[object_id]["intensity"][1] += 1
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="изменился"):
        service.add_measurement(object_id, revision, measurement(), reference["revision"])
    with pytest.raises(ValueError, match="изменились"):
        service.solve([measured["measurement_id"]], 400, 600, 3)
    with pytest.raises(ValueError, match="изменились"):
        service.save("Изменённый эталон", result["result_id"])


def test_unrelated_reference_change_preserves_used_object_and_provenance(service, deterministic_fit):
    measured = add(service)
    result = service.solve([measured["measurement_id"]], 400, 600, 3)
    snapshot = copy.deepcopy(result["provenance"]["reference_objects"])
    payload = json.loads(service.reference_path.read_text())
    payload["other"]["intensity"][1] += 1
    service.reference_path.write_text(json.dumps(payload))
    service.solve([measured["measurement_id"]], 400, 600, 3)
    result["provenance"]["reference_objects"][0]["intensity"][1] = -999
    assert service.save("Снимок эталона", result["result_id"])["provenance"]["reference_objects"] == snapshot


def test_legacy_measurement_and_result_keep_global_revision_guard(service, deterministic_fit):
    measured = add(service)
    result = service.solve([measured["measurement_id"]], 400, 600, 3)
    service._measurements[measured["measurement_id"]].pop("object_reference_revision")
    service._results[result["result_id"]].pop("object_reference_revisions")
    service.import_references(encoded({"new": spectrum()}), "new.json")
    with pytest.raises(ValueError, match="изменились"):
        service.solve([measured["measurement_id"]], 400, 600, 3)
    with pytest.raises(ValueError, match="изменились"):
        service.save("Старый снимок", result["result_id"])
