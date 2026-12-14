from types import SimpleNamespace

import numpy as np
import pytest

from services.hsi.color import synthesize_rgb


def test_simplified_preview_preserves_legacy_channel_order_and_global_scale():
    data = np.array([[[0, 1, 2, 3, 4, 5, 6], [10, 11, 12, 13, 14, 15, 16]]], dtype=np.uint16)
    cube = SimpleNamespace(data=data, wavelengths=[450, 500, 525, 550, 600, 650, 700])
    np.testing.assert_array_equal(
        synthesize_rgb(cube),
        np.array([[[0, 36, 72], [182, 218, 255]]], dtype=np.uint8),
    )


def test_simplified_preview_selects_first_band_above_each_threshold():
    cube = SimpleNamespace(
        data=np.array([[[900, 0, 900, 10, 900, 20]]], dtype=np.uint16),
        wavelengths=[490, 505, 541, 561, 645, 660],
    )
    np.testing.assert_array_equal(synthesize_rgb(cube), [[[0, 127, 255]]])


@pytest.mark.parametrize("dtype", [np.uint8, np.uint16, np.float32, np.float64])
def test_simplified_preview_matches_installed_hs_for_nonconstant_cubes(dtype):
    # An optional migration check; the shipped application does not import hs.
    legacy = pytest.importorskip("hs.core.hs_image").hsi2rgb
    data = np.random.default_rng(12).integers(0, 220, size=(4, 5, 8)).astype(dtype)
    cube = SimpleNamespace(data=data, wavelengths=[420, 495, 500, 515, 552, 600, 660, 720])
    np.testing.assert_array_equal(synthesize_rgb(cube), legacy(cube))


def test_constant_spectra_produce_black_without_dividing_by_zero():
    cube = SimpleNamespace(data=np.full((2, 3, 3), 17, dtype=np.uint16), wavelengths=[500, 550, 650])
    with np.errstate(all="raise"):
        result = synthesize_rgb(cube)
    np.testing.assert_array_equal(result, np.zeros((2, 3, 3), dtype=np.uint8))


@pytest.mark.parametrize("wavelengths,match", [
    ([500, 550], "one wavelength"),
    ([500, 550, 600], "650 nm"),
    ([550, 500, 650], "sorted"),
    ([500, float("nan"), 650], "finite"),
])
def test_invalid_wavelength_metadata_has_actionable_error(wavelengths, match):
    cube = SimpleNamespace(data=np.zeros((1, 1, 3)), wavelengths=wavelengths)
    with pytest.raises(ValueError, match=match):
        synthesize_rgb(cube)


def test_nonfinite_selected_values_are_rejected():
    cube = SimpleNamespace(data=np.array([[[0.0, np.inf, 1.0]]]), wavelengths=[500, 550, 650])
    with pytest.raises(ValueError, match="non-finite"):
        synthesize_rgb(cube)
