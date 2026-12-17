from __future__ import annotations

import asyncio
import errno
import logging
import os
import shutil
import socket
import sys
import threading
import time
from pathlib import Path


def resource_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[1]


def default_data_dir() -> Path:
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        root = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return root / "CSBS"
    return Path.home() / "Library" / "Application Support" / "CSBS"


def webview_gui() -> str:
    if sys.platform == "win32":
        return "edgechromium"
    if sys.platform == "darwin":
        return "cocoa"
    raise RuntimeError("Настольное приложение CSBS поддерживает macOS и Windows.")


def open_data_folder(data_dir: Path) -> None:
    if sys.platform == "win32":
        os.startfile(str(data_dir))
    else:
        from AppKit import NSWorkspace
        from Foundation import NSURL

        NSWorkspace.sharedWorkspace().openURL_(NSURL.fileURLWithPath_(str(data_dir)))


def prepare_data_dir(data_dir: Path, resources: Path) -> None:
    for name in ("recordings", "hsi", "exports", "jobs", "calibration", "logs"):
        (data_dir / name).mkdir(parents=True, exist_ok=True)
    # Copy defaults once; application upgrades must preserve calibration edits.
    from services.calibration.defaults import ensure_default_profiles

    ensure_default_profiles(data_dir / "calibration", resources)
    os.environ["HSI_DATA_DIR"] = str(data_dir)


def configure_bundled_libraries(resources: Path) -> None:
    if not getattr(sys, "frozen", False):
        return
    if sys.platform == "darwin":
        os.environ["GI_TYPELIB_PATH"] = str(resources / "gi_typelibs")
        os.environ["GIO_MODULE_DIR"] = str(resources / "gio_modules")
        os.environ["GIO_EXTRA_MODULES"] = str(resources / "gio_modules")
    # Use the included encoder even if Homebrew is installed on the host.
    import imageio_ffmpeg

    os.environ.pop("IMAGEIO_FFMPEG_EXE", None)
    encoder = Path(imageio_ffmpeg.get_ffmpeg_exe()).resolve()
    executable = Path(sys.executable).resolve()
    if sys.platform == "win32":
        # Onedir installs put resources beside the EXE or under _internal;
        # onefile builds unpack into a separate trusted _MEIPASS directory.
        bundled = encoder.is_relative_to(resources.resolve()) or encoder.is_relative_to(executable.parent)
    else:
        bundled = encoder.is_relative_to(executable.parents[1])
    if not bundled:
        raise RuntimeError("Встроенный FFmpeg не найден в приложении CSBS.")
    os.environ["IMAGEIO_FFMPEG_EXE"] = str(encoder)


# CoInitializeEx results (winerror.h).
_S_OK, _S_FALSE, _RPC_E_CHANGED_MODE = 0, 1, -2147417850


def enter_mta() -> str:
    """Make the calling thread a COM multithreaded apartment (Windows only).

    bleak's WinRT backend needs an MTA thread: on an STA thread with no
    Windows message loop it fails with «Thread is configured for Windows GUI
    but callbacks are not working». The API thread runs the slider driver, so
    it claims MTA before any library (IC4, pythonnet) can make it STA.
    Returns "mta", "sta" (already STA: the slider will not work) or "n/a".
    """
    if sys.platform != "win32":
        return "n/a"
    import ctypes

    result = ctypes.windll.ole32.CoInitializeEx(None, 0)  # COINIT_MULTITHREADED
    if result in (_S_OK, _S_FALSE):
        return "mta"
    if result == _RPC_E_CHANGED_MODE:
        logging.error("Поток API уже в однопоточном COM-режиме: Bluetooth-слайдер не будет работать")
        return "sta"
    raise OSError(f"CoInitializeEx failed: {result:#x}")


def leave_com(apartment: str) -> None:
    if apartment == "mta":
        import ctypes

        ctypes.windll.ole32.CoUninitialize()


class InstanceLock:
    def __init__(self, data_dir: Path):
        self._file = (data_dir / ".desktop.lock").open("a+b")
        self._msvcrt = None
        try:
            if sys.platform == "win32":
                import msvcrt

                self._msvcrt = msvcrt
                # Lock the same byte even in an empty file; CRT locks may
                # extend beyond EOF. Never wait for another app to exit.
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._file.close()
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise RuntimeError("CSBS уже запущен. Переключитесь на открытое окно.") from None
            raise
        except Exception:
            self._file.close()
            raise

    def close(self) -> None:
        if self._file.closed:
            return
        try:
            if self._msvcrt is not None:
                self._file.seek(0)
                self._msvcrt.locking(self._file.fileno(), self._msvcrt.LK_UNLCK, 1)
        finally:
            self._file.close()


