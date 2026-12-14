"""Import ready detector calibration JSON for the supported camera geometry."""
from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path

from .catalog import decode_json
from .profiles import _integer, _vector, save_profile

MAX_CALIBRATION_UPLOAD_BYTES = 2 * 1024 * 1024
BUILTIN_PROFILE_IDS = ("default_1x1", "default_2x2")


def default_profile_id(horizontal: int, vertical: int) -> str:
    if (horizontal, vertical) not in ((1, 1), (2, 2)):
        raise ValueError("Стандартная калибровка доступна для биннинга 1×1 и 2×2")
    return f"default_{horizontal}x{vertical}"


LASER_CALIBRATED_PROFILE = "default"


def resolve_profile_id(
    calibration_dir: Path | None,
    requested: str,
    horizontal: int,
    vertical: int,
    camera_serial: str | None = None,
) -> str:
    """Resolve ``"auto"`` to a concrete calibration profile.

    A laser calibration (``spectral_calibration.json``) maps wavelengths to
    sensor rows for any ROI and binning of its rig, so it wins when it was
    measured on the connected camera (a calibration without a recorded
    serial is trusted as the local rig's). The built-in ``default_NxN``
    profiles describe another rig's full-frame rows (400-1000 nm at rows
    1039-1286) and are the fallback only.
    """
    if requested != "auto":
        return requested
    if calibration_dir is not None:
        from tis_camera.spectral_calibration import load_spectral_calibration

        laser = load_spectral_calibration(Path(calibration_dir) / LASER_CALIBRATED_PROFILE)
        if laser is not None and (laser.camera_serial is None or laser.camera_serial == camera_serial):
            return LASER_CALIBRATED_PROFILE
    return default_profile_id(horizontal, vertical)


def import_device_profile(calibration_dir: Path, content: bytes, filename: str, binning: int) -> dict:
    if isinstance(binning, bool) or binning not in (1, 2):
        raise ValueError("Укажите биннинг 1×1 или 2×2")
    try:
        device = decode_json(content, MAX_CALIBRATION_UPLOAD_BYTES)
    except ValueError as exc:
        raise ValueError(str(exc).replace("эталонов", "калибровки")) from exc
    if not isinstance(device, dict):
        raise ValueError("Калибровка должна быть JSON-объектом с roi и wavelengths")
    allowed = {"pitch", "tangent", "focus_distance", "roi", "flip_wavelengths",
               "frame_orientation", "undistortion_coefficients", "distortion_coefficients",
               "wavelengths", "rotation_angle"}
    if device.keys() - allowed:
        raise ValueError("Неизвестные поля калибровки: " + ", ".join(sorted(device.keys() - allowed)))
    device = copy.deepcopy(device)
    if device.get("frame_orientation") != "h":
        raise ValueError("Импорт калибровки по строкам Y требует frame_orientation: h")
    if not isinstance(device.get("flip_wavelengths"), bool):
        raise ValueError("flip_wavelengths должен быть true или false")
    for field in ("pitch", "tangent"):
        if field in device and device[field] is None:
            raise ValueError(f"{field}: требуется конечное число")
    for field in ("pitch", "tangent", "focus_distance", "rotation_angle"):
        value = device.get(field)
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"{field}: требуется конечное число или null")
            try:
                finite = math.isfinite(value)
            except OverflowError:
                finite = False
            if not finite:
                raise ValueError(f"{field}: требуется конечное число или null")
    # The local builder has no lens distortion model; never silently drop it.
    for field in ("undistortion_coefficients", "distortion_coefficients"):
        if device.get(field) is not None:
            raise ValueError(f"{field}: поддерживается только null")
    device["distortion_coefficients"] = device.pop("undistortion_coefficients", None)
    width, height = 2048 // binning, 1536 // binning
    roi = device.get("roi")
    if not isinstance(roi, dict) or set(roi) != {"top_left", "bottom_right"}:
        raise ValueError("roi должен содержать top_left и bottom_right")
    pairs = []
    for key in ("top_left", "bottom_right"):
        pair = roi[key]
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError(f"roi.{key}: требуется пара координат X, Y")
        pairs.append([_integer(item, f"roi.{key}") for item in pair])
    (x0, y0), (x1, y1) = pairs
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise ValueError("ROI калибровки должен находиться внутри кадра выбранного биннинга")
    try:
        wavelengths = _vector(device.get("wavelengths"), "Длины волн")
    except OverflowError as exc:
        raise ValueError("Длины волн должны быть конечными") from exc
    if len(wavelengths) != y1 - y0:
        raise ValueError("Число длин волн должно совпадать с высотой ROI (bottom_right Y − top_left Y)")
    rows = list(range(y0, y1))
    if device["flip_wavelengths"]:
        rows.reverse()
        # The native builder retains flip_wavelengths as metadata only.
        # Explicit row sampling implements the imported detector direction.
        device["spectral_sampling_rows"] = rows
    device["wavelengths"] = wavelengths
    # Filenames are labels only; paths are never taken from uploaded data.
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1]
    name = Path(filename).stem[:120] or "Импортированная калибровка"
    result = {
        "frame_width": width, "frame_height": height, "roi_y_start": y0, "roi_y_end": y1,
        "wavelengths_nm": wavelengths, "spectral_sampling_rows": rows,
        "geometry": {"mode": "2048x1536@60", "pixel_format": "mono16",
                     "binning": {"horizontal": binning, "vertical": binning}, "roi": None,
                     "exposure_us": None, "gain_db": None},
        "method": "device_params_import", "estimated": False, "normalized_rmse": None,
        "object_fits": [], "warnings": [],
        "provenance": {"filename": filename, "sha256": hashlib.sha256(content).hexdigest()},
    }
    return save_profile(calibration_dir, name, result, device_params=device)
