from __future__ import annotations

import json
import os
import tempfile
import threading
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shared.schemas.recording import RecordingConfig, RecordingStatus
from tis_camera.binning import SensorBinning
from tis_camera.scan_settings import ScanCaptureSettings
from tis_camera.roi import SensorRoi

from .manager import CameraManager


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _epoch_iso(epoch_s: float) -> str:
    return datetime.fromtimestamp(epoch_s, timezone.utc).isoformat()


def _frame_number_gaps(frame_ids: list[int | None]) -> int | None:
    """Count frames the camera produced but the host never received."""

    ids = [value for value in frame_ids if value is not None]
    if len(ids) < 2 or len(ids) != len(frame_ids):
        return None
    missing = 0
    for previous, current in zip(ids, ids[1:]):
        step = current - previous
        if step > 1:
            missing += step - 1
    return missing


@dataclass
class _ActiveRecording:
    recording_id: str
    config: RecordingConfig
    output_path: Path
    stop_event: threading.Event = field(default_factory=threading.Event)
    thread: threading.Thread | None = None
    started_at: float = field(default_factory=time.monotonic)
    started_at_utc: str = field(default_factory=_utc_now)
    frame_count: int = 0
    status: str = "recording"
    file_path: str | None = None
    metadata_path: str | None = None
    source_data_type: str | None = None
    error: str | None = None
    camera_start_timestamp: str | None = None
    camera_first_frame_timestamp: str | None = None
    camera_last_frame_timestamp: str | None = None
    first_frame_monotonic: float | None = None
    last_frame_monotonic: float | None = None
    requested_fps: float | None = None
    applied_fps: float | None = None
    frame_number_gaps: int | None = None
    extra_metadata: dict[str, Any] = field(default_factory=dict)
    # Host epoch seconds and camera frame ids, appended at capture time.
    frame_epochs: list[float] = field(default_factory=list)
    frame_ids: list[int | None] = field(default_factory=list)
    frame_times_path: str | None = None
    processing_started_at: float | None = None
    finished_at: float | None = None
    diagnostics: dict | None = None
    scan: object | None = None


