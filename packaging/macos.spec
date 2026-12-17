# Build on macOS arm64 using the project's Python 3.10 virtual environment.
from pathlib import Path
import os
import runpy
import _ssl

from PyInstaller.depend.bindepend import get_imports
from PyInstaller.utils.hooks import collect_submodules, copy_metadata

root = Path(SPECPATH).parent
version = runpy.run_path(str(root / "shared" / "version.py"))["APP_VERSION"]
deployment_target = os.environ.get("MACOSX_DEPLOYMENT_TARGET", "15.0")
datas = [(str(root / "frontend" / "dist"), "frontend/dist"),
         (str(root / "data" / "calibration" / "default"), "data/calibration/default"),
         (str(root / "data" / "calibration" / "default_1x1"), "data/calibration/default_1x1"),
         (str(root / "data" / "calibration" / "default_2x2"), "data/calibration/default_2x2"),
         (str(root / "data" / "calibration" / "stage" / "CE5FB902E1A4F7.json"), "data/calibration/stage"),
         (str(root / "calib.json"), ".")]
datas += copy_metadata("bleak")
python_ssl_binaries = [(path, "python_ssl") for name, path in get_imports(_ssl.__file__)
                       if path and Path(path).name.startswith(("libcrypto.", "libssl."))]
if len(python_ssl_binaries) != 2:
    raise RuntimeError("Could not find Python's two OpenSSL libraries")

a = Analysis(
    [str(root / "desktop" / "main.py")], pathex=[str(root)],
    binaries=python_ssl_binaries, datas=datas,
    hiddenimports=["serial.tools.list_ports", "serial.tools.list_ports_osx", "serial.serialposix",
                   "gi.repository.Aravis", "webview.platforms.cocoa",
                   *collect_submodules("bleak.backends.corebluetooth"),
                   "uvicorn.logging", "uvicorn.loops.asyncio", "uvicorn.protocols.http.h11_impl",
                   "uvicorn.protocols.websockets.websockets_impl", "uvicorn.lifespan.on"],
    hookspath=[str(root / "packaging" / "hooks")],
    hooksconfig={"gi": {"module-versions": {"Aravis": "0.8"}, "languages": []}},
    runtime_hooks=[],
    excludes=["PyQt5", "PyQt6", "PySide2", "PySide6", "tkinter", "gi.repository.Gtk",
              "gi.repository.WebKit2", "gi.repository.Gdk", "gi.repository.GdkPixbuf",
              "hs", "torch", "torchvision", "torcheval", "torchsummary", "tensorflow",
              "scipy", "sklearn", "numba", "llvmlite", "panel", "bokeh", "pandas",
              "rasterio", "osgeo", "colour", "matplotlib", "IPython", "notebook", "jupyterlab", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, [], exclude_binaries=True, name="CSBS", debug=False,
    bootloader_ignore_signals=False, strip=False, upx=False, console=False,
    argv_emulation=False, target_arch="arm64", codesign_identity=None, entitlements_file=None,
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="CSBS")
app = BUNDLE(
    coll, name="CSBS.app", icon=str(root / "build" / "macos" / "CSBS.icns"),
    bundle_identifier="com.csbs.desktop",
    info_plist={"CFBundleName": "CSBS", "CFBundleDisplayName": "CSBS",
                "CFBundleShortVersionString": version, "CFBundleVersion": "25",
                "LSMinimumSystemVersion": deployment_target, "NSHighResolutionCapable": True,
                "NSCameraUsageDescription": "CSBS использует камеру для гиперспектральной съёмки.",
                "NSBluetoothAlwaysUsageDescription": "CSBS использует Bluetooth для поиска слайдера YC Onion и управления его движением при съёмке.",
                "NSAppTransportSecurity": {"NSAllowsLocalNetworking": True}},
)
