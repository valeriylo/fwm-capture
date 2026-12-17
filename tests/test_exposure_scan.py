"""Three-pass metering with synthetic pixels and a serial firmware emulator."""
import asyncio
import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from services.capture.exposure_meter import ExposureMeter, has_clipping, recommend, select_safe_pass, verified
from services.capture.exposure_scan import ExposureScanController
from services.capture.preview import _RawFrameSettings, _RawPreviewFrame
from services.capture.service import CaptureService
from services.dark_current.acquisition import DarkCurrentController
from services.dark_current.store import DarkCurrentStore
from services.zifon.service import ZifonService
from shared.schemas.camera import CameraProperty
from shared.schemas.exposure_scan import ExposureScanRequest
from tis_camera.binning import SensorBinning
from test_dark_current_acquisition import FakeManager, NativePreview
from test_zifon import wait_for
from test_zifon_scan import ScanFirmware


def sample(data, number=1):
    return _RawPreviewFrame(data, number, number*.02, 'now', 1,
                            _RawFrameSettings('256x6@60', 'mono8' if data.dtype == np.uint8 else 'mono16', SensorBinning.default(), None, 100, 0))


def test_native_msb_clipping_and_narrow_spectral_highlight_are_not_pooled_away():
    data = np.full((128, 256), 1000, dtype=np.uint16)
    data[72] = 65520  # 12-bit data in MSBs never equals uint16.max.
    meter = ExposureMeter(0, 128)
    meter.add(sample(data), 80)
    stats = meter.result()
    assert stats['maximum'] == 65520 and stats['bright_fraction'] > .99
    assert stats['p99'] == 1000
    assert 0 < stats['near_clipped_fraction'] < .01
    assert stats['worst_row_near_clipped_fraction'] == 1
    assert not verified(stats)
    assert recommend(stats, 1000, 0, (5, 10000), (0, 24), 8000)['exposure_us'] == 500


def test_single_clipped_pixel_forces_reduction_but_pixels_outside_roi_do_not():
    data = np.full((8, 256), 30000, dtype=np.uint16)
    data[0] = 65520
    data[4, 20] = 65520
    meter = ExposureMeter(2, 7)
    meter.add(sample(data), 80)
    stats = meter.result()
    assert stats['bright'] == 65520 and stats['maximum'] == 65520
    assert has_clipping(stats) and not verified(stats)
    clipped = recommend(stats, 1000, 12, (5, 10000), (0, 24), 8000)
    assert clipped['exposure_us'] == 500 and clipped['gain_db'] == 12
    data[4, 20] = 30000
    meter = ExposureMeter(2, 7)
    meter.add(sample(data), 80)
    stats = meter.result()
    assert not has_clipping(stats) and stats['maximum'] == 30000
    assert recommend(stats, 1000, 12, (5, 10000), (0, 24), 8000)['gain_db'] == 12
    constrained = recommend(stats, 8000, 12, (5, 10000), (0, 24), 4000)
    assert constrained['exposure_us'] == 4000 and constrained['gain_db'] > 12


def test_dark_scene_raises_exposure_above_old_fps_cap_without_gain_above_preference():
    stats = dict(bright_fraction=.1, full_scale=255, worst_row_near_clipped_fraction=0)
    values = recommend(stats, 15000, 20, (20, 4e6), (0, 48), 200000)
    assert values['exposure_us'] == 120000 and values['gain_db'] == 20
    fixed = recommend(stats, 15000, 20, (20, 4e6), (0, 48), 8333, preferred_gain=(10, 15))
    assert fixed['gain_db'] == 15
    assert fixed['exposure_us'] == 8333
    assert not verified(dict(stats, bright_fraction=.75))
    assert verified(dict(stats, bright_fraction=.85))
    assert not verified(dict(stats, bright_fraction=.93))


def test_recommendation_never_exceeds_half_second_even_with_larger_external_caps():
    stats = dict(bright_fraction=.01, full_scale=65535, worst_row_near_clipped_fraction=0)
    values = recommend(stats, 1e6, 20, (20, 4e6), (0, 48), 4e6)
    assert values['exposure_us'] == 500000
    assert values['gain_db'] <= 20


