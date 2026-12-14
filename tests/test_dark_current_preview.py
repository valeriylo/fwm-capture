"""Corrected preview statistics preserve native samples and detector saturation."""
import io
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from services.capture.preview import PreviewController, _RawFrameSettings, _raw_bytes_to_jpeg
from services.dark_current.store import DarkCurrentStore
from tis_camera.binning import SensorBinning
from test_dark_current_store import _profile


@pytest.mark.parametrize('bits', [8, 16])
def test_display_and_statistics_corrected_while_detector_saturation_remains_visible(bits):
    ceiling = (1 << bits) - 1
    raw = np.full((32, 32), ceiling, dtype=f'uint{bits}')
    original = raw.copy()
    dark = np.full(raw.shape, 55 if bits == 8 else 55 * 256, np.float32)
    stats = {}
    jpeg = _raw_bytes_to_jpeg(raw.tobytes(), 32, 32, 32 * raw.dtype.itemsize,
                             f'mono{bits}', 100, stats, None, dark)
    display = np.array(Image.open(io.BytesIO(jpeg)))
    assert 198 <= float(display.mean()) <= 201
    assert stats['min'] == stats['max'] == float(ceiling - dark[0, 0])
    assert stats['raw_max'] == ceiling and stats['raw_near_clipped_pixels'] == raw.size
    np.testing.assert_array_equal(raw, original)
    raw_jpeg = _raw_bytes_to_jpeg(raw.tobytes(), 32, 32, 32 * raw.dtype.itemsize, f'mono{bits}', 100)
    assert np.array(Image.open(io.BytesIO(raw_jpeg))).min() == 255
    zero = np.zeros_like(raw)
    dark_jpeg = _raw_bytes_to_jpeg(zero.tobytes(), 32, 32, 32 * zero.dtype.itemsize,
                                    f'mono{bits}', 100, None, None, dark)
    assert np.array(Image.open(io.BytesIO(dark_jpeg))).max() == 0


def preview_with_profile(tmp_path, bits=8):
    store = DarkCurrentStore(tmp_path / 'dark')
    profile, pattern, _ = _profile(store, bits=bits)
    manager = SimpleNamespace(get_status=lambda: SimpleNamespace(serial='serial-123'))
    preview = PreviewController(manager)
    preview.configure(mode='4x3@10', pixel_format=f'mono{bits}', exposure_us=999, gain_db=99)
    settings, epoch = preview._current_settings()
    actual = _RawFrameSettings('4x3@10', f'mono{bits}', SensorBinning.from_factors(1, 1), None, 200, 2)
    preview._applied_raw_settings = settings, actual
    preview.set_dark_profile(profile, store)
    return preview, store, profile, pattern, settings, epoch


def test_actual_readback_interpolation_cached_and_native_observer_unchanged(tmp_path):
    preview, store, profile, pattern, settings, epoch = preview_with_profile(tmp_path)
    calls = []
    lookup = store.lookup
    def counted(*args):
        calls.append(args)
        return lookup(*args)
    store.lookup = counted
    mean, status = preview._display_dark(settings, epoch, 4, 3, 'mono8')
    np.testing.assert_array_equal(mean, pattern + 2.5)
    assert status == dict(profile_id=profile, applied=True, error=None)
    assert calls[0][1]['exposure_us'] == 200 and calls[0][1]['gain_db'] == 2
    assert preview._display_dark(settings, epoch, 4, 3, 'mono8')[0] is mean
    assert len(calls) == 1
    observed = []
    preview.set_native_observer(observed.append)
    preview._publish_raw_sample(bytes([255] * 12), 4, 3, 4, 'mono8', settings, epoch)
    assert observed[0].data.min() == 255
    preview._applied_raw_settings = settings, replace(preview._applied_raw_settings[1], exposure_us=300)
    assert preview._display_dark(settings, epoch, 4, 3, 'mono8')[0] is not mean
    assert len(calls) == 2
    preview.set_dark_profile(None, store)
    assert preview._display_dark(settings, epoch, 4, 3, 'mono8') == (None, None)
    assert preview._current_settings()[1] == epoch  # No SDK restart on profile change.


@pytest.mark.parametrize('changes', [dict(mode='4x3@40'), dict(exposure_us=400),
    dict(gain_db=9), dict(exposure_gain_confirmed=False), dict(pixel_format='mono16')])
def test_incompatible_profile_keeps_raw_preview_and_reports_reason(tmp_path, changes):
    preview, store, profile, pattern, settings, epoch = preview_with_profile(tmp_path)
    preview._applied_raw_settings = settings, replace(preview._applied_raw_settings[1], **changes)
    # Actual image format must agree with readback for a meaningful format test.
    fmt = changes.get('pixel_format', 'mono8')
    mean, status = preview._display_dark(settings, epoch, 4, 3, fmt)
    assert mean is None and not status['applied'] and status['error']


def test_changed_epoch_and_deleted_profile_never_reuse_old_map(tmp_path):
    preview, store, profile, pattern, settings, epoch = preview_with_profile(tmp_path)
    assert preview._display_dark(settings, epoch, 4, 3, 'mono8')[0] is not None
    store.delete(profile)
    assert preview._display_dark(settings, epoch, 4, 3, 'mono8')[0] is None
    preview.configure(exposure_us=500)
    mean, status = preview._display_dark(settings, epoch, 4, 3, 'mono8')
    assert mean is None and not status['applied']
    preview.set_dark_profile(None, store)
    preview.set_dark_profile(profile, store)
    settings, epoch = preview._current_settings()
    preview._applied_raw_settings = settings, _RawFrameSettings('4x3@10', 'mono8', SensorBinning.default(), None, 200, 2)
    mean, status = preview._display_dark(settings, epoch, 4, 3, 'mono8')
    assert mean is None and status['error']


@pytest.mark.parametrize('bits', [8, 16])
def test_preview_statistics_use_fractional_dark_values_in_the_selected_roi(bits):
    raw = np.full((3, 4), 240 if bits == 8 else 60000, dtype=f'uint{bits}')
    raw[0] = (1 << bits) - 1  # Saturation outside the spectral ROI must not count.
    dark = np.full(raw.shape, 22.25, np.float32)
    dark[1, 0] = raw[1, 0] + 1
    stats = {}
    _raw_bytes_to_jpeg(raw.tobytes(), 4, 3, 4*raw.dtype.itemsize, f'mono{bits}', 100, stats, (1, 3), dark)
    assert stats['min'] == 0
    assert stats['max'] == float(raw[1, 1]) - 22.25
    assert stats['raw_max'] == int(raw[1, 1])
    assert stats['raw_near_clipped_pixels'] == 0
