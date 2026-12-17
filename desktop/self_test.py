"""Offline checks of the packaged runtime; never starts camera capture."""
from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path
from urllib.request import urlopen


def loaded_libraries() -> list[str]:
    if sys.platform == "win32":
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.K32EnumProcessModules.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE),
                                                wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        kernel.K32EnumProcessModules.restype = wintypes.BOOL
        kernel.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
        kernel.GetModuleFileNameW.restype = wintypes.DWORD
        process = kernel.GetCurrentProcess()
        capacity = 256
        while True:
            modules = (wintypes.HMODULE * capacity)()
            required = wintypes.DWORD()
            if not kernel.K32EnumProcessModules(process, modules, ctypes.sizeof(modules), ctypes.byref(required)):
                raise ctypes.WinError(ctypes.get_last_error())
            count = required.value // ctypes.sizeof(wintypes.HMODULE)
            if count <= capacity:
                break
            capacity = count
        paths = []
        buffer = ctypes.create_unicode_buffer(32768)
        for module in modules[:count]:
            length = kernel.GetModuleFileNameW(module, buffer, len(buffer))
            if not length or length == len(buffer):
                raise ctypes.WinError(ctypes.get_last_error())
            paths.append(buffer.value)
        return paths
    if sys.platform != "darwin":
        raise RuntimeError("CSBS desktop self-test supports macOS and Windows only")
    dyld = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    dyld._dyld_image_count.restype = ctypes.c_uint32
    dyld._dyld_get_image_name.argtypes = [ctypes.c_uint32]
    dyld._dyld_get_image_name.restype = ctypes.c_char_p
    return [dyld._dyld_get_image_name(i).decode() for i in range(dyld._dyld_image_count())]


def check_camera_runtime() -> dict:
    """Initialize the platform SDK and enumerate devices without opening a camera."""
    if sys.platform == "darwin":
        import AppKit
        import WebKit
        from tis_camera.aravis_backend import import_aravis

        aravis = import_aravis()
        return {"aravis": {"typelib": "0.8", "device_count": aravis.get_n_devices()}}
    if sys.platform == "win32":
        from tis_camera.ic4_backend import init_library

        ic4 = init_library()
        return {"ic4": {"library_initialized": True, "version": ic4.Library.get_version_info(),
                        "device_count": len(ic4.DeviceEnum.devices()), "camera_acquisition": "not_run"}}
    raise RuntimeError("CSBS desktop self-test supports macOS and Windows only")


