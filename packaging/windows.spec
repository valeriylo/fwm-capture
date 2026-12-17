# Native Windows x64 build; one-dir keeps DLL/resource paths deterministic.
import os
import platform
import re
import struct
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_dynamic_libs, collect_submodules, copy_metadata
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

if sys.platform != "win32" or struct.calcsize("P") != 8 or platform.machine().lower() != "amd64":
    raise RuntimeError("CSBS Windows packaging requires Windows and CPython 3.10 x64")
if sys.version_info[:2] != (3, 10):
    raise RuntimeError("CSBS Windows packaging requires CPython 3.10")

root = Path(SPECPATH).parent
# shared/version.py is the one place for the version; a build may override it.
default_version = re.search(r'APP_VERSION = "([^"]+)"', (root / "shared" / "version.py").read_text(encoding="utf-8")).group(1)
version = os.environ.get("CSBS_WINDOWS_VERSION") or default_version
if not re.fullmatch(r"\d+\.\d+\.\d+", version):
    raise RuntimeError("CSBS_WINDOWS_VERSION must contain three numeric version components")
version_tuple = tuple(map(int, version.split("."))) + (0,)

def x64_resource(source):
    path = source.replace("\\", "/").lower()
    return not any(part in path for part in (
        "/win-x86/", "/win-arm64/", "/dlls/x86/", "webbrowserinterop.x86.dll", ".jar",
    ))

datas = [(str(root / "frontend" / "dist"), "frontend/dist"),
         (str(root / "data" / "calibration" / "default"), "data/calibration/default"),
         (str(root / "data" / "calibration" / "default_1x1"), "data/calibration/default_1x1"),
         (str(root / "data" / "calibration" / "default_2x2"), "data/calibration/default_2x2"),
         # Only the shipped stage profile, never additional per-machine measurements.
         (str(root / "data" / "calibration" / "stage" / "CE5FB902E1A4F7.json"), "data/calibration/stage"),
         (str(root / "calib.json"), ".")]
datas += [item for item in collect_data_files("webview", subdir="lib") if x64_resource(item[0])]
# The IC4 wheel includes its SDK EULA. It does not include the separately installed GenTL driver.
datas += copy_metadata("imagingcontrol4")
binaries = []
for package in ("imagingcontrol4", "webview", "pythonnet", "clr_loader", "winrt"):
    binaries += [item for item in collect_dynamic_libs(package) if x64_resource(item[0])]
# YC Onion slider over Bluetooth LE: bleak picks its WinRT backend at run time
# (bleak.backends.scanner / client import it inside a function), and the
# contrib hook for bleak still targets the old .NET backend.
bluetooth_imports = collect_submodules("bleak.backends.winrt") + collect_submodules("winrt")

a = Analysis(
    [str(root / "desktop" / "main.py")], pathex=[str(root)],
    binaries=binaries, datas=datas,
    hiddenimports=["serial.tools.list_ports", "serial.tools.list_ports_windows", "serial.serialwin32",
                   "imagingcontrol4", "clr", "pythonnet", "clr_loader",
                   "webview.platforms.winforms", "webview.platforms.edgechromium",
                   "uvicorn.logging", "uvicorn.loops.asyncio", "uvicorn.protocols.http.h11_impl",
                   "uvicorn.protocols.websockets.websockets_impl", "uvicorn.lifespan.on",
                   *bluetooth_imports],
    hookspath=[], runtime_hooks=[],
    excludes=["gi", "cairo", "objc", "AppKit", "Foundation", "WebKit", "webview.platforms.cocoa",
              "PyQt5", "PyQt6", "PySide2", "PySide6", "tkinter", "webview.platforms.qt",
              "webview.platforms.gtk", "hs", "torch", "torchvision", "torcheval", "torchsummary",
              "tensorflow", "scipy", "sklearn", "numba", "llvmlite", "panel", "bokeh", "pandas",
              "rasterio", "osgeo", "colour", "matplotlib", "IPython", "notebook", "jupyterlab", "pytest"],
    noarchive=False,
)
# Upstream pywebview/clr_loader hooks also enumerate other architectures.
a.binaries = [item for item in a.binaries if x64_resource(item[0]) and x64_resource(item[1])]
a.datas = [item for item in a.datas if x64_resource(item[0]) and x64_resource(item[1])]
# pywebview 6.1 resolves all three runtime directories before choosing x64.
# Keep harmless text resources in the two empty foreign-architecture directories.
for architecture in ("win-arm64", "win-x86"):
    marker = root / "build" / "windows" / "webview-directory-markers" / architecture / "CSBS-x64.txt"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("CSBS includes only x64 WebView2Loader.dll.\n", encoding="utf-8")
    a.datas.append((f"webview/lib/runtimes/{architecture}/native/CSBS-x64.txt", str(marker), "DATA"))
version_info = VSVersionInfo(
    ffi=FixedFileInfo(filevers=version_tuple, prodvers=version_tuple, mask=0x3f, flags=0,
                      OS=0x40004, fileType=1, subtype=0, date=(0, 0)),
    kids=[StringFileInfo([StringTable("040904b0", [
        StringStruct("FileDescription", "CSBS — Hyperspectral Scan & Build System"),
        StringStruct("FileVersion", version), StringStruct("ProductName", "CSBS"),
        StringStruct("ProductVersion", version), StringStruct("OriginalFilename", "CSBS.exe"),
    ])]), VarFileInfo([VarStruct("Translation", [1033, 1200])])],
)
pyz = PYZ(a.pure)
# Python UTF-8 mode (-X utf8): text files default to UTF-8 instead of the
# Windows code page, also inside third-party libraries. CSBS code names the
# encoding itself (tests/test_text_encoding.py); this is the backstop.
exe = EXE(
    pyz, a.scripts, [("X utf8", None, "OPTION")], exclude_binaries=True, name="CSBS", debug=False,
    bootloader_ignore_signals=False, strip=False, upx=False, console=False,
    icon=str(root / "build" / "windows" / "CSBS.ico"), version=version_info,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="CSBS")
