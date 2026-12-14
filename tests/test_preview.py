from __future__ import annotations

import asyncio
import threading
import weakref
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import WebSocketDisconnect

from services.capture.preview import PreviewController
from services.web_api.routers.ws import stream_preview


def test_identical_settings_do_not_restart_acquisition():
    preview = PreviewController(SimpleNamespace())
    preview.configure(mode='2048x1536@60', max_fps=60)
    _, epoch = preview._current_settings()
    preview.configure(mode='2048x1536@60', max_fps=60)
    settings, unchanged_epoch = preview._current_settings()
    assert unchanged_epoch == epoch
    assert settings.max_fps == 30
    preview.configure(mode='2048x1536@60', exposure_us=20000)
    assert preview._current_settings()[1] == epoch + 1


def test_frame_numbers_survive_stop():
    preview = PreviewController(SimpleNamespace())
    preview._latest_frame = b'old'
    preview._frame_number = 42
    preview.stop()
    assert preview.get_latest_frame() == (None, 42)


def test_aravis_uses_latest_frame_and_returns_buffers_before_encoding(monkeypatch):
    from tis_camera import aravis_capture

    returned = []
    queued = iter([b'newer', b'latest', None])
    stream = SimpleNamespace(
        timeout_pop_buffer=lambda timeout: b'old',
        try_pop_buffer=lambda: next(queued),
        push_buffer=returned.append,
    )
    manager = SimpleNamespace(
        _lock=threading.RLock(), _alive=lambda: True,
        _session=SimpleNamespace(camera=SimpleNamespace(stop_acquisition=Mock())),
    )
    preview = PreviewController(manager)
    monkeypatch.setattr(preview, '_apply_aravis_stream_settings', lambda *args: (stream, 250000))
    monkeypatch.setattr(aravis_capture, 'buffer_frame_payload', lambda buffer: (buffer, 1, 1, 1))

    def encode(data, *args):
        assert data == b'latest'
        assert returned == [b'old', b'newer', b'latest']
        preview._stop.set()
        return b'jpeg'

    monkeypatch.setattr('services.capture.preview._raw_bytes_to_jpeg', encode)
    preview._run_aravis()
    assert preview.get_latest_frame() == (b'jpeg', 1)
    manager._session.camera.stop_acquisition.assert_called_once()


def test_aravis_restarts_acquisition_after_missing_frames(monkeypatch):
    from tis_camera import aravis_capture

    manager = SimpleNamespace(
        _lock=threading.RLock(), _alive=lambda: True,
        _session=SimpleNamespace(camera=SimpleNamespace(stop_acquisition=Mock())),
    )
    preview = PreviewController(manager)
    starts = []

    def configure(*args):
        starts.append(True)
        stalled = len(starts) == 1
        return SimpleNamespace(
            timeout_pop_buffer=lambda timeout: None if stalled else b'recovered',
            try_pop_buffer=lambda: None,
            push_buffer=lambda buffer: None,
        ), 250000

    def encode(*args):
        preview._stop.set()
        return b'jpeg'

    monkeypatch.setattr(preview, '_apply_aravis_stream_settings', configure)
    monkeypatch.setattr(aravis_capture, 'buffer_frame_payload', lambda buffer: (buffer, 1, 1, 1))
    monkeypatch.setattr('services.capture.preview._raw_bytes_to_jpeg', encode)
    preview._run_aravis()
    assert len(starts) == 2
    assert preview.get_latest_frame() == (b'jpeg', 1)


def test_aravis_releases_usb_stream_before_reconfiguration(monkeypatch):
    from tis_camera import aravis_capture

    manager = SimpleNamespace(
        _lock=threading.RLock(), _alive=lambda: True,
        _session=SimpleNamespace(camera=SimpleNamespace(stop_acquisition=Mock())),
    )
    preview = PreviewController(manager)
    streams = []
    encoded = []

    class Stream:
        def timeout_pop_buffer(self, timeout):
            return b'frame'

        def try_pop_buffer(self):
            return None

        def push_buffer(self, buffer):
            pass

    def configure(*args):
        if streams:
            if streams[-1]() is not None:
                preview._stop.set()
            assert streams[-1]() is None
        stream = Stream()
        streams.append(weakref.ref(stream))
        return stream, 250000

    def encode(*args):
        encoded.append(True)
        if len(encoded) == 1:
            preview.configure(exposure_us=20000)
        else:
            preview._stop.set()
        return b'jpeg'

    monkeypatch.setattr(preview, '_apply_aravis_stream_settings', configure)
    monkeypatch.setattr(aravis_capture, 'buffer_frame_payload', lambda buffer: (buffer, 1, 1, 1))
    monkeypatch.setattr('services.capture.preview._raw_bytes_to_jpeg', encode)
    preview._run_aravis()
    assert len(streams) == 2
    assert preview.get_latest_frame() == (b'jpeg', 2)


