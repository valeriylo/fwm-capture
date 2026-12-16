"""Scan sessions on disk, the session dark, and live scan progress.

A session is one sitting at the rig: auto-setup fixes the camera settings,
one dark frame is recorded with the lens cap on, then one or more slider
scans are taken and built. The session record ties these together so that

* the dark is chosen automatically for every scan with the same settings
  (no more picking a dark file by name on the build page), and
* the work survives a server restart: sessions are saved as JSON in
  ``data/sessions/<session_id>.json`` after every change.

Only the record is persisted. Running jobs (scan, dark, build) live in the
server process; after a restart a job that was running is marked as
interrupted (see :meth:`SessionStore.load`).
"""

from __future__ import annotations

import math
import os
import re
from pathlib import Path

from shared.schemas.acquisition import (
    AcquisitionSession,
    CaptureFingerprint,
    ScanPlan,
    ScanProgress,
    ScanState,
    SessionDark,
    utc_now_iso,
)
from shared.schemas.recording import RecordingConfig, RecordingStatus

_SCAN_TERMINAL = {ScanState.COMPLETED, ScanState.FAILED, ScanState.CANCELLED}
_SESSION_ID = re.compile(r"^session_[0-9a-f]{12}$")


class SessionStore:
    """JSON files, one per session. ``directory=None`` keeps sessions in memory only."""

    def __init__(self, directory: Path | None) -> None:
        self._dir = Path(directory) if directory is not None else None

    def _path(self, session_id: str) -> Path | None:
        if self._dir is None or not _SESSION_ID.match(session_id):
            return None
        return self._dir / f"{session_id}.json"

    def save(self, session: AcquisitionSession) -> None:
        path = self._path(session.session_id)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(session.model_dump_json(indent=2), encoding="utf-8")
        os.replace(temporary, path)  # atomic on POSIX and Windows

    def load(self, session_id: str) -> AcquisitionSession | None:
        """Read a saved session; jobs that were running are marked interrupted."""

        path = self._path(session_id)
        if path is None or not path.is_file():
            return None
        session = AcquisitionSession.model_validate_json(path.read_text(encoding="utf-8"))
        return _mark_interrupted(session)

    def latest(self) -> AcquisitionSession | None:
        if self._dir is None or not self._dir.is_dir():
            return None
        newest: AcquisitionSession | None = None
        for path in self._dir.glob("session_*.json"):
            try:
                session = AcquisitionSession.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # a damaged file must not hide the other sessions
            if newest is None or session.updated_at > newest.updated_at:
                newest = session
        return _mark_interrupted(newest) if newest is not None else None


def _mark_interrupted(session: AcquisitionSession) -> AcquisitionSession:
    message = "Прервано перезапуском сервера"
    dark = session.dark
    if dark is not None and dark.state == "recording":
        dark = dark.model_copy(update={"state": "failed", "error": message})
    scans = [
        scan if scan.state in _SCAN_TERMINAL else scan.model_copy(update={"state": ScanState.FAILED})
        for scan in session.scans
    ]
    return session.model_copy(update={"dark": dark, "scans": scans})


def usable_dark(session: AcquisitionSession) -> SessionDark | None:
    """The session's valid dark: the current one when completed, else the one
    a retake (still recording, or failed) would have replaced."""

    dark = session.dark
    if dark is None:
        return None
    if dark.state == "completed" and dark.file_path:
        return dark
    previous = dark.previous
    if previous is not None and previous.state == "completed" and previous.file_path:
        return previous
    return None


def dark_matches(session: AcquisitionSession, settings: CaptureFingerprint) -> bool:
    """True when the session has a finished dark taken with these settings."""

    dark = usable_dark(session)
    return bool(dark and dark.settings.matches(settings))


def matched_dark_path(session: AcquisitionSession, settings: CaptureFingerprint) -> str | None:
    dark = usable_dark(session)
    return dark.file_path if dark and dark.settings.matches(settings) else None


def dark_recording_config(settings: RecordingConfig, frames: int, now: str | None = None) -> RecordingConfig:
    """Camera settings of the scan, recording ``frames`` frames under a ``dark_...`` name.

    The recorder stops on time, so the frame count is turned into a duration
    from the frame period (the longer of exposure and 1/fps), plus one spare
    second for the camera start, with 3 s minimum. More frames than asked
    only make the mean dark less noisy.
    """

    fps = _mode_fps(settings.mode) or 10.0
    frame_s = max(settings.exposure_us / 1e6, 1.0 / fps)
    stamp = re.sub(r"\D", "", (now or utc_now_iso())[11:19])  # HHMMSS
    binning = settings.binning
    name = (
        f"dark_{round(settings.exposure_us / 1000)}ms_{settings.gain_db or 0:g}dB_"
        f"{binning.horizontal}x{binning.vertical}_{stamp}"
    )
    return settings.model_copy(
        update={
            "max_duration_s": float(max(3, math.ceil(frames * frame_s) + 1)),
            "output_name": name,
            "zifon_scan": None,
        }
    )


def scan_progress(plan: ScanPlan, recording: RecordingStatus) -> ScanProgress:
    """Frames so far, fraction done and time left while the camera records.

    The expected frame count comes from the plan (auto-setup: one frame per
    scan line between A and B). Pre- and post-roll add a few frames, so the
    fraction is capped at 1 and the time left is approximate to ~1 s.
    Without an expected count, the planned duration is used instead.
    """

    frames = int(recording.frame_count)
    elapsed = float(recording.capture_elapsed_s or recording.elapsed_s or 0.0)
    fps = recording.measured_fps or recording.applied_fps or recording.requested_fps or _mode_fps(
        plan.camera_settings.mode
    )
    fraction = remaining = None
    if plan.expected_frames:
        fraction = min(1.0, frames / plan.expected_frames)
        if fps:
            remaining = max(0.0, (plan.expected_frames - frames) / fps)
    elif plan.expected_duration_s:
        fraction = min(1.0, elapsed / plan.expected_duration_s)
        remaining = max(0.0, plan.expected_duration_s - elapsed)
    return ScanProgress(
        frames=frames,
        expected_frames=plan.expected_frames,
        elapsed_s=round(elapsed, 2),
        remaining_s=round(remaining, 1) if remaining is not None else None,
        fraction=round(fraction, 4) if fraction is not None else None,
    )


def _mode_fps(mode: str | None) -> float | None:
    """FPS from a ``WIDTHxHEIGHT@FPS`` mode string."""

    if not mode or "@" not in mode:
        return None
    try:
        value = float(mode.rsplit("@", 1)[1])
    except ValueError:
        return None
    return value if value > 0 else None
