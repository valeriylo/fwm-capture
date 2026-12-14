"""Camera preview loop (Aravis) without hardware."""

from __future__ import annotations

import weakref
from types import SimpleNamespace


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
