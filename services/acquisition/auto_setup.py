"""Automatic exposure, gain, frame rate and stage speed for a push-broom pass.

Two parts:

* :func:`plan_auto_parameters` is pure arithmetic.  The sensor is linear, so
  one unsaturated light measurement gives the signal rate (DN per microsecond
  at 0 dB) and therefore the exposure*gain product needed for the target
  level.  The frame rate is chosen as high as the light allows (exposure must
  fit in the frame period), inside the window imposed by the requested
  duration / line count / step, the stage speed limits and the camera.
  Balanced and fast can spend part of the gain budget to shorten exposure.

* :class:`AutoSetupRunner` gathers the measurement: it sweeps the stage
  between A and B (or measures statically without a stage) with the camera
  streaming, adjusting the exposure between passes until the brightest part of
  the object is measured without clipping and well above the noise.
"""

from __future__ import annotations

import asyncio
import math
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from shared.contracts.capture import ICaptureService
from shared.contracts.stage import IStageController
from shared.schemas.acquisition import (
    AutoSetupPlan,
    AutoSetupRequest,
    AutoSetupState,
    LightMeasurement,
    SamplingMode,
    ScanPlanRequest,
    StageMotionTelemetry,
    StageProfile,
)
from shared.schemas.hsi import Binning, Roi
from tis_camera.binning import SensorBinning
from tis_camera.light_probe import FULL_SCALE, LightProbeSettings, LightStats
from tis_camera.roi import SensorRoi
from tis_camera.spectral_calibration import CaptureGeometry, load_spectral_calibration

from .scene_preview import SweepPreview, rgb_rows

# Fraction of the frame period the exposure may occupy.
EXPOSURE_DUTY = 0.95
# Sustained writer throughput is the practical frame-rate limit, not the sensor.
DEFAULT_FPS_CAP = {"mono8": 400.0, "mono16": 250.0}
DEFAULT_DURATION_S = 10.0
# (fraction of frame period, fraction of available gain in dB, preferred gain ceiling).
# The latter two are soft preferences: the lower fps bound may require more.
# No target pass time. Preserve the old exposure-first policy in base mode.
PRESETS = {
    "base": (EXPOSURE_DUTY, 0.0, 0.0),
    "detail": (0.60, 0.0, 0.0),
    "balanced": (0.90, 0.50, 15.0),
    "fast": (EXPOSURE_DUTY, 0.60, 20.0),
}
SENSOR_SIZE = (2048, 1536)

INITIAL_PROBE_EXPOSURE_US = 1_000.0
MAX_PROBE_EXPOSURE_US = 250_000.0
PROBE_FPS = 200.0
MAX_PROBE_PASSES = 6
SATURATION_LIMIT = 2e-4
# Re-probe below this level; the estimate is then dominated by noise.
MIN_RELIABLE_LEVEL = 0.08
# Aim the next probe pass at this level after a dark pass.
REPROBE_LEVEL = 0.4
# Below this many DN above black no light is measurable at all.
MIN_SIGNAL_DN = 3.0


class AutoSetupError(RuntimeError):
    pass


@dataclass(frozen=True)
class MeteringWindow:
    """Frame rows (spectral axis) the light is measured on."""

    rows: tuple[int, int] | None = None
    range_nm: tuple[float, float] | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)
    rgb_rows: tuple[int, int, int] | None = None


def spectral_metering_window(
    calibration_dir: Path | None,
    camera: Roi | None,
    binning: Binning,
    frame_orientation: str = "h",
) -> MeteringWindow:
    """Rows of the probe frame inside the calibrated wavelength range.

    The zero order (the undispersed slit image) is many times brighter than
    any spectral band; metering on the whole frame exposes for it and leaves
    the spectrum dark.
    """

    calibration = load_spectral_calibration(calibration_dir)
    if calibration is None:
        return MeteringWindow(
            warnings=(
                "Нет спектральной калибровки: свет меряется по всему кадру "
                "(нулевой порядок может занизить экспозицию)",
            )
        )
    if frame_orientation != "h":
        return MeteringWindow()
    geometry = CaptureGeometry.from_requested(_sensor_roi(camera), binning.vertical)
    layout = calibration.band_layout(geometry)
    lo, hi = calibration.range_nm
    if layout is None:
        return MeteringWindow(
            warnings=(
                f"ROI не захватывает спектр {lo:.0f}–{hi:.0f} нм — включите ROI из калибровки",
            )
        )
    warnings: tuple[str, ...] = ()
    if not layout.complete:
        warnings = (
            f"ROI покрывает только {layout.coverage_nm[0]:.0f}–{layout.coverage_nm[1]:.0f} нм "
            f"из {lo:.0f}–{hi:.0f} нм",
        )
    return MeteringWindow(
        rows=(layout.row_start, layout.row_end),
        range_nm=layout.coverage_nm,
        warnings=warnings,
        rgb_rows=rgb_rows(layout),
    )


