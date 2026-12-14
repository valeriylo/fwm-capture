from types import SimpleNamespace
import threading

import pytest

from services.capture.recording import RecordingController, _ActiveRecording
from shared.schemas.recording import RecordingConfig
from tis_camera.recording_diagnostics import RecordDiagnostics


def metrics():
    return RecordDiagnostics(backend='test', acquisition='queue', requested_fps=60,
                             actual_fps=30, recording_format='raw', queue_capacity=4,
                             native_pool_size=8, frame_bytes=100)


def test_independent_delivery_writer_rates_and_frozen_capture_clock(monkeypatch):
    current = [10.0]
    monkeypatch.setattr('tis_camera.recording_diagnostics.time.monotonic', lambda: current[0])
    diagnostic = metrics()
    diagnostic.start_capture()
    diagnostic.delivered(10, 0, 10_000_000_000)
    diagnostic.delivered(12, 100_000_000, 10_100_000_000)
    current[0] = 10.2
    diagnostic.written(.02)
    diagnostic.queued(3)
    diagnostic.queued(1)
    first = diagnostic.snapshot()
    assert first['camera_fps'] == pytest.approx(10)
    assert first['device_fps'] == pytest.approx(10)
    assert first['writer_fps'] == pytest.approx(5)
    assert first['frame_number_gaps'] == 1 and first['dropped_frames'] == 1
    assert first['io_queue_peak'] == 3 and first['io_queue_depth'] == 1
    assert first['write_ms_avg'] == pytest.approx(20)
    diagnostic.end_capture()
    diagnostic.finished()
    current[0] = 1000
    assert diagnostic.snapshot() == first


def test_unknown_device_counters_stay_unknown_and_timings_are_bounded():
    diagnostic = metrics()
    diagnostic.start_capture()
    diagnostic.delivered()
    for _ in range(2000):
        diagnostic.written(.001)
    result = diagnostic.snapshot()
    assert result['frame_number_gaps'] is None and result['dropped_frames'] is None
    assert result['device_fps'] is None
    assert result['written_frames'] == 2000 and result['write_sample_count'] == 512
    diagnostic.dropped(1)
    assert diagnostic.snapshot()['dropped_frames'] == 1


def test_device_resets_do_not_invent_gaps_and_warning_snapshot_is_independent():
    diagnostic = metrics()
    diagnostic.delivered(100, 100, 1)
    diagnostic.delivered(1, 1, 2)
    result = diagnostic.snapshot()
    assert result['frame_number_gaps'] == 0 and result['device_fps'] is None
    assert len(result['warnings']) == 1
    result['warnings'].clear()
    assert len(diagnostic.snapshot()['warnings']) == 1


def test_controller_freezes_total_capture_and_processing_times_after_finish(tmp_path, monkeypatch):
    active = _ActiveRecording('one', RecordingConfig(exposure_us=15000), tmp_path/'one.raw',
                              started_at=10, processing_started_at=15, finished_at=17,
                              diagnostics={'capture_elapsed_s': 4.0}, status='completed')
    controller = RecordingController(SimpleNamespace(), tmp_path, tmp_path)
    monkeypatch.setattr('services.capture.recording.time.monotonic', lambda: 1000)
    first = controller._to_status(active)
    assert first.elapsed_s == first.duration_s == 7
    assert first.capture_elapsed_s == 4 and first.processing_elapsed_s == 2
    assert controller._to_status(active) == first


