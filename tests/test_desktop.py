import pytest

from desktop.runtime import InstanceLock, prepare_data_dir
from services.hsi.service import HsiBuildService, _BuildJob
from shared.schemas.hsi import BuildParams
from tis_camera.video_writer import _resolve_ffmpeg


@pytest.mark.parametrize("version", ["0.3.1", "0.3.2"])
def test_desktop_startup_url_tracks_version_and_preserves_webview_storage(tmp_path, monkeypatch, version):
    import sys
    from types import ModuleType, SimpleNamespace
    import desktop.main as desktop

    monkeypatch.setattr(sys, "platform", "darwin")

    urls = []
    starts = []

    class ClosingEvent:
        def __iadd__(self, callback):
            return self

    window = SimpleNamespace(events=SimpleNamespace(closing=ClosingEvent()))
    webview = ModuleType("webview")
    webview.settings = {}

    def create_window(_title, url, **kwargs):
        urls.append(url)
        return window

    webview.create_window = create_window
    webview.start = lambda **kwargs: starts.append(kwargs)
    menu = ModuleType("webview.menu")
    menu.Menu = lambda *args: args
    menu.MenuAction = lambda *args: args
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setitem(sys.modules, "webview.menu", menu)
    monkeypatch.setattr("desktop.file_dialog.configure_file_dialog", lambda: None)
    server = SimpleNamespace(url="http://127.0.0.1:60259", app=SimpleNamespace(version=version),
                             start=lambda: None, stop=lambda: None)
    monkeypatch.setattr(desktop, "LocalServer", lambda: server)
    monkeypatch.setattr(desktop, "resource_root", lambda: tmp_path)
    monkeypatch.setattr(desktop, "prepare_data_dir", lambda *_: None)
    monkeypatch.setattr(desktop, "configure_bundled_libraries", lambda *_: None)
    monkeypatch.setattr(desktop, "InstanceLock", lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(desktop.logging.handlers, "RotatingFileHandler", lambda *args, **kwargs: object())
    monkeypatch.setattr(desktop.logging, "basicConfig", lambda **kwargs: None)
    monkeypatch.setattr(sys, "argv", ["CSBS", "--data-dir", str(tmp_path)])

    assert desktop.main() == 0
    assert urls == [f"http://127.0.0.1:60259/?v={version}"]
    assert starts[0]["storage_path"] == str(tmp_path / "webview")
    assert starts[0]["private_mode"] is False
    assert starts[0]["gui"] == "cocoa"


def test_desktop_seed_preserves_user_calibration(tmp_path, monkeypatch):
    monkeypatch.delenv("HSI_DATA_DIR", raising=False)
    resources = tmp_path / "resources"
    default = resources / "data" / "calibration" / "default"
    default.mkdir(parents=True)
    (default / "profile.json").write_text("original")
    data = tmp_path / "user_data"
    prepare_data_dir(data, resources)
    profile = data / "calibration" / "default" / "profile.json"
    assert profile.read_text() == "original"
    profile.write_text("user calibration")
    (default / "profile.json").write_text("new app default")
    prepare_data_dir(data, resources)
    assert profile.read_text() == "user calibration"


def test_desktop_prevents_second_instance(tmp_path):
    first = InstanceLock(tmp_path)
    try:
        with pytest.raises(RuntimeError, match="уже запущен"):
            InstanceLock(tmp_path)
    finally:
        first.close()
    second = InstanceLock(tmp_path)
    second.close()


@pytest.mark.parametrize("status,active", [
    ("queued", True), ("running", True), ("completed", False), ("failed", False),
])
def test_exit_guard_distinguishes_unfinished_builds(tmp_path, status, active):
    service = HsiBuildService(tmp_path / "hsi", tmp_path / "jobs")
    service._jobs["test"] = _BuildJob("test", BuildParams(source_path="scan.avi"), status=status)
    assert service.has_active_jobs() is active


def test_desktop_uses_included_encoder_over_host_path(tmp_path, monkeypatch):
    encoder = tmp_path / "ffmpeg"
    encoder.touch()
    monkeypatch.setenv("IMAGEIO_FFMPEG_EXE", str(encoder))
    monkeypatch.setattr("tis_camera.video_writer.shutil.which", lambda _: "/host/ffmpeg")
    assert _resolve_ffmpeg() == str(encoder)


def test_envi_viewer_uses_local_metadata_argument(tmp_path, monkeypatch):
    from services.hsi.viewer import load_hsi_cube

    data = tmp_path / "cube.dat"
    data.touch()
    hdr = data.with_suffix(".hdr")
    hdr.touch()
    cube = object()

    def load_hsi(path, *, path_to_metadata):
        assert path == data
        assert path_to_metadata == hdr
        return cube

    monkeypatch.setattr("services.hsi.viewer.load_cube", load_hsi)
    assert load_hsi_cube(data) is cube


def test_shutdown_waits_for_build_output(tmp_path):
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    service = HsiBuildService(tmp_path / "hsi", jobs, backend="mock")
    job_id = service.start_build(BuildParams(source_path="scan.avi"))
    service.wait_for_jobs()
    assert service.get_job_status(job_id).status == "completed"
    assert (tmp_path / "hsi" / "scan.tiff").is_file()


@pytest.mark.parametrize("platform,ipv4_broken", [
    ("darwin", False), ("darwin", True), ("win32", False),
])
def test_desktop_listener_uses_only_reachable_loopback(monkeypatch, platform, ipv4_broken):
    from unittest.mock import MagicMock, call
    from desktop import runtime

    ipv4, ipv6 = MagicMock(), MagicMock()
    ipv4.getsockname.return_value = ("127.0.0.1", 54321)
    ipv6.getsockname.return_value = ("::1", 54321, 0, 0)
    factory = MagicMock(side_effect=[ipv4, ipv6])
    probe = MagicMock(side_effect=[OSError("unreachable"), MagicMock()]) if ipv4_broken else MagicMock()
    monkeypatch.setattr(runtime.sys, "platform", platform)
    monkeypatch.setattr(runtime.socket, "socket", factory)
    monkeypatch.setattr(runtime.socket, "create_connection", probe)
    listener, url = runtime._listen_loopback(54321)
    ipv4.bind.assert_called_once_with(("127.0.0.1", 54321))
    if ipv4_broken:
        ipv4.close.assert_called_once()
        ipv6.bind.assert_called_once_with(("::1", 54321))
        assert listener is ipv6 and url == "http://[::1]:54321"
        assert probe.call_args_list == [call(("127.0.0.1", 54321), timeout=1), call(("::1", 54321), timeout=1)]
    else:
        assert listener is ipv4 and url == "http://127.0.0.1:54321"
        assert probe.call_count == (1 if platform == "darwin" else 0)
        ipv6.bind.assert_not_called()
    if platform == "darwin":
        listener.setblocking.assert_called_once_with(True)


@pytest.mark.parametrize("scope_type,host,origin,allowed", [
    ("http", b"127.0.0.1:12345", None, True),
    ("http", b"127.0.0.1:12345", b"http://127.0.0.1:12345", True),
    ("http", b"127.0.0.1:12345", b"https://external.example", False),
    ("http", b"external.example", None, False),
    ("websocket", b"127.0.0.1:12345", b"https://external.example", False),
])
def test_desktop_rejects_foreign_browser_origins(scope_type, host, origin, allowed):
    import asyncio
    from desktop.runtime import DesktopRequestGuard

    messages = []
    calls = []

    async def app(scope, receive, send):
        calls.append(scope)

    async def send(message):
        messages.append(message)

    headers = [(b"host", host)]
    if origin is not None:
        headers.append((b"origin", origin))
    asyncio.run(DesktopRequestGuard(app, "http://127.0.0.1:12345")(
        {"type": scope_type, "headers": headers}, None, send,
    ))
    assert bool(calls) is allowed
    if not allowed:
        assert messages[0].get("status", messages[0].get("code")) in {403, 1008}


@pytest.mark.parametrize('development,origin,host,allowed', [
    (False, b'http://127.0.0.1:5173', b'127.0.0.1:12345', False),
    (True, b'http://127.0.0.1:5173', b'127.0.0.1:12345', True),
    (True, b'https://external.example', b'127.0.0.1:12345', False),
    (True, b'http://127.0.0.1:5173', b'external.example', False),
])
def test_dev_frontend_keeps_loopback_host_and_explicit_origin_guard(development, origin, host, allowed):
    import asyncio
    from desktop.runtime import DesktopRequestGuard
    calls, messages = [], []
    async def app(scope, receive, send): calls.append(scope)
    async def send(message): messages.append(message)
    guard = DesktopRequestGuard(app, 'http://127.0.0.1:12345',
                                frontend_origin='http://127.0.0.1:5173' if development else None)
    asyncio.run(guard({'type':'http','headers':[(b'host',host),(b'origin',origin)]}, None, send))
    assert bool(calls) is allowed


@pytest.mark.parametrize("building,recording,confirm,closes", [
    (True, False, True, False), (False, True, False, False),
    (False, True, True, True), (False, False, True, True),
])
def test_cocoa_quit_finishes_operations_before_allowing_exit(monkeypatch, building, recording, confirm, closes):
    from types import SimpleNamespace
    from desktop.main import request_close

    calls = []
    server = SimpleNamespace(stopped=False, build_active=lambda: building,
                             recording_active=lambda: recording)

    def stop():
        calls.append("finished")
        server.stopped = True

    server.stop = stop
    monkeypatch.setattr("desktop.main.alert", lambda *args, **kwargs: confirm)
    assert request_close(server) is closes
    assert calls == (["finished"] if closes else [])
    if closes:
        assert request_close(server) is True
        assert calls == ["finished"]


@pytest.mark.parametrize("confirm", [False, True])
def test_quit_cancels_dark_collection_only_after_confirmation(monkeypatch, confirm):
    from types import SimpleNamespace
    from desktop.main import request_close

    calls, messages = [], []
    server = SimpleNamespace(stopped=False, build_active=lambda: False,
                             recording_active=lambda: False, dark_current_active=lambda: True,
                             stop=lambda: calls.append("cancel-and-join"))
    def alert(message, **kwargs):
        messages.append((message, kwargs))
        return confirm
    monkeypatch.setattr("desktop.main.alert", alert)
    assert request_close(server) is confirm
    assert calls == (["cancel-and-join"] if confirm else [])
    assert "неполный профиль" in messages[0][0]
    assert messages[0][1] == {"confirm": True}


def test_desktop_waits_for_recording_processing(tmp_path):
    import threading
    from services.capture.recording import RecordingController, _ActiveRecording
    from shared.schemas.recording import RecordingConfig

    controller = RecordingController(None, tmp_path, tmp_path)
    active = _ActiveRecording("test", RecordingConfig(exposure_us=10000), tmp_path / "scan.avi", status="processing")

    def finish_processing():
        active.stop_event.wait()
        active.output_path.write_bytes(b"finalized")
        active.status = "completed"

    active.thread = threading.Thread(target=finish_processing, daemon=True)
    controller._active = active
    active.thread.start()
    assert controller.is_recording()
    controller.finish()
    assert not active.thread.is_alive()
    assert active.output_path.read_bytes() == b"finalized"
