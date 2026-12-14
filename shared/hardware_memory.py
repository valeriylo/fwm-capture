"""Small persistent memory of the rig: last camera, last slider and its A/B points.

Stored as JSON (``data/settings/hardware.json``) so a server restart or a
dropped connection does not lose what the operator already set up.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class HardwareMemory:
    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()

    @property
    def path(self) -> Path:
        return self._path

    def _read_unlocked(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _write_unlocked(self, data: dict[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".hardware-", suffix=".json", dir=self._path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
            os.replace(tmp, self._path)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, section: str) -> dict[str, Any]:
        with self._lock:
            value = self._read_unlocked().get(section)
        return dict(value) if isinstance(value, dict) else {}

    def update(self, section: str, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            data = self._read_unlocked()
            current = data.get(section)
            merged = dict(current) if isinstance(current, dict) else {}
            merged.update(values)
            data[section] = merged
            self._write_unlocked(data)
        return merged

    # ----------------------------------------------------------------- camera

    def camera_serial(self) -> str | None:
        serial = self.get("camera").get("serial")
        return str(serial) if serial else None

    def remember_camera(self, serial: str, model: str | None = None) -> None:
        self.update("camera", {"serial": serial, "model": model, "connected_at": utc_now()})

    # ----------------------------------------------------------------- slider

    def last_slider(self) -> dict[str, Any]:
        slider = self.get("slider")
        return {key: slider.get(key) for key in ("identifier", "name", "device_id")}

    def remember_slider(self, identifier: str, name: str | None, device_id: str) -> None:
        self.update(
            "slider",
            {"identifier": identifier, "name": name, "device_id": device_id, "connected_at": utc_now()},
        )

    def slider_points(self, device_id: str) -> dict[str, Any] | None:
        points = self.get("slider").get("points")
        if not isinstance(points, dict):
            return None
        entry = points.get(device_id)
        return dict(entry) if isinstance(entry, dict) else None

    def remember_slider_points(self, device_id: str, point_a: int | None, point_b: int | None) -> str:
        saved_at = utc_now()
        with self._lock:
            data = self._read_unlocked()
            slider = data.get("slider") if isinstance(data.get("slider"), dict) else {}
            points = slider.get("points") if isinstance(slider.get("points"), dict) else {}
            points[device_id] = {"point_a": point_a, "point_b": point_b, "saved_at": saved_at}
            slider["points"] = points
            data["slider"] = slider
            self._write_unlocked(data)
        return saved_at
