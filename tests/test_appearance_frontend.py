"""Theme persistence and page preservation without camera acquisition."""
from pathlib import Path
import shutil
import subprocess

import pytest


def test_application_appearance_persistence():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Appearance checks require the existing Node/TypeScript development runtime")
    result = subprocess.run(
        [node, str(root / "tests/frontend/appearance.cjs"), str(root)],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "appearance persistence, restricted storage and page preservation checks passed" in result.stdout