def check_calibration_pipeline(root: Path, reference_path: Path) -> dict:
    """Exercise JSON import, profile persistence and Mono16 in an isolated root."""
    import cv2
    import numpy as np
    from services.calibration.service import CalibrationService
    from services.hsi.service import HSIBuilderAdapter
    from services.hsi.viewer import load_hsi_cube
    from shared.schemas.hsi import BuildParams
    from tis_camera.build_metadata import CaptureBuildMetadata

    calibration_dir = root / "calibration"
    bundled_content = reference_path.read_bytes()
    service = CalibrationService(reference_path, calibration_dir)
    catalog = service.references()
    assert {item["id"] for item in catalog["objects"]} == {"Spectralon", "red_laser"}
    assert all(len(item["wavelengths_nm"]) == len(item["intensity"]) == 204 for item in catalog["objects"])
    width, height = 8, 768
    row_at_min, row_at_max = 539.4, 661.8
    settings = {"mode": "16x1536@20", "binning": {"horizontal": 2, "vertical": 2}, "roi": None}

    def measure(target, reference, revision):
        wavelengths = np.asarray(reference["wavelengths_nm"])
        intensity = np.asarray(reference["intensity"])
        detector_wavelengths = wavelengths[0] + (np.arange(height) - row_at_min) * (
            wavelengths[-1] - wavelengths[0]) / (row_at_max - row_at_min)
        measured = 1200 + 8 * np.interp(detector_wavelengths, wavelengths, intensity,
                                      left=float(intensity.min()), right=float(intensity.min()))
        peak_row = row_at_min + (wavelengths[np.argmax(intensity)] - wavelengths[0]) * (
            row_at_max - row_at_min) / (wavelengths[-1] - wavelengths[0])
        y_start, y_end = ((530, 670) if reference["id"] != "red_laser"
                          else (int(peak_row) - 5, int(peak_row) + 7))
        return target.add_measurement(reference["id"], revision, {
            "intensity": np.rint(measured).tolist(), "frame_width": width, "frame_height": height,
            "region": {"x_start": 0, "x_end": width, "y_start": y_start, "y_end": y_end},
            "settings": settings, "bit_depth": 16, "frame_count": 16, "saturated_fraction": 0,
            "camera_serial": "offline-self-test", "camera_model": "synthetic Mono16",
        }, object_reference_revision=reference["revision"])

    measurement_ids = [measure(service, reference, catalog["revision"])["measurement_id"]
                       for reference in catalog["objects"]]
    fit = service.solve(measurement_ids, 400, 1000, 120)
    assert abs(fit["mapping"]["row_at_reference_min"] - row_at_min) < 0.5
    assert abs(fit["mapping"]["row_at_reference_max"] - row_at_max) < 0.5
    assert fit["normalized_rmse"] < 0.01 and not fit["estimated"]

    imported_id = "offline_imported_spectralon"
    source = next(item for item in catalog["objects"] if item["id"] == "Spectralon")
    uploaded = {imported_id: {"wavelengths": source["wavelengths_nm"], "intensity": source["intensity"]}}
    imported = service.import_references(json.dumps(uploaded).encode("utf-8"), "offline-reference.json")
    assert imported["imported_ids"] == [imported_id]
    assert {item["id"] for item in imported["objects"]} == {"Spectralon", "red_laser", imported_id}
    for reference in catalog["objects"]:
        assert next(item for item in imported["objects"] if item["id"] == reference["id"]) == reference
    previous_profile = service.save("offline-existing-fit", fit["result_id"])
    assert (calibration_dir / previous_profile["name"] / "profile.json").is_file(), "Import invalidated the existing fit"

    # Recreate the service to read the persisted overlay, rather than memory.
    restarted = CalibrationService(reference_path, calibration_dir)
    restarted_catalog = restarted.references()
    assert restarted_catalog == service.references(), "Imported reference disappeared after restart"
    selected = [item for item in restarted_catalog["objects"] if item["id"] in {imported_id, "red_laser"}]
    imported_measurements = [measure(restarted, reference, restarted_catalog["revision"])["measurement_id"]
                             for reference in selected]
    fit = restarted.solve(imported_measurements, 400, 1000, 120)
    assert {item["object_id"] for item in fit["object_fits"]} == {imported_id, "red_laser"}
    assert abs(fit["mapping"]["row_at_reference_min"] - row_at_min) < 0.5
    assert abs(fit["mapping"]["row_at_reference_max"] - row_at_max) < 0.5
    assert fit["normalized_rmse"] < 0.01 and not fit["estimated"]
    profile = restarted.save("offline-imported-reference", fit["result_id"])
    assert profile["name"] != "default" and (calibration_dir / profile["name"] / "profile.json").is_file()
    assert reference_path.read_bytes() == bundled_content, "JSON import changed bundled references"

    frames = root / "calibrated_mono16_frames"
    frames.mkdir()
    for index in range(3):
        frame = (np.arange(height)[:, None] * 64 + np.arange(width)[None, :] * 5 + index * 23).astype(np.uint16)
        assert cv2.imwrite(str(frames / f"{index:03}.png"), frame), "Mono16 PNG encoding failed"
    metadata_path = root / "calibrated_build_params.json"
    CaptureBuildMetadata(roi=None, wavelengths_nm=[]).write_json(metadata_path, capture_settings={
        "mode": settings["mode"], "binning": settings["binning"], "video_width": width, "video_height": height,
        "sensor_roi": {"offset_x": 0, "offset_y": 0, "width": width, "height": height}, "bits_per_pixel": 16,
    })
    result = HSIBuilderAdapter(calibration_dir).build(
        BuildParams(source_path=str(frames), metadata_path=str(metadata_path), data_source="images",
                    output_format="tiff", calibration_profile=profile["name"]),
        root / "calibrated_mono16_cube",
    )
    cube = load_hsi_cube(Path(result.hsi_path))
    assert cube.data.shape == (3, width, 120) and cube.data.dtype == np.uint16
    assert np.allclose(cube.wavelengths, np.linspace(400, 1000, 120))
    rows = np.asarray(profile["result"]["spectral_sampling_rows"])
    assert np.any(np.abs(rows - np.rint(rows)) > 0.1), "Calibration did not exercise fractional rows"
    expected = np.rint(rows[None, :] * 64 + np.arange(width)[:, None] * 5).astype(np.uint16)
    assert np.array_equal(cube.data[0], expected), "Fractional spectral interpolation changed Mono16 signal"
    assert np.array_equal(cube.data[2], expected + 46), "Scan lines changed during calibrated assembly"
    assert cube.data.max() > 255, "Mono16 signal was reduced to 8 bits"
    return {"reference_objects": 2, "reference_samples": 204, "shape": list(cube.data.shape),
            "dtype": str(cube.data.dtype), "wavelengths_nm": [cube.wavelengths[0], cube.wavelengths[-1]],
            "normalized_rmse": fit["normalized_rmse"], "fractional_interpolation": True,
            "json_reference_import": True, "imported_reference_id": imported_id,
            "reference_objects_after_import": len(restarted_catalog["objects"]),
            "reference_import_restart_persistence": True, "unchanged_fit_saved_after_import": True,
            "imported_reference_profile_mono16": True, "bundled_references_unchanged": True}


