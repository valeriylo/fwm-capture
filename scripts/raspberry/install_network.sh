#!/usr/bin/env bash
# Install the helper only. Never changes the current Wi-Fi renderer or connection.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ $(uname -s) != Linux || $(uname -m) != aarch64 || $EUID == 0 ]]; then
  echo 'Run as the Raspberry service user on ARM64 Linux.' >&2
  exit 1
fi
group=$(id -gn)
[[ $group =~ ^[a-zA-Z0-9_-]+$ ]]
command -v nmcli >/dev/null
sudo install -d -m 755 /usr/local/lib/csbs
sudo install -m 644 scripts/raspberry/network_helper.py /usr/local/lib/csbs/network_helper.py
unit=$(mktemp)
trap 'rm -f "$unit"' EXIT
sed "s/@GROUP@/$group/g" packaging/raspberry/csbs-network.service.in > "$unit"
sudo install -m 644 "$unit" /etc/systemd/system/csbs-network.service
sudo systemctl daemon-reload
sudo systemctl enable --now csbs-network.service
sudo systemctl restart csbs-network.service
echo 'Wi-Fi helper installed; current connection was not changed.'