def _gain_linear(gain_db: float) -> float:
    return 10 ** (gain_db / 20.0)


def _fmt_fps(fps: float) -> str:
    return f"{round(fps, 2):g}"


def measurement_verdict(stats: LightMeasurement) -> str:
    headroom = max(stats.full_scale - stats.black_level, 1.0)
    level = (stats.p999 - stats.black_level) / headroom
    if stats.saturated_fraction > SATURATION_LIMIT or stats.p999 >= 0.97 * stats.full_scale:
        return "saturated"
    if level < MIN_RELIABLE_LEVEL:
        return "too_dark"
    return "ok"


def plan_auto_parameters(
    request: AutoSetupRequest,
    light: LightMeasurement,
    *,
    distance_units: float | None,
    stage_start: float | None = None,
    stage_end: float | None = None,
    profile: StageProfile | None = None,
    metering: MeteringWindow | None = None,
) -> AutoSetupPlan:
    """Turn one light measurement plus scan geometry into scan parameters."""

    warnings: list[str] = list(metering.warnings) if metering else []
    camera = request.camera_settings
    pixel_format = (request.pixel_format or camera.pixel_format).strip().lower()
    velocity_ratio = profile.velocity_ratio if profile else 1.0

    # --- light: exposure*gain product needed for the target level ----------
    black = light.black_level
    headroom = max(light.full_scale - black, 1.0)
    signal = max(light.p999 - black, 0.0)
    if signal < MIN_SIGNAL_DN:
        warnings.append(
            "Свет почти не регистрируется: проверьте освещение, крышку объектива и диафрагму"
        )
        signal = MIN_SIGNAL_DN
    product_us = light.exposure_us * _gain_linear(light.gain_db)
    rate = signal / product_us  # DN per microsecond at 0 dB
    needed_us = request.target_level * headroom / rate
    if light.verdict == "saturated":
        warnings.append(
            "Даже минимальная экспозиция даёт пересвет: уменьшите освещение или диафрагму"
        )

    exposure_min = light.exposure_min_us or 20.0
    gain_min = light.gain_min_db or 0.0
    gain_max = min(request.max_gain_db, light.gain_max_db if light.gain_max_db is not None else 48.0)
    if gain_max < gain_min:
        raise AutoSetupError("Заданный предел усиления ниже минимума камеры")

    # --- frame-rate window from the requested sampling ----------------------
    # An explicit max_fps overrides the writer-throughput default; the camera
    # limit for the ROI/binning always applies.
    fps_cap = request.max_fps or DEFAULT_FPS_CAP.get(pixel_format, 250.0)
    if light.fps_max:
        fps_cap = min(fps_cap, light.fps_max)

    duty, gain_share, preferred_ceiling = PRESETS[request.preset or "base"]
    fps_cap = min(fps_cap, duty * 1e6 / exposure_min)
    mode = request.sampling_mode
    # Only the legacy policy or an explicit API limit can impose a time
    # constraint. New presets choose a rate independently of travel length.
    duration_limit = (
        request.max_duration_s
        if request.preset in (None, "base") or "max_duration_s" in request.model_fields_set
        else math.inf
    )
    if request.preset and distance_units:
        # Keep spatial sampling independent of the exposure policy.
        if profile and profile.units_per_line:
            mode = SamplingMode.STEP
        else:
            mode = SamplingMode.LINES
            warnings.append("Масштаб не калиброван. Число строк взято по ширине кадра, пропорции сцены приблизительны.")
    distance = abs(distance_units) if distance_units else None
    duration: float | None = None
    lines: int | None = None
    units_per_line: float | None = None
    limiting = "light"

    if distance:
        v_min = request.min_speed * velocity_ratio
        v_max = min(request.max_speed, 74_800) * velocity_ratio
        if v_min > v_max:
            raise AutoSetupError("Проверьте пределы скорости слайдера")
        if mode == SamplingMode.DURATION:
            duration = request.duration_s or DEFAULT_DURATION_S
            speed = distance / duration
            if speed > v_max or speed < v_min:
                speed = min(max(speed, v_min), v_max)
                duration = distance / speed
                warnings.append(
                    f"Длительность скорректирована до {duration:.1f} с из-за ограничений скорости слайдера"
                )
            f_lo = max(request.min_fps, request.min_lines / duration)
            f_hi = min(fps_cap, request.max_lines / duration)
        elif mode == SamplingMode.LINES:
            lines = (None if request.preset else request.lines) or (light.frame_width or 1024)
            f_lo = max(request.min_fps, v_min * lines / distance, lines / duration_limit)
            f_hi = min(fps_cap, v_max * lines / distance)
        else:
            units_per_line = None if request.preset else request.units_per_line
            if not units_per_line and profile and profile.units_per_line:
                # Calibrated for horizontal binning 1: a binned pixel is wider.
                units_per_line = profile.units_per_line * max(1, camera.binning.horizontal)
            if not units_per_line:
                raise AutoSetupError(
                    "Для режима «шаг» укажите шаг (единиц координаты на строку)"
                )
            f_lo = max(
                request.min_fps,
                v_min / units_per_line,
                distance / (units_per_line * duration_limit),
            )
            f_hi = min(fps_cap, v_max / units_per_line)
    else:
        duration = request.duration_s
        f_lo, f_hi = request.min_fps, fps_cap

    if f_lo > f_hi:
        warnings.append(
            "Требования к длительности/числу строк несовместимы с ограничениями камеры и слайдера; "
            "выбран ближайший допустимый вариант"
        )
        f_lo = f_hi

    f_light = duty * 1e6 * _gain_linear(gain_min) / needed_us
    # Interpolate in dB between exposure-only fps and the fastest useful
    # camera/stage rate. On bright scenes no gain is spent beyond that rate.
    useful_db = max(0.0, 20 * math.log10(f_hi / f_light))
    boost_db = min(gain_share * useful_db, preferred_ceiling, gain_max - gain_min)
    fps = min(max(f_light * _gain_linear(boost_db), f_lo), f_hi)
    if boost_db > 0:
        limiting = "gain_preference"
    if fps == f_hi and f_light > f_hi:
        limiting = "fps_cap" if f_hi >= fps_cap - 1e-9 else "sampling"
    elif fps == f_lo and f_light < f_lo:
        limiting = "sampling_needs_gain"
    fps = min(round(fps, 2), math.floor(f_hi * 100) / 100)
    if request.preset and fps < f_lo <= f_hi:
        fps = min(math.ceil(f_lo * 100) / 100, math.floor(f_hi * 100) / 100)
    if fps <= 0:
        raise AutoSetupError("Для выбранного шага и скорости нет доступной частоты кадров")

    # --- exposure and gain ----------------------------------------------------
    exposure_max = math.floor(duty * 1e6 / fps)
    exposure = min(max(needed_us / _gain_linear(gain_min), exposure_min), exposure_max)
    gain = gain_min
    if needed_us > exposure:
        gain = 20 * math.log10(needed_us / exposure)
        if gain > gain_max + 0.05:
            gain = gain_max
            warnings.append(
                "Недостаточно света: усиление упёрлось в предел "
                f"{gain_max:.0f} дБ, кадр будет недоэкспонирован"
            )
        gain = max(gain, gain_min)
    if needed_us < exposure_min:
        warnings.append("Освещение слишком яркое даже для минимальной экспозиции")
    exposure = round(exposure)
    gain = min(gain_max, max(gain_min, round(gain, 1)))
    predicted_level = min(rate * exposure * _gain_linear(gain) / headroom, 1.5)
    if predicted_level < 0.5 * request.target_level and not any(
        "Недостаточно света" in item for item in warnings
    ):
        warnings.append("Ожидаемый уровень сигнала ниже половины целевого")

    # --- derived pass geometry --------------------------------------------------
    stage_speed: float | None = None
    if distance:
        if mode == SamplingMode.DURATION:
            assert duration is not None
            lines = max(1, int(round(fps * duration)))
        elif mode == SamplingMode.LINES:
            assert lines is not None
            duration = lines / fps
        else:
            assert units_per_line is not None
            duration = distance / (units_per_line * fps)
            lines = max(1, int(round(distance / units_per_line)))
        speed = distance / duration
        stage_speed = float(max(1, round(speed / velocity_ratio)))
        units_per_line = distance / lines if lines else None
        if not request.min_speed <= stage_speed <= min(request.max_speed, 74_800):
            raise AutoSetupError("Слайдер не поддерживает скорость для такого шага и частоты кадров")
        if duration > duration_limit + 0.01:
            warnings.append(f"Проход займёт {duration:.0f} с — дольше лимита")
    elif duration is not None:
        lines = int(round(fps * duration))

    mode_string = f"{SENSOR_SIZE[0]}x{SENSOR_SIZE[1]}@{_fmt_fps(fps)}"
    camera_settings = camera.model_copy(
        update={
            "exposure_us": float(exposure),
            "gain_db": float(gain),
            "mode": mode_string,
            "max_duration_s": duration,
            "pixel_format": pixel_format,
        }
    )
    scan_request = ScanPlanRequest(
        camera_settings=camera_settings,
        stage_mode="automated" if distance else "manual",
        capture_type=request.capture_type,
        stage_start=stage_start,
        stage_end=stage_end,
        stage_speed=stage_speed,
        expected_duration_s=duration,
        expected_frames=lines,
        pre_roll_s=request.pre_roll_s,
        post_roll_s=request.post_roll_s,
    )
    return AutoSetupPlan(
        preset=request.preset,
        target_level=request.target_level,
        max_gain_db=gain_max,
        stage_device_id=profile.device_id if profile and distance else None,
        exposure_us=float(exposure),
        gain_db=float(gain),
        fps=fps,
        mode=mode_string,
        pixel_format=pixel_format,
        stage_speed=stage_speed,
        velocity_ratio=velocity_ratio,
        distance_units=distance,
        expected_duration_s=duration,
        expected_lines=lines,
        units_per_line=units_per_line,
        predicted_level=predicted_level,
        signal_rate=rate,
        limiting_factor=limiting,
        warnings=warnings,
        metering_rows=list(metering.rows) if metering and metering.rows else None,
        metering_range_nm=list(metering.range_nm) if metering and metering.range_nm else None,
        scan_request=scan_request,
    )


