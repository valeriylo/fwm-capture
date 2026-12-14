"""Exercise frontend session transitions without starting a camera or browser."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_calibration_management_preserves_results_and_synchronizes_selection():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require the existing Node/TypeScript development runtime")
    result = subprocess.run(
        [node, str(root / "tests/frontend/calibration_management.cjs"), str(root)],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "API checks passed" in result.stdout


def test_y_confirmation_precedes_x_only_object_selection():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require the existing Node/TypeScript development runtime")
    result = subprocess.run(
        [node, str(root / "tests/frontend/calibration_selection.cjs"), str(root)],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "X-only selection checks passed" in result.stdout
