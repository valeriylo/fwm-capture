"""Milestone 3: colour images from cubes (services/hsi/rgb.py, viewer modes)."""

from __future__ import annotations

import io
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from services.hsi import rgb
from services.hsi.viewer import band_to_png, hsi_to_info, synthesize_rgb_png
from shared.schemas.hsi import RgbSynthesisRequest

# The rig's grid: 125 bands, 402.6-996.4 nm.
WAVELENGTHS = np.linspace(402.63, 996.42, 125)


def _png(data: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(data)))


def _cube(spectrum_per_pixel, *, scale: float | None = 10_000):
    data = np.asarray(spectrum_per_pixel, dtype=np.float64)
    if scale:
        data = np.rint(data * scale).astype(np.uint16)
    metadata = {"reflectance_scale_factor": str(int(scale))} if scale else {}
    return SimpleNamespace(data=data, wavelengths=list(WAVELENGTHS), metadata=metadata)


def test_colour_matching_fit_follows_the_cie_1931_table():
    reference = {  # CIE 1931 2-degree x, y, z
        450: (0.3362, 0.0380, 1.7721),
        500: (0.0049, 0.3230, 0.2720),
        550: (0.4334, 0.9950, 0.0087),
        600: (1.0622, 0.6310, 0.0008),
        650: (0.2835, 0.1070, 0.0000),
    }
    np.testing.assert_allclose(rgb.cie_xyz(list(reference)), list(reference.values()), atol=0.012)


def test_natural_colour_keeps_white_neutral_and_grey_at_srgb_level():
    weights = rgb.natural_weights(WAVELENGTHS)
    np.testing.assert_allclose(np.ones(len(WAVELENGTHS)) @ weights, [1, 1, 1], atol=1e-9)
    grey = rgb.srgb_encode(0.18 * np.ones(len(WAVELENGTHS)) @ weights)
    np.testing.assert_array_equal(grey, [118, 118, 118])  # sRGB of 18 % grey

    # Uneven grids integrate by band width: white stays white.
    uneven = np.sort(np.concatenate([np.linspace(400, 600, 80), np.linspace(605, 1000, 20)]))
    np.testing.assert_allclose(np.ones(100) @ rgb.natural_weights(uneven), [1, 1, 1], atol=1e-9)


@pytest.mark.parametrize("band,channel", [((600, 700), 0), ((500, 570), 1), ((400, 480), 2)])
def test_natural_colour_puts_spectral_regions_in_the_right_channel(band, channel):
    spectrum = ((WAVELENGTHS >= band[0]) & (WAVELENGTHS <= band[1])).astype(float)
    colour = spectrum @ rgb.natural_weights(WAVELENGTHS)
    assert int(np.argmax(colour)) == channel  # red light is red: no R/B swap


def test_wavelength_channels_average_a_window_and_refuse_out_of_range():
    weights = rgb.wavelength_weights(WAVELENGTHS, [640, 550, 460], window_nm=10)
    np.testing.assert_allclose(weights.sum(axis=0), [1, 1, 1])
    used = WAVELENGTHS[weights[:, 0] > 0]
    assert used.min() >= 635 and used.max() <= 645 and len(used) == 2

    nearest = rgb.wavelength_weights(WAVELENGTHS, [640, 550, 460], window_nm=0)
    assert (nearest > 0).sum(axis=0).tolist() == [1, 1, 1]

    with pytest.raises(ValueError, match="1100 нм вне диапазона"):
        rgb.wavelength_weights(WAVELENGTHS, [1100, 550, 460])


def test_reflectance_cubes_use_a_fixed_scale_not_min_max():
    # Half the image is reflectance 0.5, half 0.25: min/max would stretch to 0..255.
    data = np.full((4, 6, len(WAVELENGTHS)), 0.5)
    data[:, 3:] = 0.25
    png = synthesize_rgb_png(_cube(data), RgbSynthesisRequest(mode="natural"))
    image = _png(png)
    np.testing.assert_allclose(image[0, 0], [188, 188, 188], atol=1)  # sRGB(0.5)
    np.testing.assert_allclose(image[0, 5], [137, 137, 137], atol=1)  # sRGB(0.25)

    brighter = _png(synthesize_rgb_png(_cube(data), RgbSynthesisRequest(mode="natural", brightness=2)))
    np.testing.assert_array_equal(brighter[0, 0], [255, 255, 255])


def test_raw_cubes_are_white_balanced_on_the_brightest_pixels():
    # A white panel under a reddish lamp: R channel counts 3x the B channel.
    lamp = np.interp(WAVELENGTHS, [400, 1000], [1000, 3000])
    data = np.tile(lamp, (40, 40, 1)) * 1.0
    data[:20] *= 0.2  # a darker object
    cube = _cube(data, scale=None)
    image = _png(synthesize_rgb_png(cube, RgbSynthesisRequest(mode="wavelengths", wavelengths_nm=[640, 550, 460])))
    np.testing.assert_array_equal(image[30, 5], [255, 255, 255])  # the panel is white
    assert abs(int(image[5, 5, 0]) - int(image[5, 5, 2])) <= 1  # the object is grey, not red


def test_projection_in_chunks_matches_one_matrix_product(monkeypatch):
    monkeypatch.setattr(rgb, "CHUNK_LINES", 7)
    data = np.random.default_rng(3).integers(0, 4000, size=(30, 5, len(WAVELENGTHS))).astype(np.uint16)
    weights = rgb.natural_weights(WAVELENGTHS)
    np.testing.assert_allclose(rgb.project(data, weights), data.astype(np.float64) @ weights, rtol=1e-4, atol=1e-2)


def test_index_mode_still_works_and_checks_indices():
    data = np.zeros((2, 2, len(WAVELENGTHS)))
    data[..., 10] = 1.0
    image = _png(synthesize_rgb_png(_cube(data), RgbSynthesisRequest(mode="bands", r_band=10, g_band=0, b_band=0)))
    np.testing.assert_array_equal(image[0, 0], [255, 0, 0])
    with pytest.raises(IndexError):
        synthesize_rgb_png(_cube(data), RgbSynthesisRequest(mode="bands", r_band=999, g_band=0, b_band=0))


def test_single_band_view_ignores_a_hot_pixel():
    band = np.tile(np.linspace(1000, 2000, 50), (50, 1))
    data = band[:, :, None].astype(np.uint16)
    data[0, 0, 0] = 65535  # one clipped pixel; min/max would make the band nearly black
    image = _png(band_to_png(SimpleNamespace(data=data), 0))
    assert image[25, 25] > 100


def test_info_reports_the_reflectance_scale(tmp_path):
    cube = _cube(np.full((2, 2, len(WAVELENGTHS)), 0.5))
    path = tmp_path / "cube.dat"
    assert hsi_to_info("cube", path, cube).reflectance_scale_factor == 10_000
    assert hsi_to_info("raw", path, _cube(cube.data, scale=None)).reflectance_scale_factor is None


def test_presets_are_listed_for_the_ui():
    from services.web_api.routers.hsi import list_rgb_presets

    presets = {preset.id: preset for preset in list_rgb_presets()}
    assert list(presets) == ["natural", "rgb", "cir", "nir"]
    assert presets["natural"].mode == "natural" and presets["natural"].wavelengths_nm is None
    assert presets["cir"].wavelengths_nm == [800, 650, 550]
    for preset in presets.values():  # every preset fits the rig's 400-1000 nm grid
        if preset.wavelengths_nm:
            rgb.wavelength_weights(WAVELENGTHS, preset.wavelengths_nm)
