import numpy as np
import pytest

from services.hsi.cube import HsiCube
from services.hsi.formats import save_cube
from services.hsi.viewer import hsi_to_info, load_hsi_cube


@pytest.mark.parametrize("suffix", [".tiff", ".dat"])
def test_viewer_and_api_preserve_fractional_calibration_grid(tmp_path, suffix):
    wavelengths = np.linspace(400, 1000, 120).tolist()
    pixels = np.arange(3 * 8 * 120, dtype=np.uint16).reshape(3, 8, 120)
    path, _ = save_cube(tmp_path / f"calibrated{suffix}", HsiCube(pixels, wavelengths))
    loaded = load_hsi_cube(path)
    assert loaded.wavelengths == wavelengths
    assert hsi_to_info("calibrated", path, loaded).wavelengths_nm == wavelengths
    np.testing.assert_array_equal(loaded.data, pixels)