def next_probe_exposure(stats: LightMeasurement) -> float | None:
    """Exposure for the next probe pass, or None when this pass is usable."""

    exposure_min = stats.exposure_min_us or 20.0
    if stats.verdict == "saturated":
        if stats.exposure_us <= exposure_min * 1.01:
            return None
        return max(exposure_min, stats.exposure_us / 8.0)
    if stats.verdict == "too_dark":
        if stats.exposure_us >= MAX_PROBE_EXPOSURE_US * 0.99:
            return None
        headroom = max(stats.full_scale - stats.black_level, 1.0)
        signal = max(stats.p999 - stats.black_level, 1.0)
        factor = min(32.0, max(2.0, REPROBE_LEVEL * headroom / signal))
        return min(MAX_PROBE_EXPOSURE_US, stats.exposure_us * factor)
    return None


def _measurement(
    stats: LightStats,
    *,
    pass_index: int,
    probe: str,
    stage_from: float | None = None,
    stage_to: float | None = None,
    stage_speed: float | None = None,
    motion: StageMotionTelemetry | None = None,
) -> LightMeasurement:
    data = stats.to_dict()
    data.pop("duration_s", None)
    data.pop("first_frame_epoch_s", None)
    data.pop("last_frame_epoch_s", None)
    measurement = LightMeasurement(
        pass_index=pass_index,
        probe=probe,  # type: ignore[arg-type]
        stage_from=stage_from,
        stage_to=stage_to,
        stage_speed=stage_speed,
        measured_velocity=motion.measured_velocity if motion else None,
        **data,
    )
    return measurement.model_copy(update={"verdict": measurement_verdict(measurement)})