def check_raw_pipeline(root: Path) -> dict:
    """Verify lossless RAW, frame identity and calibrated output without a camera."""
    import numpy as np
    from services.hsi.service import HSIBuilderAdapter
    from services.hsi.viewer import load_hsi_cube
    from shared.schemas.hsi import BuildParams
    from tis_camera.build_metadata import build_metadata_path_for_source
    from tis_camera.raw_stream import RawStreamWriter, iter_raw_frames, read_raw_metadata

    checks = {}
    for bits, dtype, scale in ((8, np.uint8, 1), (16, np.uint16, 1000)):
        first = (np.arange(6, dtype=dtype)[:, None] * 10 + np.arange(4, dtype=dtype)[None, :]) * scale
        first[0] = [0, 1, 127, 255] if bits == 8 else [0, 255, 256, 65535]
        second = first.copy()
        second[1:] += 2 * scale
        frames = [first, second]
        path = root / f"self_test_mono{bits}.raw"
        with RawStreamWriter(path, 4, 6, bits, 10, 15000) as writer:
            for index, frame in enumerate(frames):
                writer.write_frame_raw(frame, 4, 6, frame.strides[0], frame_number=100 + index,
                                       timestamp_ns=1_000_000 + index * 100_000_000,
                                       captured_at_ns=2_000_000 + index * 100_000_000)
        metadata = read_raw_metadata(path)
        assert metadata["complete"] and metadata["frame_count"] == 2, "RAW completion metadata changed"
        assert metadata["bits_per_pixel"] == bits, "RAW signal depth changed"
        restored = list(iter_raw_frames(path))
        assert len(restored) == 2, "RAW frame count changed"
        for index, (frame, description) in enumerate(restored):
            assert frame.dtype == dtype and np.array_equal(frame, frames[index]), "RAW pixels changed"
            assert description == {
                "index": index, "frame_number": 100 + index,
                "timestamp_ns": 1_000_000 + index * 100_000_000,
                "captured_at_ns": 2_000_000 + index * 100_000_000,
            }, "RAW frame identity changed"
        build_metadata_path_for_source(path).write_text(json.dumps({
            "hyper_device_params": {
                "frame_orientation": "h", "roi": {"top_left": [1, 2], "bottom_right": [4, 6]},
                "spectral_sampling_rows": [5.0, 3.5, 2.25], "wavelengths": [450, 550, 650],
            },
            "capture_settings": {"video_width": 4, "video_height": 6, "bits_per_pixel": bits,
                                 "pixel_layout": "mono8" if bits == 8 else "mono16_le"},
        }), encoding="utf-8")
        expected = np.array(
            [[51, 36, 24], [52, 37, 24], [53, 38, 26]] if bits == 8 else
            [[51000, 36000, 23500], [52000, 37000, 24500], [53000, 38000, 25500]], dtype=dtype,
        )
        expected_cube = np.stack([expected, expected + 2 * scale])
        for output_format in ("tiff", "envi"):
            result = HSIBuilderAdapter().build(
                BuildParams(source_path=str(path), calibration_profile="recorded", output_format=output_format),
                root / f"raw_mono{bits}_{output_format}",
            )
            cube = load_hsi_cube(Path(result.hsi_path))
            assert cube.data.dtype == dtype and np.array_equal(cube.data, expected_cube), "Calibrated RAW pixels changed"
            assert cube.wavelengths == [450, 550, 650], "Calibrated RAW wavelength order changed"
            assert Path(result.hdr_path).is_file(), "Calibrated RAW header is missing"
        checks[f"raw_mono{bits}_calibrated_build"] = {
            "raw_shape": [2, 6, 4], "cube_shape": [2, 3, 3], "dtype": str(np.dtype(dtype)),
            "output_formats": ["tiff", "envi"], "pixels_exact": True, "frame_identity": True,
            "fractional_interpolation": True, "decreasing_rows": True, "wavelengths_nm": [450, 550, 650],
        }
    return checks