class FakeSocket:
    def __init__(self, flow='ack'):
        self.query_params = {'flow': flow}
        self.client_state = SimpleNamespace(name='CONNECTED')
        self.messages = asyncio.Queue()
        self.frames = asyncio.Queue()
        self.latest = (b'first', 1)
        self.app = SimpleNamespace(state=SimpleNamespace(capture_service=SimpleNamespace(
            get_preview_frame=lambda: self.latest,
        )))

    async def accept(self):
        pass

    async def receive_text(self):
        message = await self.messages.get()
        if message is None:
            self.client_state.name = 'DISCONNECTED'
            raise WebSocketDisconnect()
        return message

    async def send_bytes(self, frame):
        await self.frames.put(frame)

    async def close(self):
        self.client_state.name = 'DISCONNECTED'


def test_websocket_waits_for_decode_ack_and_skips_backlog():
    async def run():
        socket = FakeSocket()
        task = asyncio.create_task(stream_preview(socket))
        try:
            assert await asyncio.wait_for(socket.frames.get(), 1) == b'first'
            socket.latest = (b'intermediate', 2)
            await asyncio.sleep(0.1)
            assert socket.frames.empty()
            socket.latest = (b'latest', 3)
            await socket.messages.put('ack')
            assert await asyncio.wait_for(socket.frames.get(), 1) == b'latest'
            await socket.messages.put('ack')
            await socket.messages.put(None)
            await asyncio.wait_for(task, 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())


def test_legacy_websocket_streams_without_ack_and_exits_on_disconnect():
    async def run():
        socket = FakeSocket(flow='')
        task = asyncio.create_task(stream_preview(socket))
        try:
            assert await asyncio.wait_for(socket.frames.get(), 1) == b'first'
            socket.latest = (b'next', 2)
            assert await asyncio.wait_for(socket.frames.get(), 1) == b'next'
            await socket.messages.put(None)
            await asyncio.wait_for(task, 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())


def test_mono8_statistics_ignore_row_padding():
    from services.capture.preview import _raw_bytes_to_jpeg

    statistics = {}
    _raw_bytes_to_jpeg(bytes([10, 100, 255, 20, 200, 0]), 2, 2, 3, 'mono8', 80, statistics)
    assert statistics == {'min': 10, 'max': 200, 'bit_depth': 8, 'frame_height': 2}


def test_mono16_statistics_preserve_values_before_jpeg_conversion():
    import numpy as np
    from services.capture.preview import _raw_bytes_to_jpeg

    statistics = {}
    data = np.array([[257, 65534, 65535], [512, 12345, 0]], dtype=np.uint16).tobytes()
    _raw_bytes_to_jpeg(data, 2, 2, 6, 'mono16', 80, statistics)
    assert statistics == {'min': 257, 'max': 65534, 'bit_depth': 16, 'frame_height': 2}


def test_websocket_statistics_correspond_to_the_sent_frame():
    async def run():
        socket = FakeSocket()
        socket.query_params['stats'] = '1'
        socket.app.state.capture_service.get_preview_sample = lambda: (b'jpeg', 123, {
            'min': 257, 'max': 65534, 'bit_depth': 16,
        })
        socket.send_json = socket.frames.put
        task = asyncio.create_task(stream_preview(socket))
        try:
            metadata = await asyncio.wait_for(socket.frames.get(), 1)
            assert metadata == {'type': 'frame_stats', 'frame_number': 123,
                                'min': 257, 'max': 65534, 'bit_depth': 16}
            assert await asyncio.wait_for(socket.frames.get(), 1) == b'jpeg'
            await socket.messages.put('ack')
            await socket.messages.put(None)
            await asyncio.wait_for(task, 1)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    asyncio.run(run())


