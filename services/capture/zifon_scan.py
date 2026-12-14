from __future__ import annotations

import copy
import json
import threading
import time
from pathlib import Path


class ScanCancelled(Exception):
    pass


class ZifonScan:
    """Own the head until the camera and file have finished, independent of UI."""

    def __init__(self, head, owner, config, output: Path, camera_stop: threading.Event, *, frame_timeout_s=2):
        self.head, self.owner, self.config = head, owner, config
        self.camera_stop = camera_stop
        self.ready = threading.Event()
        self.camera_allowed = threading.Event()
        self.cancelled = threading.Event()
        self.camera_done = threading.Event()
        self.lock = threading.RLock()
        self.thread = threading.Thread(target=self._run, daemon=True, name="zifon-scan")
        self.path = output.with_name(output.stem+"_zifon.jsonl")
        self._trace = None
        self._previous = None
        self._armed = False
        self._last_frame_at = None
        self._frame_timeout_s = frame_timeout_s
        self._state = dict(phase="preparing", result=None, direction=config.direction,
                           speed=config.speed, requested_deg=config.angle_deg,
                           progress_deg=0.0, origin_h=None, current_h=None,
                           motion_start_ns=None, motion_end_ns=None, stop_confirmed=False,
                           telemetry_path=str(self.path), error=None,
                           boundary_method="host_monotonic_telemetry_brackets",
                           angle_tolerance_deg=1.0, zero_crossing_supported=False)
        head.reserve_scan(owner, self.cancelled, config.direction, config.angle_deg, center_h=config.center_h)

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self._state)

    def _update(self, **values):
        with self.lock:
            self._state.update(values)

    def start(self):
        try:
            self.thread.start()
        except BaseException:
            self.head.release_scan(self.owner)
            raise

    def frame_received(self):
        self._last_frame_at = time.monotonic()
        self.ready.set()

    def cancel(self):
        self.cancelled.set()
        # STOP never waits for the camera writer or finalization lock.
        self.head.stop(owner=self.owner)

    def _check(self):
        if self.cancelled.is_set():
            raise ScanCancelled()
        if self._armed and self._last_frame_at is not None and time.monotonic()-self._last_frame_at > self._frame_timeout_s:
            raise RuntimeError("Камера перестала сохранять новые кадры. Проход остановлен.")
        if self.camera_done.is_set() or self.camera_stop.is_set():
            raise RuntimeError("Камера прекратила запись до завершения прохода.")

    def _observe(self):
        state = self.head.status()
        sample = state.get("feedback_at_ns")
        if state.get("fresh") and sample and (self._previous is None or sample > self._previous[0]):
            h = state["h"]
            if self._armed and self._previous is not None and h != self._previous[1]:
                if self._state["motion_start_ns"] is None:
                    self._update(motion_start_ns=self._previous[0])
                self._update(motion_end_ns=sample)
            self._previous = (sample, h)
            self._update(current_h=h)
            scan = state.get("scan")
            if self._armed and scan:
                self._update(origin_h=scan["origin_h"], progress_deg=max(0, scan["progress_deg"]))
            if self._trace:
                self._trace.write(json.dumps(dict(received_ns=time.monotonic_ns(), feedback_at_ns=sample,
                    h=h, v=state["v"], h_raw=state["h_raw"], v_raw=state["v_raw"],
                    h_speed=state["h_speed"], phase=state["phase"]))+"\n")
        if self._armed and state.get("phase") in {"stopping", "retrying_start", "moving"}:
            self._update(phase=state["phase"], startup_retries=(state.get('scan') or {}).get('startup_retries', 0))
        return state

    def _wait_action(self, kind, value, timeout):
        self._check()
        self.head.submit(kind, value, owner=self.owner)
        deadline = time.monotonic()+timeout
        while True:
            self._check()
            state = self._observe()
            if not state["connected"] or state["fault"]:
                raise RuntimeError(state.get("error") or "Связь с Zyfon потеряна.")
            if not state["operation"]:
                result = state.get("last_operation")
                if not result or result["kind"] != kind or state.get("error"):
                    raise RuntimeError(state.get("error") or "Команда Zyfon не завершена.")
                return result["result"]
            if time.monotonic() >= deadline:
                raise RuntimeError("Истекло время ожидания команды Zyfon.")
            self.cancelled.wait(.02)

    def _stop_head(self):
        self._update(phase="stopping")
        self.head.stop(owner=self.owner)
        deadline = time.monotonic()+3
        while time.monotonic() < deadline:
            try:
                state = self._observe()
            except OSError:
                state = self.head.status()
            if not state["may_be_moving"] and not state["operation"]:
                return not state["fault"]
            if not state["connected"]:
                break
            time.sleep(.02)
        return False

    def _set_speed(self, value):
        result = self._wait_action("speed_h", value, 8)
        if result.get("confirmed") != "1" or self.head.status()["h_speed"] != value:
            raise RuntimeError("Скорость H не подтверждена головкой.")
        self._wait_ready()

    def _wait_ready(self):
        deadline = time.monotonic()+5
        while not self.head.status()["control_ready"]:
            self._check(); self._observe()
            if time.monotonic() >= deadline:
                raise RuntimeError("Связь Zyfon не готова к движению.")
            self.cancelled.wait(.02)

    def _run(self):
        result, error = "failed", None
        try:
            self._trace = self.path.open("x", encoding="utf-8", buffering=8192)
            self._check()
            sweep_tenths = round(self.config.angle_deg*10)
            if self.config.center_h is not None:
                start_h = self.config.center_h-self.config.angle_deg/2
                end_h = self.config.center_h+self.config.angle_deg/2
                delta = start_h-self.head.status()["h"]
                if abs(delta) >= .5:
                    self._update(phase="positioning", positioning_speed=6)
                    self._set_speed(6)
                    positioning = self._wait_action("scan_right" if delta > 0 else "scan_left", round(abs(delta)*10), 1807)
                    if positioning.get("reached") != "1" or positioning.get("stop_confirmed") != "1":
                        raise RuntimeError("Левый край и остановка не подтверждены.")
                    self._wait_ready()
                sweep_tenths = round((end_h-self.head.status()["h"])*10)
                if not 5 <= sweep_tenths <= 1800:
                    raise RuntimeError("После наведения проход вне допустимого диапазона. Уточните левое положение.")
                self._update(center_h=self.config.center_h, target_h=end_h)
            self._update(phase="setting_speed")
            self._set_speed(self.config.speed)
            self._update(phase="preparing")
            self.camera_allowed.set()
            deadline = time.monotonic()+15
            while not self.ready.wait(.02):
                self._check()
                self._observe()
                if time.monotonic() >= deadline:
                    raise RuntimeError("Камера не начала выдавать записываемые кадры за 15 секунд.")
            self._check()
            self._wait_ready()
            self._previous = None
            self._observe()
            self._armed = True
            self._update(phase="moving", origin_h=self.head.status()["h"])
            motion = self._wait_action("scan_right", sweep_tenths, 1807)
            self._update(stop_confirmed=motion.get("stop_confirmed") == "1")
            if motion.get("reached") != "1" or motion.get("stop_confirmed") != "1":
                raise RuntimeError("Проход на заданный угол и остановка не подтверждены.")
            if not self._state["motion_start_ns"] or not self._state["motion_end_ns"]:
                raise RuntimeError("Не удалось определить интервал движения по телеметрии.")
            result = "completed"
        except ScanCancelled:
            result = "cancelled"
            if not self._stop_head():
                result, error = "failed", "Остановка не подтверждена. Выключите головку вручную."
            else:
                self._update(stop_confirmed=True)
        except Exception as exc:
            error = str(exc)
            try:
                stopped = self._stop_head()
                self._update(stop_confirmed=stopped)
                if not stopped:
                    error += " Остановка не подтверждена. Выключите головку вручную."
            except Exception:
                error += " Не удалось запросить остановку головки."
        finally:
            self.camera_stop.set()
            if self._trace:
                try:
                    self._trace.close()
                except OSError as exc:
                    result, error = "failed", str(exc)
            self._update(phase="saving", result=result, error=error)

    def finish(self):
        self.camera_done.set()
        if self.thread.ident is not None:
            self.thread.join()
        self.head.release_scan(self.owner)
        snapshot = self.snapshot()
        self._update(phase=snapshot["result"] or "failed")
        return self.snapshot()
