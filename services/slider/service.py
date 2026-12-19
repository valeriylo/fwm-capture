from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from time import monotonic
from typing import Any

from bleak import BleakClient, BleakScanner

from shared.hardware_memory import HardwareMemory
from shared.schemas.acquisition import StageMotionTelemetry
from shared.schemas.slider import SliderDevice, SliderStatus

from .yc_onion_protocol import (
    CMD_STATUS,
    FragmentAssembler,
    Frame,
    ProtocolError,
    encode_frame,
    fragment_frame,
    goto_frame,
    jog_frame,
    jog_stop_frame,
    parse_ack_coordinate,
    parse_normal_status,
    response_command,
    status_frame,
)


SERVICE_UUID = "0000ffe0-0000-1000-8000-00805f9b34fb"
WRITE_UUID = "0000ffe1-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "0000ffe2-0000-1000-8000-00805f9b34fb"
DEFAULT_JOG_SPEED = 74800
MAX_SPEED = 74800
SETUP_JOG_SPEED = 964
# Speed used to drive to A/B before a pass.  The speed command is measured in
# coordinate units per second (≈1.0 ratio on model 1006 / fw 1.0.0).
TRAVEL_SPEED = 20000
LOW_BATTERY_PERCENT = 20
JOG_WATCHDOG_SECONDS = 1.5
SHORT_STATUS_LENGTH = 3
MIN_POINT_SEPARATION = 20

# The controller silently drops a frame that arrives while it is still
# processing the previous one (~150-200 ms after a jog).  Every command is
# therefore sent only after the previous one was acknowledged, and retried
# when no acknowledgement arrives.
ACK_TIMEOUT_S = 0.6
COMMAND_RETRIES = 3
STOP_RETRIES = 6

AUTOMATED_POSITION_TOLERANCE = 3
AUTOMATED_STATUS_INTERVAL_SECONDS = 0.15
AUTOMATED_MOVE_MARGIN_SECONDS = 5.0
MOTION_START_GRACE_SECONDS = 2.0
MAX_CONSECUTIVE_STATUS_FAILURES = 5

DEVICE_INFO_UUIDS = {
    "model": "00002a24-0000-1000-8000-00805f9b34fb",
    "firmware": "00002a26-0000-1000-8000-00805f9b34fb",
    "manufacturer": "00002a29-0000-1000-8000-00805f9b34fb",
}


@dataclass(slots=True)
class _DiscoveredDevice:
    device: Any
    public: SliderDevice


class MotionInterrupted(RuntimeError):
    """An automated move ended away from its target."""


def device_id_from_manufacturer_data(data: dict[int, bytes]) -> bytes | None:
    """Extract the seven-byte motor ID from a YC Onion advertisement."""

    for value in data.values():
        if len(value) >= 10 and value[:3] == bytes.fromhex("100A02"):
            return bytes(value[3:10])
    return None


def analyze_motion_trace(
    trace: list[list[float]],
    *,
    initial: int,
    target: int,
) -> dict[str, float | None]:
    """Fit velocity and estimate physical start/end times from a trace.

    ``trace`` rows are ``[epoch_s, coordinate, velocity]``.  Only samples that
    lie strictly between the start and the target are used for the fit, so
    the stationary samples before the start and after arrival do not bias it.
    """

    result: dict[str, float | None] = {
        "measured_velocity": None,
        "velocity_cv": None,
        "motion_start_epoch_s": None,
        "motion_end_epoch_s": None,
    }
    lo, hi = min(initial, target), max(initial, target)
    moving = [row for row in trace if lo < row[1] < hi]
    if len(moving) < 2:
        return result

    times = [row[0] for row in moving]
    coords = [row[1] for row in moving]
    t_mean = sum(times) / len(times)
    c_mean = sum(coords) / len(coords)
    var_t = sum((t - t_mean) ** 2 for t in times)
    if var_t <= 0:
        return result
    slope = sum((t - t_mean) * (c - c_mean) for t, c in zip(times, coords)) / var_t
    if slope == 0:
        return result
    speed = abs(slope)
    result["measured_velocity"] = speed

    segments = []
    for prev, cur in zip(moving, moving[1:]):
        dt = cur[0] - prev[0]
        if dt > 0:
            segments.append(abs(cur[1] - prev[1]) / dt)
    if len(segments) >= 2:
        mean = sum(segments) / len(segments)
        if mean > 0:
            std = (sum((v - mean) ** 2 for v in segments) / len(segments)) ** 0.5
            result["velocity_cv"] = std / mean

    # Intercepts of the fitted line with the start and target coordinates.
    result["motion_start_epoch_s"] = t_mean + (initial - c_mean) / slope
    result["motion_end_epoch_s"] = t_mean + (target - c_mean) / slope
    return result


