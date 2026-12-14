import threading
import time

import pytest
from fastapi.testclient import TestClient

from services.zifon.service import ZifonService
from services.web_api.app import create_app


class Firmware:
    """Serial v4.4 emulator with real ordering, cancellation and unplug cases."""
    def __init__(self, *, head=True, correct=True):
        self.head, self.correct = head, correct
        self.commands = []
        self.buffer = bytearray()
        self.lock = threading.Lock()
        self.closed = self.unplugged = self.fail_stop = False
        self.poll_end = self.move_end = None
        self.move_reason = 0
        self.h_speed = self.v_speed = 8
        self.h, self.v = 7162, 2323

    def emit(self, line):
        self.buffer.extend((line + '\n').encode())

    @property
    def in_waiting(self):
        return len(self.buffer)

    def write(self, data):
        with self.lock:
            if self.unplugged:
                raise OSError('USB removed')
            for cmd in data.decode().splitlines():
                if not cmd:
                    continue
                self.commands.append(cmd)
                if cmd == 'STATUS':
                    self.emit(f'STATUS ready={int(self.correct)} TX_RF=41 transport=HYBRID_FULL_RX')
                elif cmd == 'ANGLES':
                    self.emit('ANGLES known=0 model=LCD_EMPIRICAL_V1')
                elif cmd == 'ACQUIRE 4':
                    assert self.poll_end is None and self.move_end is None
                    self.poll_end = time.monotonic() + .05
                elif cmd.startswith('SPEED '):
                    assert self.poll_end is None, 'Firmware ignores SPEED during ACQUIRE'
                    axis, value = cmd.split()[1:]
                    if axis == 'H': self.h_speed = int(value)
                    else: self.v_speed = int(value)
                    self.feedback()
                    self.emit('SPEED_DONE confirmed=1')
                elif cmd.startswith('SMOOTH '):
                    assert self.poll_end is None, 'Firmware ignores motion during ACQUIRE'
                    self.move_end = time.monotonic() + .3
                    self.emit('PHASE SMOOTH_LEFT t_ms=1500')
                elif cmd == 'STOP':
                    if self.move_end is not None:
                        if self.fail_stop:
                            self.emit('ALARM STOP UNCONFIRMED')
                        else:
                            self.move_end = None
                            self.emit('SMOOTH_DONE reason=1 stop_confirmed=1')
                    elif self.poll_end is not None:
                        self.poll_end = None
                        self.emit('DONE stable_probe=0 max_gap_ms=20')
                elif cmd == 'HEAD_OFF':
                    self.move_end = None
                    self.emit('SMOOTH_DONE stop_confirmed=0 head_off_confirmed=1')
        return len(data)

    def feedback(self):
        if self.head:
            payload = bytes([5, 0x37, self.h_speed, self.v_speed]) + self.h.to_bytes(2, 'big') + self.v.to_bytes(2, 'big') + b'\xaa\x55'
            self.emit('FEEDBACK t_ms=5 data=' + payload.hex())

    def read(self, count):
        time.sleep(.002)
        with self.lock:
            if self.unplugged:
                raise OSError('USB removed')
            now = time.monotonic()
            if self.poll_end is not None and now >= self.poll_end:
                self.poll_end = None
                self.feedback()
                self.emit(f'DONE stable_probe={int(self.head)} max_gap_ms=20')
            if self.move_end is not None and now >= self.move_end and not self.fail_stop:
                self.move_end = None
                self.h -= 4
                self.feedback()
                self.emit(f'SMOOTH_DONE reason={self.move_reason} stop_confirmed=1')
            data = bytes(self.buffer[:count]); del self.buffer[:count]
            return data

    def close(self):
        self.closed = True


def wait_for(predicate, timeout=2):
    end = time.monotonic()+timeout
    while time.monotonic() < end:
        if predicate(): return
        time.sleep(.003)
    raise AssertionError('Timed out waiting for controller state')


@pytest.fixture
def controller():
    fw = Firmware()
    service = ZifonService(serial_factory=lambda _: fw,
                           port_provider=lambda: [dict(device='COM_TEST')])
    service.connect('COM_TEST')
    wait_for(lambda: service.status()['can_control'])
    yield service, fw
    fw.fail_stop = False
    if service.status()['fault']: service.confirm_head_off()
    service.disconnect()


def test_polling_telemetry_speed_and_motion_are_serialized(controller):
    service, fw = controller
    assert service.status()['h'] == 346.6 and service.status()['v'] == 18.1
    assert fw.commands[:3] == ['CAPS', 'STATUS', 'ANGLES']
    assert ['HYBRID', 'POWER 0', 'PERIOD 20'] == fw.commands[3:6]
    service.submit('speed_h', 1)
    wait_for(lambda: service.status()['h_speed'] == 1 and service.status()['can_control'])
    assert service.status()['v_speed'] == 8
    service.submit('left', 1)
    wait_for(lambda: 'SMOOTH LEFT 1' in fw.commands)
    wait_for(lambda: not service.status()['operation'])
    assert not service.status()['may_be_moving']
    assert 'Остановка подтверждена' in service.status()['last_result']


