from __future__ import annotations

import logging
import os
import re
import threading
import time
import uuid
from typing import Callable

import serial
from serial.tools import list_ports

log = logging.getLogger(__name__)


def ports() -> list[dict]:
    from services.zifon.spi_transport import spi_ports
    return spi_ports() + [dict(device=p.device, description=p.description or p.device,
                 serial_number=p.serial_number)
            for p in sorted(list_ports.comports(), key=lambda p: p.device)]


def open_port(device: str):
    from services.zifon.spi_transport import SPI_DEVICE, SpiTransport
    if device == SPI_DEVICE:
        return SpiTransport()
    connection = serial.Serial(port=None, baudrate=460800, timeout=0.05, write_timeout=1)
    connection.dtr = False
    connection.rts = False
    if os.name == "posix":
        connection.exclusive = True
    connection.port = device
    connection.open()
    return connection


def fields(line: str) -> dict[str, str]:
    return dict(re.findall(r"(\w+)=([^\s]+)", line))


class ZifonService:
    """One Serial owner; continuous v4.6 sessions, with a v4.4 polling fallback.

    Only the worker touches Serial. STOP/power-off events are processed while
    reading any operation, so HTTP handlers never wait behind a motion lock.
    """

    def __init__(self, *, serial_factory: Callable = open_port,
                 port_provider: Callable = ports, clock: Callable = time.monotonic):
        self._factory, self._ports, self._clock = serial_factory, port_provider, clock
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._serial = None
        self._closing = threading.Event()
        self._stop = threading.Event()
        self._head_off = threading.Event()
        self._pending: tuple[str, int] | None = None
        self._buffer = b""
        self._state = self._initial()
        self._feedback_at: float | None = None
        self._probe_at: float | None = None
        self._live = False
        self._submitted_at = 0.0
        self._reservation_cancel: threading.Event | None = None

    @staticmethod
    def _initial():
        return dict(connected=False, port=None, phase="disconnected", operation=None,
                    h=None, v=None, h_raw=None, v_raw=None, h_speed=None, v_speed=None,
                    stable_probe=False, max_gap_ms=None, feedback_count=None, radio_gap_count=None, may_be_moving=False,
                    fault=False, error=None, last_result=None, last_operation=None,
                    control_mode="legacy", command_queue_ms=None, firmware_version=None,
                    capabilities=dict(vertical=False, points=False, scan=False, vertical_poll=False, link_diag=False, experimental=False),
                    reserved_by=None, scan=None, center=None,
                    points=dict(A=None, B=None))

    def status(self) -> dict:
        with self._lock:
            result = dict(self._state)
            if self._state["connected"] and self._feedback_at is not None and self._clock()-self._feedback_at >= 1:
                self._state["center"] = None
            result["center"] = dict(self._state["center"]) if self._state["center"] else None
            result["scan"] = dict(self._state["scan"]) if self._state["scan"] else None
            result["feedback_at_ns"] = None if self._feedback_at is None else int(self._feedback_at*1e9)
            result["capabilities"] = dict(self._state["capabilities"])
            result["points"] = {key: dict(value) if value else None for key, value in self._state["points"].items()}
            age = None if self._feedback_at is None else max(0, int((self._clock()-self._feedback_at)*1000))
            result.update(age_ms=age, fresh=bool(result["connected"] and age is not None and age <= 200))
            result["head_connected"] = bool(result["connected"] and age is not None and age < 1000)
            result["control_ready"] = bool(result["connected"] and result["fresh"]
                and result["stable_probe"] and self._probe_at is not None
                and self._clock()-self._probe_at < 30 and result["h_speed"] is not None
                and not result["operation"] and not result["fault"])
            result["can_control"] = result["control_ready"] and result["reserved_by"] is None
            return result

    def _update(self, **values):
        with self._lock:
            self._state.update(values)

    def connect(self, device: str) -> dict:
        if device not in {p["device"] for p in self._ports()}:
            raise ValueError("USB-порт недоступен. Обновите список портов.")
        with self._lock:
            if self._state["reserved_by"] is not None:
                raise RuntimeError("Дождитесь завершения синхронной съёмки перед повторным подключением.")
            if self._state["may_be_moving"] or self._state["fault"]:
                raise RuntimeError("Сначала выключите головку и подтвердите её выключение.")
            if self._thread and self._thread.is_alive():
                raise RuntimeError("Контроллер уже подключён или подключается.")
            self._state = self._initial()
            self._state.update(port=device, phase="connecting")
            self._feedback_at = self._probe_at = None
            self._live = False
            self._pending = None
            self._closing.clear(); self._stop.clear(); self._head_off.clear()
            self._thread = threading.Thread(target=self._run, args=(device,), daemon=True,
                                            name="zifon-serial")
            self._thread.start()
        return self.status()

    def validate_scan(self, direction: str, angle_deg: float):
        state = self.status()
        if not self._live or not state["capabilities"]["scan"]:
            raise RuntimeError("Для съёмки по углу нужна прошивка ESP32 v4.8 с поддержкой SCAN.")
        if direction not in {"left", "right"} or not 0.5 <= angle_deg <= 180:
            raise ValueError("Угол прохода: 0,5–180°; направление: влево или вправо.")
        if state["h"] is None:
            raise RuntimeError("Дождитесь положения головки.")
        target = state["h"] + (angle_deg if direction == "right" else -angle_deg)
        if not 1 <= state["h"] <= 358.9 or not 1 <= target <= 358.9:
            raise ValueError("Проход через 0/360° пока недоступен. Измените направление, угол или начальное положение.")

    def save_center(self):
        with self._lock:
            state = self.status()
            if not state["can_control"]:
                raise RuntimeError("Дождитесь свежего положения и остановки головки.")
            self._state["center"] = dict(h=state["h"], v=state["v"])
        return self.status()

    def validate_center(self, center_h, angle_deg):
        state = self.status()
        center = state["center"]
        if not center or abs(center["h"]-center_h) > .01:
            raise RuntimeError("Заново задайте центр кадра в текущем подключении.")
        if state["v"] is None or abs(state["v"]-center["v"]) > .2:
            raise RuntimeError("Наклон изменился. Заново задайте центр кадра.")
        if not 1 <= center_h-angle_deg/2 <= center_h+angle_deg/2 <= 358.9:
            raise ValueError("Края прохода пересекают 0/360°. Измените центр или угол.")

    def check_position(self, side, angle_deg, speed=6):
        with self._lock:
            center = self._state["center"]
            if not center:
                raise RuntimeError("Сначала задайте центр кадра.")
            self.validate_center(center["h"], angle_deg)
            target = center["h"] + (0 if side == "center" else (-1 if side == "left" else 1)*angle_deg/2)
            delta = target-self._state["h"]
            if abs(delta) > 180:
                raise ValueError("Переход превышает 180°. Подведите головку ближе вручную.")
            if not self.status()["can_control"]:
                raise RuntimeError("Дождитесь завершения текущего движения и свежей телеметрии.")
            if not self._live or not self._state["capabilities"]["scan"]:
                raise RuntimeError("Для проверки края нужна прошивка с SCAN.")
            if abs(delta) < .5:
                self._state["last_result"] = "Головка уже в пределах 0,5° от выбранного положения."
                return self.status()
            owner = "position_"+uuid.uuid4().hex[:12]
            cancel = threading.Event()
            self.reserve_scan(owner, cancel, "right" if delta > 0 else "left", abs(delta))
        def run():
            try:
                # Keep the legacy speed argument for older clients; navigation
                # to any of the three rays always uses the positioning speed H6.
                self.submit("speed_h", 6, owner=owner)
                for kind, value in [(None, None), ("scan_right" if delta > 0 else "scan_left", round(abs(delta)*10))]:
                    if kind:
                        deadline = self._clock()+5
                        while not self.status()["control_ready"] and not cancel.is_set() and self._clock()<deadline:
                            time.sleep(.02)
                        if cancel.is_set(): break
                        self.submit(kind, value, owner=owner)
                    while self.status()["operation"] and not cancel.is_set():
                        if self.status()["fault"] or not self.status()["connected"]: break
                        time.sleep(.02)
                    state = self.status()
                    if cancel.is_set() or state["error"] or state["fault"] or not state["connected"]: break
            except Exception as exc:
                self._update(error=str(exc))
            finally:
                if self.status()["operation"] or self.status()["may_be_moving"]:
                    self.stop(owner=owner)
                    deadline = self._clock()+3
                    while self.status()["operation"] and self._clock()<deadline: time.sleep(.02)
                self.release_scan(owner)
        threading.Thread(target=run, daemon=True, name="zifon-position").start()
        return self.status()

    def reserve_scan(self, owner: str, cancel: threading.Event, direction: str, angle_deg: float, *, center_h=None):
        with self._lock:
            if center_h is None:
                self.validate_scan(direction, angle_deg)
            else:
                self.validate_center(center_h, angle_deg)
                initial = center_h + (-angle_deg/2 if direction == "right" else angle_deg/2)
                if abs(initial-self._state["h"]) > 180:
                    raise ValueError("Начальный край дальше 180°. Подведите головку ближе вручную.")
                if not self._live or not self._state["capabilities"]["scan"]:
                    raise RuntimeError("Для съёмки по углу нужна прошивка с SCAN.")
            if not self.status()["can_control"]:
                raise RuntimeError("Дождитесь устойчивой связи Zyfon и завершения текущей операции.")
            self._state["reserved_by"] = owner
            self._reservation_cancel = cancel

    def release_scan(self, owner: str):
        with self._lock:
            if self._state["reserved_by"] == owner:
                self._state["reserved_by"] = None
                self._reservation_cancel = None

    def submit(self, kind: str, value: int, *, owner: str | None = None) -> dict:
        if kind not in {"left", "right", "up", "down", "speed_h", "speed_v", "set_a", "set_b", "goto_a", "goto_b", "scan_left", "scan_right"}:
            raise ValueError("Неизвестная команда головки.")
        maximum = 1800 if kind.startswith("scan_") else 5 if kind in {"left", "right", "up", "down"} else 8 if kind.startswith("speed_") else 1
        minimum = 5 if kind.startswith("scan_") else 1
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError("Длительность: 1–5 секунд; скорость: 1–8.")
        with self._lock:
            if self._state["reserved_by"] is not None and owner != self._state["reserved_by"]:
                raise RuntimeError("Головка занята синхронной съёмкой. Используйте «Остановить всё».")
            if owner is not None and self._reservation_cancel is not None and self._reservation_cancel.is_set():
                raise RuntimeError("Операция отменена. Новое движение не будет запущено.")
            if owner is not None and owner != self._state["reserved_by"]:
                raise RuntimeError("Сеанс синхронной съёмки уже завершён.")
            if kind.startswith("scan_"):
                if owner is None:
                    raise RuntimeError("Проход по углу доступен только в синхронной съёмке.")
                self.validate_scan(kind.removeprefix("scan_"), value/10)
            capability = "scan" if kind.startswith("scan_") else "vertical" if kind in {"up", "down"} else "points" if kind.startswith(("set_", "goto_")) else None
            if capability and (not self._live or not self._state["capabilities"][capability]):
                raise RuntimeError("Команда требует новой прошивки ESP32 с поддержкой наклона и A/B.")
            if kind.startswith("goto_") and not self._state["points"][kind[-1].upper()]:
                raise RuntimeError("Сначала сохраните эту точку в текущем подключении.")
            if not self.status()["control_ready" if owner else "can_control"]:
                raise RuntimeError("Дождитесь свежей телеметрии и устойчивого опроса головки.")
            if self._pending or self._state["operation"]:
                raise RuntimeError("Дождитесь завершения текущей операции.")
            self._submitted_at = self._clock()
            self._pending = (kind, value)
            self._state.update(operation=kind, phase="queued", error=None, last_result=None, last_operation=None)
        return self.status()

    def stop(self, *, owner: str | None = None) -> dict:
        with self._lock:
            if self._reservation_cancel is not None and owner != self._state["reserved_by"]:
                self._reservation_cancel.set()
        self._stop.set()
        with self._lock:
            self._pending = None
            if not self._state["may_be_moving"]:
                self._state["operation"] = None
            else:
                self._state["phase"] = "stopping"
        return self.status()

    def confirm_head_off(self) -> dict:
        with self._lock:
            if not self._state["fault"]:
                raise RuntimeError("Подтверждение требуется только после неподтверждённой остановки.")
            self._state["points"] = dict(A=None, B=None)
            self._state["center"] = None
            if self._thread and self._thread.is_alive() and self._state["connected"]:
                self._head_off.set()
            else:
                self._state.update(fault=False, may_be_moving=False, operation=None,
                                   phase="disconnected", error=None, last_result="Головка выключена оператором.")
                self._feedback_at = self._probe_at = None
        return self.status()

    def disconnect(self) -> dict:
        self.stop()
        self._closing.set()
        with self._lock:
            self._pending = None
        thread = self._thread
        if thread and thread is not threading.current_thread():
            thread.join(timeout=5)
        if thread and thread.is_alive():
            raise RuntimeError("Остановка не подтверждена. Выключите головку и подтвердите выключение; USB пока не отключайте.")
        return self.status()

    def shutdown(self):
        try:
            self.disconnect()
        except RuntimeError:
            log.error("ZIFON stop not confirmed during shutdown; physical head power OFF required")

    def _write(self, command: str):
        self._serial.write((command + "\n").encode("ascii"))

    def _line(self) -> str:
        if b"\n" not in self._buffer:
            self._buffer += self._serial.read(max(1, min(getattr(self._serial, "in_waiting", 0), 4096)))
        if len(self._buffer) > 16384:
            self._buffer = self._buffer[-4096:]
        if b"\n" not in self._buffer:
            return ""
        line, self._buffer = self._buffer.split(b"\n", 1)
        return line.decode("ascii", errors="replace").strip()

    def _parse(self, line: str):
        data = fields(line)
        now = self._clock()
        if line.startswith("PACKET "):
            # Hardware-CRC-valid RF data is not necessarily a position reply.
            # Keep it diagnostic-only: never refresh the position/qualification.
            log.warning("ZIFON unexpected radio payload: %s", line[:512])
        if line.startswith("CAPS "):
            self._update(firmware_version=data.get("version"), capabilities=dict(
                vertical=data.get("live") == "1" and data.get("vertical") == "1",
                points=data.get("live") == "1" and data.get("points") == "1",
                scan=data.get("live") == "1" and data.get("scan") == "1",
                vertical_poll=data.get("vertical_poll") == "1", link_diag=data.get("link_diag") == "1",
                experimental=data.get("experimental") == "1"))
        elif line.startswith("POINTS "):
            try:
                points = {}
                for name in ("A", "B"):
                    if data[name+"_known"] == "0":
                        points[name] = None
                    elif data[name+"_known"] == "1":
                        h, v = int(data[name+"_H_raw"]), int(data[name+"_V_raw"])
                        if not (0 <= h <= 65535 and 0 <= v <= 65535):
                            return
                        points[name] = dict(h_raw=h, v_raw=v, h=(h*121//250)/10, v=(v*5//64)/10)
                    else:
                        return
                self._update(points=points)
            except (KeyError, ValueError):
                return
        elif line.startswith("FEEDBACK "):
            try:
                packet = bytes.fromhex(data["data"])
                if len(packet) != 10 or packet[:2] != b"\x05\x37" or packet[-2:] != b"\xaa\x55":
                    return
                h, v = int.from_bytes(packet[4:6], "big"), int.from_bytes(packet[6:8], "big")
                with self._lock:
                    self._state.update(h_raw=h, v_raw=v, h=(h*121//250)/10, v=(v*5//64)/10)
                    if 1 <= packet[2] <= 8 and 1 <= packet[3] <= 8:
                        self._state.update(h_speed=packet[2], v_speed=packet[3])
                    self._feedback_at = now
            except (KeyError, ValueError):
                return
        elif line.startswith("ANGLES ") and data.get("known") == "1":
            try:
                h, v, age = int(data["H_raw"]), int(data["V_raw"]), int(data["age_ms"])
                if not (0 <= h <= 65535 and 0 <= v <= 65535 and 0 <= age <= 0xFFFFFFFF):
                    return
                with self._lock:
                    self._state.update(h_raw=h, v_raw=v, h=(h*121//250)/10, v=(v*5//64)/10)
                    self._feedback_at = now - age/1000
            except (KeyError, ValueError):
                return
        elif line.startswith("LIVE_STATE "):
            try:
                for field, key in (("feedback", "feedback_count"), ("max_gap_ms", "max_gap_ms"), ("gap_count", "radio_gap_count")):
                    if field in data and data[field].isdigit() and 0 <= int(data[field]) <= 0xFFFFFFFF:
                        if key == "radio_gap_count" and self._state[key] is not None and int(data[field]) > self._state[key]:
                            log.warning("ZIFON radio gaps increased %s -> %s; session_max_gap_ms=%s firmware_phase=%s operation=%s",
                                        self._state[key], data[field], data.get('max_gap_ms'), data.get('phase'), self._state['operation'])
                        self._update(**{key: int(data[field])})
                ready = data.get("ready") == "1"
                if data.get("known") == "1":
                    h, v, age = int(data["H_raw"]), int(data["V_raw"]), int(data["age_ms"])
                    hs, vs = int(data["H_speed"]), int(data["V_speed"])
                    if not (0 <= h <= 65535 and 0 <= v <= 65535 and 0 <= age <= 0xFFFFFFFF):
                        return
                    with self._lock:
                        self._state.update(h_raw=h, v_raw=v, h=(h*121//250)/10, v=(v*5//64)/10)
                        self._feedback_at = now-age/1000
                        if 1 <= hs <= 8 and 1 <= vs <= 8:
                            self._state.update(h_speed=hs, v_speed=vs)
                        else:
                            ready = False
                else:
                    ready = False
                with self._lock:
                    if self._state["scan"] and self._state["operation"] in {"scan_left", "scan_right"}:
                        scan = self._state["scan"]
                        if self._state['h_raw'] != scan.get("origin_h_raw"):
                            scan["motion_seen"] = True
                        scan["progress_deg"] = round((self._state["h"]-scan["origin_h"])*(1 if scan["direction"] == "right" else -1), 1)
                        scan["phase"] = "stopping" if data.get("phase") == "SCAN_STOPPING" else "moving"
                    if data.get("phase") in {"HEAD_STOPPING", "SCAN_STOPPING"} and self._state["operation"] and not self._state["fault"]:
                        self._state["phase"] = "stopping"
                    self._state["stable_probe"] = ready
                    self._probe_at = now if ready else None
            except (KeyError, ValueError):
                return
        elif line.startswith("BEGIN mode=SMOOTH_") and self._live:
            self._update(phase="moving")
        elif line.startswith("BEGIN mode=SCAN_"):
            with self._lock:
                if self._state["scan"]:
                    if "H_raw" in data:
                        self._state["scan"]["origin_h"] = (int(data["H_raw"])*121//250)/10
                        self._state["scan"]["origin_h_raw"] = int(data["H_raw"])
                    self._state["scan"]["phase"] = "moving"
            self._update(phase="moving")
        elif line.startswith("BEGIN mode=HEAD_"):
            self._update(phase="saving_point" if "HEAD_SET_" in line else "moving")
        elif line.startswith("PHASE SMOOTH_"):
            phase = "fault" if "UNCONFIRMED" in line else "stopping" if "STOP_" in line else "moving" if any(x in line for x in ("SMOOTH_LEFT ", "SMOOTH_RIGHT ")) else "preflight"
            self._update(phase=phase)
        if line.startswith("ALARM "):
            self._update(fault=True, phase="fault", error="Остановка не подтверждена. Выключите питание головки.")

    def _identify(self):
        deadline, next_request = self._clock()+6, 0.0
        ready = model = False
        while self._clock() < deadline and not self._closing.is_set():
            if self._clock() >= next_request:
                self._write("\nCAPS"); self._write("STATUS"); self._write("ANGLES")
                next_request = self._clock()+1
            line = self._line()
            self._parse(line)
            if line.startswith("CAPS "):
                self._live = fields(line).get("live") == "1"
            if line.startswith("STATUS "):
                ready = fields(line).get("ready") == "1" and "TX_RF=" in line and "transport=" in line
            if line.startswith("ANGLES "):
                model = fields(line).get("model") == "LCD_EMPIRICAL_V1"
            if ready and model:
                return
        if self._closing.is_set():
            return
        raise RuntimeError("Контроллер ZIFON не ответил. Проверьте радио, питание, прошивку и журнал сервиса.")

    def _execute(self, command: str, ending: str, timeout: float, *, cancelled_result=None) -> dict:
        with self._lock:
            if cancelled_result is not None and self._scan_cancelled():
                return cancelled_result
            self._write(command)
        deadline, next_angles, stop_sent = self._clock()+timeout, 0.0, False
        off_requested_at = None
        while True:
            now = self._clock()
            if (self._stop.is_set() or self._closing.is_set()) and not stop_sent:
                self._write("STOP"); stop_sent = True
            if self._head_off.is_set() and off_requested_at is None:
                self._write("HEAD_OFF"); off_requested_at = now
            if off_requested_at is not None and now-off_requested_at > 1.5:
                return {"operator_power_off": "1"}
            if now >= next_angles:
                self._write("PING" if self._live else "ANGLES"); next_angles = now+0.1
            line = self._line()
            self._parse(line)
            if line.startswith("REFUSED ") or line.startswith("ERROR "):
                raise RuntimeError("Прошивка отклонила команду: " + line)
            if line.startswith(ending + " "):
                return fields(line)
            if now > deadline:
                if not self._state["may_be_moving"]:
                    raise RuntimeError("Истекло время ответа контроллера.")
                self._update(fault=True, phase="fault", error="Остановка не подтверждена. Выключите питание головки.")
                if not stop_sent:
                    self._write("STOP"); stop_sent = True

    def _scan_cancelled(self):
        return (self._stop.is_set() or self._closing.is_set()
                or (self._reservation_cancel is not None and self._reservation_cancel.is_set()))

    def _execute_scan(self, command, timeout):
        result = self._execute(command, "SCAN_DONE", timeout)
        scan = self.status().get("scan") or {}
        # Auto LEFT/RIGHT is a toggle, so repeating an unacknowledged RF packet
        # can stop a moving head. Retry the whole start ONCE only after S-stop
        # confirmation, zero raw displacement, no observed motion and fresh
        # qualified feedback. A mid-pass stall or radio loss never resumes.
        try:
            stationary = (result['travel_tenths'] == '0'
                          and int(result['start_H_raw']) == int(result['H_raw']) == scan['origin_h_raw']
                          and int(result['V_raw']) == scan['origin_v_raw'])
        except (KeyError, ValueError):
            stationary = False
        if (result.get('reason') != '4' or result.get('stop_confirmed') != '1'
                or result.get('head_off_confirmed') == '1' or not stationary
                or scan.get('motion_seen') or self._scan_cancelled()):
            return result
        completed_at, deadline, next_ping = self._clock(), self._clock()+4, 0
        self._update(phase="retrying_start", may_be_moving=False)
        log.warning("ZIFON scan start not observed; confirmed stop, checking one retry: %s", result)
        while self._clock() < deadline:
            if self._scan_cancelled():
                return result
            now = self._clock()
            if now >= next_ping:
                self._write("PING"); next_ping = now+.1
            line = self._line()
            self._parse(line)
            if line.startswith(("REFUSED ", "ERROR ", "LIVE_END ")):
                raise RuntimeError("Сеанс контроллера завершён: " + line)
            state = self.status()
            if (state['h_raw'] != scan['origin_h_raw'] or state['v_raw'] != scan['origin_v_raw']
                    or not state['connected'] or state['fault']):
                return result
            if (state['fresh'] and state['stable_probe'] and self._feedback_at is not None
                    and self._feedback_at > completed_at):
                with self._lock:
                    self._state['scan'].update(startup_retries=1, failed_start=dict(result))
                    self._state.update(phase='preflight', may_be_moving=True)
                retried = self._execute(command, "SCAN_DONE", timeout, cancelled_result=result)
                return dict(retried, startup_retries="1", failed_start=result)
        return result

    def _action(self, action: tuple[str, int]):
        kind, value = action
        if self._stop.is_set() or self._closing.is_set():
            self._update(operation=None)
            return
        if not self._state["stable_probe"] or (self._live and not self.status()["fresh"]):
            self._update(operation=None, phase="polling", error="Связь не прошла проверку устойчивости. Повторите после восстановления связи.")
            return
        self._update(command_queue_ms=max(0, int((self._clock()-self._submitted_at)*1000)))
        if not self._live:
            self._update(stable_probe=False)
        if not kind.startswith("speed_"):
            self._update(phase="preflight", may_be_moving=True)
            if kind in {"left", "right"}:
                command, ending, timeout = f"SMOOTH {kind.upper()} {value}", "SMOOTH_DONE", value+6
            elif kind.startswith("scan_"):
                direction = kind.removeprefix("scan_")
                self._update(scan=dict(direction=direction, requested_deg=value/10, origin_h=self._state["h"],
                                       origin_h_raw=self._state['h_raw'], origin_v_raw=self._state['v_raw'],
                                       motion_seen=False, startup_retries=0,
                                       progress_deg=0.0, phase="queued", command_sent_ns=int(self._clock()*1e9)))
                command = f"SCAN {direction.upper()} {value} {self._state['h_speed']}"
                ending, timeout = "SCAN_DONE", 1806
            elif kind in {"up", "down"}:
                command, ending, timeout = f"HEAD {kind.upper()} {value}", "HEAD_DONE", value+6
            else:
                verb, point = kind.split("_")
                command, ending = f"POINT {verb.upper()} {point.upper()}", "HEAD_DONE"
                timeout = 66 if verb == "goto" else 7
            result = self._execute_scan(command, timeout) if kind.startswith('scan_') else self._execute(command, ending, timeout)
            log.info("ZIFON %s complete: %s", kind, result)
            stopped = result.get("stop_confirmed") == "1"
            off = result.get("head_off_confirmed") == "1" or result.get("operator_power_off") == "1"
            reason = result.get("reason")
            reasons = {"2": "Проверка перед движением не пройдена.", "3": "Поворот прерван: потеря обратной связи.",
                       "4": "Поворот прерван: движение не обнаружено.", "5": "Поворот прерван: неожиданное движение.",
                       "6": "Остановка не была подтверждена в отведённое время.",
                       "7": "Поворот прерван: потеря связи с приложением.",
                       "8": "Точка не достигнута за 60 секунд. Остановка запрошена."}
            error = None if off or (stopped and reason in {"0", "1"}) else reasons.get(reason, "Результат поворота не подтверждён.")
            if kind.startswith("scan_") and reason == "8":
                error = "Проход прерван: достигнут защитный предел 30 минут."
            if kind.startswith(("goto_", "scan_")) and not off and not error and result.get("reached") != "1":
                error = "Проход не подтверждён или угол превысил допуск 1°." if kind.startswith("scan_") else "Достижение точки не подтверждено."
            if kind.startswith("set_") and not off and not error and result.get("saved") != "1":
                error = "Сохранение точки не подтверждено."
            if not (stopped or off):
                error = "Выключите питание головки: остановка не подтверждена."
            if off:
                self._update(points=dict(A=None, B=None), center=None)
                self._closing.set()
            message = "Остановка подтверждена." if stopped else None
            if not error and not off:
                if kind.startswith("set_"):
                    message = f"Точка {kind[-1].upper()} сохранена в текущем сеансе. Запись в память головки не подтверждается телеметрией."
                elif kind.startswith("scan_"):
                    message = "Заданный угол пройден. Остановка подтверждена."
                elif kind.startswith("goto_"):
                    message = f"Точка {kind[-1].upper()} достигнута. Остановка подтверждена."
            self._update(may_be_moving=not (stopped or off), fault=not (stopped or off),
                         last_result="Головка выключена оператором." if off else message,
                         error=error)
        else:
            self._update(phase="setting_speed")
            axis = "H" if kind == "speed_h" else "V"
            result = self._execute(f"SPEED {axis} {value}", "SPEED_DONE", 5)
            ok = result.get("confirmed") == "1"
            self._update(last_result=f"Скорость {axis}={value} подтверждена." if ok else None,
                         error=None if ok else "Изменение скорости не подтверждено головкой.")
        self._update(last_operation={"kind": kind, "value": value, "result": result})
        self._head_off.clear(); self._stop.clear()
        self._update(operation=None, phase="polling" if not self._state["fault"] else "fault")

    def _run_live(self):
        self._write("LIVE ON")
        next_heartbeat = 0.0
        while not self._closing.is_set():
            now = self._clock()
            if now >= next_heartbeat:
                self._write("PING"); next_heartbeat = now+0.1
            line = self._line()
            self._parse(line)
            if line.startswith(("REFUSED ", "ERROR ", "LIVE_END ")):
                raise RuntimeError("Сеанс контроллера завершён: " + line)
            with self._lock:
                action, self._pending = self._pending, None
            if self._stop.is_set():
                self._stop.clear(); self._update(operation=None)
                continue
            if self._closing.is_set():
                break
            if action:
                self._action(action)
        self._execute("LIVE OFF", "LIVE_END", 2)

    def _run(self, device: str):
        try:
            self._serial = self._factory(device)
            self._buffer = b""
            self._identify()
            if self._closing.is_set():
                return
            self._write("HYBRID"); self._write("POWER 0"); self._write("PERIOD 20")
            self._update(connected=True, phase="polling", control_mode="live" if self._live else "legacy")
            if self._live:
                self._run_live()
                return
            while not self._closing.is_set():
                if not self._state["operation"]:
                    self._update(phase="polling")
                result = self._execute("ACQUIRE 4", "DONE", 7)
                stable = result.get("stable_probe") == "1" and not self._stop.is_set()
                with self._lock:
                    self._state.update(stable_probe=stable, max_gap_ms=int(result.get("max_gap_ms", 0)))
                    self._probe_at = self._clock() if stable else None
                    action, self._pending = self._pending, None
                if self._closing.is_set():
                    break
                if self._stop.is_set():
                    self._stop.clear(); self._update(operation=None)
                    continue
                if action:
                    self._action(action)
        except Exception as exc:
            self._update(error=str(exc), fault=self._state["may_be_moving"])
        finally:
            if self._serial is not None:
                try:
                    self._serial.close()
                except Exception:
                    log.exception("Could not close ZIFON Serial")
            self._serial = None
            self._update(connected=False, stable_probe=False, points=dict(A=None, B=None), center=None,
                         phase="fault" if self._state["may_be_moving"] else "disconnected",
                         operation=None)
            if self._state["may_be_moving"]:
                self._update(fault=True, error="Связь с контроллером потеряна во время движения. Немедленно выключите головку.")
