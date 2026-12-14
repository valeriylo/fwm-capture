import hashlib
import json
from pathlib import Path

import pytest

from services.calibration.catalog import load_catalog


def _catalog(tmp_path, wavelengths=None, intensity=None):
    path = tmp_path / "calib.json"
    path.write_text(json.dumps({"Spectralon": {
        "wavelengths": wavelengths if wavelengths is not None else [400, 500, 600],
        "intensity": intensity if intensity is not None else [10, 20, 15],
    }}))
    return path


def test_catalog_preserves_ids_values_and_hash_without_writing(tmp_path):
    path = _catalog(tmp_path)
    before = path.read_bytes()
    catalog = load_catalog(path)
    assert path.read_bytes() == before
    assert catalog["revision"] == hashlib.sha256(before).hexdigest()
    object_revision = catalog["objects"][0].pop("revision")
    assert len(object_revision) == 64
    assert catalog["objects"] == [{"id": "Spectralon", "label": "Белый эталон (Spectralon)",
                                   "wavelengths_nm": [400.0, 500.0, 600.0], "intensity": [10.0, 20.0, 15.0]}]


def test_user_catalog_contains_two_valid_204_sample_references():
    catalog = load_catalog(Path(__file__).resolve().parents[1] / "calib.json")
    assert [item["id"] for item in catalog["objects"]] == ["Spectralon", "red_laser"]
    assert all(len(item["intensity"]) == len(item["wavelengths_nm"]) == 204 for item in catalog["objects"])


@pytest.mark.parametrize("wavelengths,intensity", [
    ([400, 400, 600], [1, 2, 3]), ([600, 500, 400], [1, 2, 3]),
    ([400, 500], [1, 2]), ([400, 500, 600], [1, 2]),
    ([400, 500, 600], [1, 1, 1]), ([400, float("nan"), 600], [1, 2, 3]),
    ([400, 500, 600], [1, float("inf"), 3]), ([400, 500, 600], [1, True, 3]),
])
def test_invalid_reference_spectra_are_rejected(tmp_path, wavelengths, intensity):
    with pytest.raises(ValueError):
        load_catalog(_catalog(tmp_path, wavelengths, intensity))


def test_catalog_revision_changes_when_reference_changes(tmp_path):
    path = _catalog(tmp_path)
    first = load_catalog(path)["revision"]
    path.write_text(path.read_text().replace("20", "21"))
    assert load_catalog(path)["revision"] != first


def test_object_revision_ignores_json_format_and_other_objects(tmp_path):
    path = _catalog(tmp_path)
    first = load_catalog(path)
    payload = json.loads(path.read_text())
    payload["other"] = {"wavelengths": [300, 400, 500], "intensity": [1, 4, 2]}
    path.write_text(json.dumps(payload, indent=2))
    second = load_catalog(path)
    assert second["revision"] != first["revision"]
    assert second["objects"][0]["revision"] == first["objects"][0]["revision"]


@pytest.mark.parametrize("change", ["label", "wavelength", "intensity"])
def test_object_revision_binds_label_and_spectrum(tmp_path, change):
    path = _catalog(tmp_path)
    first = load_catalog(path)["objects"][0]["revision"]
    payload = json.loads(path.read_text())
    if change == "label":
        payload["Spectralon"]["label"] = "Другой эталон"
    elif change == "wavelength":
        payload["Spectralon"]["wavelengths"][1] = 510
    else:
        payload["Spectralon"]["intensity"][1] = 21
    path.write_text(json.dumps(payload))
    assert load_catalog(path)["objects"][0]["revision"] != first
