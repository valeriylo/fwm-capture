#!/usr/bin/env bash
# Run in a Mac/Linux terminal with SSH access to the Raspberry.
set -euo pipefail
cd "$(dirname "$0")/../.."
target="${1:-liptee@10.200.11.93}"
pip_index="${2:-}"
if [[ ! "$target" =~ ^[a-zA-Z0-9_-]+@[a-zA-Z0-9.-]+$ ]]; then
  echo 'Usage: bash scripts/raspberry/deploy.sh user@host [https://mirror/path/simple]' >&2
  exit 1
fi
if [[ -n "$pip_index" && ! "$pip_index" =~ ^https://[a-zA-Z0-9][a-zA-Z0-9.-]*(:[0-9]+)?(/[a-zA-Z0-9._/-]*)?$ ]]; then
  echo 'Invalid package index: use an HTTPS URL without credentials or query parameters.' >&2
  exit 1
fi
pip_prefix=""
if [[ -n "$pip_index" ]]; then
  pip_prefix="PIP_INDEX_URL='$pip_index' "
fi
if [[ ! -f frontend/dist/index.html ]]; then
  echo 'Build the frontend first: cd frontend && npm ci && npm run build' >&2
  exit 1
fi
release="csbs-$(date -u +%Y%m%dT%H%M%SZ)-$$"
archive="$(mktemp -t csbs-deploy.XXXXXX)"
trap 'rm -f "$archive"' EXIT
# Include only application resources, never credentials, recordings or a Mac venv.
python3 - "$archive" <<'PY'
import sys
import tarfile
from pathlib import Path

resources = [
    'services', 'shared', 'tis_camera', 'config/settings.example.yaml',
    'calib.json', 'requirements.txt', 'requirements-dev.txt',
    'frontend/dist', 'packaging/raspberry', 'scripts/raspberry',
    'firmware/raspberry', 'firmware/yt2000_csbs',
    'data/calibration/default', 'data/calibration/default_1x1',
    'data/calibration/default_2x2',
]

def allowed(info):
    parts = Path(info.name).parts
    if info.issym() or info.islnk():
        raise RuntimeError(f'Refusing symlink in deployment: {info.name}')
    if 'build' in parts or '__pycache__' in parts or '.DS_Store' in parts or info.name.endswith(('.pyc', '.pyo')):
        return None
    return info

with tarfile.open(sys.argv[1], 'w:gz') as bundle:
    for resource in resources:
        bundle.add(resource, arcname=resource, filter=allowed)
PY
scp "$archive" "$target:/tmp/$release.tar.gz"
# Fresh release directory: existing source and data are preserved.
# Persistent application data is shared across deployment versions.
ssh -t "$target" "set -eu; mkdir -p \"\$HOME/csbs-releases/$release\" \"\$HOME/csbs-data\"; tar -xzf /tmp/$release.tar.gz -C \"\$HOME/csbs-releases/$release\"; rm /tmp/$release.tar.gz; cd \"\$HOME/csbs-releases/$release\"; ${pip_prefix}bash scripts/raspberry/install.sh --persistent-data; sudo systemctl restart csbs.service; curl --fail --retry 20 --retry-connrefused --retry-delay 2 --max-time 5 http://127.0.0.1:8000/health; sudo systemctl --no-pager --full status csbs.service"
echo "Web UI: http://${target#*@}:8000"
