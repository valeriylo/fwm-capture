#!/usr/bin/env bash
# One-time Ubuntu Server migration. Use a local console or Ethernet for recovery.
# Original netplan files (including Wi-Fi credentials) are never printed/edited.
set -euo pipefail
if [[ $EUID != 0 ]]; then
  echo 'Run with sudo from a local console or Ethernet.' >&2
  exit 1
fi
override=/etc/netplan/90-csbs-wifi.yaml
if [[ -e $override ]]; then
  echo 'CSBS netplan override already exists; inspect the current renderer first.' >&2
  exit 1
fi
command -v nmcli >/dev/null
command -v netplan >/dev/null
nmcli -g GENERAL.NM-MANAGED device show wlan0
install -d -m 700 /var/lib/csbs-network
backup="/var/lib/csbs-network/netplan-before-$(date -u +%Y%m%dT%H%M%SZ)"
cp -a /etc/netplan "$backup"
install -d -m 755 /usr/local/lib/csbs
cat > /usr/local/lib/csbs/rollback_network.sh <<'ROLLBACK'
#!/usr/bin/env bash
set -euo pipefail
rm -f /etc/netplan/90-csbs-wifi.yaml
/usr/sbin/netplan apply
ROLLBACK
chmod 700 /usr/local/lib/csbs/rollback_network.sh
systemd-run --unit=csbs-wifi-migration-rollback --on-active=180s /usr/local/lib/csbs/rollback_network.sh
umask 077
cat > "$override" <<'YAML'
network:
  version: 2
  wifis:
    wlan0:
      renderer: NetworkManager
YAML
if ! netplan generate; then
  rm -f "$override"
  systemctl stop csbs-wifi-migration-rollback.timer
  exit 1
fi
systemd-run --unit=csbs-wifi-migration --collect /usr/sbin/netplan apply
echo 'Migration scheduled with 180-second rollback. Reconnect and verify Wi-Fi/SSH.'
echo 'Only after reconnecting: sudo systemctl stop csbs-wifi-migration-rollback.timer'
echo "Original configuration backup: $backup"