def test_stop_interrupts_active_motion(controller):
    service, fw = controller
    service.submit('right', 5)
    wait_for(lambda: service.status()['may_be_moving'])
    service.stop()
    wait_for(lambda: not service.status()['may_be_moving'])
    assert 'STOP' in fw.commands
    assert not service.status()['fault']


def test_stop_cancels_queued_action_before_it_can_start(controller):
    service, fw = controller
    service.submit('left', 1); service.stop()
    wait_for(lambda: service.status()['can_control'])
    assert not any(x.startswith('SMOOTH') for x in fw.commands)


def test_unknown_head_is_not_a_zero_position_or_ready():
    fw = Firmware(head=False)
    service = ZifonService(serial_factory=lambda _: fw, port_provider=lambda: [dict(device='COM_TEST')])
    service.connect('COM_TEST')
    wait_for(lambda: service.status()['connected'])
    assert service.status()['h'] is None and not service.status()['head_connected']
    with pytest.raises(RuntimeError): service.submit('left', 1)
    service.disconnect()


def test_stale_cached_angles_never_become_fresh_by_being_printed_again():
    now = [100.0]
    service = ZifonService(clock=lambda: now[0])
    service._update(connected=True)
    service._parse('ANGLES known=1 H_raw=7162 V_raw=2323 age_ms=5000 model=LCD_EMPIRICAL_V1')
    assert service.status()['age_ms'] == 5000
    assert not service.status()['fresh']
    service._parse('FEEDBACK data=053708081BFA0913AA55')
    assert service.status()['fresh']
    now[0] += .3
    assert not service.status()['fresh']
    service._parse('FEEDBACK data=063708081BFA0913AA55')
    assert not service.status()['fresh']


def test_usb_loss_during_motion_latches_fault_until_physical_power_off(controller):
    service, fw = controller
    service.submit('left', 5)
    wait_for(lambda: service.status()['may_be_moving'])
    fw.unplugged = True
    wait_for(lambda: not service.status()['connected'])
    assert service.status()['fault'] and service.status()['may_be_moving']
    with pytest.raises(RuntimeError): service.connect('COM_TEST')
    assert not any(x.startswith('REPLAY') for x in fw.commands)
    service.confirm_head_off()
    assert not service.status()['fault'] and not service.status()['may_be_moving']


def test_unconfirmed_stop_keeps_serial_open_and_disconnect_refuses(controller):
    service, fw = controller
    fw.fail_stop = True
    service.submit('left', 5)
    wait_for(lambda: service.status()['may_be_moving'])
    service.stop()
    wait_for(lambda: service.status()['fault'])
    with pytest.raises(RuntimeError): service.disconnect()
    assert not fw.closed and service.status()['may_be_moving']
    service.confirm_head_off()
    wait_for(lambda: not service.status()['connected'])
    assert not service.status()['may_be_moving']


def test_arbitrary_files_and_out_of_range_commands_are_rejected(controller):
    service, _ = controller
    with pytest.raises(ValueError): service.connect('/etc/passwd')
    for kind, value in [('left', 6), ('right', 0), ('speed_h', 9), ('diagonal', 1), ('left', True)]:
        with pytest.raises(ValueError): service.submit(kind, value)


def test_api_routes_validate_and_keep_camera_independent(controller, monkeypatch):
    from services.web_api.routers import zifon
    service, _ = controller
    app = create_app(); app.state.zifon_service = service
    monkeypatch.setattr(zifon, 'ports', lambda: [dict(device='COM_TEST', description='ESP32', serial_number=None)])
    browser = TestClient(app)
    assert browser.get('/api/v1/zifon/ports').json()['ports'][0]['device'] == 'COM_TEST'
    assert browser.get('/api/v1/zifon/status').json()['connected']
    assert browser.post('/api/v1/zifon/move', json=dict(direction='up', seconds=1)).status_code == 409
    assert browser.post('/api/v1/zifon/move', json=dict(direction='left', seconds=1.5)).status_code == 422
    assert browser.post('/api/v1/zifon/speed', json=dict(axis='H', value=9)).status_code == 422
    assert browser.post('/api/v1/zifon/connect', json=dict(port='/etc/passwd')).status_code == 422
    assert browser.post('/api/v1/zifon/head-off-confirmed').status_code == 409