def check_nonlinear_calibration(root: Path) -> dict:
    """Fit a known curved scale, save it, and build RAW from its literal grid."""
    import numpy as np
    from services.calibration.service import CalibrationService
    from services.hsi.service import HSIBuilderAdapter
    from services.hsi.viewer import load_hsi_cube
    from shared.schemas.hsi import BuildParams
    from tis_camera.modes import CaptureMode
    from tis_camera.raw_stream import RawStreamWriter
    from tis_camera.roi import SensorRoi
    from tis_camera.scan_output import finalize_scan_capture_output
    from tis_camera.scan_settings import ScanCaptureSettings

    width, height = 4, 240
    row_min, row_max, a, b = 53.35, 191.8, .32, .14
    wavelengths = np.linspace(400, 1000, 601)
    spectra = {
        "offline_nonlinear_broadband": .2 + np.exp(-((wavelengths - 470) / 22) ** 2)
            + .65 * np.exp(-((wavelengths - 650) / 36) ** 2) + .43 * np.exp(-((wavelengths - 900) / 20) ** 2),
        "offline_nonlinear_laser": .05 + np.exp(-((wavelengths - 735) / 6) ** 2),
    }
    reference_path = root / "nonlinear_references.json"
    reference_path.write_text(json.dumps({name: {"wavelengths": wavelengths.tolist(), "intensity": values.tolist()}
                                          for name, values in spectra.items()}), encoding="utf-8")
    calibration_dir = root / "nonlinear_calibration"
    service = CalibrationService(reference_path, calibration_dir)
    t = (np.arange(height) - row_min) / (row_max - row_min)
    native_wavelengths = 400 + 600 * (t + a * t * (1 - t) + b * t * (1 - t) * (2 * t - 1))
    dense_t = np.linspace(0, 1, 100001)
    truth_wavelengths = 400 + 600 * (dense_t + a * dense_t * (1 - dense_t)
                                     + b * dense_t * (1 - dense_t) * (2 * dense_t - 1))
    truth_rows = row_min + dense_t * (row_max - row_min)
    laser_row = np.interp(735, truth_wavelengths, truth_rows)
    settings = {"mode": "4x240@9", "pixel_format": "mono16", "exposure_us": 15000, "gain_db": 0,
                "binning": {"horizontal": 1, "vertical": 1},
                "roi": {"offset_x": 0, "offset_y": 0, "width": width, "height": height}}
    ids = []
    for name, spectrum in spectra.items():
        observed = np.rint(1000 + 20000 * np.interp(native_wavelengths, wavelengths, spectrum,
                                                  left=spectrum[0], right=spectrum[-1]))
        start, end = (45, 202) if name.endswith("broadband") else (int(laser_row) - 5, int(laser_row) + 7)
        reference, revision = service.reference(name)
        measured = service.add_measurement(name, revision, {
            "intensity": observed.tolist(), "frame_width": width, "frame_height": height,
            "region": {"x_start": 0, "x_end": width, "y_start": start, "y_end": end},
            "settings": settings, "bit_depth": 16, "frame_count": 8, "saturated_fraction": 0,
        }, object_reference_revision=reference["revision"])
        ids.append(measured["measurement_id"])
    fit = service.solve(ids, 450, 930, 25, model="auto", use_derivative=True)
    assert fit["model"] == "nonlinear" and fit["mapping"]["degree"] >= 2, "Curved spectral scale was fitted as linear"
    assert fit["method"] == "monotonic_polynomial_normalized" and fit["use_derivative"]
    assert fit["derivative_rmse"] is not None and np.isfinite(fit["derivative_rmse"]), "Derivative fit diagnostics are missing"
    rows = np.asarray(fit["spectral_sampling_rows"])
    row_error = float(np.max(np.abs(rows - np.interp(fit["wavelengths_nm"], truth_wavelengths, truth_rows))))
    assert row_error < .7, f"Nonlinear calibration misses the known detector scale: {row_error} pixels"
    assert np.ptp(np.diff(rows)) > .1, "Nonlinear detector grid became uniform"
    for fitted in fit["object_fits"]:
        assert len(fitted["wavelengths_nm"]) == len(fitted["reference_derivative"]) == len(fitted["measured_derivative"])

    profile = service.save("offline-nonlinear", fit["result_id"])
    profile_dir = calibration_dir / profile["name"]
    persisted = json.loads((profile_dir / "profile.json").read_text(encoding="utf-8"))
    assert persisted["result"]["mapping"] == fit["mapping"], "Saved nonlinear mapping changed"
    source = root / "nonlinear_mono16.raw"
    frames = [(np.arange(height)[:, None] * 220 + np.arange(width)[None, :] * 7 + index * 300).astype(np.uint16)
              for index in range(2)]
    writer = RawStreamWriter(source, width, height, 16, 9, 15000)
    try:
        for index, frame in enumerate(frames):
            writer.write_frame_raw(frame, width, height, frame.strides[0], frame_number=100 + index)
        capture = writer.close()
    except BaseException:
        writer.abort()
        raise
    _, metadata_path = finalize_scan_capture_output(
        capture, avi_path=source, settings=ScanCaptureSettings(15000, pixel_format="mono16", recording_format="raw"),
        active_mode=CaptureMode(width, height, 9), calibration_dir=profile_dir,
        applied_roi=SensorRoi(0, 0, width, height),
    )
    embedded = json.loads(metadata_path.read_text(encoding="utf-8"))["hyper_device_params"]
    assert embedded["spectral_sampling_rows"] == fit["spectral_sampling_rows"], "Recorded nonlinear grid changed"
    expected = np.stack([np.column_stack([
        np.rint(np.interp(rows, np.arange(height), frame[:, column])).astype(np.uint16)
        for column in range(width)
    ]).T for frame in frames])
    adapter = HSIBuilderAdapter(calibration_dir)
    for selected_profile in ("recorded", profile["name"]):
        for output_format in ("tiff", "envi"):
            tag = "recorded" if selected_profile == "recorded" else "saved"
            result = adapter.build(BuildParams(source_path=str(source), calibration_profile=selected_profile,
                                               output_format=output_format), root / f"nonlinear_{tag}_{output_format}")
            cube = load_hsi_cube(Path(result.hsi_path))
            assert cube.data.dtype == np.uint16 and np.array_equal(cube.data, expected), "Nonlinear RAW pixels changed"
            assert cube.wavelengths == fit["wavelengths_nm"], "Nonlinear RAW wavelength order changed"
    return {"model": fit["model"], "method": fit["method"], "degree": fit["mapping"]["degree"],
            "use_derivative": fit["use_derivative"], "derivative_rmse": fit["derivative_rmse"],
            "maximum_row_error": row_error, "cube_shape": list(expected.shape), "dtype": "uint16",
            "output_formats": ["tiff", "envi"], "pixels_exact": True,
            "recorded_and_saved_profiles": True, "calibration_profile": profile["name"]}


