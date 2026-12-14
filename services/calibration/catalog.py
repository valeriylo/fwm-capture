"""Read the user's reference spectra without changing their source file."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path


MAX_REFERENCE_UPLOAD_BYTES = 2 * 1024 * 1024
MAX_REFERENCE_OBJECTS = 64
MAX_REFERENCE_POINTS = 16384
MAX_TOTAL_REFERENCE_POINTS = 65536


def _unique_keys(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Повторяющийся ключ JSON: {key}")
        result[key] = value
    return result


def decode_json(content: bytes, maximum_bytes: int = MAX_REFERENCE_UPLOAD_BYTES):
    if not isinstance(content, bytes) or not content or len(content) > maximum_bytes:
        raise ValueError("Файл эталонов должен содержать JSON UTF-8 размером не более 2 МиБ")
    try:
        return json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique_keys)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Некорректный JSON, строка {exc.lineno}, столбец {exc.colno}") from exc
    except (UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError("Некорректный JSON UTF-8 эталонов") from exc


def _numbers(values, name: str) -> list[float]:
    if not isinstance(values, list) or not 3 <= len(values) <= MAX_REFERENCE_POINTS:
        raise ValueError(f"{name}: требуется от 3 до {MAX_REFERENCE_POINTS} числовых значений")
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
        raise ValueError(f"{name}: значения должны быть числами")
    try:
        result = [float(value) for value in values]
    except OverflowError as exc:
        raise ValueError(f"{name}: значения должны быть конечными") from exc
    if not all(math.isfinite(value) for value in result):
        raise ValueError(f"{name}: значения должны быть конечными")
    return result


def validate_objects(raw) -> list[dict]:
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Каталог эталонов должен содержать хотя бы один объект")
    if len(raw) > MAX_REFERENCE_OBJECTS:
        raise ValueError(f"В одном файле допускается не более {MAX_REFERENCE_OBJECTS} объектов")
    labels = {"Spectralon": "Белый эталон (Spectralon)", "red_laser": "Красный лазер"}
    objects = []
    for object_id, spectrum in raw.items():
        if (not isinstance(object_id, str) or not object_id.strip() or len(object_id) > 128
                or any(ord(char) < 32 for char in object_id) or not isinstance(spectrum, dict)):
            raise ValueError("Недопустимое описание эталонного объекта")
        label = spectrum.get("label", labels.get(object_id, f"Эталон: {object_id}"))
        if (not isinstance(label, str) or not label.strip() or len(label) > 200
                or any(ord(char) < 32 for char in label)):
            raise ValueError(f"{object_id}: недопустимое название эталона")
        wavelengths = _numbers(spectrum.get("wavelengths"), f"{object_id}: длины волн")
        intensity = _numbers(spectrum.get("intensity"), f"{object_id}: интенсивность")
        if len(wavelengths) != len(intensity):
            raise ValueError(f"{object_id}: число длин волн и интенсивностей различается")
        if (wavelengths[0] <= 0 or wavelengths[-1] > 100000
                or any(right <= left for left, right in zip(wavelengths, wavelengths[1:]))):
            raise ValueError(f"{object_id}: длины волн должны строго возрастать в пределах (0, 100000] нм")
        if min(intensity) == max(intensity):
            raise ValueError(f"{object_id}: эталонный спектр не должен быть постоянным")
        item = {"id": object_id, "label": label,
                "wavelengths_nm": wavelengths, "intensity": intensity}
        canonical = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        item["revision"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        objects.append(item)
    if sum(len(item["wavelengths_nm"]) for item in objects) > MAX_TOTAL_REFERENCE_POINTS:
        raise ValueError(f"В одном файле допускается не более {MAX_TOTAL_REFERENCE_POINTS} спектральных точек")
    return objects


def parse_catalog(content: bytes) -> dict:
    """Keep the original file revision and give each validated object a stable revision."""
    objects = validate_objects(decode_json(content))
    return {"revision": hashlib.sha256(content).hexdigest(), "objects": objects}


def load_catalog(path: str | Path) -> dict:
    """Read reference spectra without modifying their source file."""
    path = Path(path)
    if path.stat().st_size > MAX_REFERENCE_UPLOAD_BYTES:
        raise ValueError("Файл эталонов превышает предел 2 МиБ")
    return parse_catalog(path.read_bytes())
