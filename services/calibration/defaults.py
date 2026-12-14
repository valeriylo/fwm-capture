"""Seed bundled profiles on first use without replacing user calibration data."""
from pathlib import Path
import shutil

from .device_import import BUILTIN_PROFILE_IDS


def ensure_default_profiles(calibration_dir: Path, resources: Path) -> None:
    calibration_dir.mkdir(parents=True, exist_ok=True)
    if calibration_dir.is_symlink():
        raise ValueError("Каталог калибровки не должен быть символической ссылкой")
    for name in ("default", *BUILTIN_PROFILE_IDS):
        source = resources / "data" / "calibration" / name
        target = calibration_dir / name
        if source.is_dir() and not target.exists() and not target.is_symlink():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns(".DS_Store"))
