"""Persist the destination of new captures/builds separately from application data."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from threading import RLock


class OutputSettings:
    def __init__(self, data_dir: Path):
        self.path = data_dir / "output-settings.json"
        self.directory = data_dir.resolve()
        self._lock = RLock()
        if self.path.is_file():
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            self.directory = self._absolute_path(payload.get("directory"))

    @staticmethod
    def _absolute_path(value: str) -> Path:
        if not isinstance(value, str) or not value.strip() or any(ord(c) < 32 for c in value):
            raise ValueError("Укажите абсолютный путь к папке для сохранения")
        path = Path(value.strip()).expanduser()
        if not path.is_absolute():
            raise ValueError("Укажите абсолютный путь к папке для сохранения")
        return path.resolve()

    @property
    def recordings_dir(self) -> Path:
        return self.directory / "recordings"

    @property
    def hsi_dir(self) -> Path:
        return self.directory / "hsi"

    def view(self) -> dict:
        with self._lock:
            return {"directory": str(self.directory), "recordings_dir": str(self.recordings_dir),
                    "hsi_dir": str(self.hsi_dir)}

    def validate_current(self) -> None:
        # A disconnected external volume must not be recreated as a local folder.
        if not self.directory.is_dir():
            raise ValueError("Папка для сохранения недоступна. Подключите диск или выберите другую папку в настройках.")

    def change(self, directory: str, capture, hsi) -> dict:
        target = self._absolute_path(directory)
        recorder = capture._recording
        # These are also the locks used when recording/build jobs are submitted.
        # Publish settings and service destinations together, between operations.
        with self._lock, recorder._lock, hsi._lock:
            if (recorder._active is not None and recorder._active.status in recorder._BUSY_STATUSES
                    or any(job.status in {"queued", "running"} for job in hsi._jobs.values())):
                raise RuntimeError("Дождитесь завершения записи и сборки перед сменой папки")
            if not target.is_dir():
                raise ValueError("Папка не найдена. Создайте её или выберите существующую папку.")
            for name in ("recordings", "hsi"):
                child = target / name
                if child.is_symlink():
                    raise ValueError("Подпапки recordings и hsi не должны быть символическими ссылками")
                child.mkdir(exist_ok=True)
                with tempfile.TemporaryFile(dir=child) as probe:
                    probe.write(b"CSBS")
                    probe.flush()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".output-settings-", dir=self.path.parent)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                    json.dump({"directory": str(target)}, stream, ensure_ascii=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, self.path)
            finally:
                Path(temporary).unlink(missing_ok=True)
            recorder._recordings_dir = target / "recordings"
            hsi.hsi_dir = target / "hsi"
            self.directory = target
            return self.view()
