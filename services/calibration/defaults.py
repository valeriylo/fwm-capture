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
    # Slider stage profiles, one file per slider: add the bundled ones that are
    # missing, never replace a profile measured on this machine.
    stage_source = resources / "data" / "calibration" / "stage"
    stage_target = calibration_dir / "stage"
    if stage_source.is_dir() and not stage_target.is_symlink():
        stage_target.mkdir(exist_ok=True)
        for profile in sorted(stage_source.glob("*.json")):
            target = stage_target / profile.name
            if not target.exists() and not target.is_symlink():
                shutil.copy2(profile, target)