@pytest.mark.parametrize('dtype,ceiling', [(np.uint8,255), (np.uint8,253), (np.uint16,65520)])
def test_one_saturated_sample_is_never_hidden_by_percentiles_or_rounded_percentages(dtype, ceiling):
    limit = np.iinfo(dtype).max
    data = np.full((128,256),round(.85*limit),dtype=dtype)
    data[64,10] = ceiling
    meter = ExposureMeter(0,128)
    meter.add(sample(data),80)
    stats = meter.result()
    assert .8 < stats['p99']/limit < .9  # Almost all pixels look good; one clips.
    assert stats['bright_fraction'] > .99
    assert stats['near_clipped_pixels'] == 1
    assert stats['near_clipped_fraction'] < .0001
    assert not verified(stats)
    reduced = recommend(stats,1000,10,(5,4e6),(0,48),500000)
    assert reduced['exposure_us'] == 500 and reduced['gain_db'] <= 10
    constrained = recommend(stats,1000,10,(5,4e6),(0,48),100)
    assert constrained['exposure_us'] == 100 and constrained['gain_db'] <= 10


def test_sparse_clipping_from_real_report_reduces_instead_of_increasing_sensitivity():
    stats = dict(bright_fraction=.16862745098, maximum=255, full_scale=255,
                 near_clipped_fraction=8.41864224137931e-6, worst_row_near_clipped_fraction=.0009765625)
    adjusted = recommend(stats,445028,8.6,(20,4e6),(0,48),500000)
    assert adjusted['exposure_us'] == 222514
    assert adjusted['gain_db'] <= 8.6
    assert not verified(stats)


def measured_pass(index, exposure, maximum):
    return dict(pass_index=index, settings=dict(exposure_us=exposure,gain_db=10),
                maximum=maximum,full_scale=255,bright_fraction=.85,
                near_clipped_pixels=int(maximum>=253))


def test_fallback_uses_a_previously_measured_unsaturated_pair_and_never_a_known_clipped_pair():
    first, second, third = measured_pass(1,100,180), measured_pass(2,200,217), measured_pass(3,300,255)
    assert select_safe_pass([first,second,third]) is second
    assert verified(second) and not verified(third)
    third['settings'] = second['settings'].copy()
    assert select_safe_pass([first,second,third]) is first
    assert select_safe_pass([first,second,third],exposure_cap=50) is None
    assert select_safe_pass([measured_pass(1,100,255),measured_pass(2,50,255),measured_pass(3,25,255)]) is None


def test_requested_gain_band_cannot_be_reversed_or_have_no_camera_overlap(rig):
    controller, manager, preview, head, fw = rig
    with pytest.raises(ValueError):
        request(head, gain_min_db=21, gain_max_db=20)
    with pytest.raises(ValueError, match='диапазон Gain'):
        controller.start(request(head, gain_min_db=15, gain_max_db=20))
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)


def test_all_passes_obey_gain_band_even_when_starting_from_previous_gain_48(rig):
    controller, manager, preview, head, fw = rig
    manager.get_properties = lambda: [CameraProperty(id=name, type='float', value=manager.properties.values[name], min=lo, max=hi)
                                    for name,lo,hi in [('ExposureTime',5,2e6),('Gain',0,48)]]
    controller.start(request(head, gain_db=48, gain_min_db=2, gain_max_db=5))
    state = done(controller)
    assert state['status'] == 'completed', state
    assert all(2 <= p['settings']['gain_db'] <= 5 for p in state['passes'])
    assert state['request']['gain_max_db'] == 5
    assert len(state['head_actions']) == 4


