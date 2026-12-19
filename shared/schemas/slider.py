from __future__ import annotations

from pydantic import BaseModel


class SliderDevice(BaseModel):
    identifier: str
    name: str
    local_name: str | None = None
    rssi: int | None = None
    device_id: str


class SliderStatus(BaseModel):
    connected: bool = False
    identifier: str | None = None
    name: str | None = None
    model: str | None = None
    firmware: str | None = None
    manufacturer: str | None = None
    device_id: str | None = None
    battery_percent: int | None = None
    low_battery: bool = False
    # Units without a battery (mains adapter) report 0 % while fully working.
    external_power: bool = False
    status_ready: bool = False
    control_available: bool = False
    coordinate: int | None = None
    velocity: int | None = None
    point_a: int | None = None
    point_b: int | None = None
    points_ready: bool = False
    # Set when A/B were restored from a previous session (time they were saved);
    # cleared once a point is set again in this session.
    points_restored_at: str | None = None
    # Last connected slider (kept across server restarts) for a one-click reconnect.
    last_identifier: str | None = None
    last_name: str | None = None
    # Motor ID of the last slider: the reconnect matches it when the BLE address changed.
    last_device_id: str | None = None
    jogging: bool = False
    # True while the server drives an automated move (go-to / scan pass);
    # manual jog and point changes are refused until it finishes.
    motion_active: bool = False
    motion_target: int | None = None
    error: str | None = None
