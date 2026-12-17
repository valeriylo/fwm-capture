import ctypes
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

from desktop import self_test


@pytest.mark.parametrize("devices", [[], [object(), object()]])
def test_windows_self_test_initializes_sdk_without_opening_camera(monkeypatch, devices):
    library = SimpleNamespace(get_version_info=Mock(return_value="IC Imaging Control 4 test runtime"))
    sdk = SimpleNamespace(Library=library, DeviceEnum=SimpleNamespace(devices=Mock(return_value=devices)),
                          Grabber=Mock(side_effect=AssertionError("Must not open a camera")))
    backend = ModuleType("tis_camera.ic4_backend")
    backend.init_library = Mock(return_value=sdk)
    monkeypatch.setitem(sys.modules, "tis_camera.ic4_backend", backend)
    monkeypatch.setattr(sys, "platform", "win32")

    checks = self_test.check_camera_runtime()

    assert checks == {"ic4": {"library_initialized": True, "version": "IC Imaging Control 4 test runtime",
                              "device_count": len(devices), "camera_acquisition": "not_run"}}
    backend.init_library.assert_called_once_with()
    sdk.DeviceEnum.devices.assert_called_once_with()
    sdk.Grabber.assert_not_called()


def test_windows_self_test_does_not_mask_missing_sdk_runtime(monkeypatch):
    backend = ModuleType("tis_camera.ic4_backend")
    backend.init_library = Mock(side_effect=RuntimeError("IC4 DLL missing"))
    monkeypatch.setitem(sys.modules, "tis_camera.ic4_backend", backend)
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(RuntimeError, match="IC4 DLL missing"):
        self_test.check_camera_runtime()


def test_macos_self_test_retains_aravis_and_cocoa_check(monkeypatch):
    backend = ModuleType("tis_camera.aravis_backend")
    backend.import_aravis = Mock(return_value=SimpleNamespace(get_n_devices=lambda: 3))
    monkeypatch.setitem(sys.modules, "tis_camera.aravis_backend", backend)
    monkeypatch.setitem(sys.modules, "AppKit", ModuleType("AppKit"))
    monkeypatch.setitem(sys.modules, "WebKit", ModuleType("WebKit"))
    monkeypatch.setattr(sys, "platform", "darwin")
    assert self_test.check_camera_runtime() == {"aravis": {"typelib": "0.8", "device_count": 3}}


