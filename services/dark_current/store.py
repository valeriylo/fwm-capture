"""Persist native averaged dark frames and interpolate compatible measurements."""
from __future__ import annotations

import copy
import hashlib
from itertools import chain
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
from threading import RLock
import uuid
import zipfile
from datetime import datetime, timezone

import numpy as np


MAX_FRAME_BYTES = 128 * 1024 * 1024
MAX_ENTRIES = 2048
MAX_PROFILE_BYTES = 2 * 1024 * 1024 * 1024
MAX_METADATA_BYTES = 4 * 1024 * 1024
_PROFILE_ID = re.compile(r"dark_[0-9a-f]{32}")
_MODE = re.compile(r"([1-9][0-9]*)x([1-9][0-9]*)@([0-9]+(?:\.[0-9]+)?)")


def _number(value, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}: требуется конечное число")
    try:
        value = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name}: слишком большое число") from exc
    if not math.isfinite(value) or (positive and value <= 0):
        raise ValueError(f"{name}: требуется {'положительное ' if positive else ''}конечное число")
    return value


def _integer(value, name: str, minimum: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name}: требуется целое число не меньше {minimum}")
    return value


def _text(value, name: str, maximum: int = 120) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ValueError(f"{name}: укажите от 1 до {maximum} символов")
    value = value.strip()
    if any(ord(char) < 32 for char in value):
        raise ValueError(f"{name}: управляющие символы недопустимы")
    return value