class MeterPreview(NativePreview):
    def __init__(self, manager, head):
        super().__init__(manager)
        self.head = head
        self.forced_dark = False
        self.signal_multiplier = 1
        self.real_cadence = False
        self.saturated_streams = set()
        self.native_streams = 0
        self.observed_epoch = None

    def _publish_raw_sample(self, data, width, height, pitch, pixel_format, settings, epoch, timestamp=None):
        scale = 65520 if pixel_format == 'mono16' else 255
        # Brighter scene towards the right; signal is proportional to E*10^(G/20).
        h = self.head.status()['h']
        illumination = .7 + (h-94)/10
        fraction = settings.exposure_us/2000 * 10**(settings.gain_db/20) * illumination * self.signal_multiplier
        value = 0 if self.forced_dark else min(scale, max(0, round(scale*fraction)))
        dtype = np.uint16 if pixel_format == 'mono16' else np.uint8
        frame = np.full((height, width), value, dtype=dtype)
        if not settings.encode_jpeg:
            if epoch != self.observed_epoch:
                self.native_streams += 1
                self.observed_epoch = epoch
            if self.native_streams in self.saturated_streams:
                frame[height//2, 0] = scale
        if self.real_cadence:
            self._manager.properties.values['AcquisitionFrameRate'] = min(60, 1e6/settings.exposure_us)
        super()._publish_raw_sample(frame.tobytes(), width, height, width*frame.dtype.itemsize,
                                   pixel_format, settings, epoch, timestamp)
        if self.real_cadence:
            self._stop.wait(settings.exposure_us/1e6)


@pytest.fixture
def rig(tmp_path):
    fw = ScanFirmware()
    head = ZifonService(serial_factory=lambda _:fw, port_provider=lambda:[dict(device='COM_TEST')])
    head.connect('COM_TEST'); wait_for(lambda: head.status()['can_control'])
    head.save_center()
    manager = FakeManager()
    manager.get_properties = lambda: [CameraProperty(id=name, type='float', value=manager.properties.values[name],
                                                     min=lo, max=hi) for name, lo, hi in
                                     [('ExposureTime', 5, 2e6), ('Gain', 0, 12)]]
    def set_properties(values):
        manager.properties.values.update(values)
        return manager.get_properties()
    manager.set_properties = set_properties
    preview = MeterPreview(manager, head)
    recording = SimpleNamespace(is_recording=lambda:False)
    dark = DarkCurrentController(manager, preview, recording, DarkCurrentStore(tmp_path/'dark'))
    controller = ExposureScanController(manager, preview, recording, dark, head, tmp_path/'reports')
    yield controller, manager, preview, head, fw
    fw.fail_stop = False
    controller.finish()
    preview.stop()
    if head.status()['fault']: head.confirm_head_off()
    head.disconnect()


def request(head, **changes):
    values = dict(scan=dict(speed=3, angle_deg=5., center_h=head.status()['center']['h']),
                  mode='8x6@60', binning=dict(horizontal=1, vertical=1), pixel_format='mono16',
                  exposure_us=333., gain_db=3., y_start=1, y_end=5)
    values.update(changes)
    return ExposureScanRequest(**values)


def done(controller):
    wait_for(lambda: controller.active() is None, timeout=10)
    return controller.status()


def test_half_second_limit_applies_to_initial_and_refining_passes_even_with_null_limit(rig):
    controller, manager, preview, head, fw = rig
    assert request(head).max_exposure_us == 500000
    with pytest.raises(ValueError):
        request(head, max_exposure_us=500001)
    preview.signal_multiplier = .00001
    controller.start(request(head, exposure_us=1e6, mode='8x6@1', max_exposure_us=None))
    state = done(controller)
    assert state['status'] == 'completed', state
    assert state['passes'][0]['settings']['exposure_us'] == 500000
    assert all(p['settings']['exposure_us'] <= 500000 for p in state['passes'])
    assert state['exposure_cap_us'] <= 500000 and state['recommended']['exposure_us'] <= 500000


def test_clipped_third_pass_does_not_become_recommendation_or_final_camera_settings(rig):
    controller, manager, preview, head, fw = rig
    preview.saturated_streams = {3}
    controller.start(request(head))
    state = done(controller)
    assert state['status'] == 'completed', state
    assert state['passes'][2]['clipped'] and state['fallback_used']
    assert state['recommended_pass_index'] in (1,2)
    chosen = state['passes'][state['recommended_pass_index']-1]
    assert not chosen['clipped'] and chosen['maximum'] < chosen['near_clip_threshold']
    assert state['recommended'] == chosen['settings']
    assert manager.properties.values['ExposureTime'] == chosen['settings']['exposure_us']
    assert state['verified'] == verified(chosen)
    assert any('третьего прохода не принята' in w for w in state['warnings'])


def test_no_recommendation_if_all_three_passes_have_a_saturated_pixel(rig):
    controller, manager, preview, head, fw = rig
    original = manager.properties.values.copy()
    preview.saturated_streams = {1,2,3}
    controller.start(request(head))
    state = done(controller)
    assert state['status'] == 'failed' and state['recommended'] is None and not state['verified'], state
    assert state['restored'] and manager.properties.values == original
    assert len(state['passes']) == 3 and all(p['clipped'] for p in state['passes'])
    assert 'Рекомендация не сформирована' in state['error']


def test_camera_readback_above_half_second_is_rejected_before_metering_motion(rig):
    controller, manager, preview, head, fw = rig
    original = manager.properties.values.copy()
    preview.round_exposure = lambda _:500001
    controller.start(request(head))
    state = done(controller)
    assert state['status'] == 'failed' and '500000' in state['error']
    assert state['restored'] and manager.properties.values == original
    assert not any(command.startswith('SCAN RIGHT') for command in fw.commands)


def test_three_passes_alternate_without_empty_returns_and_apply_only_tested_pair(rig):
    controller, manager, preview, head, fw = rig
    before = manager.properties.values.copy()
    controller.start(request(head))
    state = done(controller)
    assert state['status'] == 'completed', state
    assert state['verified'] and not state['restored']
    assert [p['direction'] for p in state['passes']] == ['right', 'left', 'right']
    moves = [cmd.split()[1] for cmd in fw.commands if cmd.startswith('SCAN ')]
    assert moves == ['LEFT', 'RIGHT', 'LEFT', 'RIGHT']  # One initial position, no empty returns.
    assert fw.commands.count('SPEED H 6') == 1
    assert all(cmd.endswith(' 6') for cmd in fw.commands if cmd.startswith('SCAN '))
    assert state['recommended'] == state['passes'][2]['settings']
    assert manager.properties.values['ExposureTime'] == state['recommended']['exposure_us']
    assert manager.properties.values['Gain'] == state['recommended']['gain_db'] == 3
    assert state['recommended']['exposure_us'] <= state['exposure_cap_us']
    assert manager.properties.values['PixelFormat'] == before['PixelFormat']
    assert head.status()['h'] == pytest.approx(state['right_h'], abs=1)
    assert head.status()['reserved_by'] is None
    report = json.loads(open(state['report_path'], encoding='utf-8').read())
    assert report['status'] == 'completed' and len(report['passes']) == 3
    assert list(controller.reports_dir.iterdir()) == [controller.reports_dir/(state['job_id']+'.json')]
    controller.restore_original(state['job_id'])
    assert manager.properties.values['ExposureTime'] == before['ExposureTime']
    assert manager.properties.values['Gain'] == before['Gain']


def test_low_light_with_long_frame_cadence_uses_exposure_and_stays_below_gain_20(rig):
    controller, manager, preview, head, fw = rig
    manager.get_properties = lambda: [CameraProperty(id=name, type='float', value=manager.properties.values[name], min=lo, max=hi)
                                    for name,lo,hi in [('ExposureTime',5,2e6),('Gain',0,48)]]
    preview.signal_multiplier, preview.real_cadence = .001, True
    write = manager.properties.set_value
    def exposure_dependent_rate(name, value):
        if name == 'AcquisitionFrameRate' and value > 1e6/manager.properties.values['ExposureTime']:
            raise ValueError('frame rate exceeds exposure-dependent limit')
        return write(name, value)
    manager.properties.set_value = exposure_dependent_rate
    scan = dict(speed=3, angle_deg=20., center_h=head.status()['center']['h'])
    controller.start(request(head, scan=scan, exposure_us=15000., gain_db=48.))
    state = done(controller)
    assert state['status'] == 'completed', state
    assert state['recommended']['exposure_us'] > 8333
    assert state['verified'] and .8 <= state['passes'][-1]['bright_fraction'] <= .9
    assert all(p['settings']['gain_db'] <= 20 for p in state['passes'])
    assert any('FPS будет ниже' in warning for warning in state['warnings'])


@pytest.mark.parametrize('external', [False, True])
def test_cancel_restores_camera_and_releases_both_resources(rig, external):
    controller, manager, preview, head, fw = rig
    before = manager.properties.values.copy()
    fw.scan_hang = True
    controller.start(request(head))
    wait_for(lambda: head.status()['may_be_moving'])
    if external:
        head.stop()
    else:
        controller.cancel()
    state = done(controller)
    assert state['status'] == 'cancelled' and state['restored'], state
    assert manager.properties.values == before
    assert head.status()['reserved_by'] is None and not head.status()['may_be_moving']
    with controller.camera_operation(), controller.dark_current.camera_operation():
        pass


def test_camera_and_head_mutations_cannot_race_job_or_pending_camera_operation(rig):
    controller, manager, preview, head, fw = rig
    with controller.camera_operation(), pytest.raises(RuntimeError, match='занята'):
        controller.start(request(head))
    fw.scan_hang = True
    controller.start(request(head))
    with pytest.raises(RuntimeError, match='быстрым'):
        with controller.camera_operation():
            pass
    with pytest.raises(RuntimeError, match='занята'):
        controller.dark_current.plan({})
    with pytest.raises(RuntimeError):
        head.submit('right', 1)
    controller.cancel()
    assert done(controller)['status'] == 'cancelled'


def test_unconfirmed_speed_does_not_start_scan_and_rolls_back(rig):
    controller, manager, preview, head, fw = rig
    before = manager.properties.values.copy()
    fw.speed_ok = False
    controller.start(request(head))
    state = done(controller)
    assert state['status'] == 'failed' and state['restored'], state
    assert 'скорост' in state['error'].lower()
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)
    assert manager.properties.values == before


