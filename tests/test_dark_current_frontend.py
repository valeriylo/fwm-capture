"""Frontend job recovery and correction selection, with no camera acquisition."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_dark_current_frontend_workflow():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require the existing Node/TypeScript development runtime")
    result = subprocess.run(
        [node, str(root / "tests/frontend/dark_current.cjs"), str(root)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "dark-current workflow and API checks passed" in result.stdout
