from __future__ import annotations

import json
import re
from pathlib import Path

from shared.schemas.acquisition import StageMotionTelemetry, StageProfile, utc_now_iso

# Only learn from traces with enough samples and a steady speed.
MIN_TRACE_SAMPLES = 4
MAX_VELOCITY_CV = 0.3
RATIO_BOUNDS = (0.5, 2.0)
EMA_WEIGHT = 0.3


class StageProfileStore:
    """Persist per-device stage characterization as JSON files."""

    def __init__(self, root: Path | None) -> None:
        self._root = root
        self._cache: dict[str, StageProfile] = {}

    def _path(self, device_id: str) -> Path | None:
        if self._root is None:
            return None
        safe = re.sub(r"[^A-Za-z0-9_-]", "_", device_id)
        return self._root / f"{safe}.json"

    def load(self, device_id: str | None) -> StageProfile:
        key = device_id or "unknown"
        if key in self._cache:
            return self._cache[key]
        profile = StageProfile(device_id=key)
        path = self._path(key)
        if path is not None and path.is_file():
            try:
                profile = StageProfile.model_validate_json(path.read_text(encoding="utf-8"))
            except Exception:
                profile = StageProfile(device_id=key)
        self._cache[key] = profile
        return profile

    def save(self, profile: StageProfile) -> None:
        self._cache[profile.device_id] = profile
        path = self._path(profile.device_id)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(
            json.dumps(profile.model_dump(mode="json"), indent=2), encoding="utf-8"
        )
        temporary.replace(path)

    def learn_from_motion(
        self,
        device_id: str | None,
        motion: StageMotionTelemetry | None,
    ) -> StageProfile:
        """Fold a traced move into the velocity ratio (exponential average)."""

        profile = self.load(device_id)
        if motion is None or not motion.speed_command or not motion.measured_velocity:
            return profile
        if len(motion.trace) < MIN_TRACE_SAMPLES:
            return profile
        if motion.velocity_cv is not None and motion.velocity_cv > MAX_VELOCITY_CV:
            return profile
        ratio = motion.measured_velocity / motion.speed_command
        if not RATIO_BOUNDS[0] <= ratio <= RATIO_BOUNDS[1]:
            return profile
        if profile.velocity_samples == 0:
            new_ratio = ratio
        else:
            new_ratio = (1 - EMA_WEIGHT) * profile.velocity_ratio + EMA_WEIGHT * ratio
        profile = profile.model_copy(
            update={
                "velocity_ratio": new_ratio,
                "velocity_samples": profile.velocity_samples + 1,
                "updated_at": utc_now_iso(),
            }
        )
        try:
            self.save(profile)
        except OSError:
            self._cache[profile.device_id] = profile
        return profile
