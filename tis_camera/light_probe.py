"""Light measurement used by automatic exposure/gain/fps selection.

A probe streams frames with fixed exposure/gain (always Mono16 so the full
12-bit sensor range is measured, whatever pixel format the scan will use) and
accumulates a histogram, per-band peaks and the saturated fraction.  It writes
nothing to disk.  Backends provide the frame source; this module owns the
statistics so Aravis and IC4 report identical numbers.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field

import numpy as np

from .binning import SensorBinning
from .roi import SensorRoi

SENSOR_BITS = 12
FULL_SCALE = (1 << SENSOR_BITS) - 1
# Pixels at or above this 12-bit value are treated as clipped.
SATURATION_THRESHOLD = FULL_SCALE - 8

# Borrowed 12-bit frame and host arrival time. Only called for analysed frames.
ProbeSample = Callable[[np.ndarray, float], None]


@dataclass(frozen=True)
class LightProbeSettings:
    exposure_us: float
    gain_db: float = 0.0
    fps: float = 60.0
    roi: SensorRoi | None = None
    binning: SensorBinning = field(default_factory=SensorBinning.default)
    frame_orientation: str = "h"
    max_duration_s: float = 10.0
    max_frames: int | None = None
    # Statistics cost ~1 ms per 1024x120 frame; analyse at most this rate.
    analysis_fps: float = 150.0
    # Spectral-axis frame rows [start, end) to measure; None = whole frame.
    metering_rows: tuple[int, int] | None = None
    on_sample: ProbeSample | None = None


@dataclass
class LightStats:
    exposure_us: float
    gain_db: float
    requested_fps: float
    applied_fps: float | None = None
    fps_max: float | None = None
    exposure_min_us: float | None = None
    exposure_max_us: float | None = None
    gain_min_db: float | None = None
    gain_max_db: float | None = None
    black_level: float = 0.0
    full_scale: int = FULL_SCALE
    frames_received: int = 0
    frames_analyzed: int = 0
    duration_s: float = 0.0
    first_frame_epoch_s: float | None = None
    last_frame_epoch_s: float | None = None
    frame_width: int | None = None
    frame_height: int | None = None
    p50: float = 0.0
    p99: float = 0.0
    p999: float = 0.0
    maximum: float = 0.0
    saturated_fraction: float = 0.0
    band_peak: list[float] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class LightAccumulator:
    """Accumulate 12-bit statistics over many frames cheaply."""

    def __init__(
        self,
        frame_orientation: str = "h",
        metering_rows: tuple[int, int] | None = None,
        on_sample: ProbeSample | None = None,
    ) -> None:
        self._orientation = frame_orientation
        self._metering_rows = metering_rows
        self._on_sample = on_sample
        self.histogram = np.zeros(FULL_SCALE + 1, dtype=np.int64)
        self.band_peak: np.ndarray | None = None
        self.frames = 0
        self.saturated = 0
        self.pixels = 0
        self.shape: tuple[int, int] | None = None

    def add(self, frame: np.ndarray, epoch_s: float | None = None) -> None:
        values = to_12bit(frame)
        if self._on_sample is not None:
            self._on_sample(values, epoch_s if epoch_s is not None else time.time())
        if self._metering_rows is not None:
            start, end = self._metering_rows
            # 'h': the spectral axis runs along frame rows; 'v': along columns.
            if self._orientation == "h":
                values = values[start:end, :]
            else:
                values = values[:, start:end]
            if values.size == 0:
                return
        flat = values.ravel()
        self.histogram += np.bincount(flat, minlength=FULL_SCALE + 1)[: FULL_SCALE + 1]
        self.saturated += int(np.count_nonzero(flat >= SATURATION_THRESHOLD))
        self.pixels += flat.size
        # 'h': spectral axis along rows (one row per band); 'v': along columns.
        axis = 1 if self._orientation == "h" else 0
        peak = values.max(axis=axis)
        self.band_peak = peak if self.band_peak is None else np.maximum(self.band_peak, peak)
        self.frames += 1
        self.shape = values.shape

    def percentile(self, q: float) -> float:
        total = int(self.histogram.sum())
        if total == 0:
            return 0.0
        rank = q / 100.0 * (total - 1)
        cumulative = np.cumsum(self.histogram)
        return float(np.searchsorted(cumulative, rank, side="right"))

    def fill(self, stats: LightStats) -> LightStats:
        stats.frames_analyzed = self.frames
        if self.frames == 0:
            return stats
        nonzero = np.nonzero(self.histogram)[0]
        stats.p50 = self.percentile(50)
        stats.p99 = self.percentile(99)
        stats.p999 = self.percentile(99.9)
        stats.maximum = float(nonzero[-1]) if nonzero.size else 0.0
        stats.saturated_fraction = self.saturated / self.pixels if self.pixels else 0.0
        if self.band_peak is not None:
            stats.band_peak = [float(v) for v in self.band_peak]
        if self.shape is not None:
            stats.frame_height, stats.frame_width = int(self.shape[0]), int(self.shape[1])
        return stats


def to_12bit(frame: np.ndarray) -> np.ndarray:
    """Mono16 from these cameras carries 12-bit data in the upper bits."""

    if frame.dtype == np.uint8:
        return frame.astype(np.uint16) << 4
    return (frame >> (16 - SENSOR_BITS)).astype(np.uint16)


class ProbeClock:
    """Decide which frames to analyse and when to stop."""

    def __init__(self, settings: LightProbeSettings) -> None:
        self._settings = settings
        self._started = time.monotonic()
        self._last_analyzed = 0.0
        self._interval = 1.0 / max(settings.analysis_fps, 1.0)

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._started

    def should_analyze(self) -> bool:
        now = time.monotonic()
        if now - self._last_analyzed >= self._interval:
            self._last_analyzed = now
            return True
        return False

    def expired(self, frames_received: int) -> bool:
        if self.elapsed >= self._settings.max_duration_s:
            return True
        max_frames = self._settings.max_frames
        return max_frames is not None and frames_received >= max_frames
