""""auto" must pick this rig's laser calibration over main's built-in profiles."""
from __future__ import annotations

import pytest

from services.calibration.device_import import resolve_profile_id


def test_auto_prefers_laser_calibrated_profile(tmp_path):
    from tests.test_spectral_calibration import RIG

    (tmp_path / "default").mkdir()
    RIG.save(tmp_path / "default")
    assert resolve_profile_id(tmp_path, "auto", 1, 1) == "default"
    assert resolve_profile_id(tmp_path, "auto", 1, 2) == "default"  # any binning


def test_auto_falls_back_to_builtin_profiles(tmp_path):
    assert resolve_profile_id(tmp_path, "auto", 2, 2) == "default_2x2"
    with pytest.raises(ValueError):
        resolve_profile_id(tmp_path, "auto", 1, 2)


def test_named_profile_is_kept(tmp_path):
    assert resolve_profile_id(tmp_path, "my-profile", 1, 1) == "my-profile"


def test_laser_calibration_is_bound_to_its_camera(tmp_path):
    import dataclasses

    from tests.test_spectral_calibration import RIG

    (tmp_path / "default").mkdir()
    dataclasses.replace(RIG, camera_serial="47221067").save(tmp_path / "default")
    assert resolve_profile_id(tmp_path, "auto", 1, 1, camera_serial="47221067") == "default"
    # Another camera, or an unknown one, gets the built-in profile.
    assert resolve_profile_id(tmp_path, "auto", 1, 1, camera_serial="02524135") == "default_1x1"
    assert resolve_profile_id(tmp_path, "auto", 1, 1) == "default_1x1"
