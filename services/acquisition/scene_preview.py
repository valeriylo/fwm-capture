"""Small RGB scene from a light-probe sweep, never from the recording path."""

from __future__ import annotations

from io import BytesIO

import numpy as np
from PIL import Image

from shared.schemas.acquisition import AutoSetupPlan, LightMeasurement, ScanPlan, StageMode, StageMotionTelemetry
from tis_camera.spectral_calibration import BandLayout

MAX_LINES = 768
MAX_SAMPLES = 512


def matching_preview(plan: ScanPlan, setup: AutoSetupPlan | None, device_id: str | None) -> str | None:
    """A new filename and recorder timeout do not change the scene geometry."""

    if not setup or not setup.scene_preview_id or plan.stage_mode != StageMode.AUTOMATED:
        return None
    if setup.stage_device_id and setup.stage_device_id != (device_id or "unknown"):
        return None
    probe = setup.scan_request
    if (plan.stage_start, plan.stage_end, plan.stage_speed) != (probe.stage_start, probe.stage_end, probe.stage_speed):
        return None
    ignore = {"output_name", "max_duration_s"}
    if probe.camera_settings.model_dump(exclude=ignore) != plan.camera_settings.model_dump(exclude=ignore):
        return None
    return setup.scene_preview_id


def rgb_rows(layout: BandLayout) -> tuple[int, int, int] | None:
    """Full frame indices in channel order, even on a descending spectral axis."""

    lo, hi = layout.coverage_nm
    if lo > 460 or hi < 640:
        return None
    wavelengths = np.asarray(layout.wavelengths_nm)

    def nearest(nm: int) -> int:
        return layout.row_start + int(np.argmin(np.abs(wavelengths - nm)))

    return nearest(640), nearest(550), nearest(460)


class SweepPreview:
    """Keep at most 2.25 MiB per sweep, without retaining camera buffers."""

    def __init__(self, rows: tuple[int, int, int]) -> None:
        self.rows = rows
        self.lines: list[tuple[float, np.ndarray]] = []
        self._count = 0
        self._stride = 1

    def add(self, values: np.ndarray, epoch_s: float) -> None:
        self._count += 1
        if (self._count - 1) % self._stride or max(self.rows) >= values.shape[0]:
            return
        if len(self.lines) >= MAX_LINES:
            self.lines = self.lines[::2]
            self._stride *= 2
        # Advanced indexing copies just the three rows out of the borrowed frame.
        step = max(1, (values.shape[1] + MAX_SAMPLES - 1) // MAX_SAMPLES)
        self.lines.append((epoch_s, values[self.rows, ::step].T))

    def jpeg(
        self,
        light: LightMeasurement,
        motion: StageMotionTelemetry,
        *,
        aspect: float,
    ) -> bytes | None:
        """Place each line by exposure centre. Screen X increases to the right
        like a positive jog, regardless of the direction of the chosen sweep.
        """

        from services.hsi.rgb import render_rgb

        start, end = light.stage_from, light.stage_to
        if len(self.lines) < 3 or start is None or end is None or start == end:
            return None
        times = np.array([line[0] for line in self.lines]) - light.exposure_us / 2e6
        if len(motion.trace) >= 2:
            trace = np.asarray(motion.trace)
            if trace.ndim != 2 or trace.shape[1] < 2:
                return None
            positions = np.interp(times, trace[:, 0], trace[:, 1])
            fractions = (positions - start) / (end - start)
        else:
            t0, t1 = motion.motion_start_epoch_s, motion.motion_end_epoch_s
            if t0 is None or t1 is None or t1 <= t0:
                return None
            fractions = (times - t0) / (t1 - t0)
        # Never stretch a partial pass into a misleading full-scene preview.
        if not (fractions[0] <= 0.1 and fractions[-1] >= 0.9):
            return None

        # Remove repeated stationary samples around A/B and small reversals.
        fractions, keep = np.unique(np.maximum.accumulate(fractions), return_index=True)
        if len(keep) < 3:
            return None
        samples = self.lines[0][1].shape[0]
        width = min(MAX_LINES, max(1, round(samples * aspect)))
        height = min(samples, max(1, round(width / aspect)))
        grid = np.linspace(0.0, 1.0, width)
        if start > end:
            grid = grid[::-1]
        indices = np.rint(np.interp(grid, fractions, keep)).astype(int)
        data = np.stack([self.lines[i][1] for i in indices]).astype(np.float32)
        data -= light.black_level
        rgb = render_rgb(data, np.eye(3), reflectance_scale=None)
        image = Image.fromarray(np.rot90(rgb)).resize((width, height), Image.Resampling.BILINEAR)
        result = BytesIO()
        image.save(result, format="JPEG", quality=88)
        return result.getvalue()