def test_windows_loaded_dll_report_grows_buffer_and_preserves_unicode(monkeypatch):
    from ctypes import wintypes

    paths = {index + 1: f"C:\\Программа\\module{index}.dll" for index in range(300)}
    capacities = []

    def enum_modules(_process, modules, _size, required):
        capacities.append(len(modules))
        required._obj.value = len(paths) * ctypes.sizeof(wintypes.HMODULE)
        for index, handle in enumerate(list(paths)[:len(modules)]):
            modules[index] = handle
        return True

    def filename(handle, buffer, _capacity):
        buffer.value = paths[handle]
        return len(buffer.value)

    kernel = SimpleNamespace(GetCurrentProcess=lambda: 42, K32EnumProcessModules=enum_modules,
                             GetModuleFileNameW=filename)
    monkeypatch.setattr(ctypes, "WinDLL", lambda *_args, **_kwargs: kernel, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert self_test.loaded_libraries() == list(paths.values())
    assert capacities == [256, 300]


def test_raw_self_test_preserves_full_depth_and_calibrated_pixels(tmp_path):
    import numpy as np
    from services.hsi.formats import load_cube

    checks = self_test.check_raw_pipeline(tmp_path)
    assert set(checks) == {"raw_mono8_calibrated_build", "raw_mono16_calibrated_build"}
    for bits in (8, 16):
        assert checks[f"raw_mono{bits}_calibrated_build"] == {
            "raw_shape": [2, 6, 4], "cube_shape": [2, 3, 3], "dtype": f"uint{bits}",
            "output_formats": ["tiff", "envi"], "pixels_exact": True, "frame_identity": True,
            "fractional_interpolation": True, "decreasing_rows": True, "wavelengths_nm": [450, 550, 650],
        }
    # Inspect the stored little-endian signal independently of the RAW reader.
    stored = np.frombuffer((tmp_path / "self_test_mono16.raw").read_bytes()[64:], dtype="<u2")
    assert stored[:4].tolist() == [0, 255, 256, 65535]
    for output in ("tiff", "dat"):
        cube = load_cube(tmp_path / f"raw_mono16_{'tiff' if output == 'tiff' else 'envi'}.{output}")
        assert cube.data.tolist() == [
            [[51000, 36000, 23500], [52000, 37000, 24500], [53000, 38000, 25500]],
            [[53000, 38000, 25500], [54000, 39000, 26500], [55000, 40000, 27500]],
        ]


@pytest.mark.parametrize("damage", ["pixels", "identity"])
def test_raw_self_test_rejects_reader_signal_or_frame_identity_corruption(tmp_path, monkeypatch, damage):
    from tis_camera import raw_stream

    original = raw_stream.iter_raw_frames

    def corrupted(path):
        for frame, description in original(path):
            if damage == "pixels":
                frame[0, 0] = 99
            else:
                description["frame_number"] += 1
            yield frame, description

    monkeypatch.setattr(raw_stream, "iter_raw_frames", corrupted)
    with pytest.raises(AssertionError, match="RAW pixels changed" if damage == "pixels" else "RAW frame identity changed"):
        self_test.check_raw_pipeline(tmp_path)


def test_nonlinear_self_test_saves_literal_grid_and_builds_exact_raw_signal(tmp_path):
    import json
    import numpy as np
    from services.hsi.formats import load_cube

    checks = self_test.check_nonlinear_calibration(tmp_path)
    assert checks["model"] == "nonlinear" and checks["degree"] >= 2
    assert checks["use_derivative"] is True and np.isfinite(checks["derivative_rmse"])
    assert checks["maximum_row_error"] < .7
    path = tmp_path / "nonlinear_calibration" / checks["calibration_profile"] / "profile.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    rows = np.asarray(profile["result"]["spectral_sampling_rows"])
    assert np.ptp(np.diff(rows)) > .1
    expected = np.stack([np.rint(rows[None, :] * 220 + np.arange(4)[:, None] * 7 + index * 300).astype(np.uint16)
                         for index in range(2)])
    for selection in ("recorded", "saved"):
        for format_name, extension in (("tiff", "tiff"), ("envi", "dat")):
            cube = load_cube(tmp_path / f"nonlinear_{selection}_{format_name}.{extension}")
            np.testing.assert_array_equal(cube.data, expected)
            assert cube.data.dtype == np.uint16
            assert cube.wavelengths == profile["result"]["wavelengths_nm"]


def test_dark_profile_self_test_persists_grid_and_corrects_raw16_exactly(tmp_path):
    import json
    import numpy as np
    from services.hsi.formats import load_cube

    checks = self_test.check_dark_current_profile(tmp_path)
    assert checks == {"native_shape": [6, 4], "cube_shape": [2, 4, 3], "dtype": "uint16",
                      "configuration_count": 4, "interpolation": "bilinear", "profile_restart": True,
                      "parameter_readback": True, "fractional_mean_preserved": True,
                      "decreasing_nonuniform_rows": True, "pixels_exact": True,
                      "output_formats": ["tiff", "envi"]}
    recorded = json.loads((tmp_path / "dark_corrected_mono16_build_params.json").read_text(encoding="utf-8"))
    assert recorded["capture_settings"]["exposure_us"] == 2000
    assert recorded["capture_settings"]["gain_db"] == 2
    for extension in ("tiff", "dat"):
        output = "tiff" if extension == "tiff" else "envi"
        cube = load_cube(tmp_path / f"dark_profile_{output}.{extension}")
        assert cube.data.dtype == np.uint16 and np.all(cube.data[0, 0] == 0)
        assert len(cube.metadata["dark_current"]["entries"]) == 4


def test_dark_profile_self_test_rejects_rounded_average(tmp_path, monkeypatch):
    import numpy as np
    from services.hsi import service

    original = service.preprocess_frame
    monkeypatch.setattr(service, "preprocess_frame", lambda frame, device: np.rint(original(frame, device)))
    with pytest.raises(AssertionError, match="Dark profile correction changed RAW pixels"):
        self_test.check_dark_current_profile(tmp_path)