def test_dark_scene_is_not_falsely_reported_as_verified(rig):
    controller, manager, preview, head, fw = rig
    preview.forced_dark = True
    controller.start(request(head, max_exposure_us=1000))
    state = done(controller)
    assert state['status'] == 'completed' and not state['verified'], state
    assert state['recommended'] == state['passes'][2]['settings']
    assert state['recommended']['exposure_us'] <= 1000
    assert any('не достигнута' in warning for warning in state['warnings'])


def test_capture_service_guard_also_protects_calibration_and_recording(rig):
    controller, manager, preview, head, fw = rig
    service = CaptureService.__new__(CaptureService)
    service._exposure_scan, service._dark_current = controller, controller.dark_current
    fw.scan_hang = True
    controller.start(request(head))
    async def run():
        with pytest.raises(RuntimeError, match='быстрым'):
            await service.set_properties({'Gain': 0})
        with pytest.raises(RuntimeError, match='быстрым'):
            await service.start_preview()
        with pytest.raises(RuntimeError, match='быстрым'):
            await service.sample_calibration({})
    asyncio.run(run())
    controller.cancel()
    done(controller)


@pytest.mark.parametrize("cancel_before_release", [False, True])
def test_scan_waits_for_preview_stop_guard_without_blocking_executor(rig, cancel_before_release):
    from concurrent.futures import ThreadPoolExecutor

    controller, manager, preview, head, fw = rig
    service = CaptureService.__new__(CaptureService)
    service._exposure_scan, service._dark_current = controller, controller.dark_current
    service._preview = preview
    service._executor = ThreadPoolExecutor(max_workers=1)
    fw.scan_hang = True

    async def run():
        stopped = asyncio.Event()
        release_guard = asyncio.Event()
        dispatch = service._run

        async def delayed_completion(func, *args):
            result = await dispatch(func, *args)
            if func == preview.stop:
                stopped.set()
                await release_guard.wait()
            return result

        service._run = delayed_completion
        stopping = asyncio.create_task(service.stop_preview())
        await asyncio.wait_for(stopped.wait(), 2)
        starting = asyncio.create_task(service.start_exposure_scan(request(head)))
        try:
            await asyncio.sleep(.05)
            assert controller.active() is None
            assert not starting.done(), 'Preview shutdown must complete before metering reserves the camera'
            if cancel_before_release:
                starting.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await starting
            release_guard.set()
            await stopping
            if cancel_before_release:
                assert controller.active() is None
                assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)
            else:
                result = await asyncio.wait_for(starting, 2)
                assert result['status'] == 'running'
        finally:
            release_guard.set()
            await asyncio.gather(stopping, starting, return_exceptions=True)

    try:
        asyncio.run(run())
    finally:
        controller.cancel()
        if controller.thread is not None:
            done(controller)
        service._executor.shutdown(wait=True)


