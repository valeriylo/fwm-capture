"""Bounded native-pixel statistics and a conservative manual E/G recommendation."""
from __future__ import annotations

import math

import numpy as np

from shared.schemas.exposure_scan import MAX_EXPOSURE_SCAN_US
from services.dark_current.correction import subtract_dark


class ExposureMeter:
    def __init__(self, y_start, y_end, dark_mean=None):
        self.dark_mean = dark_mean
        self.raw_maximum = self.raw_near_clipped = 0
        self.y_start, self.y_end = y_start, y_end
        self.histogram = np.zeros(65536, dtype=np.int64)
        self.frames = self.pixels = self.near_clipped = 0
        self.minimum, self.maximum = 65535, 0
        self.row_clip_fraction = 0.0
        self.settings = self.geometry = None
        self.first_h = self.last_h = None
        self.max_step_deg = self.max_frame_gap_s = 0.0
        self.first_at = self.last_at = None
        self.motion_start_at = self.motion_end_at = None
        self.error = None

    def add(self, sample, h):
        data = sample.data
        if data.dtype not in (np.dtype('uint8'), np.dtype('uint16')) or data.ndim != 2:
            raise RuntimeError("Для автоподбора нужны исходные Mono8/Mono16 кадры")
        if not 0 <= self.y_start < self.y_end <= data.shape[0]:
            raise ValueError("Спектральная область Y выходит за фактический кадр")
        geometry = (data.shape, str(data.dtype), sample.settings_epoch)
        if self.geometry is not None and (geometry != self.geometry or self.settings != sample.settings):
            raise RuntimeError("Параметры камеры изменились во время измерительного прохода")
        self.geometry, self.settings = geometry, sample.settings
        raw_region = data[self.y_start:self.y_end]
        region = raw_region
        limit = np.iinfo(data.dtype).max
        if self.dark_mean is not None:
            if self.dark_mean.shape != data.shape:
                raise ValueError("Геометрия темновой карты не соответствует кадру")
            region = subtract_dark(raw_region, self.dark_mean[self.y_start:self.y_end])
            self.raw_maximum = max(self.raw_maximum, int(raw_region.max()))
            self.raw_near_clipped += int(np.count_nonzero(raw_region >= math.ceil(.99 * limit)))
        # Mono16 sensor codes can occupy only the MSBs (e.g. 65520, not 65535).
        # A near-full-scale threshold detects their plateau without guessing ADC bits.
        clipped = region >= math.ceil(.99 * limit)
        self.near_clipped += int(np.count_nonzero(clipped))
        self.row_clip_fraction = max(self.row_clip_fraction, float(clipped.mean(axis=1).max()))
        # Histogram bins are native codes; fractional dark values remain in extrema.
        bins = region.astype(np.uint16) if self.dark_mean is not None else region
        self.histogram += np.bincount(bins.ravel(), minlength=65536)
        # Every ROI pixel participates: a percentile or spatial average must
        # never hide an isolated saturated sample.
        scalar = float if self.dark_mean is not None else int
        self.minimum = min(self.minimum, scalar(region.min()))
        self.maximum = max(self.maximum, scalar(region.max()))
        self.frames += 1
        self.pixels += region.size
        if self.last_h is not None:
            if h != self.last_h:
                if self.motion_start_at is None:
                    self.motion_start_at = self.last_at
                self.motion_end_at = sample.timestamp
            self.max_step_deg = max(self.max_step_deg, abs(h-self.last_h))
            self.max_frame_gap_s = max(self.max_frame_gap_s, sample.timestamp-self.last_at)
        else:
            self.first_h, self.first_at = h, sample.timestamp
        self.last_h, self.last_at = h, sample.timestamp

    def result(self):
        if not self.frames:
            raise RuntimeError("Нет измерений ROI во время прохода")
        cumulative = self.histogram.cumsum()
        percentile = lambda p: int(np.searchsorted(cumulative, max(1, math.ceil(self.pixels*p))))
        limit = 255 if self.geometry[1] == 'uint8' else 65535
        result = dict(frames=self.frames, pixels=self.pixels, minimum=self.minimum, maximum=self.maximum,
                    p01=percentile(.01), p99=percentile(.99), bright=self.maximum,
                    bright_fraction=self.maximum/limit, near_clipped_fraction=self.near_clipped/self.pixels,
                    peak_fraction=self.maximum/limit, near_clipped_pixels=self.near_clipped,
                    worst_row_near_clipped_fraction=self.row_clip_fraction, full_scale=limit,
                    near_clip_threshold=math.ceil(.99*limit),
                    first_h=self.first_h, last_h=self.last_h, max_step_deg=self.max_step_deg,
                    max_frame_gap_s=self.max_frame_gap_s, elapsed_s=self.last_at-self.first_at,
                    motion_elapsed_s=0 if self.motion_start_at is None else self.motion_end_at-self.motion_start_at)
        if self.dark_mean is not None:
            result.update(raw_maximum=self.raw_maximum, raw_near_clipped_pixels=self.raw_near_clipped,
                          raw_near_clipped_fraction=self.raw_near_clipped/self.pixels)
        return result