def test_statistics_use_selected_rows_without_cropping_preview():
    import io
    import numpy as np
    from PIL import Image
    from services.capture.preview import _raw_bytes_to_jpeg

    raw = np.array([[0, 255], [12, 63], [20, 40], [1, 254]], dtype=np.uint8)
    statistics = {}
    jpeg = _raw_bytes_to_jpeg(raw.tobytes(), 2, 4, 2, 'mono8', 80, statistics, (1, 3))
    assert statistics == {'min': 12, 'max': 63, 'bit_depth': 8, 'frame_height': 4,
                          'roi_y_start': 1, 'roi_y_end': 3}
    assert Image.open(io.BytesIO(jpeg)).size == (2, 4)


def test_mono16_roi_statistics_remain_native_precision():
    import numpy as np
    from services.capture.preview import _raw_bytes_to_jpeg

    raw = np.array([[0, 65535], [257, 65000], [900, 12345]], dtype=np.uint16)
    statistics = {}
    _raw_bytes_to_jpeg(raw.tobytes(), 2, 3, 4, 'mono16', 80, statistics, (1, 2))
    assert (statistics['min'], statistics['max']) == (257, 65000)


def test_out_of_frame_statistics_roi_does_not_fall_back_to_full_frame():
    from services.capture.preview import _raw_bytes_to_jpeg

    statistics = {}
    jpeg = _raw_bytes_to_jpeg(bytes([0, 255]), 2, 1, 2, 'mono8', 80, statistics, (1, 3))
    assert jpeg
    assert statistics['min'] is None and statistics['max'] is None
    assert statistics['frame_height'] == 1


def test_statistics_roi_changes_do_not_restart_camera():
    preview = PreviewController(SimpleNamespace(is_connected=True))
    preview._thread = SimpleNamespace(is_alive=lambda: True)
    preview.start(statistics_rows=(1, 3))
    epoch = preview._current_settings()[1]
    preview.start(statistics_rows=(2, 4))
    assert preview._current_settings()[1] == epoch
    assert preview._current_statistics_rows() == (2, 4)


def test_preview_request_rejects_invalid_statistics_rows():
    import pytest
    from pydantic import ValidationError
    from services.web_api.routers.camera import PreviewStartRequest

    for args in [{'statistics_y_start': 5}, {'statistics_y_end': 9},
                 {'statistics_y_start': 8, 'statistics_y_end': 8},
                 {'statistics_y_start': -1, 'statistics_y_end': 8}]:
        with pytest.raises(ValidationError):
            PreviewStartRequest(**args)


def test_preview_drops_old_stream_before_opening_a_new_one(monkeypatch):
    """A second Aravis stream opened while the first is alive never gets frames."""

    import services.capture.preview as preview_module
    import tis_camera.aravis_capture as aravis_capture

    events: list[str] = []
    live_streams: weakref.WeakSet = weakref.WeakSet()

    class FakeStream:
        def __init__(self) -> None:
            live_streams.add(self)

        def timeout_pop_buffer(self, _timeout):
            return "buffer"

        def try_pop_buffer(self):
            return None

        def push_buffer(self, _buffer):
            pass

    camera = SimpleNamespace(stop_acquisition=lambda: events.append("stop"))
    manager = SimpleNamespace(
        _lock=preview_module.threading.RLock(),
        _alive=lambda: True,
        _session=SimpleNamespace(camera=camera, backend_name="aravis"),
        is_connected=True,
    )
    controller = preview_module.PreviewController(manager)  # type: ignore[arg-type]

    def fake_apply(session, settings):
        events.append(f"open with {len(live_streams)} live")
        return FakeStream(), 1000

    controller._apply_aravis_stream_settings = fake_apply  # type: ignore[method-assign]
    monkeypatch.setattr(aravis_capture, "buffer_frame_payload", lambda _b: (bytes(16), 4, 4, 4))
    monkeypatch.setattr(preview_module, "_raw_bytes_to_jpeg", lambda *a: b"jpeg")

    controller.configure(exposure_us=1000.0)
    controller._stop.clear()
    thread = preview_module.threading.Thread(target=controller._run_aravis)
    thread.start()
    try:
        for _ in range(200):
            if controller.get_latest_frame()[1] > 0:
                break
            preview_module.time.sleep(0.005)
        controller.configure(exposure_us=2000.0)
        for _ in range(200):
            if sum(e.startswith("open") for e in events) >= 2:
                break
            preview_module.time.sleep(0.005)
    finally:
        controller._stop.set()
        thread.join(timeout=5)

    opens = [e for e in events if e.startswith("open")]
    assert opens[:2] == ["open with 0 live", "open with 0 live"]
    assert controller.get_latest_frame()[0] == b"jpeg"
