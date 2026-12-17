from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from services.dark_current.store import DarkCurrentStore, normalize_capture_settings


def _settings(bits=16, exposure=100, gain=0, **updates):
    return {"camera_serial": "serial-123", "mode": "4x3@10", "video_width": 4,
            "video_height": 3, "bits_per_pixel": bits, "binning": {"horizontal": 1, "vertical": 1},
            "sensor_roi": None, "exposure_us": exposure, "gain_db": gain, **updates}


def _profile(store, *, bits=16, points=((100, 0), (100, 4), (300, 0), (300, 4))):
    profile_id = store.create("Закрытый объектив", "serial-123", "Camera model", {"frame_count": 5})
    pattern = np.arange(12, dtype=np.float32).reshape(3, 4) / 16
    for exposure, gain in points:
        mean = pattern + exposure / 100 + gain / 4
        store.add_entry(profile_id, mean, _settings(bits, exposure, gain), 5)
    info = store.complete(profile_id, ["Temperature was not measured"])
    return profile_id, pattern, info


@pytest.mark.parametrize("bits", [8, 16])
def test_complete_restart_exact_bilinear_and_edge_coverage(tmp_path, bits):
    store = DarkCurrentStore(tmp_path / "dark")
    profile_id, pattern, info = _profile(store, bits=bits)
    assert info["configuration_count"] == 4
    assert info["ranges"] == {"exposure_us": [100, 300], "gain_db": [0, 4]}
    assert info["pixel_formats"] == [f"mono{bits}"]
    assert info["frame_count"] == 20 and info["bytes"] > 0
    store = DarkCurrentStore(tmp_path / "dark")
    assert store.list_profiles()[0]["id"] == profile_id
    exact, diagnostics = store.lookup(profile_id, _settings(bits, 100, 0))
    np.testing.assert_array_equal(exact, pattern + 1)
    assert exact.dtype == np.float32 and diagnostics["method"] == "exact"
    exact[:] = 99
    interpolated, diagnostics = store.lookup(profile_id, _settings(bits, 150, 1))
    np.testing.assert_array_equal(interpolated, pattern + 1.75)
    assert diagnostics["method"] == "bilinear"
    assert sum(entry["weight"] for entry in diagnostics["entries"]) == 1
    edge, _ = store.lookup(profile_id, _settings(bits, 200, 0))
    np.testing.assert_array_equal(edge, pattern + 2)
    assert len(store.list_profiles()[0]["entries"]) == 4


def test_preview_aliases_and_actual_fps_diagnostics(tmp_path):
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("Preview", "serial-123", "Camera", {})
    preview = {"camera_serial": "serial-123", "mode": "4x3@10.0", "frame_width": 4,
               "frame_height": 3, "pixel_format": "Mono16", "bit_depth": 16,
               "binning": {"horizontal": 1, "vertical": 1}, "roi": None,
               "exposure_us": 100, "gain_db": 0, "fps": 9.98}
    store.add_entry(profile_id, np.full((3, 4), 2.125, np.float32), preview, 8)
    store.complete(profile_id, [])
    native, _ = store.lookup(profile_id, _settings(fps=10.01))
    assert np.all(native == 2.125)
    native, _ = store.lookup(profile_id, _settings(sensor_roi={"offset_x": 0, "offset_y": 0,
                                                             "width": 4, "height": 3}))
    assert np.all(native == 2.125)


def test_configured_frame_rate_survives_restart_without_changing_requested_mode(tmp_path):
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("Cadence", "serial-123", "Camera", {})
    settings = _settings(mode="4x3@60", frame_rate=40.)
    store.add_entry(profile_id, np.full((3, 4), 2.125, np.float32), settings, 8)
    store.complete(profile_id, [])
    store = DarkCurrentStore(tmp_path)
    entry = store.list_profiles()[0]["entries"][0]
    assert entry["frame_rate"] == 40
    assert entry["settings"]["mode"] == "4x3@60"
    native, _ = store.lookup(profile_id, _settings(mode="4x3@60"))
    assert np.all(native == 2.125)


@pytest.mark.parametrize("rate", [True, 0, -1, float("inf"), float("nan"), "40"])
def test_invalid_configured_frame_rate_rejected_before_saving(tmp_path, rate):
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("Cadence", "serial-123", "Camera", {})
    with pytest.raises(ValueError, match="частота кадров"):
        store.add_entry(profile_id, np.zeros((3, 4), np.float32), _settings(frame_rate=rate), 8)
    assert not list(tmp_path.rglob("*.npz"))


