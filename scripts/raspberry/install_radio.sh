#!/usr/bin/env bash
# Run on Pi 4 as the CSBS service user, after enabling SPI and rebooting.
set -euo pipefail
cd "$(dirname "$0")/../.."
if [[ "$(uname -s)" != Linux || "$EUID" == 0 ]]; then
  echo 'Run on Raspberry Pi Linux as the normal CSBS user (without sudo).' >&2; exit 1
fi
if [[ ! -e /dev/spidev0.0 || ! -e /dev/gpiochip0 ]]; then
  echo 'Enable SPI0 and reboot. Expected /dev/spidev0.0 and /dev/gpiochip0 (Pi 4).' >&2; exit 1
fi
sudo apt-get update
sudo apt-get install -y build-essential cmake git
mkdir -p .run
# An offline source directory can be supplied if GitHub is inaccessible.
rf24_source="${RF24_SOURCE_DIR:-$PWD/.run/RF24}"
if [[ ! -f "$rf24_source/CMakeLists.txt" ]]; then
  git clone --depth 1 --branch v1.6.2 https://github.com/nRF24/RF24.git "$rf24_source"
fi
cmake -S "$rf24_source" -B .run/rf24-build -D RF24_DRIVER=SPIDEV \
  -D RF24_LINUX_GPIO_CHIP=/dev/gpiochip0 -D BUILD_SHARED_LIBS=ON
cmake --build .run/rf24-build --parallel 2
sudo cmake --install .run/rf24-build
sudo ldconfig
cmake -S firmware/raspberry -B .run/zifon-radio-build
cmake --build .run/zifon-radio-build --parallel 2
sudo cmake --install .run/zifon-radio-build
# Limit device-node access to members of the two hardware groups.
getent group spi >/dev/null || sudo groupadd --system spi
getent group gpio >/dev/null || sudo groupadd --system gpio
sudo usermod -aG spi,gpio "$(id -un)"
rule_file="$(mktemp)"
trap 'rm -f "$rule_file"' EXIT
cat > "$rule_file" <<'EOF'
SUBSYSTEM=="spidev", KERNEL=="spidev0.0", GROUP="spi", MODE="0660"
SUBSYSTEM=="gpio", KERNEL=="gpiochip0", GROUP="gpio", MODE="0660"
EOF
sudo install -m 644 "$rule_file" /etc/udev/rules.d/70-csbs-radio.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=spidev
sudo udevadm trigger --subsystem-match=gpio
sudo install -d -m 755 /etc/systemd/system/csbs.service.d
cat > "$rule_file" <<'EOF'
[Service]
SupplementaryGroups=spi gpio
Environment=CSBS_ZIFON_BACKEND=spi
Environment=CSBS_ZIFON_RADIO=/usr/local/bin/csbs-zifon-radio
# Do not kill the child radio process while it retries an unconfirmed STOP.
KillMode=process
EOF
sudo install -m 644 "$rule_file" /etc/systemd/system/csbs.service.d/radio.conf
sudo systemctl daemon-reload
echo 'Installed. Stop recordings and disconnect the current Zifon controller first.'
echo 'Then: sudo systemctl restart csbs.service'
echo 'Check, with head powered OFF: sudo -u '"$(id -un)"' /usr/local/bin/csbs-zifon-radio --check'
