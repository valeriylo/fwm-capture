"""Calibration sessions keep raw measurements and bind saved profiles to a fit."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
import os
import tempfile
import threading
import uuid
from pathlib import Path

from .catalog import MAX_REFERENCE_UPLOAD_BYTES, decode_json, load_catalog, parse_catalog, validate_objects
from .profiles import read_profile, save_profile


def geometry_key(sample: dict) -> tuple:
    settings = sample["settings"]
    # Exposure, gain and pixel depth change amplitudes, not detector coordinates.
    mode = (settings.get("mode") or "").split("@")[0]
    return (
        sample["frame_width"], sample["frame_height"], mode,
        json.dumps(settings.get("binning"), sort_keys=True),
        json.dumps(settings.get("roi"), sort_keys=True),
        sample.get("camera_serial"),
    )


class CalibrationService:
    def __init__(self, reference_path: Path, calibration_dir: Path) -> None:
        self.reference_path = Path(reference_path)
        self.calibration_dir = Path(calibration_dir)
        self._measurements: dict[str, dict] = {}
        self._results: dict[str, dict] = {}
        self._lock = threading.Lock()
        self._references_lock = threading.RLock()

    def _reference_directory(self) -> Path:
        directory = self.calibration_dir / "reference_objects"
        root = self.calibration_dir.absolute()
        # Normalize ancestors (for example macOS /var -> /private/var), then
        # reject aliases in the two managed entries, including Windows junctions.
        root_entry = root.parent.resolve() / root.name
        if (self.calibration_dir.is_symlink() or root_entry.resolve() != root_entry
                or directory.is_symlink() or directory.resolve() != root_entry / "reference_objects"):
            raise ValueError("Каталог эталонов не должен быть символической ссылкой")
        if directory.exists() and not directory.is_dir():
            raise ValueError("Путь эталонов должен быть каталогом")
        return directory

    def _reference_state(self) -> dict:
        self._reference_directory()
        path = self.calibration_dir / ".reference-overrides.json"
        if path.is_symlink():
            raise ValueError("Настройки эталонов не должны быть символической ссылкой")
        if not path.exists():
            return {"version": 1, "labels": {}, "deleted_builtin_ids": []}
        if not path.is_file() or path.stat().st_size > MAX_REFERENCE_UPLOAD_BYTES:
            raise ValueError("Недопустимый файл настроек эталонов")
        state = decode_json(path.read_bytes())
        if (not isinstance(state, dict) or state.get("version") != 1
                or not isinstance(state.get("labels"), dict)
                or not isinstance(state.get("deleted_builtin_ids"), list)
                or len(state["labels"]) > 256 or len(state["deleted_builtin_ids"]) > 128):
            raise ValueError("Недопустимый формат настроек эталонов")
        for object_id in [*state["labels"], *state["deleted_builtin_ids"]]:
            if (not isinstance(object_id, str) or not object_id.strip() or len(object_id) > 128
                    or any(ord(char) < 32 for char in object_id)):
                raise ValueError("Недопустимый идентификатор в настройках эталонов")
        for name in state["labels"].values():
            self._reference_name(name)
        return state

    @staticmethod
    def _reference_name(name: str) -> str:
        if (not isinstance(name, str) or not name.strip() or len(name) > 200
                or any(ord(char) < 32 for char in name)):
            raise ValueError("Укажите название эталона от 1 до 200 символов без управляющих символов")
        return name.strip()

    @staticmethod
    def _replace_json(path: Path, payload: dict) -> None:
        descriptor, temporary = tempfile.mkstemp(prefix=".reference-", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)

    def _save_reference_state(self, state: dict) -> None:
        self._reference_directory()
        path = self.calibration_dir / ".reference-overrides.json"
        if path.is_symlink():
            raise ValueError("Настройки эталонов не должны быть символической ссылкой")
        if (not isinstance(state, dict) or type(state.get("version")) is not int or state["version"] != 1
                or not isinstance(state.get("labels"), dict)
                or not isinstance(state.get("deleted_builtin_ids"), list)
                or len(state["labels"]) > 256 or len(state["deleted_builtin_ids"]) > 256):
            raise ValueError("Недопустимый формат настроек эталонов")
        for object_id in [*state["labels"], *state["deleted_builtin_ids"]]:
            if (not isinstance(object_id, str) or not object_id.strip() or len(object_id) > 128
                    or any(ord(char) < 32 for char in object_id)):
                raise ValueError("Недопустимый идентификатор в настройках эталонов")
        labels = {object_id: self._reference_name(name) for object_id, name in state["labels"].items()}
        builtin_ids = {item["id"] for item in load_catalog(self.reference_path)["objects"]}
        # Catalog upgrades can leave historical tombstones behind. Bound the
        # published state to the current built-ins and retain their deletions.
        normalized = {"version": 1, "labels": labels, "deleted_builtin_ids": list(dict.fromkeys(
            object_id for object_id in state["deleted_builtin_ids"] if object_id in builtin_ids))}
        self.calibration_dir.mkdir(parents=True, exist_ok=True)
        self._replace_json(path, normalized)

    def references(self) -> dict:
        with self._references_lock:
            catalog = load_catalog(self.reference_path)
            state = self._reference_state()
            # Built-in spectra are application resources; user edits belong
            # outside the bundle. A deleted built-in ID can be imported anew.
            catalog["objects"] = [item for item in catalog["objects"]
                                  if item["id"] not in state["deleted_builtin_ids"]]
            directory = self._reference_directory()
            imports = []
            if directory.exists():
                for path in sorted(directory.glob("*.json")):
                    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * MAX_REFERENCE_UPLOAD_BYTES:
                        raise ValueError("Недопустимый сохранённый файл эталонов")
                    record = decode_json(path.read_bytes(), 2 * MAX_REFERENCE_UPLOAD_BYTES)
                    if not isinstance(record, dict) or record.get("version") != 1:
                        raise ValueError("Недопустимый формат сохранённых эталонов")
                    objects = validate_objects(record.get("objects"))
                    for item in objects:
                        item["source_filename"] = record.get("source_filename", "")
                    imports.extend(objects)
            objects = catalog["objects"] + imports
            self._check_catalog_size(objects)
            if len({item["id"] for item in objects}) != len(objects):
                raise ValueError("Повторяющийся идентификатор сохранённого эталона")
            if imports:
                revisions = sorted((item["id"], item["revision"]) for item in imports)
                digest = json.dumps([catalog["revision"], revisions], ensure_ascii=False, separators=(",", ":"))
                catalog["revision"] = hashlib.sha256(digest.encode("utf-8")).hexdigest()
            active_labels = {item["id"]: state["labels"][item["id"]] for item in objects
                             if item["id"] in state["labels"]}
            if active_labels or state["deleted_builtin_ids"]:
                digest = json.dumps([catalog["revision"], active_labels, sorted(state["deleted_builtin_ids"])],
                                    sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                catalog["revision"] = hashlib.sha256(digest.encode("utf-8")).hexdigest()
            # Display names do not change the measured spectrum's revision.
            for item in objects:
                item["label"] = active_labels.get(item["id"], item["label"])
            catalog["objects"] = objects
            return catalog

    def rename_reference(self, object_id: str, name: str) -> dict:
        name = self._reference_name(name)
        with self._references_lock:
            catalog = self.references()
            active_ids = {item["id"] for item in catalog["objects"]}
            if object_id not in active_ids:
                raise KeyError("Эталон не найден в каталоге")
            state = self._reference_state()
            state["labels"] = {key: value for key, value in state["labels"].items() if key in active_ids}
            state["labels"][object_id] = name
            self._save_reference_state(state)
            return self.references()

    def delete_reference(self, object_id: str) -> dict:
        with self._references_lock:
            self.reference(object_id)
            directory = self._reference_directory()
            for path in sorted(directory.glob("*.json")):
                if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * MAX_REFERENCE_UPLOAD_BYTES:
                    raise ValueError("Недопустимый сохранённый файл эталонов")
                record = decode_json(path.read_bytes(), 2 * MAX_REFERENCE_UPLOAD_BYTES)
                if object_id not in record["objects"]:
                    continue
                del record["objects"][object_id]
                if record["objects"]:
                    self._replace_json(path, record)
                else:
                    path.unlink()
                self._discard_reference_measurements(object_id)
                return self.references()
            state = self._reference_state()
            state["deleted_builtin_ids"].append(object_id)
            self._save_reference_state(state)
            self._discard_reference_measurements(object_id)
            return self.references()

    def _discard_reference_measurements(self, object_id: str) -> None:
        # Deleted rows are no longer reachable in the UI and must not occupy
        # its bounded session. Saved profiles keep their independent snapshots.
        with self._lock:
            self._measurements = {key: item for key, item in self._measurements.items()
                                  if item["object_id"] != object_id}

    @staticmethod
    def _check_catalog_size(objects: list[dict]) -> None:
        if len(objects) > 128 or sum(len(item["wavelengths_nm"]) for item in objects) > 262144:
            raise ValueError("Достигнут предел каталога: 128 объектов или 262144 спектральные точки")

    def import_references(self, content: bytes, filename: str) -> dict:
        imported = parse_catalog(content)["objects"]
        if not isinstance(filename, str):
            raise ValueError("Название файла должно быть строкой")
        # The supplied name is display metadata; storage names are always generated.
        display_name = filename.replace("\\", "/").rsplit("/", 1)[-1][:255]
        display_name = "".join(char for char in display_name if ord(char) >= 32) or "references.json"
        with self._references_lock:
            catalog = self.references()
            existing = {item["id"] for item in catalog["objects"]}
            conflicts = [item["id"] for item in imported if item["id"] in existing]
            if conflicts:
                raise ValueError(f"Эталон уже существует: {', '.join(conflicts)}")
            self._check_catalog_size(catalog["objects"] + imported)
            # Reimporting a removed object starts with its new JSON label.
            state = self._reference_state()
            if any(item["id"] in state["labels"] for item in imported):
                for item in imported:
                    state["labels"].pop(item["id"], None)
                self._save_reference_state(state)
            record = {"version": 1, "source_filename": display_name, "objects": {
                item["id"]: {"label": item["label"], "wavelengths": item["wavelengths_nm"],
                             "intensity": item["intensity"]} for item in imported}}
            directory = self._reference_directory()
            directory.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".import-", suffix=".tmp", dir=directory)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump(record, stream, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                    stream.flush()
                    os.fsync(stream.fileno())
                # Linking publishes a complete file atomically without replacing
                # an existing record, including on an unlikely UUID collision.
                for _ in range(10):
                    try:
                        os.link(temporary, directory / f"{uuid.uuid4().hex}.json")
                        break
                    except FileExistsError:
                        continue
                else:
                    raise ValueError("Не удалось создать уникальный файл эталонов")
            finally:
                Path(temporary).unlink(missing_ok=True)
            catalog = self.references()
            return {**catalog, "imported_ids": [item["id"] for item in imported]}

    def reference(self, object_id: str) -> tuple[dict, str]:
        catalog = self.references()
        for item in catalog["objects"]:
            if item["id"] == object_id:
                return item, catalog["revision"]
        raise KeyError("Эталон не найден в каталоге")

    def add_measurement(self, object_id: str, revision: str, raw: dict,
                        object_reference_revision: str | None = None) -> dict:
        with self._references_lock:
            reference, current_revision = self.reference(object_id)
            if (reference["revision"] != object_reference_revision if object_reference_revision is not None
                    else current_revision != revision):
                raise ValueError("calib.json изменился во время измерения. Повторите измерение.")
            measurement = copy.deepcopy(raw)
            measurement.update(
                measurement_id=f"measure_{uuid.uuid4().hex[:16]}",
                object_id=object_id, label=reference["label"], reference_revision=revision,
                object_reference_revision=reference["revision"],
            )
            with self._lock:
                if len(self._measurements) >= 32:
                    raise ValueError("Достигнут предел 32 измерений. Удалите ненужные измерения.")
                self._measurements[measurement["measurement_id"]] = measurement
        return copy.deepcopy(measurement)

    def remove_measurement(self, measurement_id: str) -> None:
        with self._lock:
            if measurement_id not in self._measurements:
                raise KeyError("Измерение не найдено; возможно, программа была перезапущена.")
            del self._measurements[measurement_id]

    def restore_profile_measurements(self, profile_id: str) -> dict:
        profile = read_profile(self.calibration_dir, profile_id)
        provenance = profile.get("provenance", {})
        samples = provenance.get("measurements") if isinstance(provenance, dict) else None
        if not isinstance(samples, list) or not 1 <= len(samples) <= 32:
            raise ValueError("В профиле нет сохранённых измерений")
        options = provenance.get("solver_options", {})
        result = profile.get("result", {})
        if not isinstance(options, dict) or not isinstance(result, dict):
            raise ValueError("Некорректные параметры сохранённого расчёта")
        wavelengths = result.get("wavelengths_nm")
        if (not isinstance(wavelengths, list) or not 2 <= len(wavelengths) <= 2048
                or any(type(value) not in (int, float) or not 0 < value <= 100000 for value in wavelengths)
                or any(right <= left for left, right in zip(wavelengths, wavelengths[1:]))):
            raise ValueError("Некорректный диапазон сохранённого расчёта")
        model = options.get("model", "auto")
        derivative, peaks = options.get("use_derivative", True), options.get("use_peaks", True)
        if model not in ("auto", "linear") or type(derivative) is not bool or type(peaks) is not bool:
            raise ValueError("Некорректные настройки сохранённого расчёта")
        direction = result.get("direction", "auto") if result.get("direction_source") == "manual" else "auto"
        if direction not in ("auto", "increasing", "decreasing"):
            raise ValueError("Некорректное направление сохранённого расчёта")
        restored = []
        with self._references_lock:
            catalog = self.references()
            references = {item["id"]: item for item in catalog["objects"]}
            for sample in samples:
                if (not isinstance(sample, dict) or not isinstance(sample.get("object_id"), str)
                        or sample["object_id"] not in references):
                    raise ValueError("Эталон сохранённых измерений больше не доступен")
                reference = references[sample["object_id"]]
                if (sample.get("object_reference_revision") != reference["revision"]
                        if sample.get("object_reference_revision") is not None
                        else sample.get("reference_revision") != catalog["revision"]):
                    raise ValueError("Спектры эталонов изменились. Повторите измерения.")
                width, height = sample.get("frame_width"), sample.get("frame_height")
                if any(type(value) is not int or not 1 <= value <= 8192 for value in (width, height)):
                    raise ValueError("Некорректный размер сохранённого кадра")
                intensity = sample.get("intensity")
                if (not isinstance(intensity, list) or len(intensity) != height
                        or any(type(value) not in (int, float) or not math.isfinite(value) for value in intensity)):
                    raise ValueError("Сохранённый спектр должен содержать все строки кадра")
                if (type(sample.get("frame_count")) is not int or not 1 <= sample["frame_count"] <= 64
                        or sample.get("bit_depth") not in (8, 16)
                        or type(sample.get("saturated_fraction")) not in (int, float)
                        or not 0 <= sample["saturated_fraction"] <= 1):
                    raise ValueError("Некорректные параметры сохранённого измерения")
                region, settings = sample.get("region"), sample.get("settings")
                if (not isinstance(region, dict) or any(type(region.get(key)) is not int
                        for key in ("x_start", "x_end", "y_start", "y_end"))
                        or not 0 <= region["x_start"] < region["x_end"] <= width
                        or not 0 <= region["y_start"] < region["y_end"] <= height
                        or region["y_end"] - region["y_start"] < 17):
                    raise ValueError("Сохранённая область должна содержать не меньше 17 строк внутри кадра")
                if (not isinstance(settings, dict) or not isinstance(settings.get("binning"), dict)
                        or any(type(settings["binning"].get(axis)) is not int or settings["binning"][axis] not in (1, 2)
                               for axis in ("horizontal", "vertical"))
                        or settings.get("pixel_format") not in ("mono8", "mono16")
                        or not isinstance(settings.get("mode"), str)
                        or any(type(settings[key]) not in (int, float) or not math.isfinite(settings[key])
                               for key in ("exposure_us", "gain_db") if settings.get(key) is not None)):
                    raise ValueError("Некорректные настройки сохранённой камеры")
                measurement = copy.deepcopy(sample)
                measurement.update(measurement_id=f"measure_{uuid.uuid4().hex[:16]}", label=reference["label"])
                restored.append(measurement)
            first = restored[0]
            bounds = {key: first["region"][key] for key in ("y_start", "y_end")}
            if any(geometry_key(item) != geometry_key(first) or
                   any(item["region"][key] != bounds[key] for key in bounds) for item in restored):
                raise ValueError("В профиле разные области Y или геометрия. Повторите измерения в одном диапазоне.")
            with self._lock:
                if len(self._measurements) + len(restored) > 32:
                    raise ValueError("Достигнут предел 32 измерений. Удалите ненужные измерения.")
                self._measurements.update({item["measurement_id"]: item for item in restored})
        return {"measurements": copy.deepcopy(restored), "search_region": bounds,
                "minimum_nm": wavelengths[0], "maximum_nm": wavelengths[-1], "channels": len(wavelengths),
                "direction": direction,
                "model": model, "use_derivative": derivative, "use_peaks": peaks}

    def _record_failed_solve(self, payload: dict) -> None:
        try:
            self._reference_directory()
            directory = self.calibration_dir / "diagnostics"
            expected = self.calibration_dir.parent.resolve() / self.calibration_dir.name / "diagnostics"
            if directory.is_symlink() or directory.resolve() != expected:
                raise ValueError("Каталог диагностики не должен быть символической ссылкой")
            # Service callers may supply NumPy signals; archive native numbers,
            # without changing the solver's independent in-memory snapshot.
            serialized = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False,
                                                default=lambda value: value.tolist()))
            directory.mkdir(parents=True, exist_ok=True)
            self._replace_json(directory / f"failed-{uuid.uuid4().hex}.json", serialized)
        except (OSError, ValueError, TypeError, AttributeError):
            logging.exception("Cannot save failed calibration measurements for diagnostics")

    def solve(self, measurement_ids: list[str], minimum_nm: float, maximum_nm: float, channels: int,
              direction: str = "auto", *, model: str = "auto", use_derivative: bool = True,
              search_region: dict | None = None, use_peaks: bool = True) -> dict:
        from .solver import solve_calibration

        measurement_ids = list(measurement_ids)
        if not measurement_ids or len(set(measurement_ids)) != len(measurement_ids):
            raise ValueError("Выберите хотя бы одно измерение без повторов.")
        catalog = self.references()
        with self._lock:
            try:
                measurements = [copy.deepcopy(self._measurements[item]) for item in measurement_ids]
            except KeyError as exc:
                raise KeyError("Измерение недоступно. Снимите объект повторно.") from exc
        references = {item["id"]: item for item in catalog["objects"]}
        if any(item["object_id"] not in references or (
                item["object_reference_revision"] != references[item["object_id"]]["revision"]
                if item.get("object_reference_revision") is not None
                else item["reference_revision"] != catalog["revision"]) for item in measurements):
            raise ValueError("Эталоны в calib.json изменились. Снимите объекты повторно.")
        if any(geometry_key(item) != geometry_key(measurements[0]) for item in measurements[1:]):
            raise ValueError("Измерения сделаны с разной геометрией кадра или разными камерами. Повторите их с одним биннингом и ROI.")
        options = {"model": model, "use_derivative": use_derivative}
        if search_region is not None:
            options["search_region"] = copy.deepcopy(search_region)
        if use_peaks is not True:
            options["use_peaks"] = use_peaks
        try:
            result = solve_calibration(measurements, catalog["objects"], minimum_nm, maximum_nm, channels, direction,
                                       **options)
        except ValueError as exc:
            self._record_failed_solve({"version": 1, "error": str(exc), "measurements": measurements,
                "reference_objects": [copy.deepcopy(references[key]) for key in dict.fromkeys(
                    item["object_id"] for item in measurements)],
                "solver_options": {"minimum_nm": minimum_nm, "maximum_nm": maximum_nm, "channels": channels,
                                   "direction": direction, **options, "use_peaks": use_peaks}})
            raise
        used_references = [copy.deepcopy(references[object_id]) for object_id in dict.fromkeys(
            item["object_id"] for item in measurements)]
        object_revisions = {item["id"]: item["revision"] for item in used_references}
        result.update(
            result_id=f"fit_{uuid.uuid4().hex[:16]}", reference_revision=catalog["revision"],
            measurement_ids=measurement_ids, camera_serial=measurements[0].get("camera_serial"),
            camera_model=measurements[0].get("camera_model"),
            object_reference_revisions=object_revisions,
            provenance={"reference_revision": catalog["revision"], "measurements": measurements,
                        "object_reference_revisions": copy.deepcopy(object_revisions),
                        "reference_objects": used_references,
                        "solver_options": {**options, "use_peaks": use_peaks}},
        )
        with self._lock:
            if len(self._results) >= 16:
                del self._results[next(iter(self._results))]
            self._results[result["result_id"]] = copy.deepcopy(result)
        return result

    def save(self, name: str, result_id: str) -> dict:
        with self._lock:
            if result_id not in self._results:
                raise KeyError("Результат расчёта недоступен. Выполните расчёт повторно.")
            result = copy.deepcopy(self._results[result_id])
        catalog = self.references()
        revisions = {item["id"]: item["revision"] for item in catalog["objects"]}
        expected = result.get("object_reference_revisions")
        if (any(revisions.get(object_id) != revision for object_id, revision in expected.items())
                if expected is not None else catalog["revision"] != result["reference_revision"]):
            raise ValueError("Эталоны изменились после расчёта. Выполните расчёт повторно.")
        return save_profile(self.calibration_dir, name, result)
