import pytest

from services.calibration.geometry import profile_path, validate_geometry, validate_recorded_geometry


def profile():
    return {"version": 1, "result": {
        "frame_width": 1024, "frame_height": 768,
        "geometry": {"binning": {"horizontal": 2, "vertical": 2},
                     "roi": {"offset_x": 0, "offset_y": 0, "width": 1024, "height": 768}},
    }}


def test_full_frame_old_recording_can_use_new_profile():
    validate_recorded_geometry(profile(), {
        "video_width": 1024, "video_height": 768,
        "mode": "2048x1536@120", "binning": {"horizontal": 2, "vertical": 2},
    })


@pytest.mark.parametrize("width,height,binning,roi", [
    (1024, 768, {"horizontal": 1, "vertical": 1}, None),
    (1024, 767, {"horizontal": 2, "vertical": 2}, None),
    (1024, 768, {"horizontal": 2, "vertical": 2}, {"offset_y": 10}),
])
def test_pixel_geometry_mismatch_rejected(width, height, binning, roi):
    with pytest.raises(ValueError, match="Геометрия"):
        validate_geometry(profile(), width, height, binning, roi)


def test_old_cropped_recording_has_unknown_origin():
    with pytest.raises(ValueError, match="смещения"):
        validate_recorded_geometry(profile(), {
            "video_width": 1024, "video_height": 120, "mode": "2048x1536@60",
            "binning": {"horizontal": 2, "vertical": 2},
        })


@pytest.mark.parametrize("name", ["../other", "a/b", "/tmp/x", "", "recorded.json"])
def test_profile_directory_traversal_rejected(tmp_path, name):
    with pytest.raises(ValueError):
        profile_path(tmp_path, name)


def test_profile_symlink_escape_rejected(tmp_path):
    root = tmp_path / "profiles"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="вне каталога"):
        profile_path(root, "escape")
