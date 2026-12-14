"""Persist complete calibration profiles without replacing existing data."""
from __future__ import annotations

import copy
import json
import math
import os
import re
import shutil
import tempfile
import unicodedata
import uuid
from datetime import datetime, timezone
from pathlib import Path


def _root(path: str | Path, create: bool = False) -> Path:
    path = Path(path).expanduser().absolute()
    if path.is_symlink():
        raise ValueError("Каталог калибровки не должен быть символической ссылкой")
    if create:
        path.mkdir(parents=True, exist_ok=True)
    if path.exists() and not path.is_dir():
        raise ValueError("Путь калибровки должен быть каталогом")
    return path.resolve()


def _integer(value, name: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name}: требуется целое число не меньше {minimum}")
    return value


def _vector(value, name: str) -> list[float]:
    if not isinstance(value, list) or not 2 <= len(value) <= 2048:
        raise ValueError(f"{name}: требуется от 2 до 2048 значений")
    if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in value):
        raise ValueError(f"{name}: значения должны быть числами")
    result = [float(item) for item in value]
    if not all(math.isfinite(item) for item in result):
        raise ValueError(f"{name}: значения должны быть конечными")
    return result


def _validated_result(result: dict) -> dict:
    if not isinstance(result, dict):
        raise ValueError("Результат калибровки должен быть объектом")
    result = copy.deepcopy(result)
    width = _integer(result.get("frame_width"), "Ширина кадра", 1)
    height = _integer(result.get("frame_height"), "Высота кадра", 2)
    start = _integer(result.get("roi_y_start"), "Начало ROI")
    end = _integer(result.get("roi_y_end"), "Конец ROI", 1)
    if not start < end <= height:
        raise ValueError("ROI калибровки должен находиться внутри кадра")
    wavelengths = _vector(result.get("wavelengths_nm", result.get("wavelengthsnm")), "Длины волн")
    rows = _vector(result.get("spectral_sampling_rows"), "Спектральные строки")
    if len(wavelengths) != len(rows):
        raise ValueError("Число длин волн и спектральных строк различается")
    if wavelengths[0] <= 0 or any(right <= left for left, right in zip(wavelengths, wavelengths[1:])):
        raise ValueError("Длины волн должны быть положительными и строго возрастать")
    deltas = [right - left for left, right in zip(rows, rows[1:])]
    if not (all(delta > 0 for delta in deltas) or all(delta < 0 for delta in deltas)):
        raise ValueError("Спектральные строки должны быть строго монотонными")
    if min(rows) < start or max(rows) > end - 1 or max(rows) > height - 1:
        raise ValueError("Спектральные строки должны находиться внутри ROI и кадра")
    geometry = result.get("geometry")
    if not isinstance(geometry, dict) or not isinstance(geometry.get("binning"), dict):
        raise ValueError("В результате отсутствует геометрия и биннинг камеры")
    for axis in ("horizontal", "vertical"):
        _integer(geometry["binning"].get(axis), f"Биннинг {axis}", 1)
    if geometry.get("roi") is not None and not isinstance(geometry["roi"], dict):
        raise ValueError("ROI геометрии камеры должен быть объектом")
    if not isinstance(result.get("method"), str) or not result["method"].strip():
        raise ValueError("В результате отсутствует метод калибровки")
    warnings = result.get("warnings", [])
    if not isinstance(warnings, list) or any(not isinstance(item, str) for item in warnings):
        raise ValueError("Предупреждения калибровки должны быть списком строк")
    result.update(frame_width=width, frame_height=height, wavelengths_nm=wavelengths,
                  spectral_sampling_rows=rows, warnings=warnings)
    if not isinstance(result.get("provenance", {}), dict):
        raise ValueError("Происхождение калибровки должно быть объектом")
    result.pop("wavelengthsnm", None)
    # Validate full provenance before creating any directory or writing a file.
    return json.loads(json.dumps(result, ensure_ascii=False, allow_nan=False))


def _write_json(directory: Path, name: str, payload: dict) -> None:
    descriptor, temporary = tempfile.mkstemp(prefix=f".{name}-", dir=directory)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, directory / name)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _display_name(name: str) -> str:
    if not isinstance(name, str) or not name.strip() or len(name.strip()) > 120:
        raise ValueError("Укажите название профиля длиной от 1 до 120 символов")
    name = name.strip()
    if name in {".", ".."} or any(char in name for char in ("/", "\\")) or any(ord(char) < 32 for char in name):
        raise ValueError("Название профиля не должно содержать путь или управляющие символы")
    return name


