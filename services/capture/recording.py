from __future__ import annotations

import json
import threading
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
    ended_at: float | None = None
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


class RecordingController:
    def __init__(self, manager: CameraManager, recordings_dir: Path, calibration_dir: Path) -> None:
        self._manager = manager
        self._recordings_dir = recordings_dir
        self._calibration_dir = calibration_dir
        self._active: _ActiveRecording | None = None
        self._lock = threading.Lock()

    _BUSY_STATUSES = ("recording", "processing")

    def is_recording(self) -> bool:
        with self._lock:
            return self._active is not None and self._active.status in self._BUSY_STATUSES

    def start(self, config: RecordingConfig) -> RecordingStatus:
        with self._lock:
            if self._active is not None and self._active.status in self._BUSY_STATUSES:
                raise RuntimeError("Recording already in progress")

            if not self._manager.is_connected:
                raise RuntimeError("Camera is not connected")

            recording_id = f"rec_{uuid.uuid4().hex[:12]}"
            stem = config.output_name or recording_id
            output_path = self._recordings_dir / f"{stem}.avi"
            self._recordings_dir.mkdir(parents=True, exist_ok=True)

            active = _ActiveRecording(
                recording_id=recording_id,
                config=config,
                output_path=output_path,
            )
            active.thread = threading.Thread(
                target=self._run_recording,
                args=(active,),
                name=f"recording-{recording_id}",
                daemon=True,
            )
            self._active = active
            active.thread.start()

            return self._to_status(active)

    def stop(self, recording_id: str) -> RecordingStatus:
        with self._lock:
            active = self._require_active(recording_id)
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

        try:
            with self._manager._lock:
                if not self._manager._alive():
                    raise RuntimeError("Camera is not connected")
                session = self._manager._session
                mode = self._manager._resolve_mode_unlocked(config.mode)

            with self._lock:
                active.requested_fps = float(mode.fps)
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
            )
            frame_times_path = self._write_frame_times(active)
            with self._lock:
                active.frame_number_gaps = _frame_number_gaps(active.frame_ids)
                active.frame_times_path = frame_times_path
                if active.frame_epochs:
                    active.camera_last_frame_timestamp = _epoch_iso(active.frame_epochs[-1])
                active.frame_count = max(active.frame_count, video_result.frame_count)
                active.file_path = str(video_result.path)
                active.metadata_path = str(meta_path)
                active.source_data_type = video_result.source_data_type
                active.applied_fps = float(video_result.fps)
                extra_metadata = dict(active.extra_metadata)
            if extra_metadata:
                self._write_extra_metadata(meta_path, extra_metadata)
            with self._lock:
                active.status = "completed"
                active.ended_at = time.monotonic()
        except Exception as exc:
            with self._lock:
                active.status = "failed"
                active.error = str(exc)
                active.ended_at = time.monotonic()
        finally:
            with self._manager._lock:
                self._manager._recover_session_unlocked()

    def _to_status(self, active: _ActiveRecording) -> RecordingStatus:
        elapsed = (active.ended_at or time.monotonic()) - active.started_at
        duration = elapsed if active.status in {"completed", "failed"} else None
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
