"""Slider driver behaviour against a simulated controller.

The simulator reproduces what the real model 1006 / fw 1.0.0 does: every
command is acknowledged (cmd | 0x8000), a frame can be dropped, go-to (0103)
moves at the commanded speed and stops on the target by itself, and stop
(0102) freezes any motion.
"""

from __future__ import annotations

import asyncio
from struct import pack, unpack

import pytest

import services.slider.service as slider_module
from services.slider.service import (
    MotionInterrupted,
    YcOnionSliderService,
    analyze_motion_trace,
)
from services.slider.yc_onion_protocol import (
    CMD_GOTO,
    CMD_JOG,
    CMD_JOG_STOP,
    CMD_STATUS,
    FragmentAssembler,
    Frame,
    encode_frame,
    fragment_frame,
)

DEVICE_ID = bytes.fromhex("CE5FB902E1A4F7")


class SimulatedSlider:
    def __init__(self, service: YcOnionSliderService, *, coordinate: int = 1000) -> None:
        self.service = service
        self.is_connected = True
        self.assembler = FragmentAssembler()
        self.drop_next = 0
        self.commands: list[int] = []
        self._origin = coordinate
        self._origin_t = 0.0
        self._velocity = 0  # signed units/s
        self._target: int | None = None

    # -- motion model ---------------------------------------------------
    def _now(self) -> float:
        return asyncio.get_running_loop().time()

    def position(self) -> int:
        elapsed = max(0.0, self._now() - self._origin_t)
        position = self._origin + self._velocity * elapsed
        if self._target is not None:
            if (self._velocity > 0 and position >= self._target) or (
                self._velocity < 0 and position <= self._target
            ):
                target = self._target
                self._freeze(target)
                return target
        return int(round(position))

    def velocity(self) -> int:
        self.position()
        return self._velocity

    def _freeze(self, coordinate: int) -> None:
        self._origin = int(coordinate)
        self._origin_t = self._now()
        self._velocity = 0
        self._target = None

    # -- BLE client surface -------------------------------------------------
    async def write_gatt_char(self, _uuid, packet, response=False) -> None:
        frame = self.assembler.feed(bytes(packet))
        if frame is None:
            return
        if self.drop_next > 0:
            self.drop_next -= 1
            return
        self.commands.append(frame.command)
        if frame.command == CMD_STATUS:
            coordinate = self.position()
            payload = (
                bytes.fromhex("000001")
                + pack(">ii", self.velocity(), coordinate)
                + bytes([0])
                + pack(">ii", 0, 0)
                + b"\x00\x00"
            )
        elif frame.command == CMD_JOG_STOP:
            self._freeze(self.position())
            payload = b"\x00" + pack(">i", self.position())
        elif frame.command == CMD_GOTO:
            target, speed = unpack(">ii", frame.payload)
            current = self.position()
            self._origin, self._origin_t = current, self._now()
            self._target = target
            self._velocity = speed if target > current else -speed
            payload = b"\x00" + pack(">i", current)
        elif frame.command == CMD_JOG:
            (speed,) = unpack(">i", frame.payload)
            current = self.position()
            self._origin, self._origin_t = current, self._now()
            self._target = None
            self._velocity = speed
            payload = b"\x00\x00" + pack(">i", current)
        else:
            return
        response = Frame(DEVICE_ID, frame.command | 0x8000, payload)
        loop = asyncio.get_running_loop()
        for item in fragment_frame(encode_frame(response)):
            loop.call_later(0.005, self.service._on_notification, None, bytearray(item))


@pytest.fixture
def fast_timing(monkeypatch):
    monkeypatch.setattr(slider_module, "ACK_TIMEOUT_S", 0.05)
    monkeypatch.setattr(slider_module, "AUTOMATED_STATUS_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr(slider_module, "AUTOMATED_MOVE_MARGIN_SECONDS", 1.0)


def _connected_service() -> tuple[YcOnionSliderService, SimulatedSlider]:
    service = YcOnionSliderService()
    simulator = SimulatedSlider(service)
    service._client = simulator  # type: ignore[assignment]
    service._device_id = DEVICE_ID
    return service, simulator


def test_dropped_command_is_retried_until_acknowledged(fast_timing):
    async def scenario():
        service, simulator = _connected_service()
        simulator.drop_next = 2
        await service._request_status()
        assert service._coordinate == 1000
        assert simulator.commands == [CMD_STATUS]

    asyncio.run(scenario())


def test_unacknowledged_command_raises_after_retries(fast_timing):
    async def scenario():
        service, simulator = _connected_service()
        simulator.drop_next = 10
        with pytest.raises(TimeoutError):
            await service._request_status()

    asyncio.run(scenario())


def test_goto_reaches_exact_target_and_records_trace(fast_timing):
    async def scenario():
        service, simulator = _connected_service()
        telemetry = await service.move_to(1300, 1000)
        assert telemetry.final_position == 1300
        assert CMD_GOTO in simulator.commands
        assert CMD_JOG not in simulator.commands
        assert len(telemetry.trace) >= 3
        assert telemetry.measured_velocity == pytest.approx(1000, rel=0.2)
        assert service._status_model().motion_active is False

    asyncio.run(scenario())


def test_stop_interrupts_automated_move(fast_timing):
    async def scenario():
        service, simulator = _connected_service()
        task = asyncio.create_task(service.move_to(3000, 1000))
        await asyncio.sleep(0.1)
        assert service._status_model().motion_active is True
        with pytest.raises(RuntimeError, match="автоматическое"):
            await service.jog("right", 500)
        await service.stop()
        with pytest.raises(MotionInterrupted):
            await task
        assert simulator.velocity() == 0
        assert simulator.position() < 3000

    asyncio.run(scenario())


def test_cancelled_move_sends_acknowledged_stop(fast_timing):
    async def scenario():
        service, simulator = _connected_service()
        task = asyncio.create_task(service.move_to(5000, 1000))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert simulator.commands[-1] == CMD_JOG_STOP
        assert simulator.velocity() == 0

    asyncio.run(scenario())


def test_run_between_requires_start_position(fast_timing):
    async def scenario():
        service, _simulator = _connected_service()
        with pytest.raises(RuntimeError, match="находиться в начале"):
            await service.run_between(2000, 2500, 500)

    asyncio.run(scenario())


def test_mains_powered_unit_is_not_low_battery(fast_timing):
    async def scenario():
        service, _simulator = _connected_service()
        await service._request_status()
        status = service._status_model()
        assert status.battery_percent is None
        assert status.low_battery is False
        assert status.external_power is True

    asyncio.run(scenario())


def test_points_may_be_on_either_side(fast_timing):
    async def scenario():
        service, simulator = _connected_service()
        await service.set_point("a")
        simulator._freeze(400)
        status = await service.set_point("b")
        assert status.point_a == 1000 and status.point_b == 400
        assert status.points_ready is True

    asyncio.run(scenario())


def test_analyze_motion_trace_fits_velocity_and_endpoints():
    trace = [[10.0 + 0.1 * i, 1000 + 50 * i, 500] for i in range(1, 9)]
    trace.insert(0, [9.9, 1000, 0])
    result = analyze_motion_trace(trace, initial=1000, target=1500)
    assert result["measured_velocity"] == pytest.approx(500)
    assert result["motion_start_epoch_s"] == pytest.approx(10.0)
    assert result["motion_end_epoch_s"] == pytest.approx(11.0)
    assert result["velocity_cv"] == pytest.approx(0, abs=1e-9)
