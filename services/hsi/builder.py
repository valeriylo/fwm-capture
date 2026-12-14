"""Push-broom cube assembly for the camera formats used by CSBS."""
from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

import cv2
import numpy as np

from tis_camera.video_writer import unpack_mono16_from_bgr

if TYPE_CHECKING:
    from services.hsi.cube import HsiCube


@dataclass
class ROI:
    top_left: tuple[int, int] | None = None
    bottom_right: tuple[int, int] | None = None


@dataclass
class HyperDevice:
    pitch: float | None = None
    tangent: float | None = None
    focus_distance: float | None = None
    roi: ROI | None = None
    flip_wavelengths: bool = False
    frame_orientation: str | None = "h"
    distortion_coefficients: dict[str, Any] | None = None
    wavelengths: list[float] | None = None
    rotation_angle: float | None = None
    spectral_sampling_rows: list[float] | None = None


@dataclass
class BuilderParams:
    hyper_device_params: HyperDevice = field(default_factory=HyperDevice)
    capture_settings: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)
    calibration_roi: ROI | None = None

    def __post_init__(self) -> None:
        # UI cropping mutates the build ROI. Preserve the calibration's band
        # range so wavelengths can be sliced rather than attached to wrong bands.
        if self.calibration_roi is None:
            self.calibration_roi = copy.deepcopy(self.hyper_device_params.roi)


BuildParams = BuilderParams