class DesktopRequestGuard:
    """Keep browser requests tied to this instance's loopback address."""
    def __init__(self, app, origin: str, frontend_origin: str | None = None):
        self.app = app
        self.origin = origin.encode()
        self.host = origin.removeprefix("http://").encode()
        self.origins = {self.origin}
        if frontend_origin is not None:
            self.origins.add(frontend_origin.encode())

    async def __call__(self, scope, receive, send):
        if scope["type"] in {"http", "websocket"}:
            headers = dict(scope.get("headers", []))
            if headers.get(b"host") != self.host or headers.get(b"origin", self.origin) not in self.origins:
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    await send({"type": "http.response.start", "status": 403, "headers": []})
                    await send({"type": "http.response.body", "body": b"Forbidden"})
                return
        await self.app(scope, receive, send)


def _listen_loopback(port: int) -> tuple[socket.socket, str]:
    # Some macOS routing configurations let us bind 127.0.0.1 but prevent
    # WebKit from reaching it. Probe the real listener before opening the UI.
    hosts = ("127.0.0.1", "::1") if sys.platform == "darwin" else ("127.0.0.1",)
    for host in hosts:
        family = socket.AF_INET6 if host == "::1" else socket.AF_INET
        listener = socket.socket(family, socket.SOCK_STREAM)
        try:
            try:
                listener.bind((host, port))
            except OSError:
                if not port:
                    raise
                listener.bind((host, 0))
            listener.listen(128)
            bound_port = listener.getsockname()[1]
            if sys.platform == "darwin":
                listener.settimeout(1)
                with socket.create_connection((host, bound_port), timeout=1):
                    listener.accept()[0].close()
                listener.setblocking(True)
            authority = f"[{host}]" if family == socket.AF_INET6 else host
            return listener, f"http://{authority}:{bound_port}"
        except OSError as exc:
            listener.close()
            if host == hosts[-1]:
                raise
            logging.warning("Cannot reach %s (%s), trying IPv6 loopback", host, exc)


class LocalServer:
    def __init__(self, *, development: bool = False):
        # Import services only after setting the writable data directory.
        import uvicorn
        from services.web_api.app import create_app
        from shared.paths import DATA_DIR

        self.app = create_app()
        port_file = DATA_DIR / ".desktop-port"
        try:
            port = int(port_file.read_text(encoding="utf-8"))
            if not 1024 <= port <= 65535:
                port = 0
        except (OSError, ValueError):
            port = 0
        self.socket, self.url = _listen_loopback(port)
        port_file.write_text(str(self.socket.getsockname()[1]), encoding="utf-8")
        self.app.add_middleware(DesktopRequestGuard, origin=self.url,
                                frontend_origin="http://127.0.0.1:5173" if development else None)
        self.loop = asyncio.new_event_loop()
        self.server = uvicorn.Server(uvicorn.Config(
            self.app, host=self.socket.getsockname()[0], loop="asyncio", http="h11",
            ws="websockets", log_config=None, access_log=False,
        ))
        self.thread = threading.Thread(target=self._run, name="csbs-api")
        self.stopped = False
        self.com_apartment = "n/a"

    def _run(self) -> None:
        self.com_apartment = enter_mta()
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_until_complete(self.server.serve(sockets=[self.socket]))
            self.loop.run_until_complete(self.loop.shutdown_asyncgens())
            self.loop.run_until_complete(self.loop.shutdown_default_executor())
        except Exception:
            logging.exception("Local API failed")
        finally:
            self.loop.close()
            leave_com(self.com_apartment)

    def start(self) -> None:
        self.thread.start()
        deadline = time.monotonic() + 30
        while not self.server.started:
            if not self.thread.is_alive() or time.monotonic() > deadline:
                self.stop()
                raise RuntimeError("Не удалось запустить CSBS. Подробности в журнале приложения.")
            time.sleep(0.05)
        logging.info("CSBS local API: %s", self.url)

    def stop(self) -> None:
        if self.stopped:
            return
        capture = getattr(self.app.state, "capture_service", None)
        if capture is not None:
            finish_exposure = getattr(capture, "finish_exposure_scan", None)
            if finish_exposure is not None:
                finish_exposure()
            finish_dark = getattr(capture, "finish_dark_current", None)
            if finish_dark is not None:
                finish_dark()
        self.server.should_exit = True
        if self.thread.ident is not None:
            # Recording finalization must complete before the process exits.
            self.thread.join()
        capture = getattr(self.app.state, "capture_service", None)
        if capture is not None:
            # The HTTP stop operation has a timeout. Desktop exit must also
            # wait for long video conversion/PNG extraction to finish.
            capture.finish_recording()
        service = getattr(self.app.state, "hsi_service", None)
        if service is not None:
            # Also cover a build submitted just before the window closed.
            service.wait_for_jobs()
        self.socket.close()
        self.stopped = True

    def recording_active(self) -> bool:
        return self.app.state.capture_service.has_active_recording()

    def dark_current_active(self) -> bool:
        return self.app.state.capture_service.active_dark_current() is not None

    def build_active(self) -> bool:
        return self.app.state.hsi_service.has_active_jobs()
