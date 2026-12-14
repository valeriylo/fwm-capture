import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from services.web_api.app import create_app
from services.zifon.service import ZifonService
from test_zifon import LiveFirmware, wait_for


class ExtendedFirmware(LiveFirmware):
    def __init__(self):
        super().__init__()
        self.points = dict(A=None, B=None)
        self.action = None
        self.action_end = None
        self.reached = True
        self.reason = 0
        self.hang = False

    def report_points(self):
        self.emit('POINTS ' + ' '.join(
            f'{name}_known={int(point is not None)} {name}_H_raw={point[0] if point else 0} '
            f'{name}_V_raw={point[1] if point else 0}' for name, point in self.points.items()))

    def done(self, *, manual=False, off=False):
        kind = self.action
        saved = kind.startswith('SET_') and not manual and not off
        if saved:
            self.points[kind[-1]] = (self.h, self.v)
        elif kind.startswith('GOTO_') and self.reached and not manual and not off:
            self.h, self.v = self.points[kind[-1]]
        elif kind in {'UP', 'DOWN'}:
            self.v += 20 if kind == 'UP' else -20
        self.report_points()
        self.feedback()
        self.emit(f'HEAD_DONE kind={kind} reason={1 if manual else self.reason} '
                  f'stop_confirmed={int(not off)} head_off_confirmed={int(off)} '
                  f'reached={int(self.reached and not manual and not off)} saved={int(saved)}')
        self.action = self.action_end = None

    def write(self, data):
        result = super().write(data)
        with self.lock:
            for cmd in data.decode().splitlines():
                if cmd == 'CAPS':
                    self.emit('CAPS live=1 version=4.7-dev vertical=1 points=1 experimental=1')
                elif cmd.startswith(('HEAD ', 'POINT ')):
                    parts = cmd.split()
                    self.action = parts[1] if parts[0] == 'HEAD' else '_'.join(parts[1:])
                    self.action_end = time.monotonic() + .12
                    self.emit(f'BEGIN mode=HEAD_{self.action}')
                elif cmd == 'STOP' and self.action:
                    if self.fail_stop:
                        self.emit('ALARM HEAD STOP UNCONFIRMED')
                    else:
                        self.done(manual=True)
                elif cmd == 'HEAD_OFF' and self.action:
                    self.done(off=True)
        return result

    def read(self, count):
        with self.lock:
            if self.action and not self.hang and time.monotonic() >= self.action_end:
                self.done()
        return super().read(count)


@pytest.fixture
def extended():
    fw = ExtendedFirmware()
    service = ZifonService(serial_factory=lambda _: fw, port_provider=lambda: [dict(device='COM_TEST')])
    service.connect('COM_TEST')
    wait_for(lambda: service.status()['can_control'])
    yield service, fw
    fw.fail_stop = False
    if service.status()['fault']:
        service.confirm_head_off()
    service.disconnect()


def finish(service):
    wait_for(lambda: service.status()['can_control'])
    return service.status()


def test_vertical_points_and_verified_goto(extended):
    service, fw = extended
    assert service.status()['capabilities'] == dict(vertical=True, points=True, scan=False, vertical_poll=False, link_diag=False, experimental=True)
    with pytest.raises(RuntimeError, match='Сначала сохраните'):
        service.submit('goto_a', 1)
    for direction in ('up', 'down'):
        service.submit(direction, 1)
        state = finish(service)
        assert f'HEAD {direction.upper()} 1' in fw.commands
        assert state['error'] is None and not state['may_be_moving']
    for point in ('a', 'b'):
        service.submit('set_'+point, 1)
        state = finish(service)
        assert state['points'][point.upper()]['h_raw'] == fw.h
        assert 'память головки не подтверждается' in state['last_result']
        fw.h -= 100
    service.submit('goto_a', 1)
    state = finish(service)
    assert state['h_raw'] == state['points']['A']['h_raw']
    assert 'достигнута' in state['last_result'] and state['error'] is None
    service.disconnect()
    assert service.status()['points'] == dict(A=None, B=None)


def test_old_firmware_never_receives_new_radio_actions():
    fw = LiveFirmware()
    service = ZifonService(serial_factory=lambda _: fw, port_provider=lambda: [dict(device='COM_TEST')])
    service.connect('COM_TEST')
    try:
        wait_for(lambda: service.status()['can_control'])
        for action in ('up', 'down', 'set_a', 'goto_b'):
            with pytest.raises(RuntimeError, match='прошивки'):
                service.submit(action, 1)
        assert not any(cmd.startswith(('HEAD ', 'POINT ')) for cmd in fw.commands)
    finally:
        service.disconnect()


def test_goto_stop_without_target_is_not_success(extended):
    service, fw = extended
    service.submit('set_a', 1); finish(service)
    fw.reached = False
    service.submit('goto_a', 1)
    state = finish(service)
    assert 'Достижение точки не подтверждено' in state['error']
    assert not state['fault'] and not state['may_be_moving']
    fw.reason = 8
    service.submit('goto_a', 1)
    assert '60 секунд' in finish(service)['error']


