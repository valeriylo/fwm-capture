#!/usr/bin/env bash
# Run as the ordinary user who will own the camera service.
set -euo pipefail
cd "$(dirname "$0")/../.."
project_dir="$PWD"
if [[ "$(uname -s)" != Linux || "$(uname -m)" != aarch64 ]]; then
  echo 'Requires 64-bit Linux on Raspberry Pi (aarch64).' >&2
  exit 1
fi
if [[ "$EUID" == 0 ]]; then
  echo 'Run without sudo; the script requests sudo for system setup.' >&2
  exit 1
fi
# These paths are embedded in systemd directives, not interpreted by a shell.
if [[ ! "$project_dir" =~ ^/[a-zA-Z0-9_./-]+$ ]]; then
  echo 'Place the project in a path containing only letters, digits, /, _, . and -.' >&2
  exit 1
fi
if [[ ! -f frontend/dist/index.html ]]; then
  echo 'Build the UI first: cd frontend && npm ci && npm run build' >&2
  echo 'Alternatively copy frontend/dist from a successful build on another computer.' >&2
  exit 1
fi
sudo apt-get update
sudo apt-get install -y python3-venv python3-dev ffmpeg libusb-1.0-0 network-manager avahi-daemon
python3 -m venv .venv-pi
source scripts/raspberry/pip_source.sh
csbs_configure_pip
# The OS-provided pip can install the runtime; upgrading it is unnecessary.
.venv-pi/bin/python -m pip install -r requirements.txt -r requirements-dev.txt
# The vendor's ARM64 GenTL USB3 Vision driver must be installed separately.
.venv-pi/bin/python -c 'import imagingcontrol4 as ic4; ic4.Library.init(); print("IC4 devices:", ic4.DeviceEnum.devices()); ic4.Library.exit()'
sudo usermod -aG dialout,video "$(id -un)"
mkdir -p data
unit_file="$(mktemp)"
trap 'rm -f "$unit_file"' EXIT
sed -e "s|@PROJECT_DIR@|$project_dir|g" -e "s|@USER@|$(id -un)|g" \
  packaging/raspberry/csbs.service.in > "$unit_file"
sudo install -m 644 "$unit_file" /etc/systemd/system/csbs.service
# Keep local overrides across reinstalls. No shell expansion in this file.
if ! sudo test -e /etc/default/csbs; then
  sudo install -m 644 packaging/raspberry/csbs.env /etc/default/csbs
fi
sudo systemctl daemon-reload
if [[ "${1:-}" == --persistent-data ]]; then
  # A systemd override keeps data independent of the versioned source directory.
  sudo install -d -m 755 /etc/systemd/system/csbs.service.d
  printf '[Service]\nEnvironment=HSI_DATA_DIR=%s/csbs-data\n' "$HOME" > "$unit_file"
  sudo install -m 644 "$unit_file" /etc/systemd/system/csbs.service.d/data.conf
  sudo systemctl daemon-reload
fi
sudo systemctl enable --now csbs.service
echo 'Installed. Check: sudo systemctl status csbs.service'
echo 'After an update: sudo systemctl restart csbs.service'
