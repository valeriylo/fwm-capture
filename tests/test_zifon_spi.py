import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from services.zifon import spi_transport as spi

ROOT = Path(__file__).resolve().parents[1]


def test_spi_opt_in_and_platform(monkeypatch):
    monkeypatch.delenv('CSBS_ZIFON_BACKEND', raising=False)
    assert spi.spi_ports() == []
    monkeypatch.setenv('CSBS_ZIFON_BACKEND', 'spi')
    monkeypatch.setattr(spi.sys, 'platform', 'linux')
    assert spi.spi_ports()[0]['device'] == spi.SPI_DEVICE
    monkeypatch.setattr(spi.sys, 'platform', 'win32')
    assert spi.spi_ports() == []


def test_spi_pipes_roundtrip_and_eof_shutdown(tmp_path, monkeypatch):
    executable = tmp_path / 'radio'
    exited = tmp_path / 'eof-seen'
    executable.write_text(f'#!{sys.executable}\nimport sys\nfrom pathlib import Path\n'
                          'for line in sys.stdin:\n print("ECHO " + line.strip(), flush=True)\n'
                          f'Path({str(exited)!r}).write_text("stopped")\n')
    executable.chmod(0o755)
    monkeypatch.setenv('CSBS_ZIFON_BACKEND', 'spi')
    monkeypatch.setenv('CSBS_ZIFON_RADIO', str(executable))
    monkeypatch.setattr(spi.sys, 'platform', 'linux')
    transport = spi.SpiTransport()
    try:
        assert transport.write(b'CAPS\n') == 5
        output = b''
        for _ in range(50):
            output += transport.read(max(1, transport.in_waiting))
            if b'\n' in output:
                break
        assert output == b'ECHO CAPS\n'
    finally:
        transport.close()
    assert exited.read_text() == 'stopped'
    assert transport.process.returncode == 0


def test_unavailable_binary_fails_without_shell(monkeypatch):
    monkeypatch.setenv('CSBS_ZIFON_BACKEND', 'spi')
    monkeypatch.setattr(spi.sys, 'platform', 'linux')
    monkeypatch.setenv('CSBS_ZIFON_RADIO', 'relative-or-shell-command')
    with pytest.raises(RuntimeError, match='исполняемый'):
        spi.SpiTransport()


def test_linux_format_32bit_and_nonblocking_output(tmp_path):
    compiler = shutil.which('c++')
    if not compiler:
        pytest.skip('C++ compiler required')
    source = tmp_path / 'format.cpp'
    source.write_text('#include "firmware/raspberry/LinuxCompat.h"\n'
                      'int main(){char out[100];'
                      'packetFormat(out,sizeof(out),"age=%lu value=%u",uint32_t(4294967295),42u);'
                      'Serial.println(out);Serial.flush();}\n')
    executable = tmp_path / 'format'
    subprocess.run([compiler, '-std=c++17', '-I', str(ROOT), str(source), '-o', str(executable)],
                   check=True, capture_output=True)
    result = subprocess.run([str(executable)], capture_output=True, text=True, timeout=5)
    assert result.stdout == 'age=4294967295 value=42\n'
