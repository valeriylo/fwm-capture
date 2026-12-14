import json
import shutil
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from services.capture.recording import RecordingController
from services.hsi.builder import _raw_frames, _video_frames
from services.zifon.service import ZifonService
from shared.schemas.recording import RecordingConfig
from tis_camera.mkv import MkvWriter, mkv_frame_metadata_path
from tis_camera.raw_stream import RawStreamWriter, read_raw_metadata
from tis_camera.video_writer import _resolve_ffmpeg, create_scan_video_writer
from tis_camera.avi import TimestampedAviWriter, avi_frame_metadata_path
from test_zifon import LiveFirmware, wait_for


class ScanFirmware(LiveFirmware):
    def __init__(self):
        super().__init__()
        self.h = 2000
        self.scan = None
        self.stop_at = None
        self.scan_hang = False
        self.speed_ok = True
        self.start_checks = []
        self.before_move = None
        self.scan_reason = 0

    def finish_scan(self, reason):
        self.emit(f'SCAN_DONE reason={reason} stop_confirmed=1 reached={int(reason == 0)}')
        self.scan = self.stop_at = None

    def write(self, data):
        # Use the base serializer for telemetry, heartbeat and speed handling.
        if data.decode().strip().startswith('SPEED ') and not self.speed_ok:
            with self.lock:
                self.commands.append(data.decode().strip())
                self.emit('SPEED_DONE confirmed=0')
            return len(data)
        result = super().write(data)
        with self.lock:
            for cmd in data.decode().splitlines():
                if cmd == 'CAPS':
                    self.emit('CAPS live=1 version=4.8-dev vertical=1 points=1 scan=1 experimental=1')
                elif cmd.startswith('SPEED ') and not self.speed_ok:
                    self.emit('ERROR speed_not_confirmed')
                elif cmd.startswith('SCAN '):
                    if self.before_move:
                        self.start_checks.append(self.before_move())
                    _, direction, tenths, expected = cmd.split()
                    assert self.h_speed == int(expected)
                    self.scan = dict(direction=direction, origin=self.h, tenths=int(tenths), at=time.monotonic())
                    self.emit(f'BEGIN mode=SCAN_{direction} H_raw={self.h} V_raw={self.v}')
                elif cmd == 'STOP' and self.scan:
                    if self.fail_stop:
                        self.emit('ALARM SCAN STOP UNCONFIRMED')
                    else:
                        self.stop_at = time.monotonic()+.15
                        self.scan_reason = 1
                elif cmd == 'HEAD_OFF' and self.scan:
                    self.emit('SCAN_DONE reason=1 stop_confirmed=0 head_off_confirmed=1 reached=0')
                    self.scan = self.stop_at = None
        return result

    def read(self, count):
        with self.lock:
            now = time.monotonic()
            if self.scan:
                if self.stop_at and now >= self.stop_at and not self.fail_stop:
                    self.finish_scan(self.scan_reason)
                elif not self.stop_at and not self.scan_hang:
                    moved = int((now-self.scan['at'])*600)
                    maximum = (self.scan['tenths']*250+120)//121
                    moved = min(moved, maximum)
                    self.h = self.scan['origin'] + (moved if self.scan['direction'] == 'RIGHT' else -moved)
                    if moved == maximum:
                        self.stop_at = now+.18
                        self.scan_reason = 0
        return super().read(count)