def test_scan_start_wait_is_bounded_and_keeps_camera_reservations(rig, monkeypatch):
    controller, manager, preview, head, fw = rig
    service = CaptureService.__new__(CaptureService)
    service._exposure_scan = controller
    monkeypatch.setattr('services.capture.service.EXPOSURE_SCAN_START_WAIT_S', .04)

    async def direct(func, *args):
        return func(*args)

    service._run = direct
    with controller.camera_operation(), pytest.raises(RuntimeError, match='Дождитесь'):
        asyncio.run(service.start_exposure_scan(request(head)))
    assert controller.active() is None
    assert head.status()['reserved_by'] is None
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)


def test_camera_stall_stops_motion_and_restores_settings(rig):
    controller, manager, preview, head, fw = rig
    before = manager.properties.values.copy()
    controller.start(request(head))
    wait_for(lambda: controller.status()['phase'] == 'measuring' and head.status()['may_be_moving'])
    fw.scan_hang = True
    preview.hold.set()
    state = done(controller)
    assert state['status'] == 'failed' and state['restored'], state
    assert 'кадр' in state['error']
    assert manager.properties.values == before
    assert not head.status()['may_be_moving']


def test_fresh_native_frame_after_positioning_does_not_look_like_camera_stall(rig):
    controller, manager, preview, head, fw = rig
    preview.start(mode='8x6@60', exposure_us=333, gain_db=3, encode_jpeg=False)
    preview.wait_native_frame(-1, controller.cancel_event)
    controller.frame_timeout_s = 2
    # Corrected scans validate their map before a possibly retried positioning
    # move. A native frame can wake the caller before the ROI observer runs.
    controller.last_frame_at = time.monotonic() - 4
    controller.meter = ExposureMeter(1, 5)
    controller._check(frames=True)


