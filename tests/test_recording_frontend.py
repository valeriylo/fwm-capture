"""Exercise recording controls and diagnostics without acquiring camera frames."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_recording_diagnostics_and_completion_state():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require the existing Node/TypeScript development runtime")
    result = subprocess.run(
        [node, str(root / "tests/frontend/recording_diagnostics.cjs"), str(root)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "catalog checks passed" in result.stdout


def test_preview_stream_accepts_corrected_statistics_and_profile_changes():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require the existing Node/TypeScript development runtime")
    result = subprocess.run(
        [node, str(root / "tests/frontend/preview_stream.cjs"), str(root)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "profile switching checks passed" in result.stdout
