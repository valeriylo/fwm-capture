"""A detector-row calibration is valid only for its camera geometry."""
from __future__ import annotations

import json
import re
from pathlib import Path


def profile_path(calibration_dir: Path, profile_id: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", profile_id):
        raise ValueError("Недопустимое имя профиля калибровки")
    path = calibration_dir / profile_id
    if path.resolve().parent != calibration_dir.resolve():
        raise ValueError("Профиль калибровки находится вне каталога профилей")
    if not path.is_dir():
        raise ValueError("Профиль калибровки не найден")
    return path


def read_profile(path: Path | None) -> dict | None:
    if path is None or not (path / "profile.json").is_file():
        return None
    if any((path / name).is_symlink() for name in ("profile.json", "build_params.json", "roi.json", "wavelengths.json")):
        raise ValueError("Файлы профиля калибровки не должны быть символическими ссылками")
    with (path / "profile.json").open(encoding="utf-8") as source:
        profile = json.load(source)
    return profile if isinstance(profile, dict) and profile.get("version") == 1 else None


def canonical_roi(roi: dict | None, width: int, height: int) -> dict:
    roi = roi or {}
    return {
        "offset_x": roi.get("offset_x", roi.get("x", 0)),
        "offset_y": roi.get("offset_y", roi.get("y", 0)),
        "width": roi.get("width", width), "height": roi.get("height", height),
    }


def validate_geometry(profile: dict, width: int, height: int, binning: dict, roi: dict | None) -> None:
    result = profile["result"]
    geometry = result["geometry"]
    expected_roi = canonical_roi(geometry.get("roi"), result["frame_width"], result["frame_height"])
    actual_roi = canonical_roi(roi, width, height)
    if (
        width != result["frame_width"] or height != result["frame_height"]
        or binning != geometry["binning"] or actual_roi != expected_roi
    ):
        raise ValueError("Геометрия кадра не соответствует калибровке. Используйте тот же биннинг и ROI сенсора, что при калибровке.")


def validate_capture_geometry(profile_dir, applied_roi, binning) -> None:
    profile = read_profile(profile_dir)
    if profile is not None:
        validate_geometry(
            profile, applied_roi.width, applied_roi.height,
            {"horizontal": binning.horizontal, "vertical": binning.vertical},
            {"offset_x": applied_roi.offset_x, "offset_y": applied_roi.offset_y,
             "width": applied_roi.width, "height": applied_roi.height},
        )


def validate_recorded_geometry(profile: dict, capture_settings: dict) -> None:
    width, height = capture_settings.get("video_width"), capture_settings.get("video_height")
    if not width or not height or "binning" not in capture_settings:
        raise ValueError("В записи нет геометрии камеры. Выберите калибровку из записи или сделайте новую запись с этим профилем.")
    roi = capture_settings.get("sensor_roi")
    if roi is None:
        # Older recordings contain dimensions but omit offsets. Full-frame
        # recordings have a known zero origin; a cropped origin is unknown.
        mode = (capture_settings.get("mode") or "").split("@")[0]
        try:
            mode_width, mode_height = map(int, mode.split("x"))
            binning = capture_settings["binning"]
            full = width == mode_width // binning["horizontal"] and height == mode_height // binning["vertical"]
        except (ValueError, KeyError):
            full = False
        if not full:
            raise ValueError("В старой записи с ROI не сохранены смещения сенсора. Совместимость с новой калибровкой неизвестна.")
    validate_geometry(profile, width, height, capture_settings["binning"], roi)
