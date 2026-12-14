from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Lock
from typing import Callable

from shared.schemas.camera import CameraProperty
from .common import (
    BackendNotAvailableError,
    ConnectedDeviceInfo,
    ModeInfo,
    PlatformNotSupportedError,
)
from .device_info import DMM_37UX252_ML
from .mode_probe import build_mode_list
from .modes import CaptureMode

SUPPORTED_PLATFORMS = ("darwin",)
BACKEND_REVISION = "2025-06-30-aravis-session"
BACKEND_NAME = "aravis"
_aravis_module: object | None = None
_library_initialized = False
_library_lock = Lock()


def ensure_platform_supported() -> None:
    if sys.platform not in SUPPORTED_PLATFORMS:
        raise PlatformNotSupportedError(
            "Aravis camera backend supports macOS only. "
            "Use IC4 on Windows or Linux."
        )


def import_aravis():
    ensure_platform_supported()
    try:
        import gi

        gi.require_version("Aravis", "0.8")
        from gi.repository import Aravis
    except (ImportError, ValueError) as exc:
        raise BackendNotAvailableError(
            "Aravis Python bindings are not available. "
            "Install with: brew install aravis pygobject3"
        ) from exc
    return Aravis


def init_library():
    """Initialize Aravis once per process (safe to call repeatedly)."""
    global _aravis_module, _library_initialized
    with _library_lock:
        if _aravis_module is None:
            _aravis_module = import_aravis()
        if not _library_initialized:
            _aravis_module.update_device_list()
            _library_initialized = True
        return _aravis_module


def shutdown_library(library=None) -> None:
    global _aravis_module, _library_initialized
    with _library_lock:
        _library_initialized = False


def _device_info_at_index(aravis, index: int) -> ConnectedDeviceInfo:
    model = aravis.get_device_model(index) or DMM_37UX252_ML.model
    serial = aravis.get_device_serial_nbr(index) or "unknown"
    vendor = aravis.get_device_vendor(index) or DMM_37UX252_ML.vendor
    return ConnectedDeviceInfo(
        model=model,
        serial=serial,
        vendor=vendor,
        spec=DMM_37UX252_ML,
    )


def list_connected_devices(aravis) -> list[ConnectedDeviceInfo]:
    aravis.update_device_list()
    return [_device_info_at_index(aravis, index) for index in range(aravis.get_n_devices())]


def _open_camera(aravis, serial: str | None = None):
    aravis.update_device_list()
    count = aravis.get_n_devices()
    if count == 0:
        raise RuntimeError("No Imaging Source cameras found")

    if serial is None:
        return aravis.Camera.new(aravis.get_device_id(0))

    serial_lower = serial.lower()
    for index in range(count):
        device_serial = (aravis.get_device_serial_nbr(index) or "").lower()
        device_model = (aravis.get_device_model(index) or "").lower()
        if device_serial == serial_lower or serial_lower in device_model:
            return aravis.Camera.new(aravis.get_device_id(index))

    available = ", ".join(
        f"{aravis.get_device_model(index) or 'unknown'} "
        f"[{aravis.get_device_serial_nbr(index) or 'no-serial'}]"
        for index in range(count)
    )
    raise RuntimeError(f"Camera with serial/model '{serial}' not found. Available: {available}")


def _integer_limits(device, feature_name: str) -> dict | None:
    try:
        minimum, maximum = device.get_integer_feature_bounds(feature_name)
        increment = device.get_integer_feature_increment(feature_name)
        return {
            "min": int(minimum),
            "max": int(maximum),
            "increment": int(increment) if increment and increment > 1 else None,
        }
    except Exception:
        return None


def _float_limits(device, feature_name: str) -> dict | None:
    try:
        minimum, maximum = device.get_float_feature_bounds(feature_name)
        increment = device.get_float_feature_increment(feature_name)
        return {
            "min": float(minimum),
            "max": float(maximum),
            "increment": float(increment) if increment else None,
        }
    except Exception:
        return None