@pytest.mark.parametrize("updates", [
    {"camera_serial": "another"}, {"mode": "4x3@15"}, {"mode": "8x6@10"},
    {"binning": {"horizontal": 2, "vertical": 1}},
    {"sensor_roi": {"offset_x": 2, "offset_y": 0, "width": 4, "height": 3}},
    {"bits_per_pixel": 8}, {"video_width": 3}, {"video_height": 2},
    {"exposure_us": 99}, {"exposure_us": 301}, {"gain_db": -1}, {"gain_db": 5},
    {"parameter_readback": {"exposure_us": False, "gain_db": True}},
])
def test_incompatible_or_outside_never_falls_back(tmp_path, updates):
    store = DarkCurrentStore(tmp_path)
    profile_id, _, _ = _profile(store)
    with pytest.raises(ValueError):
        store.lookup(profile_id, _settings(**updates))


@pytest.mark.parametrize("field", ["camera_serial", "mode", "sensor_roi", "binning",
                                  "video_width", "video_height", "bits_per_pixel", "exposure_us", "gain_db"])
def test_missing_recording_metadata_rejected(tmp_path, field):
    store = DarkCurrentStore(tmp_path)
    profile_id, _, _ = _profile(store)
    settings = _settings()
    del settings[field]
    with pytest.raises(ValueError):
        store.lookup(profile_id, settings)


def test_missing_rectangle_corner_rejected_but_exact_still_usable(tmp_path):
    store = DarkCurrentStore(tmp_path)
    profile_id, _, _ = _profile(store, points=((100, 0), (100, 4), (300, 0)))
    store.lookup(profile_id, _settings(exposure=100, gain=4))
    with pytest.raises(ValueError, match="углы"):
        store.lookup(profile_id, _settings(exposure=200, gain=2))


def test_staging_hidden_abort_and_immutable_mean(tmp_path):
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("../display only", "serial-123", "Camera", {})
    mean = np.full((3, 4), 2.25, np.float32)
    store.add_entry(profile_id, mean, _settings(), 8)
    mean[:] = 77
    assert store.list_profiles() == []
    with pytest.raises(KeyError):
        store.lookup(profile_id, _settings())
    store.complete(profile_id, [])
    native, _ = store.lookup(profile_id, _settings())
    assert np.all(native == 2.25)
    unfinished = store.create("Abort", "serial-123", "Camera", {})
    store.abort(unfinished)
    store.abort(unfinished)
    assert not (tmp_path / f".staging-{unfinished}").exists()
    assert len(store.list_profiles()) == 1


def test_invalid_create_does_not_create_directory(tmp_path):
    root = tmp_path / "new"
    store = DarkCurrentStore(root)
    with pytest.raises(ValueError):
        store.create("Valid", "serial", "Camera", {"large": "x" * 65536})
    assert not root.exists()


def test_entry_write_failure_has_no_partial_metadata_or_payload(tmp_path, monkeypatch):
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("Failure", "serial-123", "Camera", {})
    store.add_entry(profile_id, np.ones((3, 4), np.float32), _settings(), 8)
    directory = tmp_path / f".staging-{profile_id}"
    before = {p.name: p.read_bytes() for p in directory.iterdir()}
    def fail(*args):
        raise OSError("disk full")
    monkeypatch.setattr(store, "_write", fail)
    with pytest.raises(OSError, match="disk full"):
        store.add_entry(profile_id, np.ones((3, 4), np.float32), _settings(exposure=200), 8)
    assert before == {p.name: p.read_bytes() for p in directory.iterdir()}
    assert store.list_profiles() == []


def test_complete_publication_failure_hidden_and_abortable(tmp_path, monkeypatch):
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("Failure", "serial-123", "Camera", {})
    store.add_entry(profile_id, np.ones((3, 4), np.float32), _settings(), 8)
    def fail(*args):
        raise OSError("rename failed")
    monkeypatch.setattr(Path, "rename", fail)
    with pytest.raises(OSError, match="rename failed"):
        store.complete(profile_id, [])
    assert store.list_profiles() == []
    assert not (tmp_path / profile_id).exists()
    store.abort(profile_id)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("mean", [np.full((3, 4), np.nan), np.full((3, 4), -1),
                                  np.full((3, 4), 65536), np.ones((2, 4)),
                                  np.full((3, 4), True), np.array([[object()]])])
def test_invalid_native_means_cannot_publish(tmp_path, mean):
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("Invalid", "serial-123", "Camera", {})
    with pytest.raises(ValueError):
        store.add_entry(profile_id, mean, _settings(), 8)
    with pytest.raises(ValueError, match="без измерений"):
        store.complete(profile_id, [])
    assert store.list_profiles() == []
    assert list((tmp_path / f".staging-{profile_id}").iterdir()) == [tmp_path / f".staging-{profile_id}" / "profile.json"]


