from pathlib import Path
import shutil
import subprocess

import pytest


def test_zifon_connection_and_control_states():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which("node")
    if node is None or not (root / "frontend/node_modules/typescript").is_dir():
        pytest.skip("Frontend checks require Node/TypeScript")
    result = subprocess.run([node, str(root / "tests/frontend/zifon.cjs"), str(root)],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "API-loss states passed" in result.stdout