def test_coverage_cap_keeps_margin_for_telemetry_and_frame_cadence(rig):
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller)
    controller.start(request(head, dark_current_profile=profile))
    state = done(controller)
    assert state['status'] == 'completed', state
    first = state['passes'][0]
    assert state['coverage_exposure_cap_us'] <= first['motion_elapsed_s'] * 1e6 / 8


def test_insufficient_angular_coverage_still_fails_and_keeps_failed_measurement(rig, monkeypatch):
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller)
    original = ExposureMeter.result
    def missed_region(meter):
        stats = original(meter)
        if controller.status()['pass_index'] == 3:
            stats['max_step_deg'] = 4
        return stats
    monkeypatch.setattr(ExposureMeter, 'result', missed_region)
    controller.start(request(head, dark_current_profile=profile))
    state = done(controller)
    assert state['status'] == 'failed' and state['restored'], state
    assert 'покрытие' in state['error']
    assert state['recommended'] is None and len(state['passes']) == 2
    assert state['failed_pass']['pass_index'] == 3
    assert state['failed_pass']['max_step_deg'] == 4
    saved = json.loads(open(state['report_path'], encoding='utf-8').read())
    assert saved['failed_pass'] == state['failed_pass']


def test_late_cancel_during_restoration_keeps_cancelled_report_and_original_values(rig):
    controller, manager, preview, head, fw = rig
    before = manager.properties.values.copy()
    restore = preview.restore_configuration
    cancelled = False
    def late_cancel(*args, **kwargs):
        nonlocal cancelled
        restore(*args, **kwargs)
        if not cancelled:
            cancelled = True
            controller.cancel()
    preview.restore_configuration = late_cancel
    controller.start(request(head))
    state = done(controller)
    assert state['status'] == 'cancelled' and state['restored'], state
    assert manager.properties.values == before
    assert json.loads(open(state['report_path'], encoding='utf-8').read())['status'] == 'cancelled'


@pytest.mark.parametrize('changes', [dict(exposure_us=1), dict(gain_db=100), dict(max_exposure_us=1)])
def test_camera_limits_rejected_before_motion(rig, changes):
    controller, manager, preview, head, fw = rig
    with pytest.raises(ValueError):
        controller.start(request(head, **changes))
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)
    assert head.status()['reserved_by'] is None