def check_dark_current_profile(root: Path) -> dict:
    """Persist/interpolate native means and correct calibrated RAW16 offline."""
    import numpy as np
    from services.dark_current.store import DarkCurrentStore
    from services.hsi.service import HSIBuilderAdapter
    from services.hsi.viewer import load_hsi_cube
    from shared.schemas.hsi import BuildParams
    from tis_camera.build_metadata import CaptureBuildMetadata
    from tis_camera.modes import CaptureMode
    from tis_camera.raw_stream import RawStreamWriter
    from tis_camera.roi import SensorRoi
    from tis_camera.scan_output import finalize_scan_capture_output
    from tis_camera.scan_settings import ScanCaptureSettings

    width, height, serial = 4, 6, "offline-dark-camera"
    mode = CaptureMode(width, height, 9)
    roi = SensorRoi(0, 0, width, height)
    rows = [4.875, 2.125, 1.375]
    wavelengths = [450, 650, 900]
    calibration = root / "dark_spectral_grid"
    CaptureBuildMetadata(roi=roi, wavelengths_nm=wavelengths,
                         spectral_sampling_rows=rows).write_json(calibration / "build_params.json")
    native_rows, native_columns = np.indices((height, width))
    base = (200 + native_rows * .625 + native_columns * .1875).astype(np.float32)
    store_root = root / "self_test_dark_profiles"
    store = DarkCurrentStore(store_root)
    profile_id = store.create("Offline dark grid", serial, "Synthetic Mono16", {"frame_count": 8})
    settings = {"camera_serial": serial, "mode": mode.as_string(), "video_width": width,
                "video_height": height, "bits_per_pixel": 16,
                "binning": {"horizontal": 1, "vertical": 1}, "sensor_roi": None,
                "parameter_readback": {"exposure_us": True, "gain_db": True}}
    for exposure, gain in ((1000, 0), (1000, 4), (3000, 0), (3000, 4)):
        store.add_entry(profile_id, base + exposure / 1000 + gain * .375,
                        {**settings, "exposure_us": exposure, "gain_db": gain}, 8)
    info = store.complete(profile_id, [])
    store = DarkCurrentStore(store_root)
    assert store.list_profiles()[0]["id"] == profile_id, "Dark profile disappeared after restart"
    middle = {**settings, "exposure_us": 2000, "gain_db": 2}
    mean, diagnostics = store.lookup(profile_id, middle)
    assert diagnostics["method"] == "bilinear" and len(diagnostics["entries"]) == 4
    assert np.array_equal(mean, base + 2.75), "Bilinear native dark interpolation changed"

    frames = [(native_rows * 1200 + native_columns * 35 + 1000 + index * 100).astype(np.uint16)
              for index in range(2)]
    frames[0][:, 0] = 0
    source = root / "dark_corrected_mono16.raw"
    writer = RawStreamWriter(source, width, height, 16, 9, 2000)
    try:
        for frame in frames:
            writer.write_frame_raw(frame, width, height, frame.strides[0])
        capture = writer.close()
    except BaseException:
        writer.abort()
        raise
    _, metadata_path = finalize_scan_capture_output(
        capture, avi_path=source,
        settings=ScanCaptureSettings(9999, pixel_format="mono16", gain_db=9, recording_format="raw"),
        active_mode=mode, calibration_dir=calibration, applied_roi=roi, camera_serial=serial,
        observed_settings={"exposure_us": 2000, "gain_db": 2},
    )
    recorded = json.loads(metadata_path.read_text(encoding="utf-8"))["capture_settings"]
    assert recorded["camera_serial"] == serial and recorded["exposure_us"] == 2000 and recorded["gain_db"] == 2
    assert recorded["parameter_readback"] == {"exposure_us": True, "gain_db": True}
    dark_strip = (200 + np.asarray(rows)[None, :] * .625
                  + np.arange(width)[:, None] * .1875 + 2.75).astype(np.float32)
    signal = np.stack([np.stack([np.rint(np.interp(rows, np.arange(height), frame[:, column]))
                                for column in range(width)]).astype(np.uint16) for frame in frames])
    expected = np.clip(signal.astype(np.float32) - dark_strip, 0, 65535).astype(np.uint16)
    adapter = HSIBuilderAdapter(dark_current_dir=store_root)
    for output_format in ("tiff", "envi"):
        result = adapter.build(BuildParams(source_path=str(source), calibration_profile="recorded",
                                           dark_current_profile=profile_id, output_format=output_format),
                               root / f"dark_profile_{output_format}")
        cube = load_hsi_cube(Path(result.hsi_path))
        assert cube.data.dtype == np.uint16 and np.array_equal(cube.data, expected), "Dark profile correction changed RAW pixels"
        assert cube.wavelengths == wavelengths and cube.metadata["dark_current"]["method"] == "bilinear"
    return {"native_shape": [height, width], "cube_shape": list(expected.shape), "dtype": "uint16",
            "configuration_count": info["configuration_count"], "interpolation": "bilinear",
            "profile_restart": True, "parameter_readback": True, "fractional_mean_preserved": True,
            "decreasing_nonuniform_rows": True, "pixels_exact": True, "output_formats": ["tiff", "envi"]}