class RecordingController:
    def __init__(self, manager: CameraManager, recordings_dir: Path, calibration_dir: Path, *, zifon=None) -> None:
        self._zifon = zifon
        self._manager = manager
        self._recordings_dir = recordings_dir
        self._calibration_dir = calibration_dir
        self._active: _ActiveRecording | None = None
        self._lock = threading.Lock()

    _BUSY_STATUSES = ("recording", "processing")

    def is_recording(self) -> bool:
        with self._lock:
            return self._active is not None and self._active.status in self._BUSY_STATUSES

    def _existing_names(self) -> set[str]:
        return {path.name.casefold() for path in self._recordings_dir.iterdir()} if self._recordings_dir.is_dir() else set()

    def suggest_output_name(self) -> str:
        names = self._existing_names()
        with self._lock:
            if self._active is not None and self._active.status in self._BUSY_STATUSES:
                names.add(self._active.output_path.stem.casefold())
        # Include sidecars and unfinished captures, not only buildable recordings.
        numbers = [int(match.group(1)) for name in names
                   if (match := re.match(r"scan_([0-9]+)(?:$|[._])", name))]
        return f"scan_{max(numbers, default=0) + 1:03d}"

    def ensure_output_name_available(self, stem: str | None) -> None:
        if not stem:
            return
        if (stem in {".", ".."} or any(char in stem for char in '/\\')
                or any(ord(char) < 32 for char in stem)):
            raise ValueError("Имя записи не должно содержать путь или управляющие символы")
        existing = self._existing_names()
        if any(f"{stem}{ending}".casefold() in existing for ending in (
                "", ".raw", ".raw.json", ".raw.frames", ".avi", ".avi.frames", ".mp4", ".mkv", ".mkv.frames",
                "_frames", "_build_params.json", "_zifon.jsonl")):
            raise ValueError("Запись с таким именем уже существует. Укажите другое имя.")

    def start(self, config: RecordingConfig) -> RecordingStatus:
        with self._lock:
            if self._active is not None and self._active.status in self._BUSY_STATUSES:
                raise RuntimeError("Recording already in progress")

            if not self._manager.is_connected:
                raise RuntimeError("Camera is not connected")

            self.ensure_output_name_available(config.output_name)

            from services.calibration.geometry import profile_path, read_profile

            if config.calibration_profile == "auto":
                from services.calibration.device_import import resolve_profile_id

                config = config.model_copy(update={"calibration_profile": resolve_profile_id(
                    self._calibration_dir, "auto", config.binning.horizontal, config.binning.vertical,
                    camera_serial=self._connected_serial(),
                )})
            selected_dir = self._calibration_dir / "default"
            if config.calibration_profile != "default" or selected_dir.exists():
                selected_dir = profile_path(self._calibration_dir, config.calibration_profile)
            profile = read_profile(selected_dir)
            if profile is not None:
                expected_serial = profile["result"].get("camera_serial")
                if expected_serial and self._manager.get_status().serial != expected_serial:
                    raise ValueError("Этот профиль рассчитан для другой камеры")
                if config.frame_orientation != "h":
                    raise ValueError("Калибровка по строкам Y требует горизонтальной ориентации")

            recording_id = f"rec_{uuid.uuid4().hex[:12]}"
            stem = config.output_name or recording_id
            output_path = self._recordings_dir / f"{stem}.{config.recording_format}"
            self._recordings_dir.mkdir(parents=True, exist_ok=True)
            self.ensure_output_name_available(stem)

            active = _ActiveRecording(
                recording_id=recording_id,
                config=config,
                output_path=output_path,
            )
            if config.zifon_scan:
                if self._zifon is None:
                    raise RuntimeError("Сервис Zyfon недоступен.")
                from .zifon_scan import ZifonScan
                active.scan = ZifonScan(self._zifon, recording_id, config.zifon_scan, output_path, active.stop_event,
                                        frame_timeout_s=max(2, config.exposure_us/1e6*3))
            active.thread = threading.Thread(
                target=self._run_recording,
                args=(active,),
                name=f"recording-{recording_id}",
                daemon=True,
            )
            self._active = active
            try:
                active.thread.start()
            except BaseException:
                if active.scan:
                    self._zifon.release_scan(recording_id)
                self._active = None
                raise

            return self._to_status(active)

    def stop(self, recording_id: str) -> RecordingStatus:
        with self._lock:
            active = self._require_active(recording_id)
            if active.scan:
                active.scan.cancel()
            else:
                active.stop_event.set()
        if active.thread:
            active.thread.join(timeout=120)
        with self._lock:
            return self._to_status(self._require_active(recording_id))

    def get_status(self, recording_id: str) -> RecordingStatus:
        with self._lock:
            if self._active is None or self._active.recording_id != recording_id:
                raise KeyError(recording_id)
            return self._to_status(self._active)

    def get_active_status(self) -> RecordingStatus | None:
        with self._lock:
            if self._active is None:
                return None
            return self._to_status(self._active)

    def attach_metadata(self, recording_id: str, metadata: dict[str, Any]) -> None:
        """Attach acquisition telemetry without coupling camera code to the stage."""

        with self._lock:
            active = self._require_active(recording_id)
            active.extra_metadata.update(metadata)
            metadata_path = active.metadata_path
            extra_metadata = dict(active.extra_metadata)
        if metadata_path:
            self._write_extra_metadata(Path(metadata_path), extra_metadata)

    def get_frame_times(self, recording_id: str) -> list[float]:
        with self._lock:
            active = self._require_active(recording_id)
            return list(active.frame_epochs)

    def _write_frame_times(self, active: _ActiveRecording) -> str | None:
        if not active.frame_epochs:
            return None
        path = active.output_path.with_name(f"{active.output_path.stem}_frame_times.json")
        try:
            with path.open("w", encoding="utf-8") as file:
                json.dump(
                    {
                        "clock": "host_epoch_s_at_frame_arrival",
                        "epoch_s": active.frame_epochs,
                        "frame_id": active.frame_ids,
                    },
                    file,
                )
        except OSError:
            return None
        return str(path)

    def finish(self) -> None:
        """Stop and fully finalize the current operation before desktop exit."""
        with self._lock:
            active = self._active
            if active is None:
                return
            if active.scan:
                active.scan.cancel()
            else:
                active.stop_event.set()
            thread = active.thread
        if thread is not None:
            thread.join()

    def _require_active(self, recording_id: str) -> _ActiveRecording:
        if self._active is None or self._active.recording_id != recording_id:
            raise KeyError(recording_id)
        return self._active

    def _run_recording(self, active: _ActiveRecording) -> None:
        config = active.config
        profile_dir = self._calibration_dir / config.calibration_profile

        roi = None
        if config.roi is not None:
            roi = SensorRoi.from_xywh(
                config.roi.x,
                config.roi.y,
                config.roi.width,
                config.roi.height,
            )

        settings = ScanCaptureSettings(
            exposure_us=config.exposure_us,
            pixel_format=config.pixel_format,
            binning=SensorBinning.from_factors(
                config.binning.horizontal,
                config.binning.vertical,
            ),
            gain_db=config.gain_db,
            roi=roi,
            max_duration_s=config.max_duration_s,
            frame_orientation=config.frame_orientation,
            recording_format=config.recording_format,
            keep_frame_timestamps=config.recording_format in {"avi", "mkv"} and config.zifon_scan is not None,
        )

        def on_frame(count: int) -> None:
            with self._lock:
                now_utc = _utc_now()
                now_monotonic = time.monotonic()
                if active.camera_first_frame_timestamp is None:
                    active.camera_first_frame_timestamp = now_utc
                    active.first_frame_monotonic = now_monotonic
                active.camera_last_frame_timestamp = now_utc
                active.last_frame_monotonic = now_monotonic
                active.frame_count = count
            if active.scan and count > 0:
                active.scan.frame_received()

        def on_frame_captured(epoch_s: float, frame_id: int | None) -> None:
            first = not active.frame_epochs
            active.frame_epochs.append(epoch_s)
            active.frame_ids.append(frame_id)
            if first:
                with self._lock:
                    active.camera_first_frame_timestamp = _epoch_iso(epoch_s)
                    active.first_frame_monotonic = time.monotonic()

        def on_stage(stage: str) -> None:
            with self._lock:
                if active.status == "recording":
                    active.status = stage
                    if stage == "processing":
                        active.processing_started_at = time.monotonic()

        def on_diagnostics(snapshot: dict) -> None:
            with self._lock:
                active.diagnostics = snapshot
                if snapshot.get("actual_fps"):
                    active.applied_fps = float(snapshot["actual_fps"])

        try:
            with self._manager._lock:
                if not self._manager._alive():
                    raise RuntimeError("Camera is not connected")
                session = self._manager._session
                mode = self._manager._resolve_mode_unlocked(config.mode)

            if active.scan:
                active.scan.start()
                while not active.scan.camera_allowed.wait(.02):
                    if active.stop_event.is_set():
                        return
            with self._lock:
                fps = getattr(mode, "fps", None)
                active.requested_fps = float(fps) if fps is not None else None
                active.camera_start_timestamp = _utc_now()
            video_result, meta_path = session.record_scan(
                output_path=active.output_path,
                settings=settings,
                mode=mode,
                calibration_dir=profile_dir,
                stop_event=active.stop_event,
                on_frame=on_frame,
                camera_lock=self._manager._lock,
                on_stage=on_stage,
                on_frame_captured=on_frame_captured,
                on_diagnostics=on_diagnostics,
            )
            frame_times_path = self._write_frame_times(active)
            with self._lock:
                active.status = "processing"
                active.frame_number_gaps = _frame_number_gaps(active.frame_ids)
                active.frame_times_path = frame_times_path
                if active.frame_epochs:
                    active.camera_last_frame_timestamp = _epoch_iso(active.frame_epochs[-1])
                active.frame_count = max(active.frame_count, video_result.frame_count)
                active.file_path = str(video_result.path)
                active.metadata_path = str(meta_path)
                active.source_data_type = video_result.source_data_type
                applied_fps = getattr(video_result, "fps", None)
                active.applied_fps = float(applied_fps) if applied_fps is not None else None
                active.diagnostics = video_result.diagnostics or active.diagnostics
                extra_metadata = dict(active.extra_metadata)
            if extra_metadata:
                self._write_extra_metadata(meta_path, extra_metadata)
        except Exception as exc:
            with self._lock:
                active.status = "processing"
                active.error = str(exc)
        finally:
            if active.scan:
                try:
                    scan = active.scan.finish()
                    if scan["result"] == "failed":
                        active.status = "processing"
                        active.error = active.error or scan["error"]
                    if active.metadata_path:
                        path = Path(active.metadata_path)
                        metadata = json.loads(path.read_text(encoding="utf-8"))
                        capture = metadata.setdefault("capture_settings", {})
                        capture["zifon_scan"] = scan
                        if scan["motion_start_ns"] and scan["motion_end_ns"]:
                            capture["motion_interval_ns"] = dict(start=scan["motion_start_ns"], end=scan["motion_end_ns"])
                        descriptor, temporary = tempfile.mkstemp(prefix=".zifon-", dir=path.parent)
                        try:
                            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                                json.dump(metadata, stream, ensure_ascii=False, indent=2)
                            os.replace(temporary, path)
                        finally:
                            Path(temporary).unlink(missing_ok=True)
                except Exception as exc:
                    active.status, active.error = "processing", active.error or str(exc)
            try:
                with self._manager._lock:
                    self._manager._recover_session_unlocked()
            except Exception as exc:
                with self._lock:
                    active.error = active.error or f"Не удалось восстановить камеру: {exc}"
                    active.status = "processing"
            finally:
                with self._lock:
                    active.finished_at = time.monotonic()
                    active.status = "failed" if active.error else "completed"

    def _connected_serial(self) -> str | None:
        get_status = getattr(self._manager, "get_status", None)
        if get_status is None:
            return None
        try:
            return get_status().serial
        except Exception:
            return None

    def _to_status(self, active: _ActiveRecording) -> RecordingStatus:
        current = active.finished_at if active.finished_at is not None else time.monotonic()
        elapsed = current - active.started_at
        duration = elapsed if active.status in {"completed", "failed"} else None
        processing = max(0.0, current - active.processing_started_at) if active.processing_started_at else 0.0
        capture = (active.diagnostics or {}).get('capture_elapsed_s')
        measured_fps = None
        if (
            active.first_frame_monotonic is not None
            and active.last_frame_monotonic is not None
            and active.frame_count > 1
        ):
            frame_span = active.last_frame_monotonic - active.first_frame_monotonic
            if frame_span > 0:
                measured_fps = (active.frame_count - 1) / frame_span
        return RecordingStatus(
            recording_id=active.recording_id,
            status=active.status,
            elapsed_s=elapsed,
            frame_count=active.frame_count,
            duration_s=duration,
            file_path=active.file_path,
            metadata_path=active.metadata_path,
            source_data_type=active.source_data_type,
            error=active.error,
            started_at=active.started_at_utc,
            camera_start_timestamp=active.camera_start_timestamp,
            camera_first_frame_timestamp=active.camera_first_frame_timestamp,
            camera_last_frame_timestamp=active.camera_last_frame_timestamp,
            requested_fps=active.requested_fps,
            applied_fps=active.applied_fps,
            measured_fps=measured_fps,
            frame_number_gaps=active.frame_number_gaps,
            capture_elapsed_s=capture,
            processing_elapsed_s=processing,
            diagnostics=active.diagnostics,
            zifon_scan=active.scan.snapshot() if active.scan else None,
        )

    @staticmethod
    def _write_extra_metadata(path: Path, metadata: dict[str, Any]) -> None:
        with path.open(encoding="utf-8") as file:
            payload = json.load(file)
        payload["acquisition"] = metadata
        temporary_path = path.with_name(f".{path.name}.tmp")
        with temporary_path.open("w", encoding="utf-8") as file:
            json.dump(payload, file, indent=4)
        temporary_path.replace(path)
