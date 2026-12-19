"""Rig memory: last camera serial, last slider and its A/B points."""

from __future__ import annotations

import asyncio
import json

import pytest

from services.capture.service import CaptureService
from services.slider.service import YcOnionSliderService
from shared.hardware_memory import HardwareMemory
from shared.schemas.camera import CameraStatus

from test_slider_motion import DEVICE_ID, SimulatedSlider, fast_timing  # noqa: F401


def test_memory_round_trip_and_corrupt_file(tmp_path):
    path = tmp_path / "settings" / "hardware.json"
    memory = HardwareMemory(path)
    assert memory.camera_serial() is None
    memory.remember_camera("47221067", "DMM 37UX252-ML")
    memory.remember_slider("UUID-1", "YC Onion", "CE5FB902E1A4F7")
    memory.remember_slider_points("CE5FB902E1A4F7", -635312, -95567)

    again = HardwareMemory(path)
    assert again.camera_serial() == "47221067"
    assert again.last_slider() == {"identifier": "UUID-1", "name": "YC Onion", "device_id": "CE5FB902E1A4F7"}
    points = again.slider_points("CE5FB902E1A4F7")
    assert (points["point_a"], points["point_b"]) == (-635312, -95567)
    assert again.slider_points("OTHER") is None

    path.write_text("{not json")
    assert HardwareMemory(path).camera_serial() is None


class _FakeManager:
    def __init__(self, available: list[str]) -> None:
        self.available = available
        self.calls: list[str | None] = []

    def connect(self, serial=None):
        self.calls.append(serial)
        if serial is not None and serial not in self.available:
            raise RuntimeError(f"camera {serial} not found")
        chosen = serial or self.available[0]
        return CameraStatus(connected=True, serial=chosen, model="DMM")


def _capture_service(tmp_path, manager, memory):
    service = CaptureService(recordings_dir=tmp_path, calibration_dir=tmp_path, memory=memory)
    service._manager = manager  # type: ignore[assignment]
    return service


def test_camera_connect_prefers_remembered_serial_and_falls_back(tmp_path):
    memory = HardwareMemory(tmp_path / "hardware.json")
    memory.remember_camera("222")

    manager = _FakeManager(["111", "222"])
    status = asyncio.run(_capture_service(tmp_path, manager, memory).connect())
    assert manager.calls == ["222"]
    assert status.serial == "222"

    # The remembered camera is gone: connect to whatever is there and remember it.
    manager = _FakeManager(["111"])
    status = asyncio.run(_capture_service(tmp_path, manager, memory).connect())
    assert manager.calls == ["222", None]
    assert status.serial == "111"
    assert memory.camera_serial() == "111"


def _slider(memory: HardwareMemory) -> tuple[YcOnionSliderService, SimulatedSlider]:
    service = YcOnionSliderService(memory=memory)
    simulator = SimulatedSlider(service, coordinate=-300000)
    service._client = simulator  # type: ignore[assignment]
    service._device_id = DEVICE_ID
    service._identifier = "UUID-1"
    service._name = "YC Onion"
    return service, simulator


def test_slider_points_survive_a_new_session(tmp_path, fast_timing):  # noqa: F811
    path = tmp_path / "hardware.json"

    async def first_session():
        service, _ = _slider(HardwareMemory(path))
        service._restore_points()
        assert service._status_model().point_a is None
        await service.set_point("a", -635312)
        status = await service.set_point("b", -95567)
        assert status.points_ready and status.points_restored_at is None

    async def confirm_session():
        service, simulator = _slider(HardwareMemory(path))
        service._restore_points()
        with pytest.raises(RuntimeError, match="Подтвердите"):
            await service.goto_point("a")
        status = await service.confirm_points()
        assert status.points_ready and status.points_restored_at is None
        assert simulator.commands == []

    async def second_session():
        service, _ = _slider(HardwareMemory(path))
        service._restore_points()
        status = service._status_model()
        assert (status.point_a, status.point_b) == (-635312, -95567)
        assert status.points_ready
        assert status.points_restored_at is not None
        assert status.last_identifier == "UUID-1"
        # Setting a point again makes them this session's points.
        status = await service.set_point("a", -600000)
        assert status.points_restored_at is None and status.point_b is None

    asyncio.run(first_session())
    asyncio.run(confirm_session())
    asyncio.run(second_session())
    saved = json.loads(path.read_text())["slider"]["points"][DEVICE_ID.hex().upper()]
    assert (saved["point_a"], saved["point_b"]) == (-600000, None)


def test_reconnect_finds_the_remembered_slider_by_motor_id(tmp_path, monkeypatch):
    """The BLE address changed (another host process, reassigned UUID): match the motor ID."""
    from types import SimpleNamespace

    import services.slider.service as slider_module

    memory = HardwareMemory(tmp_path / "hardware.json")
    memory.remember_slider("UUID-OLD", "YC Onion", DEVICE_ID.hex().upper())
    device = SimpleNamespace(address="UUID-NEW", name="YC Onion")
    advertisement = SimpleNamespace(service_uuids=[slider_module.SERVICE_UUID], local_name="YC Onion", rssi=-50,
                                    manufacturer_data={0x0D00: bytes.fromhex("100A02") + DEVICE_ID})

    async def discover(timeout, return_adv):
        return {"UUID-NEW": (device, advertisement)}

    opened = []

    class Client:
        def __init__(self, target, disconnected_callback=None):
            opened.append(target)
            self.is_connected = False

        async def connect(self, timeout):
            raise RuntimeError("radio off")

    monkeypatch.setattr(slider_module.BleakScanner, "discover", discover)
    monkeypatch.setattr(slider_module, "BleakClient", Client)
    service = YcOnionSliderService(memory=memory)
    with pytest.raises(RuntimeError, match="radio off"):
        asyncio.run(service.connect("UUID-OLD"))
    assert opened == [device]
    assert service._status_model().last_device_id == DEVICE_ID.hex().upper()

    # An address that is neither found nor the remembered one is not matched by motor ID.
    other = YcOnionSliderService(memory=memory)
    with pytest.raises(RuntimeError, match="больше не найден"):
        asyncio.run(other.connect("UUID-SOMETHING-ELSE"))
