"""Review of a built cube: where it came from, and whether each part is sound.

The review screen (frontend/src/pages/ViewerPage.tsx) shows one section per
part of the cube's history: the cube, the scan, the sensor, the dark frame,
the white reference and the spectral calibration. Each section carries its own
check, next to the facts it checks, and every value appears once.

Inputs, newest first:

1. the cube header (``metadata``): capture settings, slider telemetry,
   spectral geometry, and since milestone 5 ``processing`` (how it was built);
2. the saved build job (``data/jobs/build_*.json``) for cubes built before
   ``processing`` existed;
3. the acquisition session, for the time the dark frame was recorded.

Thresholds are named constants below, with the reason for each.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from services.hsi.quality import ptfe_profile, white_mask
from shared.schemas.hsi import HsiInfo, HsiReview, RawClipping, ReviewFact, ReviewSection, ReviewState, WhiteRoi
from tis_camera.build_metadata import build_metadata_path_for_source

# Clipped positions up to this share are treated as glints (warning); above it
# the exposure was too long for the scene (error). Any clipping is reported.
CLIP_GLINT_SHARE = 0.001

# Same limit the scan uses to flag an unsteady pass
# (services/acquisition/orchestrator.py: MAX_STEADY_VELOCITY_CV).
MAX_STEADY_VELOCITY_CV = 0.15

# Panel evenness: largest deviation of the 5th/95th percentile of the
# per-sample panel reflectance from the panel's own value. 3 % is within what
# the illumination-field correction leaves on a flat panel; above 6 % the
# reflectance of objects depends visibly on where they lie across the slit.
PTFE_EVEN_OK = 0.03
PTFE_EVEN_WARN = 0.06

# The dark level drifts with sensor temperature; a session is not resumed
# after 12 h for that reason (services/acquisition/service.py), so a dark
# frame further than that from its scan is flagged.
DARK_MAX_GAP_S = 12 * 3600

# Capture settings that must match between dark and scan.
_EXPOSURE_TOLERANCE = 0.01  # relative
_GAIN_TOLERANCE_DB = 0.05

QC_FLAG_LABELS = {
    "SCAN_CANCELLED": "скан остановлен",
    "STAGE_CONNECTION_LOST": "связь со слайдером потеряна",
    "MANUAL_STAGE": "слайдер без управления",
    "SYNC_UNCERTAIN": "синхронизация не проверена",
    "MOTION_STARTED_BEFORE_FIRST_FRAME": "движение началось до первого кадра",
    "CAMERA_STOPPED_BEFORE_MOTION_END": "камера остановилась раньше слайдера",
    "STAGE_VELOCITY_UNSTEADY": "скорость неровная",
    "FRAMES_DROPPED": "пропущены кадры",
}


def build_review(
    hsi_id: str,
    path: Path,
    cube,
    info: HsiInfo,
    *,
    job: dict | None = None,
    session=None,
) -> HsiReview:
    """Assemble the review of ``cube`` (an HsiCube loaded from ``path``)."""

    metadata = cube.metadata or {}
    processing = metadata.get("processing") or {}
    params = (job or {}).get("params") or {}
    result = (job or {}).get("result") or {}
    capture = metadata.get("capture_settings") or {}
    acquisition = metadata.get("acquisition") or {}
    scale = info.reflectance_scale_factor

    reference = (processing.get("white") or {}).get("roi") or params.get("white_roi")
    roi = WhiteRoi.model_validate(reference) if reference else None
    mask = white_mask(roi) if roi else None
    runs = [[roi.y, roi.y + roi.height]] if roi else _white_runs(processing, params)
    profile = ptfe_profile(cube.data, runs, info.wavelengths_nm, scale, mask) if scale and runs else None

    sections = [
        _cube_section(info, path, processing, job),
        _scan_section(capture, acquisition),
        _sensor_section(_clipping(processing, result)),
        _dark_section(processing, params, result, capture, acquisition, session, metadata),
        _white_section(scale, processing, params, result, runs, profile),
        _spectral_section(metadata.get("spectral_geometry")),
    ]
    return HsiReview(
        hsi=info,
        sections=sections,
        white_roi=roi,
        ptfe_lines=runs if mask is None else None,
        ptfe_spectrum=profile["spectrum"] if profile else None,
        ptfe_window_nm=profile.get("window_nm") if profile else None,
        session_id=acquisition.get("session_id"),
        scan_id=acquisition.get("scan_id"),
        build_job_id=(job or {}).get("job_id"),
    )


# --- sources ---------------------------------------------------------------


def _white_runs(processing: dict, params: dict) -> list[list[int]] | None:
    white = processing.get("white") or {}
    if white.get("runs"):
        return [[int(a), int(b)] for a, b in white["runs"]]
    if params.get("white_lines"):
        start, end = params["white_lines"]
        return [[int(start), int(end)]]
    return None


def _clipping(processing: dict, result: dict) -> RawClipping | None:
    raw = processing.get("raw_clipping") or result.get("raw_clipping")
    return RawClipping.model_validate(raw) if raw else None


def _parse_time(value) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _local(value: datetime | None) -> str | None:
    return value.astimezone().strftime("%d.%m.%Y %H:%M") if value else None


def _number(value: float, digits: int = 0) -> str:
    """Russian number format: comma decimals, thin-space groups from 10 000
    (four-digit numbers such as 1000 nm are written without a space)."""

    grouping = "," if abs(value) >= 10_000 else ""
    return f"{value:{grouping}.{digits}f}".replace(",", "\u2009").replace(".", ",")


def _plural(count: int, one: str, few: str, many: str) -> str:
    """Russian noun form after a number: 1 точка, 2 точки, 5 точек."""

    tail, tens = count % 10, count % 100
    if tail == 1 and tens != 11:
        return one
    if 2 <= tail <= 4 and not 12 <= tens <= 14:
        return few
    return many


def _size(nbytes: int | None) -> str | None:
    if nbytes is None:
        return None
    for unit, factor in (("ГБ", 1 << 30), ("МБ", 1 << 20), ("КБ", 1 << 10)):
        if nbytes >= factor:
            return f"{_number(nbytes / factor, 1 if nbytes < 10 * factor else 0)} {unit}"
    return f"{nbytes} Б"


def _binning(value) -> str | None:
    if isinstance(value, dict) and value.get("horizontal"):
        return f"{value['horizontal']}×{value.get('vertical', value['horizontal'])}"
    return None


# --- sections --------------------------------------------------------------


def _cube_section(info: HsiInfo, path: Path, processing: dict, job: dict | None) -> ReviewSection:
    files = [path, *([Path(info.hdr_path)] if info.hdr_path else [])]
    size = sum(item.stat().st_size for item in files if item.is_file())
    built = _parse_time(processing.get("built_at") or (job or {}).get("updated_at"))
    data = "КСЯ × 10 000" if info.reflectance_scale_factor else "отсчёты"
    facts = [
        ReviewFact(label="Строк × точек", value=f"{info.height} × {info.width}"),
        ReviewFact(label="Каналов", value=str(info.bands)),
        ReviewFact(label="Данные", value=data),
        ReviewFact(label="Формат", value=f"{'ENVI' if info.output_format == 'envi' else 'TIFF'} · {_size(size)}"),
    ]
    if built:
        facts.append(ReviewFact(label="Собран", value=_local(built)))
    return ReviewSection(id="cube", title="Куб", facts=facts)


def lost_frames(diagnostics: dict, acquisition: dict) -> int | None:
    """Frames lost during the recording, each counted once; None when nothing was measured.

    ``dropped_frames`` (tis_camera/recording_diagnostics.py) already is
    frame-number gaps plus frames the writer could not keep, so it is used as
    is. Without it, the parts that were measured are added up.
    """

    total = diagnostics.get("dropped_frames")
    if total is not None:
        return int(total)
    gaps = diagnostics.get("frame_number_gaps")
    if gaps is None:
        gaps = acquisition.get("frame_number_gaps")
    io = diagnostics.get("io_dropped_frames")
    if gaps is None and io is None:
        return None
    return int(gaps or 0) + int(io or 0)


def _scan_section(capture: dict, acquisition: dict) -> ReviewSection:
    facts = []
    started = _parse_time(acquisition.get("camera_start_timestamp"))
    if started:
        facts.append(ReviewFact(label="Снято", value=_local(started)))
    if capture.get("exposure_us") is not None:
        exposure = f"{_number(capture['exposure_us'] / 1000, 1 if capture['exposure_us'] < 10000 else 0)} мс"
        gain = f"{_number(capture.get('gain_db') or 0, 1)} дБ"
        facts.append(ReviewFact(label="Экспозиция", value=f"{exposure} · {gain}"))
    binning = _binning(capture.get("binning"))
    if binning or capture.get("bits_per_pixel"):
        facts.append(ReviewFact(label="Биннинг", value=" · ".join(
            part for part in (binning, f"{capture['bits_per_pixel']} бит" if capture.get("bits_per_pixel") else None) if part)))
    if acquisition.get("frame_count"):
        fps = acquisition.get("measured_fps") or capture.get("fps")
        facts.append(ReviewFact(label="Кадров", value=f"{acquisition['frame_count']}" + (f" при {_number(fps, 1)} к/с" if fps else "")))
    if acquisition.get("motion_lines"):
        duration = acquisition.get("measured_duration_s")
        lines = int(acquisition["motion_lines"])
        facts.append(ReviewFact(label="В движении", value=f"{lines} {_plural(lines, 'строка', 'строки', 'строк')}"
                                + (f" · {_number(duration)} с" if duration else "")))

    if not acquisition:
        return ReviewSection(id="scan", title="Съёмка", state="unknown", value="нет данных о проходе",
                             detail="Запись сделана без слайдера или до записи телеметрии.", facts=facts)
    diagnostics = capture.get("diagnostics") or {}
    dropped = lost_frames(diagnostics, acquisition)
    flags = [flag for flag in acquisition.get("qc_flags") or []]
    cv = acquisition.get("velocity_cv")
    state: ReviewState = "ok"
    if acquisition.get("stage_mode") == "manual" or not acquisition.get("stage_telemetry_available", True):
        state = "unknown"
    if cv is not None and cv > MAX_STEADY_VELOCITY_CV:
        state = "warn"
    if dropped or any(flag in flags for flag in ("FRAMES_DROPPED", "CAMERA_STOPPED_BEFORE_MOTION_END",
                                                 "MOTION_STARTED_BEFORE_FIRST_FRAME", "STAGE_CONNECTION_LOST",
                                                 "SCAN_CANCELLED")):
        state = "bad"
    parts = []
    if cv is not None:
        parts.append(f"скорость ±{_number(cv * 100, 1)} %")
    if dropped:
        parts.append(f"пропущено кадров: {dropped}")
    elif "FRAMES_DROPPED" in flags:
        parts.append("пропущены кадры")
    elif dropped == 0:
        parts.append("без пропусков кадров")
    if not parts:
        parts.append("пропуски кадров не измерялись")
    detail = ", ".join(QC_FLAG_LABELS.get(flag, flag) for flag in flags) or None
    return ReviewSection(id="scan", title="Съёмка", state=state, value=" · ".join(parts), detail=detail, facts=facts)


def _sensor_section(clipping: RawClipping | None) -> ReviewSection:
    title = "Пересвет"
    if clipping is None:
        return ReviewSection(id="sensor", title=title, state="unknown", value="нет данных",
                             detail="Куб собран до проверки пересвета: соберите его заново, чтобы проверить.")
    peak = f"пик {_number(clipping.peak)} из {_number(clipping.full_scale)} ({_number(100 * clipping.peak / clipping.full_scale)} %)"
    if clipping.clipped_pixels == 0:
        return ReviewSection(id="sensor", title=title, state="ok", value="нет", detail=peak)
    share = clipping.clipped_pixels / max(clipping.pixels, 1)
    where = ""
    if clipping.clipped_range_nm:
        low, high = clipping.clipped_range_nm
        where = f" на {_number(low)}–{_number(high)} нм"
    glints = share <= CLIP_GLINT_SHARE
    detail = (f"Значения в этих точках{where} занижены. " + (
        "Похоже на блики." if glints else "Уменьшите экспозицию или усиление (шаг «Автонастройка»).") + f" {peak.capitalize()}.")
    return ReviewSection(
        id="sensor", title=title, state="warn" if glints else "bad",
        value=f"{_number(clipping.clipped_pixels)} {_plural(clipping.clipped_pixels, 'точка', 'точки', 'точек')} "
              f"({_number(100 * share, 2)} %)", detail=detail,
    )


def _dark_settings(dark_path: Path) -> tuple[dict, Path | None]:
    """Capture settings of a dark recording from its build sidecar."""

    try:
        sidecar = build_metadata_path_for_source(dark_path)
    except (OSError, ValueError):
        return {}, None
    if not sidecar.is_file():
        return {}, None
    try:
        return (json.loads(sidecar.read_text(encoding="utf-8")).get("capture_settings") or {}), sidecar
    except (OSError, ValueError):
        return {}, sidecar


def _settings_mismatch(dark: dict, scan: dict) -> list[str]:
    differences = []
    if dark.get("exposure_us") and scan.get("exposure_us"):
        if abs(dark["exposure_us"] - scan["exposure_us"]) > _EXPOSURE_TOLERANCE * scan["exposure_us"]:
            differences.append(f"экспозиция {_number(dark['exposure_us'] / 1000)} мс вместо {_number(scan['exposure_us'] / 1000)} мс")
    if dark.get("gain_db") is not None and scan.get("gain_db") is not None:
        if abs(dark["gain_db"] - scan["gain_db"]) > _GAIN_TOLERANCE_DB:
            differences.append(f"усиление {_number(dark['gain_db'], 1)} дБ вместо {_number(scan['gain_db'], 1)} дБ")
    if _binning(dark.get("binning")) and _binning(scan.get("binning")) and _binning(dark.get("binning")) != _binning(scan.get("binning")):
        differences.append(f"биннинг {_binning(dark.get('binning'))} вместо {_binning(scan.get('binning'))}")
    if dark.get("pixel_format") and scan.get("pixel_format") and dark["pixel_format"] != scan["pixel_format"]:
        differences.append(f"формат {dark['pixel_format']} вместо {scan['pixel_format']}")
    return differences


def _dark_section(processing, params, result, capture, acquisition, session, metadata) -> ReviewSection:
    title = "Тёмный кадр"
    dark = processing.get("dark") or {}
    dark_path = dark.get("path") or params.get("dark_current_path")
    profile = dark.get("profile") or params.get("dark_current_profile")
    stray = processing.get("stray_light_floor", result.get("stray_light_floor"))
    facts = []
    if stray is not None:
        facts.append(ReviewFact(label="Рассеянный свет", value=f"{_number(stray)} отсч. вычтено"))
    if profile:
        return ReviewSection(id="dark", title=title, state="ok", value=f"профиль {profile}",
                             detail="Тёмный уровень взят из профиля темнового тока для этих настроек.", facts=facts)
    if not dark_path:
        return ReviewSection(id="dark", title=title, state="bad", value="не вычитался",
                             detail="Значения куба включают темновой сигнал сенсора.", facts=facts)

    path = Path(dark_path)
    facts.insert(0, ReviewFact(label="Файл", value=path.name))
    settings, sidecar = _dark_settings(path)
    if settings.get("frame_count"):
        count = int(settings["frame_count"])
        facts.insert(1, ReviewFact(label="Усреднено", value=f"{count} {_plural(count, 'кадр', 'кадра', 'кадров')}"))
    differences = _settings_mismatch(settings, capture) if settings else []

    # When was the dark recorded: the session knows; else the sidecar's time.
    recorded = None
    if session is not None and getattr(session, "dark", None) is not None and session.dark.file_path:
        if Path(session.dark.file_path).resolve() == path.resolve():
            recorded = _parse_time(session.dark.created_at)
    if recorded is None and sidecar is not None and sidecar.is_file():
        recorded = datetime.fromtimestamp(sidecar.stat().st_mtime, tz=timezone.utc)
    scanned = _parse_time(acquisition.get("camera_start_timestamp"))
    gap = (scanned - recorded).total_seconds() if recorded and scanned else None

    parts = ["те же настройки" if settings and not differences else "настройки не найдены" if not settings else "другие настройки"]
    if gap is not None:
        minutes = abs(gap) / 60
        when = f"{_number(minutes)} мин" if minutes < 120 else f"{_number(minutes / 60, 1)} ч"
        parts.append(f"за {when} до скана" if gap >= 0 else f"через {when} после скана")
    state: ReviewState = "ok"
    detail = None
    if differences:
        state, detail = "bad", "Не совпадает: " + ", ".join(differences) + ". Запишите тёмный кадр с настройками скана."
    elif not settings:
        state, detail = "unknown", "У записи тёмного кадра нет файла параметров."
    elif gap is not None and abs(gap) > DARK_MAX_GAP_S:
        state, detail = "warn", "Темновой уровень меняется с температурой сенсора: запишите тёмный кадр ближе ко времени скана."
    return ReviewSection(id="dark", title=title, state=state, value=" · ".join(parts), detail=detail, facts=facts)


def _white_section(scale, processing, params, result, runs, profile) -> ReviewSection:
    title = "Белый эталон"
    if not scale:
        return ReviewSection(id="white", title=title, state="warn", value="нет: значения в отсчётах",
                             detail="Для оценки КСЯ выделите область белого эталона при сборке.")
    white = processing.get("white") or {}
    panel = white.get("panel_reflectance") or params.get("white_reflectance") or 0.99
    facts = []
    lines = white.get("lines") or result.get("white_reference_lines")
    roi = white.get("roi") or params.get("white_roi")
    if roi:
        facts.append(ReviewFact(label="Область эталона", value=f"{roi['width']} × {roi['height']} пикс. "
                                f"от ({roi['x']}, {roi['y']})"))
        original = white.get("original_samples")
        if original and original != roi["width"]:
            facts.append(ReviewFact(label="Ширина куба", value=f"{roi['width']} из {original} точек по щели"))
        if roi.get("threshold"):
            facts.append(ReviewFact(label="Порог яркости", value=f"{roi['threshold']} из 255"))
    elif runs:
        spans = ", ".join(f"{a}–{b - 1}" for a, b in runs[:3]) + (" …" if len(runs) > 3 else "")
        facts.append(ReviewFact(label="Строки", value=f"{spans} ({lines or sum(b - a for a, b in runs)})"))
    reference_path = white.get("path") or params.get("white_reference_path")
    if reference_path:
        facts.append(ReviewFact(label="Запись эталона", value=Path(reference_path).name))
    facts.append(ReviewFact(label="Принятый КСЯ эталона", value=_number(panel, 3)))
    illumination = processing.get("illumination_range") or result.get("illumination_range")
    rms = processing.get("illumination_fit_rms", result.get("illumination_fit_rms"))
    if illumination:
        text = f"{_number(illumination[0], 2)}–{_number(illumination[1], 2)}, выровнена"
        if rms is not None:
            text += f" (ошибка {_number(rms * 100, 1)} %)"
        facts.append(ReviewFact(label="Подсветка", value=text))
    if profile is None:
        return ReviewSection(id="white", title=title, state="unknown",
                             value=f"{lines} {_plural(int(lines), 'строка', 'строки', 'строк')}" if lines else "строки не записаны",
                             detail="Ровность панели проверяется по области эталона в этом скане.", facts=facts)
    low, high = profile["across"]
    deviation = max(abs(low - panel), abs(high - panel)) / panel
    state: ReviewState = "ok" if deviation <= PTFE_EVEN_OK else "warn" if deviation <= PTFE_EVEN_WARN else "bad"
    window = profile.get("window_nm")
    along = profile["along"]
    detail = (f"Среднее по каналам {_number(window[0])}–{_number(window[1])} нм" if window else "Среднее по каналам") + (
        f", вдоль прохода {_number(along[0], 2)}–{_number(along[1], 2)}.")
    if state != "ok":
        detail += " Оценка КСЯ зависит от положения поперёк щели. Проверьте свет и положение панели."
    return ReviewSection(id="white", title=title, state=state,
                         value=f"{_number(low, 2)}–{_number(high, 2)} по щели", detail=detail, facts=facts)


def _spectral_section(geometry: dict | None) -> ReviewSection:
    title = "Спектр"
    if not geometry:
        return ReviewSection(id="spectral", title=title, state="unknown", value="калибровка не записана",
                             detail="Длины волн взяты из профиля калибровки без проверки покрытия.")
    calibration = geometry.get("calibration") or {}
    coverage = geometry.get("coverage_nm")
    target = calibration.get("range_nm")
    facts = []
    method = calibration.get("method") or ""
    created = _parse_time(calibration.get("created_at"))
    label = {"laser_2nd_order": "лазер, 2-й порядок"}.get(method, "лазер" if method.startswith("laser") else method or "—")
    facts.append(ReviewFact(label="Калибровка", value=" · ".join(part for part in (label, created.astimezone().strftime("%d.%m.%Y") if created else None) if part)))
    capture = geometry.get("capture") or {}
    rows = geometry.get("band_rows")
    if rows and capture.get("offset_y") is not None:
        step = capture.get("binning_vertical") or 1
        facts.append(ReviewFact(label="Строки сенсора", value=f"{capture['offset_y'] + rows[0] * step}–{capture['offset_y'] + rows[1] * step}"))
    value = f"{_number(coverage[0])}–{_number(coverage[1])} нм" if coverage else "покрытие неизвестно"
    state: ReviewState = "ok"
    detail = None
    if not geometry.get("complete", True):
        state = "warn"
        detail = (f"Область кадра покрывает не весь диапазон {_number(target[0])}–{_number(target[1])} нм: "
                  "проверьте ROI на шаге «Съёмка».") if target else "Область кадра покрывает не весь диапазон."
    elif not method.startswith("laser"):
        state = "warn"
        detail = "Калибровка не по лазеру: длины волн менее точны."
    return ReviewSection(id="spectral", title=title, state=state, value=value, detail=detail, facts=facts)
