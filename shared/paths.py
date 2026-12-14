from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = Path(os.environ.get("HSI_DATA_DIR", PROJECT_ROOT / "data"))
RECORDINGS_DIR = DATA_DIR / "recordings"
HSI_DIR = DATA_DIR / "hsi"
EXPORTS_DIR = DATA_DIR / "exports"
CALIBRATION_DIR = DATA_DIR / "calibration"
JOBS_DIR = DATA_DIR / "jobs"
DARK_CURRENT_DIR = DATA_DIR / "dark_current"

DEFAULT_CALIBRATION_PROFILE = os.environ.get("HSI_CALIBRATION_PROFILE", "default")