def check_avi_zyfon_pipeline(root: Path) -> dict:
    import numpy as np
    from tis_camera.avi import TimestampedAviWriter
    from tis_camera.video_writer import create_scan_video_writer
    from services.hsi.builder import BuilderParams, build_cube

    checks = {}
    for bits in (8, 16):
        path = root / f"zyfon_mono{bits}.avi"
        writer = TimestampedAviWriter(create_scan_video_writer(path, 64, 32, 25,
            pixel_format=f"mono{bits}"), path)
        dtype = np.uint8 if bits == 8 else np.uint16
        for i in range(4):
            frame = np.full((32, 64), (i + 1) * (40 if bits == 8 else 10000), dtype=dtype)
            writer.write_frame_raw(frame.tobytes(), 64, 32, 64 * (bits // 8),
                frame_number=i + 1, captured_at_ns=(i + 1) * 100)
        result = writer.close()
        settings = dict(bits_per_pixel=bits, pixel_layout=result.pixel_layout, frame_count=4,
                        zifon_scan={}, motion_interval_ns=dict(start=200, end=300))
        cube = build_cube(path, "video", BuilderParams(capture_settings=settings))
        assert cube.data.shape == (2, 64, 32) and cube.data.dtype == dtype
        expected = [80, 120] if bits == 8 else [20000, 30000]
        for frame, value in zip(cube.data, expected):
            assert np.abs(frame.astype(int) - value).max() <= (8 if bits == 8 else 0)
        checks[f"mono{bits}"] = {"codec": result.codec_fourcc, "kept_frames": 2, "recorded_frames": 4}
    return checks


def check_laser_calibration() -> dict:
    """Exercise the spectral line detector with no camera or external libraries."""
    import numpy as np
    from tis_camera.spectral_calibration import CaptureGeometry, calibrate_from_laser, frames_from_arrays

    # Zero order at sensor row 1100, first orders at +/-200 rows, second at -400.
    frame = np.full((768, 48), 150, dtype=np.float32)
    frame[500, :] += 1200
    frame[300, 16:32] += 1000
    frame[700, 16:32] += 850
    frame[100, 16:32] += 300
    geometry = CaptureGeometry(offset_y=600, height=frame.shape[0])
    fit = calibrate_from_laser(frames_from_arrays([frame]), geometry, laser_nm=532.0)
    calibration = fit.calibration
    assert calibration.method == "laser_2nd_order" and calibration.side == -1
    assert abs(calibration.zero_order_row - 1100) < 0.1
    assert abs(calibration.wavelength_at(900) - 532) < 0.1
    return {"method": calibration.method, "zero_order_row": calibration.zero_order_row,
            "wavelength_nm": round(calibration.wavelength_at(900), 2)}


def check_bluetooth_runtime() -> dict:
    """Import the Bluetooth LE stack the slider uses; never scans or connects."""
    import importlib.metadata as metadata

    import bleak

    result = {"bleak": metadata.version("bleak"), "scan": "not_run"}
    if sys.platform == "win32":
        # bleak chooses this backend only at run time: import it here so a
        # missing module in the bundle fails the self-test, not the operator.
        import bleak.backends.winrt.client  # noqa: F401
        import bleak.backends.winrt.scanner  # noqa: F401
        import winrt.windows.devices.bluetooth  # noqa: F401
        import winrt.windows.devices.bluetooth.genericattributeprofile  # noqa: F401
        import winrt.windows.devices.radios  # noqa: F401

        result["backend"] = "winrt"
        result["winrt_runtime"] = metadata.version("winrt-runtime")
    elif sys.platform == "darwin":
        import bleak.backends.corebluetooth.scanner  # noqa: F401

        result["backend"] = "corebluetooth"
    return result


def run_self_test(report_path: Path) -> int:
    report = {"ok": False, "executable": sys.executable, "platform": sys.platform,
              "utf8_mode": bool(sys.flags.utf8_mode), "checks": {}}
    server = None
    try:
        import numpy as np
        import cv2
        from tis_camera.video_writer import Gray8VideoWriter, Mono16VideoWriter, _resolve_ffmpeg
        from services.hsi.service import HSIBuilderAdapter
        from services.hsi.viewer import load_hsi_cube, band_to_png, synthesize_rgb_png
        from shared.schemas.hsi import BuildParams, RgbSynthesisRequest
        from shared.paths import DATA_DIR
        from desktop.runtime import LocalServer, resource_root

        report["checks"].update(check_camera_runtime())
        report["checks"]["bluetooth"] = check_bluetooth_runtime()
        ffmpeg = _resolve_ffmpeg()
        if not ffmpeg:
            raise RuntimeError("Bundled FFmpeg not found")
        version = subprocess.check_output([ffmpeg, "-version"], text=True, encoding="utf-8", errors="replace").splitlines()[0]
        report["checks"]["ffmpeg"] = {"path": ffmpeg, "version": version}

        with tempfile.TemporaryDirectory(prefix="self-test-", dir=DATA_DIR) as tmp:
            root = Path(tmp)
            frames = root / "synthetic_frames"
            frames.mkdir()
            for index in range(5):
                frame = (np.arange(128).reshape(8, 16) + index * 10).astype(np.uint8)
                if not cv2.imwrite(str(frames / f"{index:03}.png"), frame):
                    raise RuntimeError("PNG encoding failed")
            metadata = json.loads((DATA_DIR / "calibration" / "default" / "build_params.json").read_text(encoding="utf-8"))
            metadata["hyper_device_params"].update({
                "roi": {"top_left": [0, 0], "bottom_right": [16, 8]},
                "wavelengths": [450, 500, 550, 600, 650, 700, 750, 800],
            })
            metadata_path = root / "synthetic_build_params.json"
            metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
            shapes = {}
            for output_format in ("tiff", "envi"):
                result = HSIBuilderAdapter().build(
                    BuildParams(source_path=str(frames), metadata_path=str(metadata_path),
                                data_source="images", output_format=output_format),
                    root / f"result_{output_format}",
                )
                cube = load_hsi_cube(Path(result.hsi_path))
                assert cube.data.shape == (5, 16, 8), cube.data.shape
                assert np.array_equal(cube.data[0].T, np.arange(128).reshape(8, 16))
                assert band_to_png(cube, 0).startswith(b"\x89PNG")
                assert synthesize_rgb_png(cube, RgbSynthesisRequest(mode="simplified")).startswith(b"\x89PNG")
                shapes[output_format] = list(cube.data.shape)
            report["checks"]["hsi_build_save_load_rgb"] = shapes

            video = root / "mono16.avi"
            writer = Mono16VideoWriter(video, width=16, height=8, fps=10)
            expected = np.arange(128, dtype=np.uint16).reshape(8, 16) * 257
            for _ in range(3):
                writer.write_frame_raw(expected.tobytes(), width=16, height=8, pitch_bytes=32)
            writer.close()
            capture = cv2.VideoCapture(str(video))
            ok, packed = capture.read()
            capture.release()
            assert ok, "Mono16 video decode failed"
            decoded = packed[:, :, 1].astype(np.uint16) | (packed[:, :, 2].astype(np.uint16) << 8)
            assert np.array_equal(decoded, expected), "Mono16 pixels changed"
            report["checks"]["mono16_lossless_video"] = True
            h264_video = root / "mono8_h264.avi"
            writer = Gray8VideoWriter(h264_video, width=63, height=31, fps=12.5)
            expected8 = np.tile(np.linspace(0, 255, 63).astype(np.uint8), (31, 1))
            for _ in range(3):
                writer.write_frame_array(expected8)
            result = writer.close()
            assert result.codec_fourcc == "H264" and result.bits_per_pixel == 8
            capture = cv2.VideoCapture(str(h264_video))
            try:
                codec = int(capture.get(cv2.CAP_PROP_FOURCC))
                assert codec.to_bytes(4, "little").upper() == b"H264"
                for _ in range(3):
                    ok, frame8 = capture.read()
                    assert ok, "H.264 video decode failed"
                    gray8 = cv2.cvtColor(frame8, cv2.COLOR_BGR2GRAY)
                    assert gray8.shape == expected8.shape, "H.264 changed ROI dimensions"
                    assert np.abs(gray8.astype(int) - expected8.astype(int)).max() <= 8, "H.264 signal changed excessively"
                assert not capture.read()[0], "H.264 changed frame count"
            finally:
                capture.release()
            report["checks"]["mono8_h264_video"] = {"codec": "H264", "shape": [31, 63], "frames": 3}
            report["checks"]["avi_zyfon_timestamps"] = check_avi_zyfon_pipeline(root)
            report["checks"]["calibration_profile_mono16_build"] = check_calibration_pipeline(root, resource_root() / "calib.json")
            report["checks"].update(check_raw_pipeline(root))
            report["checks"]["nonlinear_derivative_profile_raw_build"] = check_nonlinear_calibration(root)
            report["checks"]["dark_current_profile_raw_build"] = check_dark_current_profile(root)

        report["checks"]["laser_calibration"] = check_laser_calibration()
        report["checks"]["local_hsi_engine"] = True
        unwanted = {"hs", "torch", "scipy", "sklearn", "numba", "llvmlite", "panel", "bokeh", "rasterio"}
        imported = unwanted.intersection(name.split(".")[0] for name in sys.modules)
        assert not imported, f"Unexpected heavy modules imported: {sorted(imported)}"

        server = LocalServer()
        server.start()
        report["api_version"] = server.app.version
        with urlopen(server.url + "/health") as response:
            assert json.load(response) == {"status": "ok"}
        with urlopen(server.url + "/") as response:
            html = response.read().decode()
            assert 'id="root"' in html and "/assets/" in html
        with urlopen(server.url + "/api/v1/hsi/calibration") as response:
            assert json.load(response)["profiles"]
        with urlopen(server.url + "/api/v1/calibration/references") as response:
            catalog = json.load(response)
            builtins = [item for item in catalog["objects"] if item["id"] in {"Spectralon", "red_laser"}]
            assert {item["id"] for item in builtins} == {"Spectralon", "red_laser"}
            assert all(len(item["wavelengths_nm"]) == len(item["intensity"]) == 204 for item in builtins)
        report["checks"]["calibration_references_api"] = True
        # Scan workflow services: slider (not connected), sessions, stage profile.
        with urlopen(server.url + "/api/v1/slider/status") as response:
            slider = json.load(response)
            assert slider["connected"] is False
        with urlopen(server.url + "/api/v1/acquisition/sessions/latest") as response:
            json.load(response)
        stage_profiles = sorted(path.name for path in (DATA_DIR / "calibration" / "stage").glob("*.json"))
        assert stage_profiles, "Bundled slider stage profile was not seeded"
        report["checks"]["scan_workflow_api"] = {"slider_connected": False, "stage_profiles": stage_profiles,
                                                 "api_thread_com": server.com_apartment}
        if sys.platform == "win32":
            assert server.com_apartment == "mta", f"API thread COM apartment is {server.com_apartment}, Bluetooth needs MTA"
        report["checks"]["api_and_frontend"] = True
        report["libraries"] = loaded_libraries()
        if getattr(sys, "frozen", False) and sys.platform == "darwin":
            bundle = Path(sys.executable).resolve().parents[1]
            external = [name for name in report["libraries"] if not (
                name.startswith(("/System/", "/usr/lib/")) or Path(name).resolve().is_relative_to(bundle)
            )]
            assert not external, f"External libraries loaded: {external}"
        report["ok"] = True
    except Exception:
        report["error"] = traceback.format_exc()
    finally:
        if server:
            server.stop()
        if sys.platform == "win32":
            from tis_camera.ic4_backend import shutdown_library

            shutdown_library()
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report["ok"] else 1
