#!/usr/bin/env bash
# Build an offline CSBS.app and a distributable zip on Apple Silicon.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
SOURCE_PYTHON="${CSBS_BUILD_PYTHON:-$ROOT/.venv/bin/python}"
if [[ -z "${CSBS_BUILD_PYTHON:-}" && ! -x "$SOURCE_PYTHON" ]]; then
  SOURCE_PYTHON=python3.10
fi
OUTPUT_DIR="${CSBS_DIST_DIR:-$ROOT/dist/macos}"
if [[ "$(uname -s)" != Darwin || "$(uname -m)" != arm64 ]]; then
  echo "This build requires macOS on Apple Silicon." >&2
  exit 1
fi
export PYINSTALLER_CONFIG_DIR="$ROOT/build/macos/cache"
export MACOSX_DEPLOYMENT_TARGET="${MACOSX_DEPLOYMENT_TARGET:-15.0}"
mkdir -p "$ROOT/build/macos" "$OUTPUT_DIR"
"$SOURCE_PYTHON" -c 'import sys; assert sys.version_info[:2] == (3, 10), "Python 3.10 required"'
# Start clean so optional hooks cannot collect scientific packages from .venv.
if [[ ! -d "$ROOT/build/macos/minimal-venv" ]]; then
  "$SOURCE_PYTHON" -m venv "$ROOT/build/macos/minimal-venv"
fi
PYTHON="$ROOT/build/macos/minimal-venv/bin/python"
"$PYTHON" -m pip install --disable-pip-version-check --cache-dir "$ROOT/build/macos/pip-cache" -r requirements-macos.txt
"$PYTHON" -m pip check
if [[ ! -x frontend/node_modules/.bin/vite ]]; then
  npm --prefix frontend ci
fi
npm --prefix frontend run build
"$PYTHON" scripts/macos_icon.py
"$PYTHON" -m PyInstaller --noconfirm --distpath "$OUTPUT_DIR" \
  --workpath "$ROOT/build/macos/work-minimal" packaging/macos.spec
"$PYTHON" scripts/audit_macos_bundle.py "$OUTPUT_DIR/CSBS.app" --fix-rpaths
# Exercise the actual bundle with a new data directory and no Homebrew search paths.
CHECK_DIR="$(mktemp -d "$ROOT/build/macos/self-test.XXXXXX")"
echo "Self-test report: $CHECK_DIR/report.json"
env -u PYTHONPATH -u PYTHONHOME -u GI_TYPELIB_PATH -u DYLD_LIBRARY_PATH \
  -u DYLD_FALLBACK_LIBRARY_PATH PATH=/usr/bin:/bin \
  "$OUTPUT_DIR/CSBS.app/Contents/MacOS/CSBS" --data-dir "$CHECK_DIR/data" --self-test "$CHECK_DIR/report.json"
cp "$CHECK_DIR/report.json" "$OUTPUT_DIR/self-test-report.json"
ditto -c -k --sequesterRsrc --keepParent "$OUTPUT_DIR/CSBS.app" "$OUTPUT_DIR/CSBS-macOS-arm64.zip"
echo "Created: $OUTPUT_DIR/CSBS.app"
echo "Archive: $OUTPUT_DIR/CSBS-macOS-arm64.zip"
