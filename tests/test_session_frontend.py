from pathlib import Path
import shutil
import subprocess

import pytest


def test_panel_settings_survive_remount_and_late_completion():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require Node/TypeScript")
    result = subprocess.run([node, str(root / "tests/frontend/session_state.cjs"), str(root)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "session lifetime checks passed" in result.stdout