def test_guarded_abort_is_not_reported_as_a_successful_full_move(controller):
    service, fw = controller
    fw.move_reason = 3
    service.submit('left', 5)
    wait_for(lambda: service.status()['may_be_moving'])
    wait_for(lambda: not service.status()['operation'])
    state = service.status()
    assert 'потеря обратной связи' in state['error']
    assert not state['may_be_moving'] and not state['fault']
    assert state['last_operation']['result']['reason'] == '3'


def test_wrong_firmware_never_sends_radio_configuration_or_moves():
    fw = Firmware(correct=False)
    service = ZifonService(serial_factory=lambda _: fw, port_provider=lambda: [dict(device='COM_TEST')],
                           clock=lambda: time.monotonic()*100)
    service.connect('COM_TEST')
    wait_for(lambda: service.status()['phase'] == 'disconnected')
    assert not service.status()['connected'] and service.status()['error']
    assert 'HYBRID' not in fw.commands
    service.disconnect()


def test_cancel_connection_during_identification_is_not_a_firmware_error():
    fw = Firmware(correct=False)
    service = ZifonService(serial_factory=lambda _: fw, port_provider=lambda: [dict(device='COM_TEST')])
    service.connect('COM_TEST')
    service.disconnect()
    state = service.status()
    assert state['phase'] == 'disconnected' and state['error'] is None
    assert fw.closed

class LiveFirmware(Firmware):
    """Continuous stream: deliberately no ACQUIRE/DONE boundary to wait for."""
    def __init__(self):
        super().__init__()
        self.live = False
        self.qualified = True
        self.next_state = 0

    def write(self, data):
        result = super().write(data)
        with self.lock:
            for cmd in data.decode().splitlines():
                if cmd == 'CAPS':
                    self.emit('CAPS live=1 version=4.6 heartbeat_ms=750')
                elif cmd == 'LIVE ON':
                    self.live = True
                    self.emit('LIVE_BEGIN active=1 qualify_ms=3000 heartbeat_ms=750')
                elif cmd == 'LIVE OFF':
                    self.live = False
                    self.emit('LIVE_END radio=POWER_DOWN')
        return result

    def read(self, count):
        with self.lock:
            if self.live and time.monotonic() >= self.next_state:
                self.next_state = time.monotonic()+.02
                self.emit(f'LIVE_STATE active=1 ready={int(self.qualified and self.head)} '
                          f'known={int(self.head)} age_ms=5 H_raw={self.h} V_raw={self.v} '
                          f'H_speed={self.h_speed} V_speed={self.v_speed} model=LCD_EMPIRICAL_V1')
        return super().read(count)


def test_live_commands_do_not_wait_for_poll_completion_or_requalify_after_every_action():
    fw = LiveFirmware()
    service = ZifonService(serial_factory=lambda _: fw, port_provider=lambda: [dict(device='COM_TEST')])
    service.connect('COM_TEST')
    try:
        wait_for(lambda: service.status()['can_control'])
        assert service.status()['control_mode'] == 'live'
        started = time.monotonic()
        service.submit('left', 1)
        wait_for(lambda: 'SMOOTH LEFT 1' in fw.commands, timeout=.2)
        assert time.monotonic()-started < .2
        wait_for(lambda: service.status()['can_control'])
        service.submit('speed_h', 3)
        wait_for(lambda: service.status()['h_speed'] == 3 and service.status()['can_control'])
        assert service.status()['v_speed'] == 8
        assert service.status()['command_queue_ms'] < 200
        assert 'ACQUIRE 4' not in fw.commands
        assert fw.commands.count('LIVE ON') == 1 and fw.commands.count('PING') >= 2
        fw.qualified = False
        wait_for(lambda: not service.status()['can_control'])
        with pytest.raises(RuntimeError): service.submit('right', 1)
    finally:
        service.disconnect()
    assert 'LIVE OFF' in fw.commands and fw.closed


def test_live_stop_and_usb_fault_preserve_existing_safety_guards():
    fw = LiveFirmware()
    service = ZifonService(serial_factory=lambda _: fw, port_provider=lambda: [dict(device='COM_TEST')])
    service.connect('COM_TEST')
    try:
        wait_for(lambda: service.status()['can_control'])
        service.submit('left', 5)
        wait_for(lambda: 'SMOOTH LEFT 5' in fw.commands)
        service.stop()
        wait_for(lambda: not service.status()['may_be_moving'])
        assert 'STOP' in fw.commands
        wait_for(lambda: service.status()['can_control'])
        service.submit('right', 5)
        wait_for(lambda: 'SMOOTH RIGHT 5' in fw.commands)
        fw.unplugged = True
        wait_for(lambda: not service.status()['connected'])
        assert service.status()['fault'] and service.status()['may_be_moving']
        service.confirm_head_off()
    finally:
        service.disconnect()
