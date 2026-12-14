import json

import pytest

from tis_camera.modes import CaptureMode
from tis_camera.roi import SensorRoi
from tis_camera.scan_output import finalize_scan_capture_output
from tis_camera.scan_settings import ScanCaptureSettings
from tis_camera.video_writer import VideoCaptureResult


@pytest.mark.parametrize("bits", [8, 16])
def test_recording_persists_camera_identity_and_applied_parameters(tmp_path, bits):
    path = tmp_path / "scan.raw"
    result = VideoCaptureResult(path=path, width=8, height=4, frame_count=3,
                               fps=9, codec_fourcc="RAW", bits_per_pixel=bits,
                               source_data_type="raw", pixel_layout="mono8" if bits == 8 else "mono16_le")
    _, metadata = finalize_scan_capture_output(
        result, avi_path=tmp_path / "scan.avi",
        settings=ScanCaptureSettings(15000, pixel_format=f"mono{bits}", gain_db=10),
        active_mode=CaptureMode(8, 4, 60), calibration_dir=None,
        applied_roi=SensorRoi(0, 0, 8, 4), camera_serial="camera-02524135",
        observed_settings={"exposure_us": 14999.8, "gain_db": 10.2},
    )
    settings = json.loads(metadata.read_text())["capture_settings"]
    assert settings["camera_serial"] == "camera-02524135"
    assert settings["exposure_us"] == 14999.8 and settings["gain_db"] == 10.2
    assert settings["parameter_readback"] == {"exposure_us": True, "gain_db": True}
    assert settings["bits_per_pixel"] == bits and settings["mode"] == "8x4@60"


def test_unavailable_readback_is_marked_and_legacy_requested_values_retained(tmp_path):
    result = VideoCaptureResult(path=tmp_path / "scan.raw", width=8, height=4, frame_count=3,
                               fps=9, codec_fourcc="RAW", bits_per_pixel=8,
                               source_data_type="raw", pixel_layout="mono8")
    _, metadata = finalize_scan_capture_output(
        result, avi_path=tmp_path / "scan.avi", settings=ScanCaptureSettings(15000),
        active_mode=CaptureMode(8, 4, 60), calibration_dir=None,
    )
    capture = json.loads(metadata.read_text())["capture_settings"]
    assert capture["exposure_us"] == 15000 and capture["gain_db"] is None
    assert capture["camera_serial"] is None
    assert capture["parameter_readback"] == {"exposure_us": False, "gain_db": False}
