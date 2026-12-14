"""Exclusive, cancellable acquisition of native averaged dark frames."""
from __future__ import annotations

import copy
from contextlib import contextmanager
from dataclasses import dataclass, field
import math
import shutil
import threading
import time
import uuid

import numpy as np

from shared.schemas.dark_current import DarkCurrentRequest
from tis_camera.binning import SensorBinning
from tis_camera.modes import CaptureMode, parse_mode
from tis_camera.roi import SensorRoi

from .store import MAX_FRAME_BYTES, MAX_PROFILE_BYTES


class DarkCurrentBusyError(RuntimeError):
    """A camera mutation conflicts with an active dark-current job."""


class _Features:
    """Read the connected SDK's actual features without probing/opening a device."""

    def __init__(self, session):
        self.session = session
        self.aravis = getattr(session, "backend_name", "ic4") == "aravis"
        self.device = session.device if self.aravis else session.grabber.device_property_map

    def read(self, name, kind="int"):
        if self.aravis:
            return getattr(self.device, f"get_{'integer' if kind == 'int' else kind}_feature_value")(name)
        return getattr(self.device, f"get_value_{'str' if kind == 'string' else kind}")(name)

    def write(self, name, value, kind="int"):
        if self.aravis:
            getattr(self.device, f"set_{'integer' if kind == 'int' else kind}_feature_value")(name, value)
        else:
            self.device.set_value(name, value)

    def limits(self, name, kind="int"):
        try:
            if self.aravis:
                prefix = "integer" if kind == "int" else kind
                minimum, maximum = getattr(self.device, f"get_{prefix}_feature_bounds")(name)
                try:
                    increment = getattr(self.device, f"get_{prefix}_feature_increment")(name)
                except Exception:
                    increment = None
            else:
                prop = getattr(self.device, f"find_{'integer' if kind == 'int' else kind}")(name)
                minimum, maximum = prop.minimum, prop.maximum
                try:
                    increment = prop.increment if prop.increment_mode.name == "INCREMENT" else None
                except Exception:
                    increment = None
            if not all(math.isfinite(float(value)) for value in (minimum, maximum)) or minimum > maximum:
                raise ValueError("invalid feature limits")
            return {"min": minimum, "max": maximum, "increment": increment}
        except Exception as exc:
            raise ValueError(f"Камера не сообщает допустимые значения {name}; сбор тёмного тока недоступен") from exc

    def pixel_formats(self):
        if self.aravis:
            values = self.session.camera.dup_available_pixel_formats_as_strings()
        else:
            values = [entry.name for entry in self.device.find_enumeration("PixelFormat").entries
                      if entry.is_available]
        return {str(value).lower() for value in values}

    def snapshot(self):
        result = {name: self.read(name) for name in (
            "Width", "Height", "OffsetX", "OffsetY", "BinningHorizontal", "BinningVertical")}
        result.update({name: self.read(name, "float") for name in ("ExposureTime", "Gain", "AcquisitionFrameRate")})
        result["PixelFormat"] = self.read("PixelFormat", "string")
        for name in ("ExposureAuto", "GainAuto", "OffsetAutoCenter"):
            try:
                result[name] = self.read(name, "string")
            except Exception:
                pass  # Optional GenICam features are absent on some cameras.
        return result

    def restore(self, values):
        for name in ("ExposureAuto", "GainAuto", "OffsetAutoCenter"):
            if name in values:
                self.write(name, "Off", "string")
        self.write("PixelFormat", values["PixelFormat"], "string")
        for name in ("OffsetX", "OffsetY"):
            self.write(name, 0)
        # Shrink while the old binning is still active: its current full width
        # may exceed the maximum after switching back to larger binning.
        for name in ("Width", "Height"):
            limits = self.limits(name)
            value = max(limits["min"], min(self.read(name), values[name]))
            increment = limits["increment"] or 1
            value -= (value - limits["min"]) % increment
            self.write(name, int(value))
        for name in ("BinningHorizontal", "BinningVertical", "Width", "Height", "OffsetX", "OffsetY"):
            self.write(name, values[name])
        # A long dark exposure can reduce the current frame-rate limit. Restore
        # the saved exposure before requesting the original, faster cadence.
        for name in ("ExposureTime", "Gain", "AcquisitionFrameRate"):
            self.write(name, values[name], "float")
        for name in ("ExposureAuto", "GainAuto", "OffsetAutoCenter"):
            if name in values:
                self.write(name, values[name], "string")
        restored = self.snapshot()
        for name, value in values.items():
            current = restored.get(name)
            if isinstance(value, (int, float)):
                equal = current is not None and math.isclose(float(current), float(value), rel_tol=1e-7, abs_tol=1e-7)
            else:
                equal = current == value
            if not equal:
                raise RuntimeError(f"Камера не восстановила исходное значение {name}")


