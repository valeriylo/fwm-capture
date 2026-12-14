#!/usr/bin/env bash
# Configure without activating: SSH over wlan0 stays connected until reboot.
set -euo pipefail
export LC_ALL=C
if [[ "$EUID" != 0 ]]; then
  echo 'Run with sudo: sudo bash scripts/raspberry/hotspot.sh' >&2
  exit 1
fi
command -v nmcli >/dev/null
interface="${1:-wlan0}"
profile=csbs-hotspot
ssid=CSBS-Camera
if nmcli -g connection.id connection show "$profile" >/dev/null 2>&1; then
  echo 'csbs-hotspot already exists; no changes made.' >&2
  exit 1
fi
read -r -s -p 'Wi-Fi password (8–63 ASCII characters): ' password
echo
if [[ ${#password} -lt 8 || ${#password} -gt 63 || "$password" == *[^\ -~]* ]]; then
  echo 'Invalid password: use 8–63 printable ASCII characters.' >&2
  exit 1
fi
# Remove only a new, incomplete profile if any configuration command fails.
trap 'nmcli connection delete "$profile" >/dev/null 2>&1 || true' ERR
nmcli connection add type wifi ifname "$interface" con-name "$profile" ssid "$ssid" \
  connection.autoconnect no
nmcli connection modify "$profile" \
  802-11-wireless.mode ap 802-11-wireless.band bg \
  wifi-sec.key-mgmt wpa-psk wifi-sec.proto rsn wifi-sec.psk "$password" \
  ipv4.method shared ipv4.addresses 192.168.50.1/24 \
  ipv4.never-default yes ipv6.method disabled \
  connection.autoconnect-priority 100 connection.autoconnect yes
unset password
trap - ERR
echo 'Configured CSBS-Camera, http://192.168.50.1:8000'
echo 'Reboot to activate, or run locally/via Ethernet: nmcli connection up csbs-hotspot'