def test_exposure_api_validates_roi_and_exposes_job_lifecycle(rig):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from services.web_api.routers.exposure_scan import router
    controller, manager, preview, head, fw = rig
    service = CaptureService.__new__(CaptureService)
    service._exposure_scan = controller
    async def direct(func, *args):
        return func(*args)
    service._run = direct
    app = FastAPI()
    app.state.capture_service = service
    app.include_router(router, prefix='/api/v1/exposure-scan')
    client = TestClient(app)
    payload = request(head).model_dump()
    for patch in [dict(y_end=100), dict(y_start=5), dict(exposure_us=0), dict(max_exposure_us=500001), dict(pixel_format='rgb8'),
                  dict(scan=dict(angle_deg=5, speed=3)),
                  dict(roi=dict(x=-1, y=0, width=8, height=6))]:
        assert client.post('/api/v1/exposure-scan/start', json={**payload, **patch}).status_code == 422
    assert client.get('/api/v1/exposure-scan/status').json() is None
    fw.scan_hang = True
    response = client.post('/api/v1/exposure-scan/start', json=payload)
    assert response.status_code == 202 and response.json()['status'] == 'running'
    assert client.post('/api/v1/exposure-scan/start', json=payload).status_code == 409
    assert client.post('/api/v1/exposure-scan/cancel').json()['status'] == 'cancelling'
    state = done(controller)
    assert client.get('/api/v1/exposure-scan/status').json()['status'] == 'cancelled'
    assert client.post(f"/api/v1/exposure-scan/{state['job_id']}/restore").status_code == 200


@pytest.mark.parametrize('dtype', [np.uint8, np.uint16])
def test_meter_uses_corrected_fractional_signal_and_keeps_raw_saturation_guard(dtype):
    limit = np.iinfo(dtype).max
    value = round(.85*limit)
    raw = np.full((8, 256), value, dtype=dtype)
    raw[0] = limit  # Outside the measured band.
    dark = np.full(raw.shape, value/4 + .25, np.float32)
    original = raw.copy()
    meter = ExposureMeter(2, 7, dark)
    meter.add(sample(raw), 80)
    stats = meter.result()
    assert stats['maximum'] == pytest.approx(value - dark[2, 0])
    assert stats['bright_fraction'] == stats['maximum']/limit
    assert stats['raw_maximum'] == value
    assert not has_clipping(stats)
    adjusted = recommend(stats, 1000, 10, (5, 10000), (0, 20), 10000)
    assert adjusted['exposure_us'] > 1300  # The raw signal would suggest ~1000.
    np.testing.assert_array_equal(raw, original)
    raw[4, 20] = limit if dtype == np.uint8 else 65520
    meter = ExposureMeter(2, 7, np.full(raw.shape, .5*limit, np.float32))
    meter.add(sample(raw), 80)
    clipped = meter.result()
    assert clipped['maximum']/limit < .51 and clipped['near_clipped_pixels'] == 0
    assert clipped['raw_near_clipped_pixels'] == 1 and has_clipping(clipped)
    assert not verified(clipped)
    assert recommend(clipped, 1000, 10, (5, 10000), (0, 20), 10000)['exposure_us'] == 500
    zero = ExposureMeter(2, 7, np.full(raw.shape, limit, np.float32))
    zero.add(sample(np.zeros_like(raw)), 80)
    assert zero.result()['minimum'] == zero.result()['maximum'] == 0


def scan_dark_profile(controller, *, mode='8x6@60', bits=16, exposures=(100, 1000, 5000), gains=(0, 12), offset=0):
    store = controller.dark_current.store
    profile = store.create('Metering', 'FAKE-DARK-ONLY', 'FAKE 8x6', {})
    for exposure in exposures:
        for gain in gains:
            store.add_entry(profile, np.full((6, 8), min((1 << bits)-1, offset + exposure*.25 + gain), np.float32),
                            dict(camera_serial='FAKE-DARK-ONLY', mode=mode, video_width=8, video_height=6,
                                 bits_per_pixel=bits, binning=dict(horizontal=1, vertical=1), sensor_roi=None,
                                 exposure_us=exposure, gain_db=gain), 8)
    store.complete(profile, [])
    return profile


