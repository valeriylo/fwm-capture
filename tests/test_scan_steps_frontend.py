"""Milestone 4: scan step states, focus measure and calibration labels (tests/frontend/scan_steps.cjs)."""

from pathlib import Path
import shutil
import subprocess

import pytest


def test_scan_steps_focus_measure_and_calibration_labels():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require Node/TypeScript")
    result = subprocess.run([node, str(root / "tests/frontend/scan_steps.cjs"), str(root)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "scan steps, focus measure and calibration label checks passed" in result.stdout