def test_rename_stable_id_delete_scoped_and_traversal_rejected(tmp_path):
    store = DarkCurrentStore(tmp_path / "dark")
    profile_id, _, _ = _profile(store)
    other = tmp_path / "scan.raw"
    other.write_bytes(b"source recording")
    assert store.rename(profile_id, "New label")["id"] == profile_id
    assert DarkCurrentStore(tmp_path / "dark").list_profiles()[0]["name"] == "New label"
    for invalid in ("..", "../scan.raw", "recorded", "dark_bad"):
        with pytest.raises(ValueError):
            store.delete(invalid)
    store.delete(profile_id)
    assert other.read_bytes() == b"source recording"
    assert store.list_profiles() == []
    with pytest.raises(KeyError):
        store.delete(profile_id)


def test_symlinks_rejected_without_touching_external_data(tmp_path):
    external = tmp_path / "external"
    external.mkdir()
    root = tmp_path / "linked"
    root.symlink_to(external, target_is_directory=True)
    with pytest.raises(ValueError, match="ссылк"):
        DarkCurrentStore(root).create("Unsafe", "serial", "Camera", {})
    store = DarkCurrentStore(tmp_path / "safe")
    profile_id, _, _ = _profile(store)
    target = external / "keep.txt"
    target.write_text("keep")
    (store.root / profile_id / "external-link").symlink_to(target)
    with pytest.raises(ValueError, match="ссылк"):
        store.delete(profile_id)
    assert target.read_text() == "keep"


def test_corrupt_and_oversized_array_rejected_before_numpy_allocation(tmp_path, monkeypatch):
    store = DarkCurrentStore(tmp_path)
    profile_id, _, _ = _profile(store, points=((100, 0),))
    directory = tmp_path / profile_id
    profile = json.loads((directory / "profile.json").read_text(encoding="utf-8"))
    entry = profile["entries"][0]
    payload = directory / entry["file"]
    with payload.open("wb") as stream:
        np.savez_compressed(stream, mean=np.ones((300, 400), np.float32))
    entry.update(size_bytes=payload.stat().st_size, sha256=hashlib.sha256(payload.read_bytes()).hexdigest())
    (directory / "profile.json").write_text(json.dumps(profile))
    def forbidden(*args, **kwargs):
        pytest.fail("untrusted header must be rejected before np.load")
    monkeypatch.setattr(np, "load", forbidden)
    with pytest.raises(ValueError, match="размер"):
        store.lookup(profile_id, _settings())


@pytest.mark.parametrize("updates", [{"bits_per_pixel": True}, {"bits_per_pixel": 8.0},
                                      {"gain_db": True}, {"exposure_us": float("inf")},
                                      {"pixel_format": {}}, {"mode": "not a mode"},
                                      {"parameter_readback": {"exposure_us": True}}])
def test_invalid_settings_are_user_facing_value_errors(updates):
    with pytest.raises(ValueError):
        normalize_capture_settings(_settings(**updates))


def test_name_limit_and_uncompressed_grid_bound_before_publication(tmp_path, monkeypatch):
    from services.dark_current import store as store_module
    store = DarkCurrentStore(tmp_path)
    profile_id = store.create("Я" * 200, "serial-123", "Camera", {})
    store.add_entry(profile_id, np.zeros((3, 4), np.float32), _settings(), 8)
    before = (tmp_path / f".staging-{profile_id}" / "profile.json").read_bytes()
    monkeypatch.setattr(store_module, "MAX_PROFILE_BYTES", 70)
    with pytest.raises(ValueError, match="уменьшите сетку"):
        store.add_entry(profile_id, np.zeros((3, 4), np.float32), _settings(exposure=200), 8)
    assert (tmp_path / f".staging-{profile_id}" / "profile.json").read_bytes() == before
    with pytest.raises(ValueError):
        store.create("Я" * 201, "serial-123", "Camera", {})


def test_parameter_ranges_match_geometry_without_including_other_modes(tmp_path):
    store = DarkCurrentStore(tmp_path)
    profile = store.create('Ranges', 'serial-123', 'Camera', {})
    for exposure, gain, mode in [(100, 0, '4x3@10'), (300, 4, '4x3@10'), (900, 20, '4x3@40')]:
        store.add_entry(profile, np.zeros((3, 4), np.float32), _settings(exposure=exposure, gain=gain, mode=mode), 8)
    store.complete(profile, [])
    assert store.parameter_ranges(profile, _settings(exposure=1, gain=99)) == dict(exposure_us=[100, 300], gain_db=[0, 4])
    with pytest.raises(ValueError):
        store.parameter_ranges(profile, _settings(camera_serial='other'))
    with pytest.raises(ValueError):
        store.parameter_ranges(profile, _settings(mode='4x3@60'))
