"""Serial-shaped pipes to the native controller; SPI never runs in an HTTP thread."""
from __future__ import annotations

import logging
import os
import select
import subprocess
import sys
import array

SPI_DEVICE = "nrf24://spi0"


def spi_ports() -> list[dict]:
    if os.environ.get("CSBS_ZIFON_BACKEND") != "spi" or sys.platform != "linux":
        return []
    return [dict(device=SPI_DEVICE, description="nRF24L01 · Raspberry Pi SPI0", serial_number=None)]


class SpiTransport:
    def __init__(self):
        if not spi_ports():
            raise RuntimeError("SPI-контроллер Zyfon не включён на Raspberry Pi.")
        binary = os.environ.get("CSBS_ZIFON_RADIO", "/usr/local/bin/csbs-zifon-radio")
        if not os.path.isabs(binary) or not os.access(binary, os.X_OK):
            raise RuntimeError("Установите исполняемый csbs-zifon-radio для SPI-контроллера.")
        # No shell and no client-provided executable/arguments. Radio errors go to journal.
        self.process = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        bufsize=0, close_fds=True)
        os.set_blocking(self.process.stdin.fileno(), False)

    @property
    def in_waiting(self):
        import fcntl
        import termios
        count = array.array("i", [0])
        fcntl.ioctl(self.process.stdout.fileno(), termios.FIONREAD, count, True)
        return count[0]

    def read(self, size: int) -> bytes:
        if not select.select([self.process.stdout], [], [], .05)[0]:
            return b""
        data = os.read(self.process.stdout.fileno(), size)
        if not data:
            raise RuntimeError("SPI-контроллер Zyfon завершился. Проверьте журнал, SPI и питание nRF24.")
        return data

    def write(self, data: bytes):
        if len(data) > 4096:
            raise ValueError("Radio command exceeds pipe atomic write limit")
        count = os.write(self.process.stdin.fileno(), data)
        if count != len(data):
            raise RuntimeError("SPI-контроллер не принял команду полностью.")
        return count

    def close(self):
        self.process.stdin.close()  # EOF requests STOP + LIVE OFF in the native loop.
        try:
            self.process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            # Never SIGKILL a controller still sending emergency stop packets.
            logging.getLogger(__name__).error(
                "Radio STOP still pending in pid=%s. Power OFF Zifon before restarting controller.",
                self.process.pid)
        finally:
            self.process.stdout.close()
