"""Lost toggle starts may be retried only after a proven stationary S-stop."""
import threading
import time

import pytest

from services.zifon.service import ZifonService
from test_zifon import wait_for
from test_zifon_scan import ScanFirmware


class FailedStarts(ScanFirmware):
    def __init__(self, failures):
        super().__init__()
        self.failures = list(failures)
        self.active_failure = None
        self.on_failed_stop = None

    def write(self, data):
        result = super().write(data)
        if data.decode().strip().startswith('SCAN ') and self.failures:
            with self.lock:
                self.active_failure = self.failures.pop(0)
                self.scan_hang = True
        return result

    def read(self, count):
        with self.lock:
            if self.scan and self.active_failure is not None and time.monotonic()-self.scan['at'] > .08:
                failure, self.active_failure = self.active_failure, None
                origin = self.scan['origin']
                self.h = origin+failure.get('raw_motion', 0)
                travel = (self.h*121//250)-(origin*121//250)
                self.emit(f"SCAN_DONE reason={failure.get('reason',4)} stop_confirmed=1 reached=0 "
                          f"travel_tenths={travel} start_H_raw={origin} H_raw={self.h} V_raw={self.v}")
                self.scan = self.stop_at = None
                self.scan_hang = False
                if self.on_failed_stop:
                    self.on_failed_stop()
        return super().read(count)


def run(failures, before_submit=None):
    fw = FailedStarts(failures)
    head = ZifonService(serial_factory=lambda _:fw, port_provider=lambda:[dict(device='COM_TEST')])
    head.connect('COM_TEST'); wait_for(lambda:head.status()['can_control'])
    cancel = threading.Event()
    head.reserve_scan('test', cancel, 'right', 5)
    if before_submit:
        before_submit(head, fw, cancel)
    head.submit('scan_right', 50, owner='test')
    wait_for(lambda: not head.status()['operation'], timeout=6)
    state = head.status()
    head.release_scan('test')
    head.disconnect()
    return state, fw


def test_lost_start_then_success_retries_once_and_keeps_diagnostics():
    state, fw = run([{}])
    assert state['error'] is None and state['last_operation']['result']['reached'] == '1'
    assert state['last_operation']['result']['startup_retries'] == '1'
    assert state['last_operation']['result']['failed_start']['travel_tenths'] == '0'
    assert len([cmd for cmd in fw.commands if cmd.startswith('SCAN ')]) == 2


def test_second_lost_start_fails_without_third_attempt():
    state, fw = run([{}, {}])
    assert 'движение не обнаружено' in state['error']
    assert not state['fault'] and not state['may_be_moving']
    assert len([cmd for cmd in fw.commands if cmd.startswith('SCAN ')]) == 2


@pytest.mark.parametrize('failure', [dict(raw_motion=1), dict(raw_motion=20), dict(reason=3), dict(reason=5)])
def test_real_motion_stall_and_radio_loss_never_resume(failure):
    state, fw = run([failure])
    assert state['error']
    assert len([cmd for cmd in fw.commands if cmd.startswith('SCAN ')]) == 1


def test_cancel_between_confirmed_stop_and_retry_sends_no_new_start():
    def prepare(head, fw, cancel):
        fw.on_failed_stop = cancel.set
    state, fw = run([{}], prepare)
    assert len([cmd for cmd in fw.commands if cmd.startswith('SCAN ')]) == 1


@pytest.mark.parametrize('patch', [dict(stop_confirmed='0'), dict(head_off_confirmed='1'),
                                  dict(travel_tenths='unknown'), dict(start_H_raw='missing')])
def test_unconfirmed_or_incomplete_result_never_retries(patch):
    head = ZifonService()
    result = dict(reason='4', stop_confirmed='1', travel_tenths='0', start_H_raw='2000', H_raw='2000', V_raw='2300')
    result.update(patch)
    calls = []
    head._execute = lambda *args, **kwargs: (calls.append(args) or result)
    head._state['scan'] = dict(origin_h_raw=2000, origin_v_raw=2300, motion_seen=False)
    assert head._execute_scan('SCAN RIGHT 50 6', 1806) == result
    assert len(calls) == 1