def _has_nonzero(value: Any) -> bool:
    if isinstance(value, dict):
        return any(_has_nonzero(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_nonzero(item) for item in value)
    return value not in (None, False, 0, "")


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be a finite number")
    return result


def _coordinate_pair(value: Any, name: str) -> tuple[int, int]:
    if not isinstance(value, (tuple, list)) or len(value) != 2:
        raise ValueError(f"{name} must contain two integer coordinates")
    if any(isinstance(item, bool) or not isinstance(item, int) or item < 0 for item in value):
        raise ValueError(f"{name} coordinates must be non-negative integers")
    return value[0], value[1]


def _validate_roi(roi: ROI) -> None:
    x0, y0 = _coordinate_pair(roi.top_left, "ROI top_left")
    x1, y1 = _coordinate_pair(roi.bottom_right, "ROI bottom_right")
    if x1 <= x0 or y1 <= y0:
        raise ValueError("ROI bottom_right must be greater than top_left on both axes")


def _validate_device(device: HyperDevice) -> None:
    if device.frame_orientation not in (None, "h", "v"):
        raise ValueError("frame_orientation must be 'h' or 'v'")
    if device.roi is not None:
        _validate_roi(device.roi)
    if not isinstance(device.flip_wavelengths, bool):
        raise ValueError("flip_wavelengths must be a boolean")
    if device.rotation_angle is not None:
        _finite_number(device.rotation_angle, "rotation_angle")
    if device.wavelengths is not None:
        if not isinstance(device.wavelengths, (list, tuple)):
            raise ValueError("wavelengths must be an array")
        for value in device.wavelengths:
            _finite_number(value, "wavelength")
    if device.spectral_sampling_rows is not None:
        rows = device.spectral_sampling_rows
        if not isinstance(rows, (list, tuple)) or not rows:
            raise ValueError("spectral_sampling_rows must be a non-empty array")
        coordinates = [_finite_number(value, "spectral_sampling_rows coordinate") for value in rows]
        differences = np.diff(coordinates)
        if differences.size and not (np.all(differences > 0) or np.all(differences < 0)):
            raise ValueError("spectral_sampling_rows must be strictly increasing or decreasing")
        wavelengths = device.wavelengths or []
        if len(wavelengths) != len(rows):
            raise ValueError("Wavelength count must match spectral_sampling_rows count")
        if len(wavelengths) > 1 and not np.all(np.diff(wavelengths) > 0):
            raise ValueError("Resampled wavelengths must be strictly increasing")
    distortion = device.distortion_coefficients
    if distortion is not None:
        if not isinstance(distortion, dict):
            raise ValueError("distortion_coefficients must be an object or null")
        if _has_nonzero(distortion):
            raise ValueError(
                "Non-zero distortion_coefficients are unsupported: the calibration "
                "does not specify a distortion model"
            )


def load_build_metadata(path: str | Path) -> BuilderParams:
    path = Path(path)
    with path.open(encoding="utf-8") as source:
        if path.suffix.lower() == ".json":
            raw = json.load(source)
        elif path.suffix.lower() == ".toml":
            import toml

            raw = toml.load(source)
        else:
            raise ValueError("Build metadata must be a JSON or TOML file")
    if not isinstance(raw, dict):
        raise ValueError("Build metadata must contain an object")
    if _has_nonzero(raw.get("snapshot_params")) or _has_nonzero(raw.get("config_path")):
        raise ValueError("Snapshot HSI assembly is unsupported by the push-broom builder")
    if _has_nonzero(raw.get("build_uav_params")) or _has_nonzero(raw.get("build_uav_type")):
        raise ValueError("UAV/GPS HSI assembly is unsupported by the push-broom builder")
    device_raw = raw.get("hyper_device_params")
    if not isinstance(device_raw, dict):
        raise ValueError("hyper_device_params must contain an object")
    roi_raw = device_raw.get("roi")
    roi = None
    if roi_raw is not None:
        if not isinstance(roi_raw, dict):
            raise ValueError("ROI must contain an object or null")
        roi = ROI(
            top_left=_coordinate_pair(roi_raw.get("top_left"), "ROI top_left"),
            bottom_right=_coordinate_pair(roi_raw.get("bottom_right"), "ROI bottom_right"),
        )
    device = HyperDevice(
        pitch=device_raw.get("pitch"),
        tangent=device_raw.get("tangent"),
        focus_distance=device_raw.get("focus_distance"),
        roi=roi,
        flip_wavelengths=device_raw.get("flip_wavelengths", False),
        frame_orientation=device_raw.get("frame_orientation", "h"),
        distortion_coefficients=device_raw.get("distortion_coefficients"),
        wavelengths=device_raw.get("wavelengths"),
        rotation_angle=device_raw.get("rotation_angle"),
        spectral_sampling_rows=device_raw.get("spectral_sampling_rows"),
    )
    _validate_device(device)
    capture_settings = raw.get("capture_settings")
    if capture_settings is None:
        capture_settings = {}
    if not isinstance(capture_settings, dict):
        raise ValueError("capture_settings must contain an object")
    for name in ("video_width", "video_height"):
        value = capture_settings.get(name)
        if value is not None and (
            isinstance(value, bool) or not isinstance(value, int) or value <= 0
        ):
            raise ValueError(f"capture_settings.{name} must be a positive integer")
    return BuilderParams(device, capture_settings=capture_settings, metadata=raw)


def _source_files(path: Path, extensions: set[str]) -> list[Path]:
    if path.is_file() and path.suffix.lower() in extensions:
        return [path]
    if path.is_dir():
        files = sorted(
            (item for item in path.iterdir() if item.is_file() and item.suffix.lower() in extensions),
            key=lambda item: [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", item.name)],
        )
        if files:
            return files
    raise ValueError(f"No supported source files at {path}")


def _image_frames(path: Path) -> Iterator[tuple[np.ndarray, str]]:
    for filename in _source_files(path, {".png", ".jpg", ".jpeg", ".bmp", ".npy", ".tif", ".tiff"}):
        if filename.suffix.lower() == ".npy":
            frame = np.load(filename, allow_pickle=False)
        else:
            frame = cv2.imread(str(filename), cv2.IMREAD_UNCHANGED)
        if frame is None or frame.size == 0:
            raise ValueError(f"Cannot decode source image: {filename}")
        if frame.ndim == 3 and frame.shape[2] in (3, 4):
            conversion = cv2.COLOR_BGR2GRAY if frame.shape[2] == 3 else cv2.COLOR_BGRA2GRAY
            frame = cv2.cvtColor(frame, conversion)
        yield frame, str(filename)


def _video_frames(path: Path, settings: dict[str, Any]) -> Iterator[tuple[np.ndarray, str]]:
    interval = _motion_interval(settings)
    for filename in _source_files(path, {".avi", ".mp4", ".mkv"}):
        if filename.suffix.lower() == ".mkv":
            yield from _mkv_frames(filename, settings)
            continue
        capture = cv2.VideoCapture(str(filename))
        if not capture.isOpened():
            capture.release()
            raise ValueError(f"Cannot open source video: {filename}")
        fourcc = int(capture.get(cv2.CAP_PROP_FOURCC))
        codec = "".join(chr((fourcc >> (8 * index)) & 255) for index in range(4))
        index = 0
        timestamps = None
        try:
            if interval is not None:
                from tis_camera.avi import avi_frame_metadata_path
                from tis_camera.raw_stream import FRAME_DESCRIPTION, _MISSING

                try:
                    timestamps = avi_frame_metadata_path(filename).open("rb")
                except FileNotFoundError as exc:
                    raise ValueError("Рядом с AVI Zyfon нужен файл .avi.frames с метками кадров.") from exc
            while True:
                ok, frame = capture.read()
                if not ok:
                    break
                if frame is None or frame.size == 0:
                    raise ValueError(f"Empty source video frame: {filename}, frame {index + 1}")
                if frame.ndim == 3:
                    layout = settings.get("pixel_layout")
                    bits = settings.get("bits_per_pixel")
                    packed = layout == "packed_mono16_bgr" or bits == 16
                    # Legacy imports can lack capture metadata. The lossless
                    # camera packing reserves the entire blue plane as zero.
                    if layout is None and bits is None:
                        packed = codec.upper() in {"FFV1", "HFYU"} and np.all(frame[:, :, 0] == 0)
                    frame = unpack_mono16_from_bgr(frame) if packed else cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                index += 1
                if timestamps is not None:
                    record = timestamps.read(FRAME_DESCRIPTION.size)
                    if len(record) != FRAME_DESCRIPTION.size:
                        raise ValueError("Для AVI Zyfon отсутствуют временные метки кадров.")
                    _, _, captured_at = FRAME_DESCRIPTION.unpack(record)
                    if captured_at == _MISSING:
                        raise ValueError("Для AVI Zyfon отсутствуют временные метки кадров.")
                    if not interval["start"] <= captured_at <= interval["end"]:
                        continue
                yield frame, f"{filename}, frame {index}"
            if timestamps is not None:
                if timestamps.read(1):
                    raise ValueError("Число кадров AVI Zyfon не совпадает с числом меток.")
                expected_count = settings.get("frame_count")
                if expected_count is not None and index != expected_count:
                    raise ValueError(f"Декодировано {index} кадров AVI, в метаданных указано {expected_count}: {filename}")
        finally:
            capture.release()
            if timestamps is not None:
                timestamps.close()
        if index == 0:
            raise ValueError(f"Source video contains no readable frames: {filename}")


def _motion_interval(settings: dict[str, Any]) -> dict[str, int] | None:
    interval = settings.get("motion_interval_ns")
    if "zifon_scan" in settings and interval is None:
        raise ValueError("В этой записи Zyfon нет подтверждённого интервала движения для сборки ГСИ.")
    if interval is not None:
        if (not isinstance(interval, dict) or any(type(interval.get(key)) is not int for key in ("start", "end"))
                or not 0 <= interval["start"] < interval["end"]):
            raise ValueError("Некорректный временной интервал движения Zyfon.")
    return interval


def _mkv_frames(path: Path, settings: dict[str, Any]) -> Iterator[tuple[np.ndarray, str]]:
    from tis_camera.mkv import iter_mkv_frames

    interval = _motion_interval(settings)
    bits = settings.get("bits_per_pixel")
    count = 0
    frames = iter_mkv_frames(path, with_timestamps=interval is not None)
    try:
        for count, (frame, captured_at) in enumerate(frames, start=1):
            if bits is not None and frame.dtype.itemsize * 8 != bits:
                raise ValueError(f"Глубина сигнала MKV отличается от метаданных записи: {path}")
            if interval is None or interval["start"] <= captured_at <= interval["end"]:
                yield frame, f"{path}, frame {count}"
    finally:
        frames.close()
    expected_count = settings.get("frame_count")
    if expected_count is not None and count != expected_count:
        raise ValueError(f"Декодировано {count} кадров MKV, в метаданных указано {expected_count}: {path}")


def _raw_frames(path: Path, settings: dict[str, Any]) -> Iterator[tuple[np.ndarray, str]]:
    from tis_camera.raw_stream import iter_raw_frames

    interval = _motion_interval(settings)
    for filename in _source_files(path, {".raw"}):
        for frame, description in iter_raw_frames(filename):
            if interval is not None:
                captured = description.get("captured_at_ns")
                if captured is None:
                    raise ValueError("Нет временных меток кадров для синхронной записи Zyfon.")
                if not interval["start"] <= captured <= interval["end"]:
                    continue
            expected_bits = settings.get("bits_per_pixel")
            actual_bits = frame.dtype.itemsize * 8
            if expected_bits is not None and expected_bits != actual_bits:
                raise ValueError(
                    f"Source bits_per_pixel {actual_bits} differs from capture metadata {expected_bits}"
                )
            yield frame, f"{filename}, frame {description['index'] + 1}"


def _preprocess(frame: np.ndarray, device: HyperDevice) -> np.ndarray:
    # Preserve the legacy cube layout: after h-transpose axis 0 is spatial X,
    # axis 1 is spectral Y. v already has this layout. ROI uses [X, Y] slices.
    oriented = frame.T if device.frame_orientation == "h" else frame
    spectral_start = 0
    if device.roi is not None:
        x0, y0 = device.roi.top_left
        x1, y1 = device.roi.bottom_right
        oriented = oriented[x0:x1, y0:y1]
        spectral_start = y0
    if oriented.size == 0:
        raise ValueError("Build ROI does not intersect the source frame")
    if device.rotation_angle:
        height, width = oriented.shape
        matrix = cv2.getRotationMatrix2D((width // 2, height // 2), device.rotation_angle, 1.0)
        oriented = cv2.warpAffine(oriented, matrix, (width, height))
    if device.spectral_sampling_rows is not None:
        oriented = _sample_spectral_rows(oriented, device.spectral_sampling_rows, spectral_start)
    # The previous builder retains this calibration flag but does not flip
    # pixels or wavelengths. Preserve that behavior during dependency removal.
    return np.ascontiguousarray(oriented)


def preprocess_frame(frame: np.ndarray, device: HyperDevice) -> np.ndarray:
    """Apply the cube's detector transform while preserving averaged floats."""
    _validate_device(device)
    if not isinstance(frame, np.ndarray) or frame.ndim != 2 or frame.dtype not in (
            np.uint8, np.uint16, np.float32, np.float64):
        raise ValueError("Native frame must be 2D uint8/uint16/float32/float64")
    return _preprocess(frame, device)


def _sample_spectral_rows(frame: np.ndarray, rows: list[float], spectral_start: int) -> np.ndarray:
    """Interpolate absolute row centers within the cropped spectral axis.

    Descending coordinates select bands in reverse detector order while the
    separately supplied wavelengths stay ascending. Integer signals use
    round-to-nearest-even so resampling retains the source storage precision.
    """
    positions = np.asarray(rows, dtype=np.float64) - spectral_start
    last = frame.shape[1] - 1
    if np.any(positions < 0) or np.any(positions > last):
        raise ValueError(
            "spectral_sampling_rows lie outside the source/ROI spectral row centers "
            f"[{spectral_start}, {spectral_start + last}]"
        )
    lower = np.floor(positions).astype(np.intp)
    upper = np.minimum(lower + 1, last)
    fraction = positions - lower
    left = frame[:, lower].astype(np.float64)
    right = frame[:, upper].astype(np.float64)
    interpolated = left + (right - left) * fraction[None, :]
    if np.issubdtype(frame.dtype, np.integer):
        interpolated = np.rint(interpolated)
    return interpolated.astype(frame.dtype)


def _select_wavelengths(params: BuilderParams, original_shape: tuple[int, int], bands: int) -> list[float]:
    device = params.hyper_device_params
    wavelengths = [float(value) for value in (device.wavelengths or [])]
    if not wavelengths or len(wavelengths) == bands:
        return wavelengths
    original_bands = original_shape[0] if device.frame_orientation == "h" else original_shape[1]
    y0, y1 = 0, original_bands
    if device.roi is not None:
        y0 = device.roi.top_left[1]
        y1 = min(device.roi.bottom_right[1], original_bands)
    calibration = params.calibration_roi
    if calibration is not None:
        baseline_start = calibration.top_left[1]
        baseline_end = calibration.bottom_right[1]
        if len(wavelengths) == baseline_end - baseline_start:
            if not baseline_start <= y0 < y1 <= baseline_end:
                raise ValueError("Build ROI spectral range lies outside the calibrated wavelength range")
            return wavelengths[y0 - baseline_start : y1 - baseline_start]
    if len(wavelengths) == original_bands:
        return wavelengths[y0:y1]
    raise ValueError(
        f"Wavelength count {len(wavelengths)} does not match {bands} cube bands "
        "or a calibrated source/ROI range"
    )


def build_cube(source_path: str | Path, source_data_type: str, build_params: BuilderParams) -> HsiCube:
    from services.hsi.cube import HsiCube

    _validate_device(build_params.hyper_device_params)
    path = Path(source_path).expanduser()
    if source_data_type == "images":
        frames = _image_frames(path)
    elif source_data_type == "video":
        frames = _video_frames(path, build_params.capture_settings)
    elif source_data_type == "raw":
        frames = _raw_frames(path, build_params.capture_settings)
    else:
        raise ValueError(f"Unsupported HSI source data type: {source_data_type}")
    strips = []
    original_shape = None
    dtype = None
    try:
        for frame, description in frames:
            if frame.ndim != 2 or frame.dtype not in (np.uint8, np.uint16):
                raise ValueError(f"Source frame must be 2D uint8/uint16: {description}")
            if original_shape is None:
                original_shape = frame.shape
                dtype = frame.dtype
                for name, actual in (("video_height", frame.shape[0]), ("video_width", frame.shape[1])):
                    expected = build_params.capture_settings.get(name)
                    if expected is not None and expected != actual:
                        raise ValueError(f"Source {name} {actual} differs from capture metadata {expected}")
            elif frame.shape != original_shape or frame.dtype != dtype:
                raise ValueError(f"Source frame size/dtype differs from the first frame: {description}")
            strips.append(_preprocess(frame, build_params.hyper_device_params))
    finally:
        frames.close()
    if not strips:
        raise ValueError(f"Source contains no readable frames: {path}")
    data = np.stack(strips, axis=0)
    wavelengths = _select_wavelengths(build_params, original_shape, data.shape[2])
    metadata = copy.deepcopy(build_params.metadata)
    metadata["capture_settings"] = copy.deepcopy(build_params.capture_settings)
    return HsiCube(data=data, wavelengths=wavelengths, metadata=metadata)