def test_point_commands_validate_busy_stale_and_cancel(extended):
    service, fw = extended
    fw.hang = True
    service.submit('set_b', 1)
    wait_for(lambda: fw.action == 'SET_B')
    with pytest.raises(RuntimeError):
        service.submit('up', 1)
    service.stop()
    state = finish(service)
    assert state['points']['B'] is None and 'Сохранение точки' in state['error']
    fw.qualified = False
    wait_for(lambda: not service.status()['can_control'])
    with pytest.raises(RuntimeError):
        service.submit('set_a', 1)


def test_new_action_usb_loss_and_unconfirmed_stop_latch_fault(extended):
    service, fw = extended
    fw.hang = fw.fail_stop = True
    service.submit('up', 5)
    wait_for(lambda: fw.action == 'UP')
    service.stop()
    wait_for(lambda: service.status()['fault'])
    assert service.status()['may_be_moving']
    service.confirm_head_off()
    wait_for(lambda: not service.status()['connected'])
    assert not service.status()['fault']
    assert service.status()['points'] == dict(A=None, B=None)


def test_new_action_usb_loss_preserves_fault(extended):
    service, fw = extended
    fw.hang = True
    service.submit('down', 5)
    wait_for(lambda: fw.action == 'DOWN')
    fw.unplugged = True
    wait_for(lambda: not service.status()['connected'])
    assert service.status()['fault'] and service.status()['may_be_moving']
    service.confirm_head_off()


def test_extended_api_validates_and_routes(extended):
    service, fw = extended
    app = create_app(); app.state.zifon_service = service
    browser = TestClient(app)
    assert browser.post('/api/v1/zifon/points/C', json=dict(action='set')).status_code == 422
    assert browser.post('/api/v1/zifon/points/A', json=dict(action='scan')).status_code == 422
    assert browser.post('/api/v1/zifon/points/A', json=dict(action='goto')).status_code == 409
    assert browser.post('/api/v1/zifon/points/A', json=dict(action='set')).status_code == 202
    finish(service)
    assert browser.post('/api/v1/zifon/points/A', json=dict(action='goto')).status_code == 202
    finish(service)
    assert browser.post('/api/v1/zifon/move', json=dict(direction='up', seconds=1)).status_code == 202
    finish(service)
    assert 'HEAD UP 1' in fw.commands


def test_firmware_action_state_machine(tmp_path):
    compiler = shutil.which('clang++') or shutil.which('g++')
    if compiler is None:
        pytest.skip('C++ compiler required')
    root = Path(__file__).resolve().parents[1]
    binary = tmp_path/'head-action'
    subprocess.run([compiler, '-std=c++11', '-Wall', '-Wextra', '-Werror',
                    str(root/'tests/firmware_head_action.cpp'), '-o', str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_live_link_diagnostics_and_vertical_query_capability_are_optional():
    service = ZifonService()
    service._parse('CAPS live=1 version=4.9-dev vertical=1 points=1 scan=1 vertical_poll=1 link_diag=1')
    service._parse('LIVE_STATE known=1 ready=1 H_raw=2000 V_raw=2300 H_speed=3 V_speed=8 age_ms=5 feedback=321 max_gap_ms=85 gap_count=0')
    state = service.status()
    assert state['capabilities']['vertical_poll'] and state['capabilities']['link_diag']
    assert (state['feedback_count'], state['max_gap_ms'], state['radio_gap_count']) == (321,85,0)
    service._parse('LIVE_STATE known=1 ready=1 H_raw=2000 V_raw=2300 H_speed=3 V_speed=8 age_ms=5 feedback=NaN max_gap_ms=-1 gap_count=999999999999999')
    assert service.status()['max_gap_ms'] == 85
    service._parse('CAPS live=1 version=4.8-dev vertical=1 points=1 scan=1')
    assert not service.status()['capabilities']['vertical_poll']


def test_radio_gaps_are_logged_and_non_position_packets_do_not_refresh_feedback(caplog):
    service = ZifonService()
    service._parse('LIVE_STATE known=1 ready=1 H_raw=2000 V_raw=2300 H_speed=3 V_speed=8 age_ms=5 feedback=321 max_gap_ms=85 gap_count=0')
    previous = service.status()['feedback_at_ns']
    service._parse('PACKET t_ms=100 phase=LIVE_IDLE other=1 data=05350000000001020304')
    assert service.status()['feedback_at_ns'] == previous
    assert 'unexpected radio payload' in caplog.text
    service._parse('LIVE_STATE known=1 ready=1 H_raw=2000 V_raw=2300 H_speed=3 V_speed=8 age_ms=5 feedback=322 max_gap_ms=400 gap_count=1 phase=LIVE_IDLE')
    assert 'radio gaps increased 0 -> 1' in caplog.text
