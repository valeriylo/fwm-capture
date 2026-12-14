"""Suggested capture names include all on-disk artifacts and protect existing scans."""
import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from services.capture.recording import RecordingController, _ActiveRecording
from services.capture.service import CaptureService
from services.web_api.app import create_app
from shared.schemas.recording import RecordingConfig


def controller(tmp_path):
    return RecordingController(SimpleNamespace(is_connected=True), tmp_path / 'recordings', tmp_path / 'calibration')


def test_empty_directory_name_is_read_only(tmp_path):
    recorder = controller(tmp_path)
    assert recorder.suggest_output_name() == 'scan_001'
    assert not (tmp_path / 'recordings').exists()


def test_next_sequence_includes_partial_files_folders_and_case_variants(tmp_path):
    recorder = controller(tmp_path)
    directory = tmp_path / 'recordings'
    directory.mkdir()
    for name in ['scan_001.avi', 'SCAN_003.raw.json', 'scan_004_build_params.json', 'custom.raw']:
        (directory / name).write_text('existing')
    (directory / 'scan_002_frames').mkdir()
    assert recorder.suggest_output_name() == 'scan_005'
    (directory / 'SCAN_999.raw').write_bytes(b'incomplete')
    assert recorder.suggest_output_name() == 'scan_1000'
    assert (directory / 'SCAN_999.raw').read_bytes() == b'incomplete'


def test_reserved_active_name_is_skipped_before_first_file_exists(tmp_path):
    recorder = controller(tmp_path)
    recorder._active = _ActiveRecording('active', RecordingConfig(exposure_us=100),
                                         tmp_path / 'recordings/scan_042.avi', status='processing')
    assert recorder.suggest_output_name() == 'scan_043'
    recorder._active.status = 'failed'
    assert recorder.suggest_output_name() == 'scan_001'


@pytest.mark.parametrize('format', ['raw', 'avi', 'mkv'])
@pytest.mark.parametrize('artifact', ['SCAN_002.raw', 'scan_002.raw.json', 'scan_002.raw.frames',
                                     'scan_002.avi', 'scan_002.avi.frames', 'scan_002.mp4', 'scan_002.mkv', 'scan_002.mkv.frames',
                                     'scan_002_build_params.json', 'scan_002_frames'])
def test_start_rechecks_all_owned_artifacts_without_overwriting(tmp_path, monkeypatch, format, artifact):
    recorder = controller(tmp_path)
    directory = tmp_path / 'recordings'
    directory.mkdir()
    existing = directory / artifact
    if artifact.endswith('_frames'):
        existing.mkdir()
    else:
        existing.write_bytes(b'keep recording')
    monkeypatch.setattr('threading.Thread.start', lambda _: pytest.fail('Collision must be rejected before capture'))
    with pytest.raises(ValueError, match='уже существует'):
        recorder.start(RecordingConfig(exposure_us=100, recording_format=format, output_name='scan_002'))
    assert existing.is_dir() or existing.read_bytes() == b'keep recording'
    assert recorder._active is None
    assert len(list(directory.iterdir())) == 1


def test_broken_symlink_is_also_an_occupied_name(tmp_path):
    recorder = controller(tmp_path)
    directory = tmp_path / 'recordings'
    directory.mkdir()
    link = directory / 'SCAN_007.raw'
    try:
        link.symlink_to(directory / 'missing-target')
    except OSError:
        pytest.skip('Symlinks unavailable in this environment')
    assert recorder.suggest_output_name() == 'scan_008'
    with pytest.raises(ValueError, match='уже существует'):
        recorder.ensure_output_name_available('scan_007')
    assert link.is_symlink()


def test_rejected_name_does_not_interrupt_preview(tmp_path):
    recorder = controller(tmp_path)
    directory = tmp_path / 'recordings'
    directory.mkdir()
    (directory / 'scan_001.avi').write_bytes(b'existing')
    service = object.__new__(CaptureService)
    service._manager = recorder._manager
    service._recording = recorder
    service._preview = SimpleNamespace(is_active=True, stop=lambda: pytest.fail('Must preserve Preview'))
    with pytest.raises(ValueError, match='уже существует'):
        asyncio.run(service.start_recording(RecordingConfig(exposure_us=100, output_name='scan_001')))
    assert asyncio.run(service.suggest_recording_name()) == 'scan_002'


def test_name_endpoint_precedes_recording_id_route_and_handles_storage_failure(tmp_path):
    recorder = controller(tmp_path)
    service = object.__new__(CaptureService)
    service._recording = recorder
    app = create_app()
    app.state.capture_service = service
    browser = TestClient(app)
    assert browser.get('/api/v1/recording/next-name').json() == {'output_name': 'scan_001'}
    assert not (tmp_path / 'recordings').exists()
    recorder.suggest_output_name = lambda: (_ for _ in ()).throw(OSError('private filesystem details'))
    response = browser.get('/api/v1/recording/next-name')
    assert response.status_code == 503
    assert 'private filesystem details' not in response.text