def _exposure_limits(device) -> dict | None:
    limits = _float_limits(device, "ExposureTime")
    if limits is None:
        return None
    try:
        limits = dict(limits)
        limits["value"] = float(device.get_float_feature_value("ExposureTime"))
    except Exception:
        pass
    return limits


def _gain_limits(device) -> dict | None:
    limits = _float_limits(device, "Gain")
    if limits is None:
        return None
    try:
        limits = dict(limits)
        limits["value"] = float(device.get_float_feature_value("Gain"))
    except Exception:
        pass
    return limits


def _set_auto_off(device, feature_name: str) -> None:
    if not device.is_feature_available(feature_name):
        return
    try:
        device.set_string_feature_value(feature_name, "Off")
    except Exception:
        pass


def _enumerate_modes(device, camera) -> list[ModeInfo]:
    width_limits = _integer_limits(device, "Width")
    height_limits = _integer_limits(device, "Height")
    fps_limits = _float_limits(device, "AcquisitionFrameRate")
    pixel_formats = list(camera.dup_available_pixel_formats_as_strings())

    if width_limits and height_limits:
        return build_mode_list(
            width_min=width_limits["min"],
            width_max=width_limits["max"],
            width_increment=width_limits.get("increment"),
            height_min=height_limits["min"],
            height_max=height_limits["max"],
            height_increment=height_limits.get("increment"),
            fps_min=float(fps_limits["min"]) if fps_limits else 1.0,
            fps_max=float(fps_limits["max"]) if fps_limits else float(DMM_37UX252_ML.max_fps),
            pixel_formats=pixel_formats,
        )

    return build_mode_list(
        width_min=256,
        width_max=DMM_37UX252_ML.max_width,
        width_increment=16,
        height_min=4,
        height_max=DMM_37UX252_ML.max_height,
        height_increment=4,
        fps_min=1.0,
        fps_max=float(DMM_37UX252_ML.max_fps),
        pixel_formats=pixel_formats,
    )


def probe_device(
    serial: str | None = None,
    library=None,
) -> tuple[ConnectedDeviceInfo, list[ModeInfo], dict]:
    aravis = library
    if aravis is None:
        aravis = init_library()

    camera = _open_camera(aravis, serial=serial)
    try:
        device = camera.get_device()
        modes = _enumerate_modes(device, camera)
        limits = {
            "width": _integer_limits(device, "Width"),
            "height": _integer_limits(device, "Height"),
            "fps": _float_limits(device, "AcquisitionFrameRate"),
            "exposure_us": _exposure_limits(device),
            "gain_db": _gain_limits(device),
            "pixel_formats": list(camera.dup_available_pixel_formats_as_strings()),
        }
        connected = ConnectedDeviceInfo(
            model=device.get_string_feature_value("DeviceModelName") or DMM_37UX252_ML.model,
            serial=device.get_string_feature_value("DeviceSerialNumber") or "unknown",
            vendor=device.get_string_feature_value("DeviceVendorName") or DMM_37UX252_ML.vendor,
            spec=DMM_37UX252_ML,
        )
        return connected, modes, limits
    finally:
        camera = None