class YcOnionSliderService:
    """Own the single BLE connection used by the local web application."""

    def __init__(self, memory: HardwareMemory | None = None) -> None:
        self._memory = memory
        self._last_slider: dict[str, Any] = memory.last_slider() if memory is not None else {}
        self._points_restored_at: str | None = None
        self._client: BleakClient | None = None
        self._device_id: bytes | None = None
        self._identifier: str | None = None
        self._name: str | None = None
        self._device_info: dict[str, str] = {}
        self._discovered: dict[str, _DiscoveredDevice] = {}
        self._assembler = FragmentAssembler()
        self._status_event = asyncio.Event()
        self._io_lock = asyncio.Lock()
        self._motion_lock = asyncio.Lock()
        self._pending: dict[int, asyncio.Future[Frame]] = {}
        self._status_sent_epoch: float | None = None
        self._last_refresh = 0.0
        self._last_status_attempt = 0.0
        self._coordinate: int | None = None
        self._velocity: int | None = None
        self._battery_percent: int | None = None
        self._battery_raw: int | None = None
        self._point_a: int | None = None
        self._point_b: int | None = None
        self._jogging = False
        self._jog_watchdog_task: asyncio.Task[None] | None = None
        self._disconnecting = False
        self._error: str | None = None
        self._motion_active = False
        self._motion_target: int | None = None
        self._motion_stop_requested = False
        self._trace: list[list[float]] | None = None

    # ------------------------------------------------------------------ state

    @property
    def connected(self) -> bool:
        return bool(self._client and self._client.is_connected)

    async def is_connected(self) -> bool:
        return self.connected

    async def is_control_available(self) -> bool:
        status = await self.get_status(refresh=True)
        return status.control_available

    async def get_position(self) -> float | None:
        if self.connected:
            try:
                await self._request_status()
            except Exception:
                pass
        return float(self._coordinate) if self._coordinate is not None else None

    # -------------------------------------------------------------- discovery

    async def scan(self, timeout_s: float = 6.0) -> list[SliderDevice]:
        timeout_s = min(max(timeout_s, 1.0), 15.0)
        found = await BleakScanner.discover(timeout=timeout_s, return_adv=True)
        discovered: dict[str, _DiscoveredDevice] = {}

        for device, advertisement in found.values():
            service_uuids = {uuid.lower() for uuid in advertisement.service_uuids or []}
            if SERVICE_UUID not in service_uuids:
                continue
            device_id = device_id_from_manufacturer_data(advertisement.manufacturer_data)
            if device_id is None:
                continue
            identifier = str(device.address)
            public = SliderDevice(
                identifier=identifier,
                name=device.name or advertisement.local_name or "YC Onion slider",
                local_name=advertisement.local_name,
                rssi=advertisement.rssi,
                device_id=device_id.hex().upper(),
            )
            discovered[identifier] = _DiscoveredDevice(device=device, public=public)

        self._discovered = discovered
        return sorted(
            (item.public for item in discovered.values()),
            key=lambda item: item.rssi if item.rssi is not None else -999,
            reverse=True,
        )

    async def connect(self, identifier: str) -> SliderStatus:
        if self.connected and self._identifier == identifier:
            return await self.get_status(refresh=True)
        if self.connected:
            await self.disconnect()

        discovered = self._find_discovered(identifier)
        if discovered is None:
            await self.scan()
            discovered = self._find_discovered(identifier)
        if discovered is None:
            raise RuntimeError("Слайдер больше не найден. Запустите поиск ещё раз.")
        identifier = discovered.public.identifier

        self._error = None
        self._point_a = None
        self._point_b = None
        self._points_restored_at = None
        self._coordinate = None
        self._velocity = 0
        self._battery_percent = None
        self._battery_raw = None
        self._last_refresh = 0.0
        self._last_status_attempt = 0.0
        self._pending.clear()
        self._assembler.reset()
        self._device_id = bytes.fromhex(discovered.public.device_id)
        self._identifier = identifier
        self._name = discovered.public.name
        client = BleakClient(discovered.device, disconnected_callback=self._on_disconnect)
        self._client = client

        try:
            await client.connect(timeout=15.0)
            if client.services.get_characteristic(WRITE_UUID) is None:
                raise RuntimeError("У слайдера отсутствует характеристика команд FFE1")
            if client.services.get_characteristic(NOTIFY_UUID) is None:
                raise RuntimeError("У слайдера отсутствует характеристика уведомлений FFE2")
            await client.start_notify(NOTIFY_UUID, self._on_notification)
            self._device_info = await self._read_device_info(client)
        except Exception:
            if client.is_connected:
                await client.disconnect()
            self._client = None
            self._discovered.pop(identifier, None)
            raise

        # A continuous jog survives BLE/client failures on this firmware.
        # Always make a newly established connection safe before status IO.
        try:
            await self._command(jog_stop_frame(self._device_id), retries=STOP_RETRIES)
        except TimeoutError:
            # Some firmware revisions need time after enabling notifications;
            # still push an unacknowledged stop rather than none at all.
            try:
                await self._write_frame(jog_stop_frame(self._device_id))
            except Exception:
                pass

        await asyncio.sleep(0.2)
        try:
            await self._request_status(retries=4)
        except TimeoutError:
            self._error = "Bluetooth подключён; ожидаем ответ статуса"

        self._restore_points()
        return self._status_model()

    def _find_discovered(self, identifier: str) -> _DiscoveredDevice | None:
        """A found slider with this address or, for the remembered one, its motor ID.

        The BLE address is not a stable key: CoreBluetooth reports a UUID that
        differs between hosts and may be reassigned, so the web server and the
        desktop app can see one slider under different addresses. The motor ID
        in the advertisement is the slider's own serial number.
        """
        found = self._discovered.get(identifier)
        if found is not None:
            return found
        last_id = self._last_slider.get("device_id")
        if not last_id or identifier != self._last_slider.get("identifier"):
            return None
        return next((item for item in self._discovered.values() if item.public.device_id == last_id), None)

    def _restore_points(self) -> None:
        """Bring back this slider's A/B from the previous session."""

        if self._memory is None or self._device_id is None or self._identifier is None:
            return
        device_id = self._device_id.hex().upper()
        try:
            self._memory.remember_slider(self._identifier, self._name, device_id)
            self._last_slider = self._memory.last_slider()
            saved = self._memory.slider_points(device_id)
        except OSError:
            return
        if not saved or saved.get("point_a") is None:
            return
        self._point_a = int(saved["point_a"])
        point_b = saved.get("point_b")
        self._point_b = int(point_b) if point_b is not None else None
        self._points_restored_at = saved.get("saved_at") or "unknown"

    def _save_points(self) -> None:
        if self._memory is None or self._device_id is None:
            return
        try:
            self._memory.remember_slider_points(self._device_id.hex().upper(), self._point_a, self._point_b)
        except OSError:
            pass

    async def disconnect(self) -> None:
        client = self._client
        if client is None:
            return
        self._cancel_jog_watchdog()
        self._disconnecting = True
        try:
            if client.is_connected:
                if (self._jogging or self._motion_active) and self._device_id is not None:
                    try:
                        await self._command(jog_stop_frame(self._device_id), retries=STOP_RETRIES)
                    except Exception:
                        pass
                try:
                    await client.stop_notify(NOTIFY_UUID)
                except Exception:
                    pass
                await client.disconnect()
        finally:
            self._client = None
            self._jogging = False
            self._disconnecting = False
            self._error = None
            self._fail_pending("Слайдер отключён")

    async def get_status(self, refresh: bool = True) -> SliderStatus:
        # During automated motion the supervisor polls continuously; do not
        # add extra traffic from UI polling.
        if (
            self.connected
            and refresh
            and not self._motion_active
            and monotonic() - self._last_status_attempt >= 2.0
        ):
            try:
                await self._request_status()
            except Exception as exc:
                if self._last_refresh == 0.0:
                    self._error = "Bluetooth подключён; ожидаем ответ статуса"
                else:
                    self._error = str(exc)
        return self._status_model()

    # ----------------------------------------------------------- manual control

    async def jog(self, direction: str, speed: int = SETUP_JOG_SPEED) -> SliderStatus:
        self._ensure_connected()
        self._ensure_no_automated_motion()
        if direction not in {"left", "right"}:
            raise ValueError("direction must be 'left' or 'right'")
        if not 1 <= speed <= DEFAULT_JOG_SPEED:
            raise ValueError(f"speed must be between 1 and {DEFAULT_JOG_SPEED}")
        assert self._device_id is not None
        signed_speed = -speed if direction == "left" else speed
        await self._command(jog_frame(self._device_id, signed_speed))
        self._jogging = True
        self._velocity = signed_speed
        self._arm_jog_watchdog()
        return self._status_model()

    async def stop(self) -> SliderStatus:
        self._ensure_connected()
        self._cancel_jog_watchdog()
        if self._motion_active:
            self._motion_stop_requested = True
        assert self._device_id is not None
        await self._command(jog_stop_frame(self._device_id), retries=STOP_RETRIES)
        self._jogging = False
        self._velocity = 0
        try:
            await self._request_status()
        except TimeoutError:
            pass
        return self._status_model()

    async def confirm_points(self) -> SliderStatus:
        """Acknowledge the saved range without moving the carriage."""
        self._ensure_connected()
        self._ensure_no_automated_motion()
        if self._jogging or self._point_a is None or self._point_b is None:
            raise RuntimeError("Остановите каретку и задайте обе точки")
        self._points_restored_at = None
        return self._status_model()

    async def goto_point(self, point: str, speed: int = TRAVEL_SPEED) -> SliderStatus:
        """Drive to a stored A/B point with the firmware go-to command."""

        if point == "a":
            target = self._point_a
        elif point == "b":
            target = self._point_b
        else:
            raise ValueError("point must be 'a' or 'b'")
        if target is None:
            raise RuntimeError(f"Точка {point.upper()} не задана")
        await self.move_to(float(target), float(speed))
        return self._status_model()

    # -------------------------------------------------------- automated motion

    async def move_to(self, position: float, speed: float) -> StageMotionTelemetry:
        """Drive to ``position`` with the firmware go-to command and supervise it.

        The controller performs closed-loop positioning and stops on the exact
        target by itself (also when the BLE link drops).  The server polls the
        status for a timestamped position trace and to detect arrival, stalls,
        STOP presses, and timeouts.  Any failure or cancellation sends an
        acknowledged stop.
        """

        self._ensure_connected()
        if self._points_restored_at:
            raise RuntimeError("Подтвердите или задайте заново начало и конец съёмки")
        if self._jogging:
            raise RuntimeError("Сначала остановите ручное перемещение слайдера")
        speed_command = int(round(speed))
        if not 1 <= speed_command <= MAX_SPEED:
            raise ValueError(f"speed must be between 1 and {MAX_SPEED}")
        target = int(round(position))
        assert self._device_id is not None

        if self._motion_lock.locked():
            raise RuntimeError("Слайдер уже выполняет автоматическое перемещение")
        async with self._motion_lock:
            self._motion_active = True
            self._motion_target = target
            self._motion_stop_requested = False
            trace: list[list[float]] = []
            self._trace = trace
            try:
                await self._request_status(retries=4)
                if self._coordinate is None:
                    raise RuntimeError(
                        "Слайдер не передаёт координату; автоматическое движение недоступно"
                    )
                initial = self._coordinate
                if abs(target - initial) <= AUTOMATED_POSITION_TOLERANCE:
                    now = self._utc_now()
                    return StageMotionTelemetry(
                        command_timestamp=now,
                        motion_start_timestamp=now,
                        motion_end_timestamp=now,
                        start_position=float(initial),
                        end_position=float(target),
                        speed_command=float(speed_command),
                        measured_duration_s=0.0,
                        final_position=float(initial),
                        trace=list(trace),
                    )

                command_timestamp = self._utc_now()
                started_at = monotonic()
                await self._command(goto_frame(self._device_id, target, speed_command))
                expected_s = abs(target - initial) / speed_command
                deadline = started_at + expected_s * 1.5 + AUTOMATED_MOVE_MARGIN_SECONDS
                await self._supervise_move(initial, target, started_at, deadline)
                ended_at = monotonic()
            except BaseException:
                await self._safe_motor_stop()
                raise
            finally:
                self._trace = None
                self._motion_active = False
                self._motion_target = None
                self._motion_stop_requested = False

        analysis = analyze_motion_trace(trace, initial=initial, target=target)
        start_epoch = analysis["motion_start_epoch_s"]
        end_epoch = analysis["motion_end_epoch_s"]
        return StageMotionTelemetry(
            command_timestamp=command_timestamp,
            motion_start_timestamp=self._epoch_iso(start_epoch),
            motion_end_timestamp=self._epoch_iso(end_epoch) or self._utc_now(),
            start_position=float(initial),
            end_position=float(target),
            speed_command=float(speed_command),
            measured_duration_s=ended_at - started_at,
            final_position=float(self._coordinate) if self._coordinate is not None else None,
            motion_start_epoch_s=start_epoch,
            motion_end_epoch_s=end_epoch,
            measured_velocity=analysis["measured_velocity"],
            velocity_cv=analysis["velocity_cv"],
            trace=trace,
        )

    async def _supervise_move(
        self,
        initial: int,
        target: int,
        started_at: float,
        deadline: float,
    ) -> None:
        moved = False
        failures = 0
        stationary_off_target = 0
        while True:
            await asyncio.sleep(AUTOMATED_STATUS_INTERVAL_SECONDS)
            if not self.connected:
                raise RuntimeError(
                    "Bluetooth-соединение со слайдером потеряно во время движения"
                )
            if self._motion_stop_requested:
                raise MotionInterrupted("Движение слайдера остановлено командой STOP")
            if monotonic() > deadline:
                raise TimeoutError("Слайдер не достиг целевой координаты за допустимое время")
            try:
                await self._request_status(retries=1)
            except TimeoutError:
                failures += 1
                if failures >= MAX_CONSECUTIVE_STATUS_FAILURES:
                    raise RuntimeError("Слайдер перестал отвечать во время движения")
                continue
            failures = 0
            coordinate = self._coordinate
            velocity = self._velocity
            if coordinate is None:
                raise RuntimeError("Потеряны данные координаты слайдера")
            if coordinate != initial:
                moved = True
            if velocity == 0 and abs(coordinate - target) <= AUTOMATED_POSITION_TOLERANCE:
                return
            if velocity == 0 and (
                moved or monotonic() - started_at > MOTION_START_GRACE_SECONDS
            ):
                stationary_off_target += 1
                if stationary_off_target >= 3:
                    raise MotionInterrupted(
                        f"Слайдер остановился на {coordinate}, не дойдя до {target}"
                    )
            else:
                stationary_off_target = 0

    async def run_between(
        self,
        start: float,
        end: float,
        speed: float,
    ) -> StageMotionTelemetry:
        position = await self.get_position()
        if position is None:
            raise RuntimeError("Не получена текущая координата слайдера")
        if abs(position - start) > AUTOMATED_POSITION_TOLERANCE:
            raise RuntimeError("Перед запуском прохода слайдер должен находиться в начале")
        result = await self.move_to(end, speed)
        return result.model_copy(update={"start_position": float(start), "end_position": float(end)})

    async def emergency_stop(self) -> SliderStatus:
        """Stop even when the managed connection has already been lost."""

        if self.connected:
            return await self.stop()

        devices = await self.scan(timeout_s=4.0)
        if self._device_id is not None:
            device_id_hex = self._device_id.hex().upper()
            target = next((item for item in devices if item.device_id == device_id_hex), None)
        else:
            target = devices[0] if devices else None
        if target is None:
            raise RuntimeError("YC Onion не найден для аварийной остановки")

        discovered = self._discovered[target.identifier]
        device_id = bytes.fromhex(target.device_id)
        client = BleakClient(discovered.device)
        try:
            await client.connect(timeout=12.0)
            # No notification channel here: repeat the stop spaced beyond the
            # controller's command-processing window instead of waiting for acks.
            for _ in range(3):
                for packet in fragment_frame(encode_frame(jog_stop_frame(device_id))):
                    await client.write_gatt_char(WRITE_UUID, packet, response=False)
                await asyncio.sleep(0.3)
        finally:
            if client.is_connected:
                await client.disconnect()
        self._jogging = False
        self._velocity = 0
        self._error = None
        return self._status_model()

    async def set_point(self, point: str, coordinate: int | None = None) -> SliderStatus:
        """Store A or B: the current position, or an explicit coordinate (no motion)."""

        self._ensure_connected()
        self._ensure_no_automated_motion()
        if self._jogging:
            raise RuntimeError("Сначала остановите слайдер")
        await self._request_status()
        if coordinate is None:
            if self._coordinate is None:
                raise RuntimeError("Не получена текущая координата слайдера")
            coordinate = self._coordinate

        if point == "a":
            self._point_a = int(coordinate)
            self._point_b = None
        elif point == "b":
            if self._points_restored_at:
                raise RuntimeError("Сначала подтвердите точки или задайте начало заново")
            if self._point_a is None:
                raise RuntimeError("Сначала задайте начало")
            if abs(int(coordinate) - self._point_a) < MIN_POINT_SEPARATION:
                raise RuntimeError("Конец должен отличаться от начала")
            self._point_b = int(coordinate)
        else:
            raise ValueError("point must be 'a' or 'b'")
        self._points_restored_at = None
        self._save_points()
        return self._status_model()

    # ------------------------------------------------------------------ I/O

    async def _command(
        self,
        frame: Frame,
        *,
        timeout_s: float = ACK_TIMEOUT_S,
        retries: int = COMMAND_RETRIES,
    ) -> Frame:
        """Send ``frame`` and wait for its acknowledgement, retrying if lost."""

        self._ensure_connected()
        expected = response_command(frame.command)
        loop = asyncio.get_running_loop()
        async with self._io_lock:
            for _attempt in range(max(1, retries)):
                self._ensure_connected()
                future: asyncio.Future[Frame] = loop.create_future()
                self._pending[expected] = future
                try:
                    if frame.command == CMD_STATUS:
                        self._last_status_attempt = monotonic()
                        self._status_sent_epoch = time.time()
                    await self._write_frame_unlocked(frame)
                    return await asyncio.wait_for(future, timeout=timeout_s)
                except asyncio.TimeoutError:
                    continue
                finally:
                    if self._pending.get(expected) is future:
                        del self._pending[expected]
        raise TimeoutError(
            "Слайдер не ответил на запрос статуса"
            if frame.command == CMD_STATUS
            else f"Слайдер не подтвердил команду 0x{frame.command:04X}"
        )

    async def _request_status(
        self,
        timeout_s: float | None = None,
        *,
        retries: int = COMMAND_RETRIES,
    ) -> None:
        self._ensure_connected()
        assert self._device_id is not None
        if timeout_s is not None:
            retries = max(retries, int(round(timeout_s / ACK_TIMEOUT_S)))
        self._status_event.clear()
        await self._command(status_frame(self._device_id), retries=retries)

    async def _write_frame(self, frame: Any) -> None:
        async with self._io_lock:
            await self._write_frame_unlocked(frame)

    async def _write_frame_unlocked(self, frame: Any) -> None:
        self._ensure_connected()
        assert self._client is not None
        for packet in fragment_frame(encode_frame(frame)):
            await self._client.write_gatt_char(WRITE_UUID, packet, response=False)

    async def _safe_motor_stop(self) -> None:
        if not self.connected or self._device_id is None:
            return
        try:
            await self._command(jog_stop_frame(self._device_id), retries=STOP_RETRIES)
        except Exception:
            try:
                await self._write_frame(jog_stop_frame(self._device_id))
            except Exception:
                pass
        self._velocity = 0

    def _on_notification(self, _characteristic: Any, data: bytearray) -> None:
        received_epoch = time.time()
        try:
            frame = self._assembler.feed(bytes(data))
        except ProtocolError as exc:
            self._error = str(exc)
            return
        if frame is None:
            return

        if frame.command == response_command(CMD_STATUS):
            self._apply_status(frame, received_epoch)
        else:
            coordinate = parse_ack_coordinate(frame)
            if coordinate is not None:
                self._coordinate = coordinate

        future = self._pending.get(frame.command)
        if future is not None and not future.done():
            future.set_result(frame)

    def _apply_status(self, frame: Frame, received_epoch: float) -> None:
        if len(frame.payload) == SHORT_STATUS_LENGTH:
            # The BLE module can answer a status request before the motor
            # controller has supplied its coordinate/battery block.  This is a
            # valid response, not a timeout or a broken connection.  Keep
            # movement disabled until a later 22-byte status arrives.
            self._error = (
                "Bluetooth подключён; контроллер мотора пока не передаёт "
                "координату. Проверьте питание слайдера."
            )
            self._status_event.set()
            return
        try:
            status = parse_normal_status(frame)
        except ProtocolError as exc:
            self._error = str(exc)
            self._status_event.set()
            return

        self._velocity = status.velocity
        self._coordinate = status.coordinate
        self._battery_percent = status.battery_percent
        self._battery_raw = status.battery_raw
        self._last_refresh = monotonic()
        self._error = None
        if self._trace is not None:
            # The controller samples between request and response; the
            # midpoint halves the timing error of the BLE round trip.
            sent = self._status_sent_epoch
            sample_epoch = (sent + received_epoch) / 2 if sent else received_epoch
            self._trace.append(
                [sample_epoch, float(status.coordinate), float(status.velocity)]
            )
        self._status_event.set()

    def _on_disconnect(self, _client: BleakClient) -> None:
        self._cancel_jog_watchdog()
        self._jogging = False
        if self._identifier is not None:
            self._discovered.pop(self._identifier, None)
        if not self._disconnecting:
            self._error = "Bluetooth-соединение со слайдером потеряно"
        self._fail_pending("Bluetooth-соединение со слайдером потеряно")

    def _fail_pending(self, message: str) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(RuntimeError(message))
        self._pending.clear()

    async def _read_device_info(self, client: BleakClient) -> dict[str, str]:
        result: dict[str, str] = {}
        for name, uuid in DEVICE_INFO_UUIDS.items():
            try:
                value = await client.read_gatt_char(uuid)
            except Exception:
                continue
            result[name] = bytes(value).rstrip(b"\x00").decode(errors="replace")
        return result

    def _ensure_connected(self) -> None:
        if not self.connected:
            raise RuntimeError("Слайдер не подключён")

    def _ensure_no_automated_motion(self) -> None:
        if self._motion_active:
            raise RuntimeError(
                "Слайдер выполняет автоматическое перемещение; дождитесь окончания или нажмите STOP"
            )

    def _arm_jog_watchdog(self) -> None:
        self._cancel_jog_watchdog()
        self._jog_watchdog_task = asyncio.create_task(self._jog_watchdog())

    def _cancel_jog_watchdog(self) -> None:
        task = self._jog_watchdog_task
        self._jog_watchdog_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _jog_watchdog(self) -> None:
        try:
            await asyncio.sleep(JOG_WATCHDOG_SECONDS)
            if self._jogging and self.connected:
                await self.stop()
        except (asyncio.CancelledError, RuntimeError):
            return
        except Exception as exc:
            self._jogging = False
            self._error = f"Не удалось автоматически остановить слайдер: {exc}"

    def _status_model(self) -> SliderStatus:
        last = self._last_slider
        battery = self._battery_percent
        external_power = (
            self.connected and self._last_refresh > 0.0 and self._battery_raw == 0
        )
        return SliderStatus(
            connected=self.connected,
            identifier=self._identifier,
            name=self._name,
            model=self._device_info.get("model"),
            firmware=self._device_info.get("firmware"),
            manufacturer=self._device_info.get("manufacturer"),
            device_id=self._device_id.hex().upper() if self._device_id else None,
            battery_percent=battery,
            low_battery=battery is not None and battery <= LOW_BATTERY_PERCENT,
            external_power=external_power,
            status_ready=self.connected and self._last_refresh > 0.0,
            control_available=(
                self.connected
                and self._last_refresh > 0.0
                and self._coordinate is not None
                and self._error is None
            ),
            coordinate=self._coordinate,
            velocity=self._velocity,
            point_a=self._point_a,
            point_b=self._point_b,
            points_ready=(
                self._point_a is not None
                and self._point_b is not None
                and abs(self._point_b - self._point_a) >= MIN_POINT_SEPARATION
            ),
            jogging=self._jogging,
            motion_active=self._motion_active,
            motion_target=self._motion_target,
            error=self._error,
            points_restored_at=self._points_restored_at,
            last_identifier=last.get("identifier"),
            last_name=last.get("name"),
            last_device_id=last.get("device_id"),
        )

    @staticmethod
    def _utc_now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _epoch_iso(epoch: float | None) -> str | None:
        if epoch is None:
            return None
        return datetime.fromtimestamp(epoch, timezone.utc).isoformat()