class Camera:
    def __init__(self):
        self.frames = 0
        self.fail = False
        self.deliver = True

    def record_scan(self, **kw):
        settings = kw['settings']
        bits = 16 if settings.pixel_format == 'mono16' else 8
        if settings.recording_format == 'mkv':
            writer = MkvWriter(kw['output_path'], 4, 3, bits, 100, 100,
                               keep_frame_metadata=settings.keep_frame_timestamps)
        elif settings.recording_format == 'avi':
            writer = TimestampedAviWriter(create_scan_video_writer(kw['output_path'], 4, 3, 100,
                pixel_format=settings.pixel_format), kw['output_path'])
        else:
            writer = RawStreamWriter(kw['output_path'], 4, 3, bits, 100, 100)
        while not kw['stop_event'].wait(.01):
            if self.fail:
                writer.abort()
                raise OSError('camera unplugged')
            if not self.deliver:
                continue
            self.frames += 1
            writer.write_frame_raw(np.full((3,4),self.frames % 256,dtype=np.uint16 if bits == 16 else np.uint8).tobytes(),4,3,4*(bits//8),
                                   frame_number=self.frames, timestamp_ns=self.frames*10000000,
                                   captured_at_ns=time.monotonic_ns())
            kw['on_frame'](self.frames)
        kw['on_stage']('processing')
        result = writer.close()
        metadata = kw['output_path'].with_name(kw['output_path'].stem+'_build_params.json')
        metadata.write_text(json.dumps(dict(hyper_device_params={},capture_settings=dict(bits_per_pixel=bits, pixel_layout=result.pixel_layout, frame_count=result.frame_count))))
        return result, metadata


@pytest.fixture
def rig(tmp_path):
    fw = ScanFirmware()
    head = ZifonService(serial_factory=lambda _:fw, port_provider=lambda:[dict(device='COM_TEST')])
    head.connect('COM_TEST'); wait_for(lambda:head.status()['can_control'])
    camera = Camera()
    manager = SimpleNamespace(is_connected=True,_lock=threading.Lock(),_session=camera,_alive=lambda:True,
                              _resolve_mode_unlocked=lambda mode:mode,_recover_session_unlocked=lambda:None)
    recorder = RecordingController(manager,tmp_path,tmp_path/'calibration',zifon=head)
    fw.before_move = lambda: camera.frames > 0
    yield recorder,head,fw,camera
    fw.fail_stop = False
    if head.status()['fault']: head.confirm_head_off()
    recorder.finish();head.disconnect()


def config(recording_format='raw', **scan):
    return RecordingConfig(exposure_us=100,pixel_format='mono16',recording_format=recording_format,output_name='scan',calibration_profile='default',
                           zifon_scan=dict(direction='right',speed=3,angle_deg=5,**scan))


def completed(recorder, recording_id):
    wait_for(lambda: recorder.get_status(recording_id).status not in {'recording','processing'},timeout=5)
    return recorder.get_status(recording_id)


@pytest.mark.parametrize('recording_format,bits', [('raw',16), ('mkv',16), ('avi',8), ('avi',16)])
def test_camera_ready_speed_angle_stop_and_filtered_cube_source(rig, recording_format, bits):
    if recording_format == 'mkv' and not _resolve_ffmpeg():
        pytest.skip("FFmpeg unavailable")
    recorder,head,fw,camera = rig
    cfg = config(recording_format)
    cfg.pixel_format = f'mono{bits}'
    started = recorder.start(cfg)
    state = completed(recorder,started.recording_id)
    assert state.status == 'completed' and state.zifon_scan['result'] == 'completed', state
    assert fw.start_checks == [True]
    assert fw.commands.index('SPEED H 3') < fw.commands.index('SCAN RIGHT 50 3')
    assert state.zifon_scan['stop_confirmed'] and not head.status()['may_be_moving']
    metadata = json.loads(Path(state.metadata_path).read_text())
    settings = metadata['capture_settings']
    assert settings['motion_interval_ns']['start'] < settings['motion_interval_ns']['end']
    path = Path(state.file_path)
    read_frames = _raw_frames if recording_format == 'raw' else _video_frames
    kept = list(read_frames(path, settings))
    assert 0 < len(kept) < state.frame_count
    assert kept[0][0].dtype == (np.uint16 if bits == 16 else np.uint8)
    assert head.status()['reserved_by'] is None
    assert Path(state.zifon_scan['telemetry_path']).read_text()
    if recording_format in {'mkv','avi'}:
        (mkv_frame_metadata_path(path) if recording_format == 'mkv' else avi_frame_metadata_path(path)).unlink()
        with pytest.raises(ValueError, match=r"\.(?:mkv|avi)\.frames"):
            list(read_frames(path, settings))


@pytest.mark.parametrize('external',[False,True])
def test_stop_and_head_stop_cancel_the_entire_scan(rig,external):
    recorder,head,fw,camera = rig
    fw.scan_hang = True
    started = recorder.start(config())
    wait_for(lambda: fw.scan is not None)
    assert head.status()['reserved_by'] == started.recording_id
    for action,value in [('left',1),('speed_h',8),('set_a',1)]:
        with pytest.raises(RuntimeError,match='занята'):head.submit(action,value)
    if external: head.stop()
    else: recorder.stop(started.recording_id)
    state = completed(recorder,started.recording_id)
    assert state.zifon_scan['result'] == 'cancelled' and state.zifon_scan['stop_confirmed']
    assert not head.status()['may_be_moving'] and head.status()['reserved_by'] is None


def test_camera_failure_stops_head_and_marks_failure(rig):
    recorder,head,fw,camera = rig
    fw.scan_hang = True
    started = recorder.start(config());wait_for(lambda:fw.scan is not None)
    camera.fail = True
    state = completed(recorder,started.recording_id)
    assert state.status == 'failed' and 'camera unplugged' in state.error
    assert 'STOP' in fw.commands and not head.status()['may_be_moving']


def test_no_frames_never_moves_and_cancel_preparing(rig):
    recorder,head,fw,camera = rig
    camera.deliver = False
    started = recorder.start(config());time.sleep(.1)
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)
    recorder.stop(started.recording_id)
    assert head.status()['reserved_by'] is None
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)