def test_three_passes_relookup_dark_map_for_actual_settings_and_constrain_search(rig):
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller, exposures=(250, 333, 1000), gains=(2, 5))
    store = controller.dark_current.store
    calls = []
    lookup = store.lookup
    def counted(profile_id, capture):
        calls.append(capture.copy())
        return lookup(profile_id, capture)
    store.lookup = counted
    controller.start(request(head, dark_current_profile=profile, gain_min_db=0, gain_max_db=12))
    state = done(controller)
    assert state['status'] == 'completed', state
    assert state['request']['dark_current_profile'] == profile
    assert state['brightness_method'] == 'dark_corrected_roi_absolute_max'
    assert len(calls) == len(state['passes']) == 3
    assert len({p['settings']['exposure_us'] for p in state['passes']}) > 1
    for record, capture in zip(state['passes'], calls):
        assert capture['parameter_readback'] == dict(exposure_us=True, gain_db=True)
        assert capture['exposure_us'] == record['settings']['exposure_us']
        assert 250 <= capture['exposure_us'] <= 1000 and 2 <= capture['gain_db'] <= 5
        assert record['dark_current']['profile_id'] == profile
        assert record['maximum'] < record['raw_maximum']
    saved = json.loads(open(state['report_path'], encoding='utf-8').read())
    assert saved['passes'][2]['dark_current']['entries']


@pytest.mark.parametrize('changes', [dict(mode='8x6@40'), dict(exposures=(600000, 700000)), dict(gains=(15, 20))])
def test_incompatible_dark_profile_rejected_before_head_motion(rig, changes):
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller, **changes)
    with pytest.raises(ValueError, match='[Тт]емнов'):
        controller.start(request(head, dark_current_profile=profile))
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)
    assert head.status()['reserved_by'] is None


def test_missing_dark_map_never_falls_back_to_raw_metering_and_restores_camera(rig, monkeypatch):
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller)
    before = manager.properties.values.copy()
    def missing(*args):
        raise ValueError('Повреждена темновая карта')
    monkeypatch.setattr(controller.dark_current.store, 'lookup', missing)
    controller.start(request(head, dark_current_profile=profile))
    state = done(controller)
    assert state['status'] == 'failed' and state['recommended'] is None
    assert 'Темновой профиль не применён' in state['error']
    assert state['passes'] == [] and state['restored']
    assert not any(cmd.startswith('SCAN ') for cmd in fw.commands)
    assert manager.properties.values == before


def test_deleted_profile_during_pass_stops_metering_and_restores_original_settings(rig):
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller)
    before = manager.properties.values.copy()
    controller.start(request(head, dark_current_profile=profile))
    wait_for(lambda: controller.status()['phase'] == 'measuring' and head.status()['may_be_moving'])
    controller.dark_current.store.delete(profile)
    state = done(controller)
    assert state['status'] == 'failed' and state['recommended'] is None
    assert 'Темновой профиль изменился' in state['error']
    assert not head.status()['may_be_moving'] and state['restored']
    assert manager.properties.values == before


def test_raw_saturation_prevents_recommendation_even_if_all_corrected_passes_are_dark(rig):
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller, offset=35000)
    preview.saturated_streams = {1, 2, 3}
    controller.start(request(head, dark_current_profile=profile))
    state = done(controller)
    assert state['status'] == 'failed' and state['recommended'] is None, state
    assert len(state['passes']) == 3
    assert all(p['maximum']/p['full_scale'] < .5 for p in state['passes'])
    assert all(p['raw_near_clipped_pixels'] > 0 and p['clipped'] for p in state['passes'])


def test_exposure_api_passes_selected_dark_profile_to_metering(rig):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from services.web_api.routers.exposure_scan import router
    controller, manager, preview, head, fw = rig
    profile = scan_dark_profile(controller)
    service = CaptureService.__new__(CaptureService)
    service._exposure_scan = controller
    async def direct(func, *args):
        return func(*args)
    service._run = direct
    app = FastAPI()
    app.state.capture_service = service
    app.include_router(router, prefix='/api/v1/exposure-scan')
    client = TestClient(app)
    payload = request(head, dark_current_profile=profile).model_dump()
    assert client.post('/api/v1/exposure-scan/start', json={**payload, 'dark_current_profile': ''}).status_code == 422
    assert client.post('/api/v1/exposure-scan/start', json={**payload, 'dark_current_profile': 'missing'}).status_code == 422
    response = client.post('/api/v1/exposure-scan/start', json=payload)
    assert response.status_code == 202 and response.json()['request']['dark_current_profile'] == profile
    state = done(controller)
    assert state['status'] == 'completed', state
    assert client.get('/api/v1/exposure-scan/status').json()['passes'][2]['dark_current']['profile_id'] == profile
