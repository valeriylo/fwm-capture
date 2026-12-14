#!/usr/bin/env bash
# Build an offline CSBS.app and a distributable zip on Apple Silicon.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
SOURCE_PYTHON="${CSBS_BUILD_PYTHON:-$ROOT/.venv/bin/python}"
OUTPUT_DIR="${CSBS_DIST_DIR:-$ROOT/dist/macos}"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
  echo "This build requires macOS on Apple Silicon." >&2
  exit 1
fi
export PYINSTALLER_CONFIG_DIR="$ROOT/build/macos/cache"
export MACOSX_DEPLOYMENT_TARGET=26.0
mkdir -p "$ROOT/build/macos" "$OUTPUT_DIR"
"$SOURCE_PYTHON" -c 'import sys; assert sys.version_info[:2] == (3, 10), "Python 3.10 required"'
# Start clean so optional hooks cannot collect scientific packages from .venv.
if [[ ! -d "$ROOT/build/macos/minimal-venv" ]]; then
  "$SOURCE_PYTHON" -m venv "$ROOT/build/macos/minimal-venv"
fi
PYTHON="$ROOT/build/macos/minimal-venv/bin/python"
"$PYTHON" -m pip install --disable-pip-version-check --no-cache-dir -r requirements-macos.txt
npm --prefix frontend run build
"$PYTHON" scripts/macos_icon.py
"$PYTHON" -m PyInstaller --noconfirm --distpath "$OUTPUT_DIR" \
  --workpath "$ROOT/build/macos/work-minimal" packaging/macos.spec
"$PYTHON" scripts/audit_macos_bundle.py "$OUTPUT_DIR/CSBS.app" --fix-rpaths
ditto -c -k --sequesterRsrc --keepParent "$OUTPUT_DIR/CSBS.app" "$OUTPUT_DIR/CSBS-macOS-arm64.zip"
echo "Created: $OUTPUT_DIR/CSBS.app"
echo "Archive: $OUTPUT_DIR/CSBS-macOS-arm64.zip"
