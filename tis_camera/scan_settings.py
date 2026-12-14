from __future__ import annotations

from dataclasses import dataclass, field

from .binning import SensorBinning
from .roi import SensorRoi


@dataclass(frozen=True)
class ScanCaptureSettings:
    exposure_us: float
    pixel_format: str = "mono8"
    binning: SensorBinning = field(default_factory=SensorBinning.default)
    gain_db: float | None = None
    roi: SensorRoi | None = None
    max_duration_s: float | None = None
    max_frames: int | None = None
    frame_orientation: str = "h"
    recording_format: str = "avi"
    keep_frame_timestamps: bool = False


def is_mono16_pixel_format(pixel_format: str) -> bool:
    return pixel_format.strip().lower() in {"mono16", "16"}