def normalize_capture_settings(settings: dict) -> dict:
    """Accept capture and preview aliases; require explicit native geometry."""
    if not isinstance(settings, dict):
        raise ValueError("В записи отсутствуют настройки камеры для тёмного тока")
    readback = settings.get("parameter_readback")
    if readback is not None and (not isinstance(readback, dict) or any(
            readback.get(name) is not True for name in ("exposure_us", "gain_db"))):
        raise ValueError("Экспозиция или усиление записи не подтверждены чтением из камеры")
    serial = _text(settings.get("camera_serial"), "Серийный номер камеры", 128)
    mode = settings.get("mode")
    match = _MODE.fullmatch(mode) if isinstance(mode, str) else None
    if match is None:
        raise ValueError("Для тёмного тока требуется режим камеры WxH@FPS")
    mode_width, mode_height = int(match[1]), int(match[2])
    fps = _number(float(match[3]), "FPS режима", positive=True)
    width = _integer(settings.get("video_width", settings.get("frame_width")), "Ширина кадра")
    height = _integer(settings.get("video_height", settings.get("frame_height")), "Высота кадра")
    if width * height * 4 > MAX_FRAME_BYTES:
        raise ValueError("Кадр тёмного тока превышает допустимый размер")
    pixel_format = settings.get("pixel_format")
    pixel_bits = {"mono8": 8, "8": 8, "mono16": 16, "16": 16}.get(
        pixel_format.strip().lower() if isinstance(pixel_format, str) else None)
    bits = settings.get("bits_per_pixel", settings.get("bit_depth", pixel_bits))
    if isinstance(bits, bool) or not isinstance(bits, int) or bits not in (8, 16):
        raise ValueError("Для тёмного тока требуется глубина Mono8 или Mono16")
    if pixel_format is not None and (pixel_bits is None or pixel_bits != bits):
        raise ValueError("Глубина сигнала и формат пикселя камеры различаются")
    binning = settings.get("binning")
    if not isinstance(binning, dict):
        raise ValueError("В записи отсутствует биннинг камеры для тёмного тока")
    binning = {axis: _integer(binning.get(axis), f"Биннинг {axis}")
               for axis in ("horizontal", "vertical")}
    if any(value > 16 for value in binning.values()):
        raise ValueError("Недопустимый биннинг камеры")
    if "sensor_roi" not in settings and "roi" not in settings:
        raise ValueError("В записи отсутствует геометрия sensor ROI для тёмного тока")
    roi = settings.get("sensor_roi", settings.get("roi"))
    if roi is None:
        if (width, height) != (mode_width // binning["horizontal"], mode_height // binning["vertical"]):
            raise ValueError("Полная геометрия тёмного тока не соответствует режиму и биннингу камеры")
        roi = {"offset_x": 0, "offset_y": 0, "width": width, "height": height}
    else:
        if not isinstance(roi, dict):
            raise ValueError("Sensor ROI должен быть объектом или null")
        roi = {"offset_x": _integer(roi.get("offset_x", roi.get("x")), "ROI X", 0),
               "offset_y": _integer(roi.get("offset_y", roi.get("y")), "ROI Y", 0),
               "width": _integer(roi.get("width"), "Ширина ROI"),
               "height": _integer(roi.get("height"), "Высота ROI")}
    return {"camera_serial": serial, "mode": f"{mode_width}x{mode_height}@{fps:g}",
            "video_width": width, "video_height": height, "bits_per_pixel": int(bits),
            "pixel_format": f"mono{bits}", "binning": binning, "sensor_roi": roi,
            "exposure_us": _number(settings.get("exposure_us"), "Экспозиция", positive=True),
            "gain_db": _number(settings.get("gain_db"), "Усиление")}


def _geometry(settings: dict) -> dict:
    return {key: value for key, value in settings.items() if key not in {"exposure_us", "gain_db"}}


def _json_bytes(payload: dict, limit: int = MAX_METADATA_BYTES) -> bytes:
    try:
        data = (json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        raise ValueError("Некорректные метаданные профиля тёмного тока") from exc
    if len(data) > limit:
        raise ValueError("Метаданные профиля тёмного тока превышают допустимый размер")
    return data


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повтор JSON-ключа в профиле тёмного тока")
        result[key] = value
    return result


def _digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            result.update(chunk)
    return result.hexdigest()


def _safe_tree(path: Path) -> None:
    for entry in chain((path,), path.rglob("*")):
        if entry.is_symlink() or entry.resolve() != entry:
            raise ValueError("Профиль тёмного тока не должен содержать ссылки")


class DarkCurrentStore:
    def __init__(self, root: str | Path) -> None:
        path = Path(root).expanduser().absolute()
        self.root = path.parent.resolve() / path.name
        self._lock = RLock()
        self._revision = 0

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _root(self, *, create: bool = False) -> Path:
        if self.root.is_symlink() or self.root.resolve() != self.root:
            raise ValueError("Каталог тёмного тока не должен быть ссылкой")
        if create:
            self.root.mkdir(parents=True, exist_ok=True)
        if self.root.exists() and not self.root.is_dir():
            raise ValueError("Путь тёмного тока должен быть каталогом")
        return self.root

    def _directory(self, profile_id: str, *, staging: bool = False) -> Path:
        if not isinstance(profile_id, str) or _PROFILE_ID.fullmatch(profile_id) is None:
            raise ValueError("Недопустимый ID профиля тёмного тока")
        directory = self._root() / (f".staging-{profile_id}" if staging else profile_id)
        if directory.is_symlink() or directory.resolve() != directory:
            raise ValueError("Каталог профиля тёмного тока не должен быть ссылкой")
        if not directory.is_dir():
            raise KeyError("Профиль тёмного тока не найден")
        return directory

    @staticmethod
    def _write(directory: Path, payload: dict) -> None:
        data = _json_bytes(payload)
        target = directory / "profile.json"
        if target.is_symlink() or target.resolve() != target:
            raise ValueError("Метаданные профиля тёмного тока не должны быть ссылкой")
        descriptor, temporary = tempfile.mkstemp(prefix=".profile-", dir=directory)
        try:
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)

    @staticmethod
    def _read(directory: Path, *, complete: bool = True) -> dict:
        path = directory / "profile.json"
        if path.is_symlink() or path.resolve() != path:
            raise ValueError("Метаданные профиля тёмного тока не должны быть ссылкой")
        if not path.is_file() or path.stat().st_size > MAX_METADATA_BYTES:
            raise ValueError("Некорректные метаданные профиля тёмного тока")
        try:
            profile = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError, UnicodeError) as exc:
            raise ValueError("Некорректный JSON профиля тёмного тока") from exc
        if not isinstance(profile, dict) or type(profile.get("version")) is not int or profile["version"] != 1:
            raise ValueError("Неподдерживаемый формат профиля тёмного тока")
        if complete and profile.get("complete") is not True:
            raise ValueError("Профиль тёмного тока не завершён")
        if _PROFILE_ID.fullmatch(str(profile.get("id"))) is None:
            raise ValueError("Некорректный ID профиля тёмного тока")
        expected = directory.name.removeprefix(".staging-")
        if profile["id"] != expected:
            raise ValueError("ID профиля тёмного тока не совпадает с каталогом")
        _text(profile.get("name"), "Название профиля", 200)
        _text(profile.get("camera_serial"), "Серийный номер камеры", 128)
        _text(profile.get("camera_model"), "Модель камеры", 200)
        if not isinstance(profile.get("request"), dict):
            raise ValueError("Запрос профиля тёмного тока должен быть объектом")
        _json_bytes(profile["request"], 64 * 1024)
        warnings = profile.get("warnings")
        if not isinstance(warnings, list) or len(warnings) > 100 or any(
                not isinstance(item, str) or len(item) > 2000 for item in warnings):
            raise ValueError("Некорректные предупреждения профиля тёмного тока")
        entries = profile.get("entries")
        if not isinstance(entries, list) or not 0 <= len(entries) <= MAX_ENTRIES:
            raise ValueError("Некорректный список измерений тёмного тока")
        seen = set()
        seen_files = set()
        total = 0
        native_total = 0
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("Некорректное измерение тёмного тока")
            settings = normalize_capture_settings(entry.get("settings"))
            if settings["camera_serial"] != profile["camera_serial"]:
                raise ValueError("Измерение тёмного тока относится к другой камере")
            key = json.dumps(settings, sort_keys=True)
            if key in seen:
                raise ValueError("Повтор настроек в профиле тёмного тока")
            seen.add(key)
            entry["settings"] = settings
            if "frame_rate" in entry:
                _number(entry["frame_rate"], "Установленная частота кадров", positive=True)
            readback = entry.get("parameter_readback")
            if readback is not None and (not isinstance(readback, dict) or any(
                    readback.get(name) is not True for name in ("exposure_us", "gain_db"))):
                raise ValueError("Параметры измерения тёмного тока не подтверждены камерой")
            if _integer(entry.get("frame_count"), "Число кадров") > 1000000:
                raise ValueError("Слишком большое число кадров тёмного тока")
            if entry.get("shape") != [settings["video_height"], settings["video_width"]]:
                raise ValueError("Размер измерения тёмного тока отличается от настроек")
            if not isinstance(entry.get("file"), str) or not re.fullmatch(r"entry_[0-9a-f]{32}\.npz", entry["file"]):
                raise ValueError("Некорректный путь измерения тёмного тока")
            if entry["file"] in seen_files or entry.get("id") != entry["file"].removesuffix(".npz"):
                raise ValueError("Повтор или некорректный ID измерения тёмного тока")
            seen_files.add(entry["file"])
            if not isinstance(entry.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", entry["sha256"]):
                raise ValueError("Некорректная контрольная сумма измерения тёмного тока")
            total += _integer(entry.get("size_bytes"), "Размер измерения")
            native_total += settings["video_width"] * settings["video_height"] * 4
        if max(total, native_total) > MAX_PROFILE_BYTES:
            raise ValueError("Профиль тёмного тока превышает допустимый размер; уменьшите сетку настроек")
        if complete and not entries:
            raise ValueError("Профиль тёмного тока не содержит измерений")
        return profile

    @staticmethod
    def _summary(profile: dict) -> dict:
        info = copy.deepcopy(profile)
        entries = info["entries"]
        exposures = sorted({entry["settings"]["exposure_us"] for entry in entries})
        gains = sorted({entry["settings"]["gain_db"] for entry in entries})
        modes = sorted({entry["settings"]["mode"] for entry in entries})
        binnings = {json.dumps(entry["settings"]["binning"], sort_keys=True): entry["settings"]["binning"]
                    for entry in entries}
        info.update(configuration_count=len(entries),
                    ranges={"exposure_us": [exposures[0], exposures[-1]] if exposures else [],
                            "gain_db": [gains[0], gains[-1]] if gains else []},
                    pixel_formats=sorted({entry["settings"]["pixel_format"] for entry in entries}),
                    binnings=list(binnings.values()), frame_count=sum(entry["frame_count"] for entry in entries),
                    mode=modes[0] if len(modes) == 1 else None, modes=modes,
                    bytes=sum(entry["size_bytes"] for entry in entries))
        return info

    def create(self, name: str, camera_serial: str, camera_model: str, request_dict: dict) -> str:
        name = _text(name, "Название профиля", 200)
        serial = _text(camera_serial, "Серийный номер камеры", 128)
        model = _text(camera_model, "Модель камеры", 200)
        if not isinstance(request_dict, dict):
            raise ValueError("Запрос тёмного тока должен быть объектом")
        request = json.loads(_json_bytes(request_dict, 64 * 1024))
        with self._lock:
            root = self._root(create=True)
            for _ in range(10):
                profile_id = f"dark_{uuid.uuid4().hex}"
                if (root / profile_id).exists() or (root / profile_id).is_symlink():
                    continue
                directory = root / f".staging-{profile_id}"
                try:
                    directory.mkdir()
                    break
                except FileExistsError:
                    continue
            else:
                raise ValueError("Не удалось создать уникальный профиль тёмного тока")
            profile = {"version": 1, "id": profile_id, "name": name, "camera_serial": serial,
                       "camera_model": model, "request": request, "entries": [], "warnings": [],
                       "created_at": datetime.now(timezone.utc).isoformat(), "complete": False}
            try:
                self._write(directory, profile)
            except BaseException:
                shutil.rmtree(directory)
                raise
            return profile_id

    def add_entry(self, profile_id: str, mean: np.ndarray, settings: dict, frame_count: int) -> dict:
        readback = copy.deepcopy(settings.get("parameter_readback")) if isinstance(settings, dict) else None
        frame_rate = settings.get("frame_rate") if isinstance(settings, dict) else None
        if frame_rate is not None:
            frame_rate = _number(frame_rate, "Установленная частота кадров", positive=True)
        settings = normalize_capture_settings(settings)
        frame_count = _integer(frame_count, "Число кадров")
        if frame_count > 1000000:
            raise ValueError("Слишком большое число кадров тёмного тока")
        if not isinstance(mean, np.ndarray) or mean.ndim != 2 or mean.dtype.kind not in "fui":
            raise ValueError("Средний тёмный кадр должен быть числовым двумерным массивом")
        if mean.shape != (settings["video_height"], settings["video_width"]):
            raise ValueError("Размер среднего тёмного кадра отличается от настроек")
        if not np.isfinite(mean).all() or np.any(mean < 0) or np.any(mean > (1 << settings["bits_per_pixel"]) - 1):
            raise ValueError("Средний тёмный кадр содержит недопустимые значения сигнала")
        array = np.array(mean, dtype="<f4", order="C", copy=True)
        with self._lock:
            directory = self._directory(profile_id, staging=True)
            profile = self._read(directory, complete=False)
            if settings["camera_serial"] != profile["camera_serial"]:
                raise ValueError("Тёмный кадр снят другой камерой")
            if len(profile["entries"]) >= MAX_ENTRIES:
                raise ValueError("Слишком много измерений в профиле тёмного тока")
            if any(entry["settings"] == settings for entry in profile["entries"]):
                raise ValueError("Такие настройки уже измерены в профиле тёмного тока")
            filename = f"entry_{uuid.uuid4().hex}.npz"
            destination = directory / filename
            descriptor, temporary = tempfile.mkstemp(prefix=".entry-", dir=directory)
            published = False
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    np.savez_compressed(stream, mean=array)
                    stream.flush()
                    os.fsync(stream.fileno())
                entry = {"id": filename.removesuffix(".npz"), "file": filename, "settings": settings,
                         "frame_count": frame_count, "shape": list(array.shape),
                         "size_bytes": Path(temporary).stat().st_size, "sha256": _digest(Path(temporary))}
                if readback is not None:
                    entry["parameter_readback"] = readback
                if frame_rate is not None:
                    entry["frame_rate"] = frame_rate
                stored_size = sum(item["size_bytes"] for item in profile["entries"]) + entry["size_bytes"]
                native_size = sum(math.prod(item["shape"]) * 4 for item in profile["entries"]) + array.nbytes
                if max(stored_size, native_size) > MAX_PROFILE_BYTES:
                    raise ValueError("Профиль тёмного тока превышает допустимый размер; уменьшите сетку настроек")
                profile["entries"].append(entry)
                _json_bytes(profile)
                # An exclusive hard link publishes a complete file without
                # replacing another entry, even on an unexpected UUID collision.
                os.link(temporary, destination)
                published = True
                self._write(directory, profile)
                return copy.deepcopy(entry)
            except BaseException:
                if published:
                    destination.unlink(missing_ok=True)
                raise
            finally:
                Path(temporary).unlink(missing_ok=True)

    @staticmethod
    def _load_mean(directory: Path, entry: dict) -> np.ndarray:
        path = directory / entry["file"]
        if path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError("Файл измерения тёмного тока отсутствует или является ссылкой")
        if path.stat().st_size != entry["size_bytes"] or _digest(path) != entry["sha256"]:
            raise ValueError("Контрольная сумма измерения тёмного тока не совпадает")
        try:
            with zipfile.ZipFile(path) as archive:
                members = archive.infolist()
                expected_bytes = math.prod(entry["shape"]) * 4
                if len(members) != 1 or members[0].filename != "mean.npy" or not expected_bytes <= members[0].file_size <= expected_bytes + 1024:
                    raise ValueError("Некорректный размер массива тёмного тока")
                with archive.open("mean.npy") as stream:
                    version = np.lib.format.read_magic(stream)
                    if version == (1, 0):
                        shape, fortran, dtype = np.lib.format.read_array_header_1_0(stream)
                    elif version == (2, 0):
                        shape, fortran, dtype = np.lib.format.read_array_header_2_0(stream)
                    else:
                        raise ValueError("Неподдерживаемый формат массива тёмного тока")
                    if list(shape) != entry["shape"] or fortran or dtype != np.dtype("<f4"):
                        raise ValueError("Размер или тип массива тёмного тока отличается от метаданных")
            with np.load(path, allow_pickle=False) as arrays:
                mean = arrays["mean"]
            bits = entry["settings"]["bits_per_pixel"]
            if not np.isfinite(mean).all() or np.any(mean < 0) or np.any(mean > (1 << bits) - 1):
                raise ValueError("Массив тёмного тока содержит недопустимые значения")
            return mean
        except (OSError, EOFError, zipfile.BadZipFile, KeyError, RuntimeError) as exc:
            raise ValueError("Не удалось прочитать массив тёмного тока") from exc

    def complete(self, profile_id: str, warnings: list[str]) -> dict:
        if not isinstance(warnings, list) or len(warnings) > 100 or any(not isinstance(item, str) or len(item) > 2000 for item in warnings):
            raise ValueError("Некорректные предупреждения профиля тёмного тока")
        with self._lock:
            directory = self._directory(profile_id, staging=True)
            profile = self._read(directory, complete=False)
            if not profile["entries"]:
                raise ValueError("Нельзя сохранить профиль тёмного тока без измерений")
            _safe_tree(directory)
            for entry in profile["entries"]:
                self._load_mean(directory, entry)
            profile.update(complete=True, warnings=list(dict.fromkeys(warnings)))
            self._write(directory, profile)
            destination = self._root() / profile_id
            if destination.exists() or destination.is_symlink():
                raise ValueError("Профиль тёмного тока с этим ID уже существует")
            directory.rename(destination)
            self._revision += 1
            return self._summary(profile)

    def abort(self, profile_id: str) -> None:
        with self._lock:
            try:
                directory = self._directory(profile_id, staging=True)
            except KeyError:
                return
            _safe_tree(directory)
            shutil.rmtree(directory)

    def list_profiles(self) -> list[dict]:
        with self._lock:
            root = self._root()
            if not root.exists():
                return []
            result = []
            for entry in sorted(root.iterdir()):
                if _PROFILE_ID.fullmatch(entry.name):
                    directory = self._directory(entry.name)
                    result.append(self._summary(self._read(directory)))
            return result

    def rename(self, profile_id: str, name: str) -> dict:
        name = _text(name, "Название профиля", 200)
        with self._lock:
            directory = self._directory(profile_id)
            profile = self._read(directory)
            profile["name"] = name
            self._write(directory, profile)
            return self._summary(profile)

    def delete(self, profile_id: str) -> None:
        with self._lock:
            directory = self._directory(profile_id)
            self._read(directory)
            _safe_tree(directory)
            shutil.rmtree(directory)
            self._revision += 1

    @staticmethod
    def _compatible_entries(profile: dict, settings: dict) -> list[dict]:
        if profile["camera_serial"] != settings["camera_serial"]:
            raise ValueError("Профиль тёмного тока относится к другой камере")
        entries = [entry for entry in profile["entries"] if _geometry(entry["settings"]) == _geometry(settings)]
        if not entries:
            raise ValueError("Геометрия, режим или глубина сигнала записи несовместимы с профилем тёмного тока")
        return entries

    def parameter_ranges(self, profile_id: str, capture_settings: dict) -> dict:
        """Bounds for a matching geometry; lookup still validates each grid cell."""
        settings = normalize_capture_settings(capture_settings)
        with self._lock:
            profile = self._read(self._directory(profile_id))
            entries = self._compatible_entries(profile, settings)
            return {key: [min(entry["settings"][key] for entry in entries),
                          max(entry["settings"][key] for entry in entries)]
                    for key in ("exposure_us", "gain_db")}

    def lookup(self, profile_id: str, capture_settings: dict) -> tuple[np.ndarray, dict]:
        settings = normalize_capture_settings(capture_settings)
        with self._lock:
            directory = self._directory(profile_id)
            profile = self._read(directory)
            compatible = self._compatible_entries(profile, settings)
            exposure, gain = settings["exposure_us"], settings["gain_db"]
            grid = {(entry["settings"]["exposure_us"], entry["settings"]["gain_db"]): entry for entry in compatible}
            if (exposure, gain) in grid:
                corners = [(exposure, gain, 1.0)]
                method = "exact"
            else:
                exposures = sorted({point[0] for point in grid})
                gains = sorted({point[1] for point in grid})
                if not exposures[0] <= exposure <= exposures[-1] or not gains[0] <= gain <= gains[-1]:
                    raise ValueError("Экспозиция или усиление записи находятся вне измеренного диапазона тёмного тока")
                e0 = max(value for value in exposures if value <= exposure)
                e1 = min(value for value in exposures if value >= exposure)
                g0 = max(value for value in gains if value <= gain)
                g1 = min(value for value in gains if value >= gain)
                e_weights = [(e0, 1.0)] if e0 == e1 else [(e0, (e1-exposure)/(e1-e0)), (e1, (exposure-e0)/(e1-e0))]
                g_weights = [(g0, 1.0)] if g0 == g1 else [(g0, (g1-gain)/(g1-g0)), (g1, (gain-g0)/(g1-g0))]
                corners = [(e, g, ew * gw) for e, ew in e_weights for g, gw in g_weights]
                if any((e, g) not in grid for e, g, _ in corners):
                    raise ValueError("В профиле тёмного тока отсутствуют углы прямоугольной сетки для интерполяции")
                method = "bilinear"
            mean = np.zeros((settings["video_height"], settings["video_width"]), dtype=np.float32)
            used = []
            for exposure_value, gain_value, weight in corners:
                entry = grid[exposure_value, gain_value]
                measured = self._load_mean(directory, entry)
                np.multiply(measured, np.float32(weight), out=measured)
                mean += measured
                used.append({"entry_id": entry["id"], "exposure_us": exposure_value,
                             "gain_db": gain_value, "weight": weight, "frame_count": entry["frame_count"],
                             "sha256": entry["sha256"], "parameter_readback": entry.get("parameter_readback")})
            diagnostics = {"profile_id": profile_id, "profile_name": profile["name"], "method": method,
                           "settings": settings, "entries": used, "warnings": copy.deepcopy(profile.get("warnings", []))}
            return mean, diagnostics