def peak_fraction(stats):
    if 'maximum' in stats:
        return stats['maximum']/stats['full_scale']
    return stats['peak_fraction'] if 'peak_fraction' in stats else stats['bright_fraction']


def has_clipping(stats):
    # No allowance for a small fraction of clipped pixels or isolated hot pixels.
    # Mono16 MSB-aligned sensor plateaus can be lower than 65535.
    return (stats.get('raw_near_clipped_pixels', 0) > 0
            or ('raw_maximum' in stats and stats['raw_maximum'] >= math.ceil(.99 * stats['full_scale']))
            or stats.get('near_clipped_pixels', 0) > 0
            or stats.get('near_clipped_fraction', 0) > 0
            or stats.get('worst_row_near_clipped_fraction', 0) > 0
            or peak_fraction(stats) >= .99)


def recommend(stats, exposure_us, gain_db, exposure_limits, gain_limits, exposure_cap, *, preferred_gain=(0, 20)):
    """Adjust exposure to the absolute ROI maximum, then gain at exposure limits."""
    peak = max(peak_fraction(stats), 1 / stats['full_scale'])
    gain_limits = (max(gain_limits[0], preferred_gain[0]), min(gain_limits[1], preferred_gain[1]))
    if gain_limits[0] > gain_limits[1]:
        raise ValueError("Предпочитаемый диапазон Gain не пересекается с пределами камеры")
    scale = min(8.0, max(.125, .85 / peak))
    if has_clipping(stats):
        scale = min(scale, .5)
    low, high = exposure_limits[0], min(exposure_limits[1], exposure_cap, MAX_EXPOSURE_SCAN_US)
    if high < low:
        raise ValueError("Предел экспозиции ниже минимальной выдержки камеры")
    # Keep the current preferred gain while correcting exposure. Reallocating
    # G20 to G0 would increase exposure tenfold and can saturate hot/dark-current
    # pixels even when the expected combined sensitivity decreases.
    desired_exposure = exposure_us*scale
    exposure = min(high, max(low, desired_exposure))
    gain = min(gain_limits[1], max(gain_limits[0], gain_db + 20*math.log10(desired_exposure/exposure)))
    if has_clipping(stats):
        gain = min(gain, max(gain_limits[0], gain_db))
    return dict(exposure_us=exposure, gain_db=gain)


def verified(stats):
    return .80 <= peak_fraction(stats) <= .90 and not has_clipping(stats)


def select_safe_pass(passes, *, exposure_cap=MAX_EXPOSURE_SCAN_US):
    """Never recommend a setting which clipped in any of its observed passes."""
    unsafe = [p['settings'] for p in passes if has_clipping(p)]
    candidates = [p for p in passes if not has_clipping(p) and peak_fraction(p) <= .90
                  and p['settings']['exposure_us'] <= exposure_cap
                  and not any(p['settings']['exposure_us'] >= bad['exposure_us']
                              and p['settings']['gain_db'] >= bad['gain_db'] for bad in unsafe)]
    if passes and passes[-1] in candidates and verified(passes[-1]):
        return passes[-1]
    return min(candidates, key=lambda p: (abs(peak_fraction(p)-.85), -p['pass_index']), default=None)
