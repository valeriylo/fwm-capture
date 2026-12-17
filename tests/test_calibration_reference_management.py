from __future__ import annotations

import copy
import json
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from services.calibration.profiles import list_profiles, save_profile
from services.calibration.service import CalibrationService
from services.web_api.app import create_app


def spectrum(label='Исходный'):
    return {'label': label, 'wavelengths': [400, 700, 1000], 'intensity': [1, 5, 2]}


def fitted(reference):
    return {'roi_y_start': 0, 'roi_y_end': 4, 'wavelengths_nm': [400, 700, 1000],
            'spectral_sampling_rows': [0, 1.5, 3], 'frame_width': 8, 'frame_height': 4,
            'geometry': {'mode': '8x4@60', 'binning': {'horizontal': 1, 'vertical': 1}, 'roi': None},
            'method': 'test', 'provenance': {'reference_objects': [copy.deepcopy(reference)]}}


@pytest.fixture
def service(tmp_path):
    reference_path = tmp_path / 'calib.json'
    reference_path.write_text(json.dumps({'Spectralon': spectrum(), 'red_laser': spectrum('Лазер')}))
    return CalibrationService(reference_path, tmp_path / 'calibration')


@pytest.mark.parametrize('object_id', ['Spectralon', 'custom/id % эталон'])
def test_rename_preserves_spectral_revision_sessions_source_and_restart(service, object_id):
    if object_id != 'Spectralon':
        service.import_references(json.dumps({object_id: spectrum()}).encode(), 'mine.json')
    source = service.reference_path.read_bytes()
    original, revision = service.reference(object_id)
    old_imports = {p.name: p.read_bytes() for p in service._reference_directory().glob('*.json')}
    updated = service.rename_reference(object_id, '  Новое имя  ')
    current = next(item for item in updated['objects'] if item['id'] == object_id)
    assert current['label'] == 'Новое имя'
    assert current['revision'] == original['revision'] and updated['revision'] != revision
    assert current['intensity'] == original['intensity']
    assert service.reference_path.read_bytes() == source
    assert {p.name: p.read_bytes() for p in service._reference_directory().glob('*.json')} == old_imports
    measured = service.add_measurement(object_id, revision, {'settings': {}}, original['revision'])
    assert measured['label'] == 'Новое имя'
    restarted = CalibrationService(service.reference_path, service.calibration_dir)
    assert restarted.references() == updated


def test_delete_builtin_preserves_source_and_saved_profiles_and_allows_empty_catalog(service):
    before = service.reference_path.read_bytes()
    reference, _ = service.reference('Spectralon')
    _, revision = service.reference('Spectralon')
    measured = service.add_measurement('Spectralon', revision, {'settings': {}}, reference['revision'])
    saved = save_profile(service.calibration_dir, 'Сохранённая', fitted(reference))
    service.delete_reference('Spectralon')
    assert measured['measurement_id'] not in service._measurements
    assert [item['id'] for item in service.references()['objects']] == ['red_laser']
    with pytest.raises(KeyError):
        service.reference('Spectralon')
    assert list_profiles(service.calibration_dir)[0]['provenance'] == saved['provenance']
    assert service.delete_reference('red_laser')['objects'] == []
    assert service.reference_path.read_bytes() == before
    assert CalibrationService(service.reference_path, service.calibration_dir).references()['objects'] == []


def test_delete_imported_object_preserves_other_batch_objects_and_reimport_name(service):
    service.import_references(json.dumps({'first': spectrum(), 'second': spectrum('Другой')}).encode(), 'batch.json')
    service.rename_reference('first', 'Переименованный')
    service.delete_reference('first')
    record_path = next(service._reference_directory().glob('*.json'))
    assert json.loads(record_path.read_text(encoding='utf-8'))['objects'] == {'second': spectrum('Другой')}
    service.import_references(json.dumps({'first': spectrum('После загрузки')}).encode(), 'new.json')
    assert service.reference('first')[0]['label'] == 'После загрузки'
    service.delete_reference('second')
    assert not record_path.exists()


