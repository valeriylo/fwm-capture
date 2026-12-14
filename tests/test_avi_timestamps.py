import sys

import numpy as np
import pytest

from services.hsi.builder import _video_frames
from tis_camera.avi import TimestampedAviWriter, avi_frame_metadata_path
from tis_camera.raw_stream import FRAME_DESCRIPTION, _MISSING
from tis_camera.video_writer import create_scan_video_writer


@pytest.fixture(params=[8, 16])
def avi(tmp_path, request):
    bits = request.param
    path = tmp_path / 'scan.avi'
    writer = TimestampedAviWriter(create_scan_video_writer(path, 64, 32, 25, pixel_format=f'mono{bits}'), path)
    dtype = np.uint8 if bits == 8 else np.uint16
    for i, captured_at in enumerate((100, 200, 300, 400)):
        frame = np.full((32, 64), (i + 1) * (40 if bits == 8 else 10000), dtype=dtype)
        writer.write_frame_raw(frame.tobytes(), 64, 32, 64 * (bits // 8),
                               frame_number=i + 10, timestamp_ns=i * 1000, captured_at_ns=captured_at)
    result = writer.close()
    settings = dict(bits_per_pixel=bits, pixel_layout=result.pixel_layout, frame_count=4,
                    zifon_scan={}, motion_interval_ns=dict(start=200, end=300))
    return path, settings


def test_avi_filters_by_capture_time_and_keeps_signal_depth(avi):
    path, settings = avi
    all_frames = list(_video_frames(path, {k: v for k, v in settings.items()
                                        if k not in {'zifon_scan', 'motion_interval_ns'}}))
    kept = list(_video_frames(path, settings))
    assert len(kept) == 2
    assert [description for _, description in kept] == [f'{path}, frame 2', f'{path}, frame 3']
    assert kept[0][0].dtype == (np.uint8 if settings['bits_per_pixel'] == 8 else np.uint16)
    for (frame, _), (original, _) in zip(kept, all_frames[1:3]):
        np.testing.assert_array_equal(frame, original)
    from services.hsi.builder import BuilderParams, build_cube
    cube = build_cube(path, "video", BuilderParams(capture_settings=settings))
    np.testing.assert_array_equal(cube.data, [frame.T for frame, _ in kept])


@pytest.mark.parametrize('damage', ['missing', 'short', 'extra', 'unknown_time', 'wrong_count', 'no_bounds'])
def test_avi_rejects_missing_or_mismatched_motion_metadata(avi, damage):
    path, settings = avi
    sidecar = avi_frame_metadata_path(path)
    data = sidecar.read_bytes()
    if damage == 'missing':
        sidecar.unlink()
    elif damage == 'short':
        sidecar.write_bytes(data[:-1])
    elif damage == 'extra':
        sidecar.write_bytes(data + FRAME_DESCRIPTION.pack(14, 4000, 500))
    elif damage == 'unknown_time':
        sidecar.write_bytes(FRAME_DESCRIPTION.pack(10, 0, _MISSING) + data[FRAME_DESCRIPTION.size:])
    elif damage == 'wrong_count':
        settings['frame_count'] = 5
    else:
        del settings['motion_interval_ns']
    with pytest.raises(ValueError):
        list(_video_frames(path, settings))


def test_avi_encoder_failure_removes_unusable_timestamps(tmp_path, monkeypatch):
    monkeypatch.setattr('tis_camera.video_writer._resolve_ffmpeg', lambda: sys.executable)
    path = tmp_path / 'failed.avi'
    writer = TimestampedAviWriter(create_scan_video_writer(path, 64, 32, 25, pixel_format='mono8'), path)
    try:
        writer.write_frame_raw(bytes(64 * 32), 64, 32, 64, captured_at_ns=100)
    except RuntimeError:
        pass
    with pytest.raises(RuntimeError, match='H.264'):
        writer.close()
    assert not list(tmp_path.iterdir())