def save_profile(calibration_dir: str | Path, name: str, result: dict, *, device_params: dict | None = None) -> dict:
    """Save under a fresh slug-ID; profile.json is published only when complete."""
    name = _display_name(name)
    result = _validated_result(result)
    root = _root(calibration_dir, create=True)
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:60] or "profile"
    # mkdir(exist_ok=False) reserves the directory without following or
    # replacing an existing directory/symlink, even on a UUID collision.
    for _ in range(10):
        profile_id = f"{slug}-{uuid.uuid4().hex[:16]}"
        directory = root / profile_id
        try:
            directory.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise ValueError("Не удалось создать уникальный каталог профиля")
    roi = {"top_left": [0, result["roi_y_start"]],
           "bottom_right": [result["frame_width"], result["roi_y_end"]]}
    provenance = copy.deepcopy(result.get("provenance", {}))
    profile = {"name": profile_id, "display_name": name, "version": 1,
               "description": "Спектральная калибровка по измеренным эталонам",
               "roi": "roi.json", "wavelengths": "wavelengths.json",
               "created_at": datetime.now(timezone.utc).isoformat(),
               "method": result["method"], "result": result, "provenance": provenance}
    device = {"pitch": 0.3, "tangent": 0.0, "focus_distance": None,
              "roi": roi, "frame_orientation": "h", "flip_wavelengths": False,
              "distortion_coefficients": None, "rotation_angle": None,
              "wavelengths": result["wavelengths_nm"],
              "spectral_sampling_rows": result["spectral_sampling_rows"]}
    if device_params is not None:
        device = copy.deepcopy(device_params)
        roi = device["roi"]
        profile["description"] = "Импортированная готовая калибровка"
    try:
        (directory / ".incomplete").touch(exist_ok=False)
        _write_json(directory, "roi.json", roi)
        _write_json(directory, "wavelengths.json", {"unit": "nm", "count": len(result["wavelengths_nm"]),
                                                   "values": result["wavelengths_nm"]})
        _write_json(directory, "build_params.json", {"hyper_device_params": device, "build_uav_params": None})
        _write_json(directory, "profile.json", profile)
        (directory / ".incomplete").unlink()
    except BaseException:
        shutil.rmtree(directory)
        raise
    return profile


def _managed_profile(calibration_dir: str | Path, profile_id: str) -> tuple[Path, dict]:
    if not isinstance(profile_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", profile_id):
        raise ValueError("Недопустимое имя профиля калибровки")
    if profile_id in {"reference_objects", "recorded"}:
        raise ValueError("Служебный каталог не является профилем калибровки")
    root_path = Path(calibration_dir).expanduser().absolute()
    root_entry = root_path.parent.resolve() / root_path.name
    if root_entry.resolve() != root_entry:
        raise ValueError("Каталог калибровки не должен быть символической ссылкой")
    root = _root(calibration_dir)
    directory = root / profile_id
    if directory.is_symlink() or directory.resolve() != directory:
        raise ValueError("Каталог профиля не должен быть символической ссылкой")
    if directory.resolve().parent != root:
        raise ValueError("Профиль калибровки находится вне каталога профилей")
    if not directory.exists():
        raise KeyError("Профиль калибровки не найден")
    if not directory.is_dir():
        raise ValueError("Профиль калибровки должен быть каталогом")
    if (directory / ".incomplete").exists() or (directory / ".incomplete").is_symlink():
        raise ValueError("Сохранение профиля калибровки не завершено")
    for name in ("profile.json", "build_params.json", "wavelengths.json", "roi.json"):
        path = directory / name
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Файлы профиля не должны быть символическими ссылками")
    profile_path = directory / "profile.json"
    if profile_path.exists():
        if not profile_path.is_file():
            raise ValueError("Некорректный файл профиля калибровки")
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        if not isinstance(profile, dict):
            raise ValueError("Некорректный профиль калибровки")
    elif (directory / "build_params.json").is_file():
        # A display label does not turn an older build-parameters-only profile
        # into a version-1 detector geometry calibration.
        profile = {}
    else:
        raise KeyError("Профиль калибровки не найден")
    return directory, {**profile, "name": profile_id}


def read_profile(calibration_dir: str | Path, profile_id: str) -> dict:
    """Read one managed profile with the same path checks as profile edits."""
    return _managed_profile(calibration_dir, profile_id)[1]


def rename_profile(calibration_dir: str | Path, profile_id: str, display_name: str) -> dict:
    """Change the label atomically while retaining the profile ID and directory."""
    display_name = _display_name(display_name)
    directory, profile = _managed_profile(calibration_dir, profile_id)
    profile["display_name"] = display_name
    _write_json(directory, "profile.json", profile)
    return profile


def delete_profile(calibration_dir: str | Path, profile_id: str) -> None:
    """Delete only a saved profile subtree, without following provenance paths."""
    if profile_id in {"default", "default_1x1", "default_2x2"}:
        raise ValueError(f"Базовый профиль {profile_id} нельзя удалить")
    directory, _ = _managed_profile(calibration_dir, profile_id)
    for path in directory.rglob("*"):
        if path.is_symlink() or path.resolve() != path or not path.resolve().is_relative_to(directory):
            raise ValueError("Профиль с символическими ссылками нельзя удалить")
    shutil.rmtree(directory)


def list_profiles(calibration_dir: str | Path) -> list[dict]:
    """List saved and legacy profiles, retaining the default profile metadata."""
    root = _root(calibration_dir)
    if not root.exists():
        return []
    profiles = []
    for directory in sorted(root.iterdir()):
        if directory.name.startswith(".") or directory.is_symlink() or not directory.is_dir():
            continue
        if (directory / ".incomplete").exists() or any(
            (directory / name).is_symlink()
            for name in ("profile.json", "build_params.json", "wavelengths.json", "roi.json")
        ):
            continue
        profile_path = directory / "profile.json"
        if profile_path.is_symlink():
            continue
        if profile_path.is_file():
            profile = json.loads(profile_path.read_text(encoding="utf-8"))
            if not isinstance(profile, dict):
                raise ValueError(f"Некорректный профиль: {directory.name}")
            profile = {**profile, "name": directory.name}
            profiles.append(profile)
        elif (directory / "build_params.json").is_file():
            profiles.append({"name": directory.name})
    return profiles
