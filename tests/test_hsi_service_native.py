import json
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from services.hsi.formats import load_cube
from services.hsi.service import HSIBuilderAdapter, HsiBuildService
from shared.schemas.hsi import BuildParams
from tis_camera.video_writer import Mono16VideoWriter


def source(tmp_path, name, frames, wavelengths):
    directory = tmp_path / name
    directory.mkdir()
    for index, frame in enumerate(frames):
        assert cv2.imwrite(str(directory / f"{index:06}.png"), frame)
    metadata = tmp_path / f"{name}_build_params.json"
    metadata.write_text(json.dumps({
        "hyper_device_params": {
            "frame_orientation": "h", "wavelengths": wavelengths,
            "roi": {"top_left": [0, 0], "bottom_right": [frames[0].shape[1], frames[0].shape[0]]},
        }, "build_uav_params": None,
    }))
    return directory, metadata


@pytest.mark.parametrize("output_format", ["tiff", "envi"])
def test_real_adapter_crops_wavelengths_and_subtracts_dark(tmp_path, output_format):
    frames = [np.array([[2, 8], [3, 10], [11, 25]], dtype=np.uint16)]
    scan, metadata = source(tmp_path, "scan", frames, [450, 550, 650])
    dark = tmp_path / "dark.avi"
    writer = Mono16VideoWriter(dark, width=2, height=3, fps=10)
    for _ in range(3):
        writer.write_frame_array(np.full((3, 2), 5, dtype=np.uint16))
    writer.close()
    result = HSIBuilderAdapter().build(BuildParams(
        source_path=str(scan), metadata_path=str(metadata), data_source="images",
        roi_y_start=1, roi_y_end=3, dark_current_path=str(dark), output_format=output_format,
    ), tmp_path / f"out_{output_format}")
    cube = load_cube(result.hsi_path)
    np.testing.assert_array_equal(cube.data, [[[0, 6], [5, 20]]])
    assert cube.data.dtype == np.uint16
    assert result.wavelengths_nm == cube.wavelengths == [550, 650]
    assert result.height == 1 and result.width == 2 and result.bands == 2
    assert Path(result.hdr_path).is_file()


def test_native_build_job_returns_real_completed_cube(tmp_path):
    scan, metadata = source(tmp_path, "scan", [np.array([[9, 10], [20, 21]], dtype=np.uint8)], [500, 650])
    service = HsiBuildService(tmp_path / "hsi", tmp_path / "jobs")
    job = service.start_build(BuildParams(source_path=str(scan), metadata_path=str(metadata)))
    service.wait_for_jobs()
    assert service.get_job_status(job).status == "completed"
    np.testing.assert_array_equal(load_cube(service.get_job_result(job).hsi_path).data, [[[9, 20], [10, 21]]])


def test_native_runtime_does_not_import_external_processing_packages():
    # Run in isolation: compatibility tests may have imported the old library.
    script = '''
import importlib.abc, sys
class RejectHeavy(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'hs','torch','scipy','sklearn','numba','llvmlite','panel','bokeh','rasterio','pandas','colour'}:
            raise ImportError('Forbidden processing dependency: ' + fullname)
sys.meta_path.insert(0, RejectHeavy())
from services.hsi.service import HSIBuilderAdapter
from services.hsi.viewer import synthesize_rgb_png
from services.web_api.app import create_app
from desktop.self_test import check_laser_calibration
assert create_app()
assert check_laser_calibration()["wavelength_nm"] == 532.0
'''
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
