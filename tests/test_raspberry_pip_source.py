import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def configure(tmp_path, index=None):
    env = dict(os.environ, XDG_CONFIG_HOME=str(tmp_path))
    env.pop('PIP_INDEX_URL', None)
    env.pop('PIP_DEFAULT_TIMEOUT', None)
    if index is not None:
        env['PIP_INDEX_URL'] = index
    return subprocess.run(
        ['bash', '-c', 'set -eu; source scripts/raspberry/pip_source.sh; '
         'csbs_configure_pip; printf "RESULT=%s TIMEOUT=%s\\n" "$PIP_INDEX_URL" "$PIP_DEFAULT_TIMEOUT"'],
        cwd=ROOT, env=env, capture_output=True, text=True)


def test_explicit_mirror_survives_new_shell(tmp_path):
    index = 'https://mirrors.tuna.tsinghua.edu.cn/pypi/web/simple'
    assert configure(tmp_path, index).returncode == 0
    result = configure(tmp_path)
    assert result.returncode == 0
    assert f'RESULT={index} TIMEOUT=120' in result.stdout
    assert (tmp_path / 'csbs/pip-index-url').read_text().strip() == index


def test_default_does_not_override_user_configuration(tmp_path):
    assert 'RESULT=https://pypi.org/simple' in configure(tmp_path).stdout
    assert not (tmp_path / 'csbs').exists()


def test_invalid_index_never_persisted_or_executed(tmp_path):
    for index in ['http://mirror/simple', 'https://user:secret@mirror/simple',
                  'https://mirror/$(touch bad)', "https://mirror/'; echo bad"]:
        assert configure(tmp_path, index).returncode != 0
        assert not (tmp_path / 'csbs').exists()
