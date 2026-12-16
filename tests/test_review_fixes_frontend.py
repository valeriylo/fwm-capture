"""M5 review fixes: probe mapping, export size, kept dark (tests/frontend/review_fixes.cjs)."""

from pathlib import Path
import shutil
import subprocess

import pytest


def test_probe_mapping_export_size_and_kept_dark():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require Node/TypeScript")
    result = subprocess.run([node, str(root / "tests/frontend/review_fixes.cjs"), str(root)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "review fix checks passed" in result.stdout