@dataclass
class _Job:
    job_id: str
    total: int
    estimated_seconds: float
    cancel_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    status: str = "running"
    stage: str = "preparing"
    completed: int = 0
    started: float = field(default_factory=time.monotonic)
    finished: float | None = None
    current: dict | None = None
    error: str | None = None
    profile_id: str | None = None
    warnings: list[str] = field(default_factory=list)
    planned_completed: float = 0.0
    request: dict = field(default_factory=dict)


class DarkCurrentController:
    def __init__(self, manager, preview, recording, store):
        self._manager, self._preview, self._recording, self.store = manager, preview, recording, store
        self._lock = threading.RLock()
        self._operations = 0
        self._jobs: dict[str, _Job] = {}
        self._active: _Job | None = None

    @contextmanager
    def camera_operation(self):
        # Reserve before asynchronous dispatch; never hold a thread lock across
        # an await. Dark start checks this count under the same lock.
        with self._lock:
            if self._active is not None:
                raise DarkCurrentBusyError("Камера занята сбором тёмного тока")
            self._operations += 1
        try:
            yield
        finally:
            with self._lock:
                self._operations -= 1

    def _check_ready(self):
        if self._active is not None or self._operations:
            raise RuntimeError("Камера занята другой операцией или сбором тёмного тока")
        if self._recording.is_recording():
            raise RuntimeError("Нельзя собирать тёмный ток во время записи или обработки")
        if not self._manager.is_connected:
            raise RuntimeError("Камера не подключена")

    @staticmethod
    def _inside(value, limits, name):
        if not limits["min"] <= value <= limits["max"]:
            raise ValueError(f"{name}: значение {value:g} вне диапазона камеры {limits['min']:g}…{limits['max']:g}")

    @staticmethod
    def _integer_grid(value, limits, name):
        DarkCurrentController._inside(value, limits, name)
        increment = limits.get("increment")
        if increment and (value - limits["min"]) % increment:
            raise ValueError(f"{name}: значение не соответствует шагу камеры {increment}")

    def _make_plan(self, request):
        request = DarkCurrentRequest.model_validate(request).model_dump()
        with self._manager._lock:
            features = _Features(self._manager.session)
            limits = {name: features.limits(name, "float") for name in ("ExposureTime", "Gain", "AcquisitionFrameRate")}
            integer_limits = {name: features.limits(name) for name in (
                "Width", "Height", "OffsetX", "OffsetY", "BinningHorizontal", "BinningVertical")}
            current_binning = (int(features.read("BinningHorizontal")), int(features.read("BinningVertical")))
            sensor = []
            for index, name in enumerate(("Width", "Height")):
                try:
                    size = int(features.read(f"Sensor{name}"))
                except Exception:
                    size = int(integer_limits[name]["max"] * current_binning[index])
                if size <= 0:
                    raise ValueError("Камера не сообщает размер сенсора")
                sensor.append(size)
            formats = features.pixel_formats()
            connected = self._manager.get_status()
        mode = parse_mode(request["mode"]) if request["mode"] else CaptureMode(*sensor, float(limits["AcquisitionFrameRate"]["max"]))
        if not math.isfinite(mode.fps):
            raise ValueError("FPS режима должен быть конечным положительным числом")
        if mode.width > sensor[0] or mode.height > sensor[1]:
            raise ValueError("Режим превышает размер подключённой камеры")
        # FPS bounds belong to the current format/ROI/exposure, not to every
        # configuration in this plan. Apply and verify each target at runtime.
        for minimum, maximum, name in ((request["exposure_min_us"], request["exposure_max_us"], "ExposureTime"),
                                       (request["gain_min_db"], request["gain_max_db"], "Gain")):
            self._inside(minimum, limits[name], name)
            self._inside(maximum, limits[name], name)
        if any(value not in formats for value in request["pixel_formats"]):
            raise ValueError("Камера не поддерживает выбранную глубину сигнала")
        exposures = np.geomspace(request["exposure_min_us"], request["exposure_max_us"], request["exposure_points"]).tolist()
        gains = np.linspace(request["gain_min_db"], request["gain_max_db"], request["gain_points"]).tolist()
        configurations = []
        estimated_bytes, estimated_seconds = 0, 0.0
        roi = request["roi"]
        if roi and (roi["x"] + roi["width"] > mode.width or roi["y"] + roi["height"] > mode.height):
            raise ValueError("ROI выходит за границы выбранного режима")
        for binning in request["binnings"]:
            bh, bv = binning["horizontal"], binning["vertical"]
            self._integer_grid(bh, integer_limits["BinningHorizontal"], "Биннинг X")
            self._integer_grid(bv, integer_limits["BinningVertical"], "Биннинг Y")
            size = (roi["width"], roi["height"]) if roi else (mode.width, mode.height)
            offsets = (roi["x"], roi["y"]) if roi else (0, 0)
            dimensions = []
            for axis, (name, factor) in enumerate((("Width", bh), ("Height", bv))):
                if size[axis] % factor or offsets[axis] % factor:
                    raise ValueError("Размер и смещения ROI должны соответствовать каждому выбранному биннингу")
                output, offset = size[axis] // factor, offsets[axis] // factor
                shape_limits = dict(integer_limits[name], max=sensor[axis] // factor)
                self._integer_grid(output, shape_limits, name)
                offset_name = "OffsetX" if axis == 0 else "OffsetY"
                offset_limits = dict(integer_limits[offset_name], max=sensor[axis] // factor - output)
                self._integer_grid(offset, offset_limits, offset_name)
                dimensions.append(output)
            frame_bytes = dimensions[0] * dimensions[1] * 4
            if frame_bytes > MAX_FRAME_BYTES:
                raise ValueError("Средний кадр тёмного тока превышает допустимый размер")
            for pixel_format in request["pixel_formats"]:
                for exposure in exposures:
                    for gain in gains:
                        duration = (request["frame_count"] + 3) * max(exposure / 1e6, 1 / min(mode.fps, 60)) + .1
                        configurations.append({"mode": mode.as_string(), "pixel_format": pixel_format,
                                               "binning": binning.copy(), "roi": copy.deepcopy(roi),
                                               "exposure_us": exposure, "gain_db": gain,
                                               "frame_width": dimensions[0], "frame_height": dimensions[1],
                                               "_planned_seconds": duration})
                        estimated_bytes += frame_bytes + 1024  # Conservative .npy/header allowance.
                        estimated_seconds += duration
        if estimated_bytes > MAX_PROFILE_BYTES:
            raise ValueError("Профиль тёмного тока превышает 2 ГиБ; уменьшите сетку настроек или ROI")
        path = self.store.root
        while not path.exists():
            path = path.parent
        required_free = estimated_bytes + max(64 * 1024 * 1024, estimated_bytes // 10)
        if shutil.disk_usage(path).free < required_free:
            raise ValueError("Недостаточно свободного места для профиля тёмного тока и запаса на сохранение")
        request["mode"] = mode.as_string()
        plan = {"configurations": len(configurations), "total_configurations": len(configurations),
                "frames": len(configurations) * (request["frame_count"] + 3),
                "frame_count": request["frame_count"], "settle_frames": 3,
                "estimated_seconds": estimated_seconds, "estimated_bytes": estimated_bytes,
                "exposures_us": exposures, "gains_db": gains, "mode": mode.as_string(),
                "camera_serial": connected.serial, "camera_model": connected.model,
                "warnings": []}
        return request, plan, configurations, limits

    def plan(self, request):
        with self._lock:
            self._check_ready()
            return self._make_plan(request)[1]

    def start(self, request):
        with self._lock:
            self._check_ready()
            request, plan, configurations, limits = self._make_plan(request)
            job = _Job(f"darkjob_{uuid.uuid4().hex}", len(configurations), plan["estimated_seconds"],
                       warnings=plan["warnings"].copy(), request=copy.deepcopy(request))
            self._jobs[job.job_id], self._active = job, job
            job.thread = threading.Thread(target=self._run, args=(job, request, plan, configurations, limits),
                                          name=f"dark-current-{job.job_id}", daemon=False)
            try:
                job.thread.start()
            except BaseException:
                self._active = None
                del self._jobs[job.job_id]
                raise
            return self._status(job)

    def _status(self, job):
        elapsed = max(0.0, (job.finished or time.monotonic()) - job.started)
        remaining = max(0.0, (elapsed / job.planned_completed * (job.estimated_seconds - job.planned_completed)
                              if job.planned_completed else job.estimated_seconds - elapsed))
        if job.stage in {"restoring", "finalizing"} or job.status == "cancelling":
            remaining = None
        if job.finished is not None:
            remaining = 0.0
        progress = 1.0 if job.status == "completed" else min(.99, job.completed / job.total)
        return {"job_id": job.job_id, "status": job.status, "progress": progress,
                "completed_configurations": job.completed, "total_configurations": job.total,
                "elapsed_seconds": elapsed, "remaining_seconds": remaining, "stage": job.stage,
                "error": job.error, "profile_id": job.profile_id, "warnings": job.warnings.copy(),
                "current_configuration": copy.deepcopy(job.current), "request": copy.deepcopy(job.request)}

    def status(self, job_id):
        with self._lock:
            if job_id not in self._jobs:
                raise KeyError(job_id)
            return self._status(self._jobs[job_id])

    def active(self):
        with self._lock:
            return self._status(self._active) if self._active is not None else None

    def cancel(self, job_id):
        with self._lock:
            if job_id not in self._jobs:
                raise KeyError(job_id)
            job = self._jobs[job_id]
            if job.finished is None:
                job.status = "cancelling"
                job.cancel_event.set()
            return self._status(job)

    def finish(self):
        with self._lock:
            job = self._active
            if job is None:
                return
            job.cancel_event.set()
            job.status = "cancelling"
            thread = job.thread
        if thread is not None:
            thread.join()

    def _update(self, job, **fields):
        with self._lock:
            for name, value in fields.items():
                setattr(job, name, value)

    def _run(self, job, request, plan, configurations, limits):
        snapshot = None
        original = None
        profile_id = None
        published = None
        terminal, error = "completed", None
        try:
            snapshot = self._preview.snapshot_configuration()
            self._preview.stop()
            with self._manager._lock:
                original = _Features(self._manager.session).snapshot()
            profile_id = self.store.create(request["name"], plan["camera_serial"], plan["camera_model"], request)
            seen = set()
            for configuration in configurations:
                if job.cancel_event.is_set():
                    raise InterruptedError("Сбор тёмного тока отменён")
                self._update(job, current={key: value for key, value in configuration.items() if not key.startswith("_")},
                             stage="settling_and_averaging")
                roi = configuration["roi"]
                self._preview.start(mode=configuration["mode"], pixel_format=configuration["pixel_format"],
                                    binning=SensorBinning(**configuration["binning"]),
                                    roi=SensorRoi.from_xywh(**roi) if roi else None,
                                    exposure_us=configuration["exposure_us"], gain_db=configuration["gain_db"],
                                    encode_jpeg=False)
                averaged = self._preview.average_native_frames(request["frame_count"], job.cancel_event, settle_frames=3)
                settings = averaged["settings"]
                frame_rate = averaged.get("frame_rate")
                if (isinstance(frame_rate, bool) or not isinstance(frame_rate, (int, float))
                        or not math.isfinite(frame_rate) or frame_rate <= 0):
                    raise RuntimeError("Камера не подтвердила установленную частоту кадров")
                requested_rate = parse_mode(configuration["mode"]).fps
                if frame_rate < requested_rate * .999:
                    with self._lock:
                        warning = ("Для части настроек камера ограничила частоту кадров; "
                                   "фактически установленная частота сохранена с каждым измерением.")
                        if warning not in job.warnings:
                            job.warnings.append(warning)
                self._update(job, current=dict(
                    {key: value for key, value in configuration.items() if not key.startswith("_")}, frame_rate=frame_rate))
                for name, key in (("ExposureTime", "exposure_us"), ("Gain", "gain_db")):
                    value = settings.get(key)
                    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                        raise RuntimeError("Камера не подтвердила экспозицию или усиление")
                    self._inside(value, limits[name], name)
                expected_bits = 8 if configuration["pixel_format"] == "mono8" else 16
                if (averaged["frame_width"], averaged["frame_height"], averaged["bit_depth"]) != (
                        configuration["frame_width"], configuration["frame_height"], expected_bits):
                    raise RuntimeError("Фактическая геометрия или глубина сигнала отличается от плана")
                if settings.get("binning") != configuration["binning"] or settings.get("pixel_format") != configuration["pixel_format"]:
                    raise RuntimeError("Камера не применила запрошенный биннинг или формат пикселя")
                bh, bv = configuration["binning"]["horizontal"], configuration["binning"]["vertical"]
                expected_roi = {"offset_x": roi["x"] // bh if roi else 0, "offset_y": roi["y"] // bv if roi else 0,
                                "width": configuration["frame_width"], "height": configuration["frame_height"]}
                if settings.get("roi") != expected_roi:
                    raise RuntimeError("Камера не применила запрошенные смещения ROI")
                key = (configuration["pixel_format"], bh, bv, settings["exposure_us"], settings["gain_db"])
                if key in seen:
                    raise RuntimeError("Камера округлила разные точки сетки к одинаковым настройкам; уменьшите число точек")
                seen.add(key)
                if any(not math.isclose(settings[name], configuration[name], rel_tol=1e-7, abs_tol=1e-7)
                       for name in ("exposure_us", "gain_db")):
                    with self._lock:
                        warning = "Часть параметров округлена камерой; сохранены фактические значения экспозиции и усиления."
                        if warning not in job.warnings:
                            job.warnings.append(warning)
                settings = dict(settings, camera_serial=plan["camera_serial"], video_width=averaged["frame_width"],
                                video_height=averaged["frame_height"], bits_per_pixel=averaged["bit_depth"],
                                sensor_roi=expected_roi, parameter_readback=averaged["parameter_readback"],
                                frame_rate=frame_rate)
                self._update(job, stage="saving")
                self.store.add_entry(profile_id, averaged["mean"], settings, averaged["frame_count"])
                self._update(job, completed=job.completed + 1,
                             planned_completed=job.planned_completed + configuration["_planned_seconds"])
        except InterruptedError:
            terminal = "cancelled"
        except BaseException as exc:
            terminal, error = "failed", str(exc)
        finally:
            self._update(job, stage="restoring")
            try:
                self._preview.stop()
                if original is not None:
                    with self._manager._lock:
                        _Features(self._manager.session).restore(original)
                    self._preview.restore_configuration(snapshot, exposure_us=original["ExposureTime"], gain_db=original["Gain"])
                elif snapshot is not None:
                    self._preview.restore_configuration(snapshot)
            except BaseException as exc:
                terminal = "failed"
                error = f"{error + '; ' if error else ''}Не удалось восстановить камеру: {exc}"
            if terminal == "completed" and job.cancel_event.is_set():
                terminal = "cancelled"
            if profile_id is not None:
                try:
                    if terminal == "completed":
                        self._update(job, stage="finalizing")
                        published = self.store.complete(profile_id, job.warnings)
                    else:
                        self.store.abort(profile_id)
                except BaseException as exc:
                    terminal, error = "failed", str(exc)
                    try:
                        self.store.abort(profile_id)
                    except Exception as abort_error:
                        error += f"; очистка незавершённого профиля: {abort_error}"
            # Completion and a last-moment cancel share one decision point.
            # A newly published profile is removed if cancel arrived during
            # its disk validation/commit; it never replaces existing profiles.
            with self._lock:
                if terminal == "completed" and not job.cancel_event.is_set():
                    job.profile_id = published["id"]
                    job.status, job.error, job.stage, job.finished = terminal, error, terminal, time.monotonic()
                    self._active = None
                    return
                if terminal == "completed":
                    terminal = "cancelled"
            if published is not None:
                try:
                    self.store.delete(published["id"])
                except Exception as exc:
                    terminal, error = "failed", f"Не удалось убрать отменённый профиль: {exc}"
            with self._lock:
                job.status, job.error, job.stage, job.finished = terminal, error, terminal, time.monotonic()
                self._active = None