def _sensor_roi(roi: Roi | None) -> SensorRoi | None:
    if roi is None:
        return None
    return SensorRoi.from_xywh(roi.x, roi.y, roi.width, roi.height)


def _sensor_binning(binning: Binning) -> SensorBinning:
    return SensorBinning.from_factors(binning.horizontal, binning.vertical)


ProgressCallback = Callable[[AutoSetupState, str, list[LightMeasurement]], Awaitable[None]]


@dataclass
class AutoSetupOutcome:
    measurements: list[LightMeasurement]
    plan: AutoSetupPlan
    motions: list[StageMotionTelemetry]
    scene_jpeg: bytes | None = None
    alternatives: dict[str, AutoSetupPlan] = field(default_factory=dict)


class AutoSetupRunner:
    """Measure the light over A..B and compute the scan parameters."""

    def __init__(
        self,
        capture: ICaptureService,
        stage: IStageController,
        *,
        travel_speed: float = 20_000.0,
        ready_timeout_s: float = 10.0,
        calibration_dir: Path | None = None,
    ) -> None:
        self._capture = capture
        self._stage = stage
        self._calibration_dir = calibration_dir
        self._travel_speed = travel_speed
        self._ready_timeout_s = ready_timeout_s

    async def run(
        self,
        request: AutoSetupRequest,
        *,
        automated: bool,
        stage_start: float | None,
        stage_end: float | None,
        profile: StageProfile | None,
        on_progress: ProgressCallback,
    ) -> AutoSetupOutcome:
        probe = request.probe_mode
        if probe == "auto":
            probe = "sweep" if automated else "static"
        if probe == "sweep":
            if not automated:
                raise AutoSetupError("Для замера с проходом нужен подключённый слайдер")
            if stage_start is None or stage_end is None:
                raise AutoSetupError("Задайте начало и конец съёмки на слайдере")

        camera = request.camera_settings
        metering = MeteringWindow()
        if request.meter_spectrum_only or probe == "sweep":
            from services.calibration.device_import import resolve_profile_id

            profile_dir = None
            if self._calibration_dir:
                try:
                    serial = (await self._capture.get_status()).serial
                except Exception:
                    serial = None
                try:
                    profile_dir = self._calibration_dir / resolve_profile_id(
                        self._calibration_dir, camera.calibration_profile,
                        camera.binning.horizontal, camera.binning.vertical,
                        camera_serial=serial,
                    )
                except ValueError:
                    profile_dir = None  # no profile for this binning: meter the whole frame
            metering = spectral_metering_window(
                profile_dir, camera.roi, camera.binning, camera.frame_orientation
            )
            if not request.meter_spectrum_only:
                metering = MeteringWindow(rgb_rows=metering.rgb_rows)
        base = dict(
            roi=_sensor_roi(camera.roi),
            binning=_sensor_binning(camera.binning),
            frame_orientation=camera.frame_orientation,
            metering_rows=metering.rows,
        )
        distance = abs(stage_end - stage_start) if stage_start is not None and stage_end is not None else None
        measurements: list[LightMeasurement] = []
        motions: list[StageMotionTelemetry] = []
        previews: dict[int, SweepPreview] = {}
        position: float | None = None

        if probe == "sweep":
            assert stage_start is not None and stage_end is not None
            await on_progress(AutoSetupState.MOVING_TO_START, "Перемещение к началу", measurements)
            await self._stage.move_to(stage_start, self._travel_speed)
            position = stage_start

        exposure = INITIAL_PROBE_EXPOSURE_US
        gain = 0.0
        for index in range(MAX_PROBE_PASSES):
            fps = min(PROBE_FPS, EXPOSURE_DUTY * 1e6 / exposure)
            message = f"Замер освещённости {index + 1}: экспозиция {exposure / 1000:.2f} мс"
            await on_progress(AutoSetupState.PROBING, message, measurements)
            if probe == "sweep":
                assert stage_start is not None and stage_end is not None and distance
                target = stage_end if position == stage_start else stage_start
                speed = min(
                    max(distance / request.probe_pass_s, request.min_speed),
                    self._travel_speed,
                )
                if metering.rgb_rows is not None:
                    previews[index] = SweepPreview(metering.rgb_rows)
                settings = LightProbeSettings(
                    exposure_us=exposure,
                    gain_db=gain,
                    fps=fps,
                    max_duration_s=distance / speed * 2 + 15,
                    on_sample=previews[index].add if index in previews else None,
                    **base,
                )
                stats, motion = await self._sweep(settings, camera.mode, target, speed)
                motions.append(motion)
                measurement = _measurement(
                    stats,
                    pass_index=index,
                    probe="sweep",
                    stage_from=position,
                    stage_to=target,
                    stage_speed=speed,
                    motion=motion,
                )
                position = target
            else:
                settings = LightProbeSettings(
                    exposure_us=exposure,
                    gain_db=gain,
                    fps=fps,
                    max_duration_s=max(0.6, 6.0 / fps),
                    **base,
                )
                stats = await self._capture.measure_light(settings, mode=camera.mode)
                measurement = _measurement(stats, pass_index=index, probe="static")
            measurements.append(measurement)
            next_exposure = next_probe_exposure(measurement)
            if next_exposure is None:
                break
            exposure = next_exposure

        # Only after a successful sweep. Never initiate a return on stop,
        # cancellation, a failed measurement or loss of the stage.
        if probe == "sweep" and position != stage_start:
            assert stage_start is not None
            await on_progress(AutoSetupState.MOVING_TO_START, "Возврат к началу", measurements)
            await self._stage.move_to(stage_start, self._travel_speed)

        await on_progress(AutoSetupState.PLANNING, "Расчёт параметров", measurements)
        usable = [m for m in measurements if m.verdict != "saturated"]
        chosen = max(usable, key=lambda m: m.p999 - m.black_level) if usable else measurements[-1]
        plan = plan_auto_parameters(
            request,
            chosen,
            distance_units=distance,
            stage_start=stage_start,
            stage_end=stage_end,
            profile=profile,
            metering=metering,
        )
        jpeg = None
        preview = previews.get(chosen.pass_index)
        if preview and chosen.frame_width and distance:
            # Respect physical scale when calibrated, otherwise show the planned cube proportions.
            along = plan.expected_lines or chosen.frame_width
            if profile and profile.units_per_line and profile.units_per_line > 0:
                along = distance / (profile.units_per_line * camera.binning.horizontal)
            try:
                jpeg = await asyncio.to_thread(
                    preview.jpeg, chosen, motions[chosen.pass_index], aspect=along / chosen.frame_width,
                )
            except (ValueError, OSError, OverflowError):
                pass  # An optional thumbnail must never prevent the scan.
        alternatives = {}
        if request.preset and distance:
            for preset in PRESETS:
                if preset == request.preset:
                    alternatives[preset] = plan
                    continue
                try:
                    alternatives[preset] = plan_auto_parameters(
                        request.model_copy(update={"preset": preset}), chosen,
                        distance_units=distance, stage_start=stage_start, stage_end=stage_end,
                        profile=profile, metering=metering,
                    )
                except AutoSetupError:
                    continue  # Other modes cannot invalidate the selected one.
        return AutoSetupOutcome(
            measurements=measurements, plan=plan, motions=motions,
            scene_jpeg=jpeg, alternatives=alternatives,
        )

    async def _sweep(
        self,
        settings: LightProbeSettings,
        mode: str | None,
        target: float,
        speed: float,
    ) -> tuple[LightStats, StageMotionTelemetry]:
        stop = threading.Event()
        ready = threading.Event()
        probe_task = asyncio.create_task(
            self._capture.measure_light(
                settings,
                mode=mode,
                stop_event=stop,
                ready_event=ready,
            )
        )
        try:
            loop = asyncio.get_running_loop()
            deadline = loop.time() + self._ready_timeout_s
            while not ready.is_set():
                if probe_task.done():
                    probe_task.result()
                    raise AutoSetupError("Камера остановилась до первого кадра замера")
                if loop.time() > deadline:
                    raise AutoSetupError("Камера не выдала кадры для замера освещённости")
                await asyncio.sleep(0.02)
            motion = await self._stage.move_to(target, speed)
        except BaseException:
            stop.set()
            try:
                await probe_task
            except BaseException:
                pass
            raise
        stop.set()
        stats = await probe_task
        return stats, motion