def test_speed_failure_never_starts_motion(rig):
    recorder,head,fw,camera = rig
    fw.speed_ok = False
    state = completed(recorder,recorder.start(config()).recording_id)
    assert state.status == 'failed'
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)
    assert head.status()['reserved_by'] is None


def test_frame_stall_stops_motion(rig):
    recorder,head,fw,camera = rig
    fw.scan_hang = True
    started = recorder.start(config());wait_for(lambda:fw.scan is not None)
    camera.deliver = False
    state = completed(recorder,started.recording_id)
    assert state.status == 'failed' and 'новые кадры' in state.error
    assert not head.status()['may_be_moving']


def test_unconfirmed_stop_preserves_fault_after_camera_finalizes(rig):
    recorder,head,fw,camera = rig
    fw.scan_hang = fw.fail_stop = True
    started = recorder.start(config());wait_for(lambda:fw.scan is not None)
    head.stop()
    state = completed(recorder,started.recording_id)
    assert state.status == 'failed' and not state.zifon_scan['stop_confirmed']
    assert head.status()['fault'] and head.status()['may_be_moving']
    head.confirm_head_off()


def test_old_firmware_rejected_before_recording(rig):
    recorder,head,fw,camera = rig
    head._parse('CAPS live=1 version=4.7-dev vertical=1 points=1 experimental=1')
    with pytest.raises(RuntimeError,match='v4.8'):recorder.start(config())
    assert camera.frames == 0


def test_recording_api_owns_both_services(rig):
    import asyncio
    from fastapi.testclient import TestClient
    from services.web_api.app import create_app
    recorder,head,fw,camera = rig
    fw.scan_hang = True
    async def start(body):return recorder.start(body)
    async def stop(recording_id):return await asyncio.to_thread(recorder.stop,recording_id)
    async def status(recording_id):return recorder.get_status(recording_id)
    app=create_app();app.state.zifon_service=head
    app.state.capture_service=SimpleNamespace(start_recording=start,stop_recording=stop,get_recording_status=status)
    browser=TestClient(app)
    response=browser.post('/api/v1/recording/start',json=config().model_dump())
    assert response.status_code == 202
    recording_id=response.json()['recording_id']
    wait_for(lambda:fw.scan is not None)
    assert browser.post('/api/v1/zifon/move',json=dict(direction='left',seconds=1)).status_code == 409
    result=browser.post(f'/api/v1/recording/{recording_id}/stop')
    assert result.status_code == 200 and result.json()['zifon_scan']['result'] == 'cancelled'
    assert browser.post('/api/v1/recording/start',json={**config().model_dump(),'max_duration_s':2}).status_code == 422


def test_usb_loss_marks_scan_failed_and_preserves_head_fault(rig):
    recorder,head,fw,camera = rig
    fw.scan_hang = True
    started=recorder.start(config());wait_for(lambda:fw.scan is not None)
    fw.unplugged=True
    state=completed(recorder,started.recording_id)
    assert state.status=='failed' and not state.zifon_scan['stop_confirmed']
    assert head.status()['fault'] and head.status()['may_be_moving']
    head.confirm_head_off()