@dataclass
class AravisSession:
    aravis: object
    camera: object
    connected: ConnectedDeviceInfo
    backend_name: str = BACKEND_NAME

    @property
    def device(self):
        return self.camera.get_device()

    def check_connection(self) -> bool:
        if self.camera is None:
            return False
        try:
            _ = self.device.get_string_feature_value("DeviceModelName")
            return True
        except Exception:
            return False

    def enumerate_modes(self) -> list[ModeInfo]:
        return _enumerate_modes(self.device, self.camera)

    def get_camera_properties(self) -> list[CameraProperty]:
        from .camera_properties import properties_from_limits

        return properties_from_limits(
            {
                "exposure_us": _exposure_limits(self.device),
                "gain_db": _gain_limits(self.device),
            }
        )

    def set_camera_properties(self, values: dict[str, float | int | str]) -> list[CameraProperty]:
        if "ExposureTime" in values:
            _set_auto_off(self.device, "ExposureAuto")
            self.device.set_float_feature_value("ExposureTime", float(values["ExposureTime"]))
        if "Gain" in values:
            _set_auto_off(self.device, "GainAuto")
            self.device.set_float_feature_value("Gain", float(values["Gain"]))
        return self.get_camera_properties()

    def max_resolution_mode(self) -> CaptureMode:
        width_limits = _integer_limits(self.device, "Width")
        height_limits = _integer_limits(self.device, "Height")
        fps_limits = _float_limits(self.device, "AcquisitionFrameRate")
        width = width_limits["max"] if width_limits else DMM_37UX252_ML.max_width
        height = height_limits["max"] if height_limits else DMM_37UX252_ML.max_height
        fps = fps_limits["max"] if fps_limits else float(DMM_37UX252_ML.max_fps)
        return CaptureMode(width=width, height=height, fps=fps)

    def recover_after_capture(self) -> None:
        if self.camera is None:
            return
        try:
            self.camera.stop_acquisition()
        except Exception:
            pass

    def record_scan(
        self,
        output_path: Path,
        settings,
        mode: CaptureMode | None = None,
        calibration_dir: Path | None = None,
        stop_event: Event | None = None,
        on_frame: Callable[[int], None] | None = None,
        camera_lock=None,
        on_stage: Callable[[str], None] | None = None,
        on_frame_captured: Callable[[float, int | None], None] | None = None,
    ):
        from .aravis_capture import run_scan_capture
        from .scan_settings import ScanCaptureSettings

        if not isinstance(settings, ScanCaptureSettings):
            raise TypeError("settings must be ScanCaptureSettings")
        stop = stop_event or Event()
        return run_scan_capture(
            self.camera,
            self.device,
            output_path,
            settings,
            mode,
            calibration_dir,
            stop,
            on_frame,
            camera_lock=camera_lock,
            on_stage=on_stage,
            on_frame_captured=on_frame_captured,
        )

    def measure_light(
        self,
        settings,
        mode: CaptureMode | None = None,
        stop_event: Event | None = None,
        ready_event: Event | None = None,
        camera_lock=None,
    ):
        from .aravis_capture import run_light_probe

        return run_light_probe(
            self.camera,
            self.device,
            mode,
            settings,
            stop_event or Event(),
            ready_event,
            camera_lock=camera_lock,
        )

    def close(self) -> None:
        self.recover_after_capture()
        self.camera = None
        self.connected = None  # type: ignore[assignment]

    @property
    def is_open(self) -> bool:
        return self.camera is not None and self.connected is not None


def open_session(serial: str | None = None) -> AravisSession:
    aravis = init_library()
    camera = _open_camera(aravis, serial=serial)
    device = camera.get_device()
    connected = ConnectedDeviceInfo(
        model=device.get_string_feature_value("DeviceModelName") or DMM_37UX252_ML.model,
        serial=device.get_string_feature_value("DeviceSerialNumber") or "unknown",
        vendor=device.get_string_feature_value("DeviceVendorName") or DMM_37UX252_ML.vendor,
        spec=DMM_37UX252_ML,
    )
    return AravisSession(aravis=aravis, camera=camera, connected=connected)


def capture_to_video(
    output_path: Path,
    settings,
    mode: CaptureMode | None = None,
    serial: str | None = None,
    calibration_dir: Path | None = None,
    stop_event: Event | None = None,
    on_frame: Callable[[int], None] | None = None,
):
    from .scan_settings import ScanCaptureSettings

    session = open_session(serial=serial)
    try:
        return session.record_scan(
            output_path=output_path,
            settings=settings,
            mode=mode,
            calibration_dir=calibration_dir,
            stop_event=stop_event,
            on_frame=on_frame,
        )
    finally:
        session.close()
