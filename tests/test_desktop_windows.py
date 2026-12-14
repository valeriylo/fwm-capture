"""Windows desktop contracts simulated on the host; no native Windows claims."""
import ctypes
import errno
import os
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

import desktop.main as desktop
from desktop import runtime


def test_windows_default_data_dir_uses_local_app_data_and_safe_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local Data"))
    assert runtime.default_data_dir() == tmp_path / "Local Data" / "CSBS"
    monkeypatch.delenv("LOCALAPPDATA")
    assert runtime.default_data_dir() == tmp_path / "home" / "AppData" / "Local" / "CSBS"


def test_mac_default_data_dir_is_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "irrelevant"))
    assert runtime.default_data_dir() == tmp_path / "Library" / "Application Support" / "CSBS"


@pytest.mark.parametrize("platform,renderer", [("win32", "edgechromium"), ("darwin", "cocoa")])
def test_desktop_selects_native_renderer(monkeypatch, platform, renderer):
    monkeypatch.setattr(sys, "platform", platform)
    assert runtime.webview_gui() == renderer


def test_unsupported_desktop_platform_has_explicit_error(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(RuntimeError, match="macOS и Windows"):
        runtime.webview_gui()


@pytest.fixture
def windows_lock_backend(monkeypatch):
    locked = set()
    calls = []

    def locking(descriptor, mode, size):
        position = os.lseek(descriptor, 0, os.SEEK_CUR)
        key = (os.fstat(descriptor).st_ino, position, size)
        calls.append((descriptor, mode, position, size))
        if mode == 1:
            if key in locked:
                raise OSError(errno.EACCES, "lock conflict")
            locked.add(key)
        else:
            assert mode == 0 and key in locked
            locked.remove(key)

    module = SimpleNamespace(locking=locking, LK_NBLCK=1, LK_UNLCK=0)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", module)
    monkeypatch.setitem(sys.modules, "fcntl", None)
    return module, calls, locked


def test_windows_lock_is_nonblocking_and_releases_same_byte_without_truncating(tmp_path, windows_lock_backend):
    _, calls, locked = windows_lock_backend
    path = tmp_path / ".desktop.lock"
    path.write_bytes(b"existing lock contents")
    first = runtime.InstanceLock(tmp_path)
    with pytest.raises(RuntimeError, match="уже запущен"):
        runtime.InstanceLock(tmp_path)
    first.close()
    first.close()
    second = runtime.InstanceLock(tmp_path)
    second.close()
    assert not locked
    assert [mode for _, mode, _, _ in calls] == [1, 1, 0, 1, 0]
    assert all(position == 0 and size == 1 for _, _, position, size in calls)
    assert path.read_bytes() == b"existing lock contents"


def test_windows_lock_supports_new_empty_file(tmp_path, windows_lock_backend):
    lock = runtime.InstanceLock(tmp_path)
    try:
        assert (tmp_path / ".desktop.lock").stat().st_size == 0
    finally:
        lock.close()


def test_windows_lock_unexpected_io_error_is_preserved_and_descriptor_closed(tmp_path, windows_lock_backend):
    module, _, _ = windows_lock_backend
    descriptors = []

    def fail(descriptor, mode, size):
        descriptors.append(descriptor)
        raise OSError(errno.EIO, "storage error")

    module.locking = fail
    with pytest.raises(OSError, match="storage error"):
        runtime.InstanceLock(tmp_path)
    with pytest.raises(OSError) as closed:
        os.fstat(descriptors[0])
    assert closed.value.errno == errno.EBADF


@pytest.mark.parametrize("confirm,result,accepted", [
    (True, 1, True), (True, 2, False), (True, 0, False), (False, 1, True),
])
def test_windows_alert_uses_unicode_messagebox_and_cancel_default(monkeypatch, confirm, result, accepted):
    monkeypatch.setattr(sys, "platform", "win32")
    message_box = Mock(return_value=result)
    library = Mock(return_value=SimpleNamespace(MessageBoxW=message_box))
    monkeypatch.setattr(ctypes, "WinDLL", library, raising=False)
    monkeypatch.setitem(sys.modules, "AppKit", None)
    assert desktop.alert("Ошибка съёмки — камера", confirm=confirm) is accepted
    library.assert_called_once_with("user32", use_last_error=True)
    owner, message, title, flags = message_box.call_args.args
    assert owner is None and title == "CSBS" and "Ошибка съёмки — камера" in message
    assert flags & 0x2000  # task modal even without a native owner HWND
    if confirm:
        assert flags & 0x01 and flags & 0x100  # OK/Cancel; Cancel receives default focus
        assert "Отмена — продолжить работу" in message
    else:
        assert not flags & 0x01
    assert message_box.argtypes == [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint]
    assert message_box.restype is ctypes.c_int


def test_windows_data_folder_opens_with_shell_without_cocoa(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    start = Mock()
    monkeypatch.setattr(os, "startfile", start, raising=False)
    monkeypatch.setitem(sys.modules, "AppKit", None)
    runtime.open_data_folder(tmp_path / "Данные CSBS")
    start.assert_called_once_with(str(tmp_path / "Данные CSBS"))


def test_mac_data_folder_keeps_workspace_file_url(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    open_url = Mock()
    file_url = Mock(return_value="native-file-url")
    monkeypatch.setitem(sys.modules, "AppKit", SimpleNamespace(
        NSWorkspace=SimpleNamespace(sharedWorkspace=lambda: SimpleNamespace(openURL_=open_url))))
    monkeypatch.setitem(sys.modules, "Foundation", SimpleNamespace(
        NSURL=SimpleNamespace(fileURLWithPath_=file_url)))
    runtime.open_data_folder(tmp_path)
    file_url.assert_called_once_with(str(tmp_path))
    open_url.assert_called_once_with("native-file-url")


@pytest.mark.parametrize("explicit", [False, True])
def test_windows_startup_uses_edge_local_data_and_preserves_browser_storage(tmp_path, monkeypatch, explicit):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local Data"))
    args = ["CSBS.exe"] + (["--data-dir", str(tmp_path / "custom")] if explicit else [])
    monkeypatch.setattr(sys, "argv", args)
    urls = []
    starts = []
    folders = []

    class ClosingEvent:
        def __iadd__(self, callback):
            return self

    webview = ModuleType("webview")
    webview.settings = {}
    webview.create_window = lambda _title, url, **kwargs: (
        urls.append(url) or SimpleNamespace(events=SimpleNamespace(closing=ClosingEvent())))
    webview.start = lambda **kwargs: starts.append(kwargs)
    menu = ModuleType("webview.menu")
    menu.Menu = lambda name, actions: (name, actions)
    menu.MenuAction = lambda name, callback: (name, callback)
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setitem(sys.modules, "webview.menu", menu)
    monkeypatch.setattr("desktop.file_dialog.configure_file_dialog", Mock(side_effect=AssertionError("Cocoa on Windows")))
    server = SimpleNamespace(url="http://127.0.0.1:60259", app=SimpleNamespace(version="0.3.2"),
                             start=lambda: None, stop=lambda: None)
    monkeypatch.setattr(desktop, "LocalServer", lambda: server)
    monkeypatch.setattr(desktop, "resource_root", lambda: tmp_path)
    seeded = Mock()
    monkeypatch.setattr(desktop, "prepare_data_dir", seeded)
    monkeypatch.setattr(desktop, "configure_bundled_libraries", lambda *_: None)
    monkeypatch.setattr(desktop, "InstanceLock", lambda *_: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(desktop, "open_data_folder", folders.append)
    monkeypatch.setattr(desktop.logging.handlers, "RotatingFileHandler", lambda *args, **kwargs: object())
    monkeypatch.setattr(desktop.logging, "basicConfig", lambda **kwargs: None)
    assert desktop.main() == 0
    data_dir = (tmp_path / "custom" if explicit else tmp_path / "Local Data" / "CSBS").resolve()
    seeded.assert_called_once_with(data_dir, tmp_path)
    assert urls == ["http://127.0.0.1:60259/?v=0.3.2"]
    assert starts[0]["gui"] == "edgechromium"
    assert starts[0]["private_mode"] is False
    assert starts[0]["storage_path"] == str(data_dir / "webview")
    starts[0]["menu"][0][1][0][1]()
    assert folders == [data_dir]


@pytest.mark.parametrize("layout", ["windows-onedir", "windows-onefile", "macos"])
def test_frozen_runtime_uses_only_included_ffmpeg_and_sets_gi_only_on_mac(tmp_path, monkeypatch, layout):
    is_mac = layout == "macos"
    monkeypatch.setattr(sys, "platform", "darwin" if is_mac else "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    if is_mac:
        executable = tmp_path / "CSBS.app" / "Contents" / "MacOS" / "CSBS"
        resources = executable.parents[1] / "Frameworks"
    else:
        executable = tmp_path / "install" / "CSBS.exe"
        resources = executable.parent / "_internal" if layout == "windows-onedir" else tmp_path / "_MEI123"
    encoder = resources / "imageio_ffmpeg" / "binaries" / ("ffmpeg" if is_mac else "ffmpeg.exe")
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setattr(sys, "_MEIPASS", str(resources), raising=False)
    monkeypatch.setenv("IMAGEIO_FFMPEG_EXE", str(tmp_path / "host-ffmpeg"))
    gi_names = ["GI_TYPELIB_PATH", "GIO_MODULE_DIR", "GIO_EXTRA_MODULES"]
    for name in gi_names:
        monkeypatch.delenv(name, raising=False)

    def included_encoder():
        assert "IMAGEIO_FFMPEG_EXE" not in os.environ
        return str(encoder)

    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", SimpleNamespace(get_ffmpeg_exe=included_encoder))
    runtime.configure_bundled_libraries(resources)
    assert runtime.resource_root() == resources
    assert os.environ["IMAGEIO_FFMPEG_EXE"] == str(encoder.resolve())
    if is_mac:
        assert os.environ["GI_TYPELIB_PATH"] == str(resources / "gi_typelibs")
        assert os.environ["GIO_MODULE_DIR"] == os.environ["GIO_EXTRA_MODULES"] == str(resources / "gio_modules")
    else:
        assert all(name not in os.environ for name in gi_names)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_frozen_runtime_rejects_host_ffmpeg_fallback(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    executable = tmp_path / "install" / "CSBS.exe" if platform == "win32" else tmp_path / "CSBS.app" / "Contents" / "MacOS" / "CSBS"
    monkeypatch.setattr(sys, "executable", str(executable))
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", SimpleNamespace(get_ffmpeg_exe=lambda: str(tmp_path / "host" / "ffmpeg")))
    with pytest.raises(RuntimeError, match="Встроенный FFmpeg не найден"):
        runtime.configure_bundled_libraries(executable.parent / "resources")


def test_source_run_leaves_native_library_environment_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setenv("IMAGEIO_FFMPEG_EXE", "source-encoder")
    monkeypatch.setenv("GI_TYPELIB_PATH", "source-typelib")
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)
    runtime.configure_bundled_libraries(tmp_path)
    assert os.environ["IMAGEIO_FFMPEG_EXE"] == "source-encoder"
    assert os.environ["GI_TYPELIB_PATH"] == "source-typelib"