def test_zero_crossing_rejected_before_camera_starts(rig):
    recorder,head,fw,camera = rig
    fw.h = 7000
    wait_for(lambda: head.status()['h'] > 330)
    request=config().model_copy(update={'zifon_scan': config().zifon_scan.model_copy(update={'angle_deg':180})})
    with pytest.raises(ValueError,match='0/360'):recorder.start(request)
    assert camera.frames == 0 and head.status()['reserved_by'] is None


@pytest.mark.parametrize('body',[
    dict(speed=True,angle_deg=5),dict(speed=0,angle_deg=5),dict(speed=3,angle_deg=float('nan')),
    dict(speed=3,angle_deg=.1),dict(speed=3,angle_deg=180.1),dict(speed=3,angle_deg=3.14),
])
def test_scan_input_validation(body):
    with pytest.raises(ValueError):RecordingConfig(exposure_us=100,recording_format='raw',zifon_scan=body)


def test_timer_rejected_for_sync():
    for args in [dict(recording_format=fmt,max_duration_s=5) for fmt in ('raw','mkv','avi')]:
        with pytest.raises(ValueError):RecordingConfig(exposure_us=100,zifon_scan=dict(speed=3,angle_deg=5),**args)


def test_real_firmware_scan_automaton(tmp_path):
    compiler=shutil.which('clang++') or shutil.which('g++')
    if not compiler:pytest.skip('C++ compiler required')
    root=Path(__file__).resolve().parents[1];binary=tmp_path/'scan'
    subprocess.run([compiler,'-std=c++11','-Wall','-Wextra','-Werror',str(root/'tests/firmware_angle_scan.cpp'),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_dark_file_does_not_inherit_scan_time_window(tmp_path):
    from services.hsi.builder import BuilderParams
    from services.hsi.service import _apply_dark_current
    path=tmp_path/'dark.raw'
    writer=RawStreamWriter(path,4,3,16,60,100)
    writer.write_frame_raw(np.full((3,4),10,dtype=np.uint16).tobytes(),4,3,8)
    writer.close()
    cube=SimpleNamespace(data=np.full((2,4,3),100,dtype=np.uint16))
    params=BuilderParams(capture_settings=dict(bits_per_pixel=16,zifon_scan={},motion_interval_ns=dict(start=100,end=200)))
    _apply_dark_current(cube,path,params)
    assert np.all(cube.data == 90)


def test_center_and_edges_without_camera_recording(rig):
    recorder,head,fw,camera = rig
    center=head.save_center()['center']
    assert center['h'] == head.status()['h']
    for side,sign in [('left',-1),('right',1),('center',0)]:
        begin = len(fw.commands)
        head.check_position(side,4,2)
        wait_for(lambda:head.status()['reserved_by'] is None)
        assert abs(head.status()['h']-(center['h']+sign*2)) <= 1
        assert head.status()['error'] is None
        assert 'SPEED H 6' in fw.commands[begin:]
        assert all(cmd.split()[-1] == '6' for cmd in fw.commands[begin:] if cmd.startswith('SCAN '))
    assert camera.frames == 0
    assert all(check is False for check in fw.start_checks)


@pytest.mark.parametrize('legacy_speed', [None, 2])
def test_position_api_uses_h6_with_omitted_or_legacy_speed(rig, legacy_speed):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from services.web_api.routers.zifon import router
    recorder, head, fw, camera = rig
    head.save_center()
    app = FastAPI()
    app.state.zifon_service = head
    app.include_router(router, prefix='/api/v1/zifon')
    payload = dict(side='left', angle_deg=4)
    if legacy_speed is not None:
        payload['speed'] = legacy_speed
    response = TestClient(app).post('/api/v1/zifon/position', json=payload)
    assert response.status_code == 202, response.text
    wait_for(lambda: head.status()['reserved_by'] is None)
    assert 'SPEED H 6' in fw.commands
    assert any(cmd.startswith('SCAN LEFT ') and cmd.endswith(' 6') for cmd in fw.commands)
    assert camera.frames == 0


def test_positioning_cancel_and_manual_lock(rig):
    recorder,head,fw,camera=rig
    head.save_center();fw.scan_hang=True
    head.check_position('left',4,2)
    wait_for(lambda:fw.scan is not None)
    with pytest.raises(RuntimeError):head.save_center()
    with pytest.raises(RuntimeError):head.submit('right',1)
    head.stop();wait_for(lambda:head.status()['reserved_by'] is None)
    assert not head.status()['may_be_moving']
    assert camera.frames == 0


def test_centered_recording_positions_then_scans(rig):
    recorder,head,fw,camera=rig
    center=head.save_center()['center']['h']
    request=config()
    request.zifon_scan=request.zifon_scan.model_copy(update={'angle_deg':4,'center_h':center})
    result=completed(recorder,recorder.start(request).recording_id)
    assert result.status == 'completed', result
    movements=[cmd for cmd in fw.commands if cmd.startswith('SCAN ')]
    assert len(movements)==2 and movements[0].startswith('SCAN LEFT ') and movements[1].startswith('SCAN RIGHT ')
    assert movements[0].endswith(' 6') and movements[1].endswith(' 3')
    assert fw.commands.index('SPEED H 6') < fw.commands.index(movements[0]) < fw.commands.index('SPEED H 3') < fw.commands.index(movements[1])
    assert fw.start_checks == [False, True]
    assert abs(head.status()['h']-(center+2)) <= 1
    assert result.zifon_scan['center_h']==center
    assert result.zifon_scan['target_h']==center+2


def test_center_session_tilt_and_wrap_guards(rig):
    recorder,head,fw,camera=rig
    with pytest.raises(RuntimeError):head.check_position('left',4,2)
    center=head.save_center()['center']['h']
    with pytest.raises(ValueError):head.validate_center(center,180*2)
    head._update(v=head.status()['v']+1)
    with pytest.raises(RuntimeError,match='Наклон'):head.validate_center(center,4)


def test_center_api_and_cancel_prevents_late_owned_motion(rig):
    from fastapi.testclient import TestClient
    from services.web_api.app import create_app
    recorder,head,fw,camera=rig
    app=create_app();app.state.zifon_service=head
    client=TestClient(app)
    assert client.post('/api/v1/zifon/center').status_code == 200
    assert client.post('/api/v1/zifon/position',json=dict(side='invalid',angle_deg=4,speed=2)).status_code == 422
    cancel=threading.Event()
    head.reserve_scan('test_owner',cancel,'left',4)
    head.stop()
    with pytest.raises(RuntimeError,match='отменена'):
        head.submit('scan_left',40,owner='test_owner')
    head.release_scan('test_owner')
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)


@pytest.mark.parametrize('angle',[.5,1,2.1])
def test_center_angle_resolution_validation(angle):
    from shared.schemas.recording import ZifonScanConfig
    with pytest.raises(ValueError):ZifonScanConfig(speed=3,angle_deg=angle,center_h=100)


def test_scan_direction_is_right_only():
    from shared.schemas.recording import ZifonScanConfig
    with pytest.raises(ValueError):ZifonScanConfig(direction='left',speed=3,angle_deg=4)
    assert ZifonScanConfig(speed=3,angle_deg=4).direction == 'right'


def test_cancel_left_return_never_starts_camera(rig):
    recorder,head,fw,camera=rig
    center=head.save_center()['center']['h']
    request=config()
    request.zifon_scan=request.zifon_scan.model_copy(update={'angle_deg':4,'center_h':center})
    fw.scan_hang=True
    started=recorder.start(request)
    wait_for(lambda:fw.scan is not None)
    assert camera.frames == 0 and fw.h_speed == 6
    recorder.stop(started.recording_id)
    state=completed(recorder,started.recording_id)
    assert state.zifon_scan['result']=='cancelled'
    assert camera.frames == 0
    assert not any(cmd.startswith('SCAN RIGHT ') for cmd in fw.commands)


def test_failed_capture_speed_after_left_return_never_starts_camera(rig):
    recorder,head,fw,camera=rig
    center=head.save_center()['center']['h']
    request=config()
    request.zifon_scan=request.zifon_scan.model_copy(update={'angle_deg':4,'center_h':center})
    original=fw.finish_scan
    def finish_return(reason):
        original(reason)
        fw.speed_ok=False
    fw.finish_scan=finish_return
    state=completed(recorder,recorder.start(request).recording_id)
    assert state.status=='failed' and camera.frames==0
    assert 'SPEED H 6' in fw.commands and 'SPEED H 3' in fw.commands
    assert not any(cmd.startswith('SCAN RIGHT ') for cmd in fw.commands)