def test_deleted_builtin_can_be_replaced_by_import_and_deleted_without_resurrection(service):
    service.rename_reference('Spectralon', 'Старое имя')
    service.delete_reference('Spectralon')
    service.import_references(json.dumps({'Spectralon': spectrum('Новый спектралон')}).encode(), 'replacement.json')
    assert service.reference('Spectralon')[0]['label'] == 'Новый спектралон'
    service.delete_reference('Spectralon')
    with pytest.raises(KeyError):
        service.reference('Spectralon')


@pytest.mark.parametrize('name', ['', ' ', 'bad\x00name', 'x' * 201, 123])
def test_invalid_reference_name_does_not_publish_changes(service, name):
    before = service.references()
    with pytest.raises(ValueError):
        service.rename_reference('Spectralon', name)
    assert service.references() == before
    assert not (service.calibration_dir / '.reference-overrides.json').exists()


def test_write_failure_keeps_reference_catalog_and_cleans_temporary_file(service, monkeypatch):
    before = service.references()
    def fail(*args):
        raise OSError('disk full')
    monkeypatch.setattr('services.calibration.service.os.replace', fail)
    with pytest.raises(OSError, match='disk full'):
        service.rename_reference('Spectralon', 'New')
    assert service.references() == before
    assert not list(service.calibration_dir.glob('.reference-*.tmp'))


def test_override_symlink_is_rejected_without_writing_external_file(service, tmp_path):
    service.calibration_dir.mkdir()
    external = tmp_path / 'external.json'
    external.write_text('{}')
    (service.calibration_dir / '.reference-overrides.json').symlink_to(external)
    with pytest.raises(ValueError, match='ссылкой'):
        service.rename_reference('Spectralon', 'New')
    assert external.read_text() == '{}'


def test_reference_management_routes_handle_unicode_and_slash_ids(service):
    object_id = 'custom/id % эталон'
    service.import_references(json.dumps({object_id: spectrum()}).encode(), 'batch.json')
    app = create_app()
    app.state.calibration_service = service
    browser = TestClient(app)
    path = '/api/v1/calibration/references/' + quote(object_id, safe='')
    response = browser.patch(path, json={'name': 'Переименован'})
    assert response.status_code == 200, response.text
    assert service.reference(object_id)[0]['label'] == 'Переименован'
    assert browser.delete(path).status_code == 200
    assert browser.delete(path).status_code == 404
    assert browser.patch('/api/v1/calibration/references/Spectralon', json={'name': ' '}).status_code == 422


@pytest.mark.parametrize('object_id', ['.', '..', 'custom/id % эталон'])
def test_reference_query_management_preserves_arbitrary_ids(service, object_id):
    service.import_references(json.dumps({object_id: spectrum()}).encode(), 'batch.json')
    app = create_app()
    app.state.calibration_service = service
    browser = TestClient(app)
    path = '/api/v1/calibration/references'
    response = browser.patch(path, params={'object_id': object_id}, json={'name': 'Новое имя'})
    assert response.status_code == 200, response.text
    assert service.reference(object_id)[0]['label'] == 'Новое имя'
    assert browser.delete(path, params={'object_id': object_id}).status_code == 200
    assert browser.delete(path, params={'object_id': object_id}).status_code == 404


def test_profile_management_routes_preserve_metadata_and_reject_active_work(service):
    app = create_app()
    app.state.calibration_service = service
    app.state.capture_service = SimpleNamespace(has_active_recording=lambda: False)
    app.state.hsi_service = SimpleNamespace(has_active_jobs=lambda: False)
    browser = TestClient(app)
    profile = save_profile(service.calibration_dir, 'Original', fitted(service.reference('Spectralon')[0]))
    path = '/api/v1/calibration/profiles/' + profile['name']
    renamed = browser.patch(path, json={'name': 'New'})
    assert renamed.status_code == 200
    assert renamed.json()['name'] == profile['name'] and renamed.json()['result'] == profile['result']
    assert renamed.json()['display_name'] == 'New'
    for service_name, method in [('capture_service', 'has_active_recording'), ('hsi_service', 'has_active_jobs')]:
        current = getattr(app.state, service_name)
        setattr(current, method, lambda: True)
        assert browser.delete(path).status_code == 409
        assert (service.calibration_dir / profile['name']).is_dir()
        setattr(current, method, lambda: False)
    assert browser.delete(path).status_code == 204
    assert browser.delete(path).status_code == 404
    assert browser.delete('/api/v1/calibration/profiles/default').status_code == 422
