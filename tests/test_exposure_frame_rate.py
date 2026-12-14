"""Recover requested cadence after a previous long manual exposure."""
from types import SimpleNamespace

import pytest

from tis_camera import aravis_capture, ic4_backend
from tis_camera.modes import CaptureMode


class ExposureLimitedCamera:
    def __init__(self):
        self.values = dict(ExposureTime=200000., AcquisitionFrameRate=5.)

    def set_value(self, name, value):
        if name == 'AcquisitionFrameRate' and value > 1e6/self.values['ExposureTime']:
            raise ValueError('frame rate exceeds exposure-dependent limit')
        self.values[name] = value

    try_set_value = set_value
    set_float_feature_value = set_value
    set_integer_feature_value = set_value

    def get_value_int(self, name):
        return self.values[name]

    get_integer_feature_value = get_value_int

    def get_integer_feature_bounds(self, name):
        return 0, 2048

    def get_integer_feature_increment(self, name):
        return 1

    def is_feature_available(self, name):
        return False


@pytest.mark.parametrize('backend', ['ic4', 'aravis'])
def test_shortening_exposure_recovers_full_requested_frame_rate(backend, monkeypatch):
    device = ExposureLimitedCamera()
    mode = CaptureMode(2048, 1536, 60)
    if backend == 'aravis':
        camera = SimpleNamespace(stop_acquisition=lambda:None, set_pixel_format_from_string=lambda _:None)
        aravis_capture.apply_capture_settings(camera, device, mode, 1000, 'mono16')
    else:
        names = dict(PIXEL_FORMAT='PixelFormat', BINNING_HORIZONTAL='BinningHorizontal', BINNING_VERTICAL='BinningVertical',
                     OFFSET_AUTO_CENTER='OffsetAutoCenter', OFFSET_X='OffsetX', OFFSET_Y='OffsetY', WIDTH='Width', HEIGHT='Height',
                     EXPOSURE_AUTO='ExposureAuto', EXPOSURE_TIME='ExposureTime', ACQUISITION_FRAME_RATE='AcquisitionFrameRate')
        ic4 = SimpleNamespace(PropId=SimpleNamespace(**names))
        monkeypatch.setattr(ic4_backend, 'resolve_pixel_format', lambda *args:'Mono16')
        ic4_backend.apply_capture_settings(ic4, device, mode, 1000, 'mono16')
    assert device.values['ExposureTime'] == 1000
    assert device.values['AcquisitionFrameRate'] == 60


@pytest.mark.parametrize('backend', ['ic4', 'aravis'])
@pytest.mark.parametrize('ceiling', [40., 60., 119.])
def test_requested_rate_is_limited_after_new_settings_instead_of_leaving_old_rate(backend, ceiling, monkeypatch):
    device = ExposureLimitedCamera()
    device.get_float_feature_bounds = lambda name: (1., min(ceiling, 1e6/device.values['ExposureTime']))
    device.find_float = lambda name: SimpleNamespace(minimum=1., maximum=min(ceiling, 1e6/device.values['ExposureTime']))
    write = device.set_value
    def bounded(name, value):
        if name == 'AcquisitionFrameRate' and value > min(ceiling, 1e6/device.values['ExposureTime']):
            raise ValueError('unsupported cadence')
        return write(name, value)
    device.set_float_feature_value = device.set_value = device.try_set_value = bounded
    mode = CaptureMode(2048, 1536, 120)
    if backend == 'aravis':
        camera = SimpleNamespace(stop_acquisition=lambda:None, set_pixel_format_from_string=lambda _:None)
        aravis_capture.apply_capture_settings(camera, device, mode, 1000, 'mono8')
    else:
        names = dict(PIXEL_FORMAT='PixelFormat', BINNING_HORIZONTAL='BinningHorizontal', BINNING_VERTICAL='BinningVertical',
                     OFFSET_AUTO_CENTER='OffsetAutoCenter', OFFSET_X='OffsetX', OFFSET_Y='OffsetY', WIDTH='Width', HEIGHT='Height',
                     EXPOSURE_AUTO='ExposureAuto', EXPOSURE_TIME='ExposureTime', ACQUISITION_FRAME_RATE='AcquisitionFrameRate')
        ic4 = SimpleNamespace(PropId=SimpleNamespace(**names))
        monkeypatch.setattr(ic4_backend, 'resolve_pixel_format', lambda *args:'Mono8')
        ic4_backend.apply_capture_settings(ic4, device, mode, 1000, 'mono8')
    assert device.values['AcquisitionFrameRate'] == ceiling


@pytest.mark.parametrize('backend', ['ic4', 'aravis'])
def test_frame_rate_write_failure_is_not_silenced(backend, monkeypatch):
    device = ExposureLimitedCamera()
    write = device.set_value
    def broken(name, value):
        if name == 'AcquisitionFrameRate':
            raise OSError('FPS write failed')
        return write(name, value)
    device.set_float_feature_value = device.set_value = device.try_set_value = broken
    with pytest.raises(OSError, match='FPS write failed'):
        if backend == 'aravis':
            camera = SimpleNamespace(stop_acquisition=lambda:None, set_pixel_format_from_string=lambda _:None)
            aravis_capture.apply_capture_settings(camera, device, CaptureMode(2048, 1536, 60), 1000, 'mono8')
        else:
            names = dict(PIXEL_FORMAT='PixelFormat', BINNING_HORIZONTAL='BinningHorizontal', BINNING_VERTICAL='BinningVertical',
                         OFFSET_AUTO_CENTER='OffsetAutoCenter', OFFSET_X='OffsetX', OFFSET_Y='OffsetY', WIDTH='Width', HEIGHT='Height',
                         EXPOSURE_AUTO='ExposureAuto', EXPOSURE_TIME='ExposureTime', ACQUISITION_FRAME_RATE='AcquisitionFrameRate')
            ic4 = SimpleNamespace(PropId=SimpleNamespace(**names))
            monkeypatch.setattr(ic4_backend, 'resolve_pixel_format', lambda *args:'Mono8')
            ic4_backend.apply_capture_settings(ic4, device, CaptureMode(2048, 1536, 60), 1000, 'mono8')