@pytest.mark.parametrize('fail', [False, True])
def test_controller_passes_format_and_diagnostics_and_finishes_thread(tmp_path, fail):
    seen = {}
    class Session:
        def record_scan(self, **kwargs):
            seen.update(kwargs)
            kwargs['on_frame'](3)
            kwargs['on_diagnostics']({'camera_fps': 60, 'writer_fps': 30, 'capture_elapsed_s': .5})
            kwargs['on_stage']('processing')
            if fail:
                raise OSError('disk failure')
            return SimpleNamespace(frame_count=3, path=tmp_path/'one.raw', source_data_type='raw',
                                   diagnostics={'camera_fps': 60, 'capture_elapsed_s': .5}), tmp_path/'one_build_params.json'
    manager = SimpleNamespace(_lock=threading.Lock(), _session=Session(), _alive=lambda: True,
                              _resolve_mode_unlocked=lambda mode: mode, _recover_session_unlocked=lambda: None)
    controller = RecordingController(manager, tmp_path, tmp_path)
    config = RecordingConfig(exposure_us=15000, recording_format='raw')
    active = _ActiveRecording('one', config, tmp_path/'one.raw')
    controller._run_recording(active)
    assert seen['settings'].recording_format == 'raw'
    assert active.finished_at is not None
    assert active.status == ('failed' if fail else 'completed')
    assert active.diagnostics['camera_fps'] == 60
    assert active.frame_count == 3
    if fail:
        assert active.error == 'disk failure'


def test_public_config_preserves_avi_default_and_rejects_unknown_format():
    assert RecordingConfig(exposure_us=15000).recording_format == 'avi'
    with pytest.raises(ValueError):
        RecordingConfig(exposure_us=15000, recording_format='h264')


def test_build_file_catalog_publishes_only_completed_raw_with_build_metadata(tmp_path, monkeypatch):
    import numpy as np
    from services.web_api.routers import files
    from tis_camera.raw_stream import RawStreamWriter

    monkeypatch.setattr(files, 'RECORDINGS_DIR', tmp_path)
    frame = np.arange(12, dtype=np.uint16).reshape(3, 4)
    def write(name, complete=True, build_metadata=True):
        path = tmp_path / f'{name}.raw'
        writer = RawStreamWriter(path, 4, 3, 16, 60, 15000)
        writer.write_frame_raw(frame, 4, 3, frame.strides[0])
        writer.close() if complete else writer.abort()
        if build_metadata:
            (tmp_path / f'{name}_build_params.json').write_text('{}')
        return path
    ready = write('ready')
    write('aborted', complete=False)
    write('unpublished', build_metadata=False)
    (tmp_path / 'invalid.raw').write_bytes(b'broken')
    (tmp_path / 'legacy.avi').touch()
    (tmp_path / 'legacy_frames').mkdir()
    entries = files.list_recording_files(None)['files']
    assert {entry['name'] for entry in entries} == {'ready.raw', 'legacy.avi', 'legacy_frames'}
    raw = next(entry for entry in entries if entry['name'] == 'ready.raw')
    assert raw['path'] == str(ready) and raw['size_bytes'] == ready.stat().st_size


def test_raw_mono16_finalization_keeps_native_source_and_diagnostics(tmp_path):
    import json
    import numpy as np
    from tis_camera.raw_stream import RawStreamWriter
    from tis_camera.scan_settings import ScanCaptureSettings
    from tis_camera.scan_output import finalize_scan_capture_output
    from tis_camera.modes import CaptureMode

    path = tmp_path / 'raw16.raw'
    frame = np.arange(12, dtype=np.uint16).reshape(3, 4)
    writer = RawStreamWriter(path, 4, 3, 16, 60, 15000)
    writer.write_frame_raw(frame, 4, 3, frame.strides[0])
    result = writer.close()
    result.diagnostics = {'camera_fps': 60.0, 'writer_fps': 59.5, 'close_elapsed_s': .25}
    result, metadata = finalize_scan_capture_output(
        result, avi_path=path, settings=ScanCaptureSettings(exposure_us=15000,
        pixel_format='mono16', recording_format='raw'), active_mode=CaptureMode(4, 3, 60),
        calibration_dir=None)
    capture = json.loads(metadata.read_text())['capture_settings']
    assert result.path == path and result.source_data_type == 'raw'
    assert capture['source_video_path'] is None
    assert capture['hsi_source_path'] == str(path) and capture['hsi_source_data_type'] == 'raw'
    assert capture['recording_format'] == 'raw' and capture['bits_per_pixel'] == 16
    assert capture['diagnostics']['camera_fps'] == 60
    assert capture['diagnostics']['actual_format'] == 'raw'
    assert capture['diagnostics']['pixel_layout'] == 'mono16_le'
    assert not (tmp_path / 'raw16_frames').exists()
