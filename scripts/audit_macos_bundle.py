"""Reject application bundles with unresolved external native dependencies."""
import argparse
import subprocess
from pathlib import Path

from macholib.MachO import MachO
from macholib.mach_o import LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_RPATH

parser = argparse.ArgumentParser()
parser.add_argument("app", type=Path)
parser.add_argument("--fix-rpaths", action="store_true")
args = parser.parse_args()
root = args.app.resolve()
failures = []
count = 0
modified = False
if args.fix_rpaths:
    frameworks = root / "Contents" / "Frameworks"
    openssl = frameworks / "python_ssl"
    # OpenCV ships an older OpenSSL with the same filenames. PyInstaller's
    # top-level aliases may select it for Python; keep Python's ABI separate.
    for name in ("libssl.3.dylib", "libcrypto.3.dylib"):
        path = openssl / name
        if not path.is_file():
            raise SystemExit(f"Missing Python OpenSSL library: {path}")
        subprocess.run(["install_name_tool", "-id", f"@rpath/python_ssl/{name}", str(path)], check=True)
    subprocess.run(["install_name_tool", "-change", "@rpath/libcrypto.3.dylib",
                    "@loader_path/libcrypto.3.dylib", str(openssl / "libssl.3.dylib")], check=True)
    extensions = list((frameworks / "python3.10" / "lib-dynload").glob("_ssl*.so"))
    extensions += list((frameworks / "python3.10" / "lib-dynload").glob("_hashlib*.so"))
    for extension in extensions:
        command = ["install_name_tool"]
        for name in ("libssl.3.dylib", "libcrypto.3.dylib"):
            command.extend(["-change", f"@rpath/{name}", f"@rpath/python_ssl/{name}"])
        subprocess.run(command + [str(extension)], check=True)
    for path in [openssl / "libcrypto.3.dylib", openssl / "libssl.3.dylib", *extensions]:
        subprocess.run(["codesign", "--force", "--sign", "-", str(path)], check=True)
    modified = True
for path in root.rglob("*"):
    if path.is_symlink() or not path.is_file():
        continue
    with path.open("rb") as file:
        magic = file.read(4)
    if magic not in (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca"):
        continue
    count += 1
    obsolete_rpaths = set()
    for header in MachO(str(path)).headers:
        for command, _, data in header.commands:
            if command.cmd not in {LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_RPATH}:
                continue
            name = data.split(b"\0", 1)[0].decode()
            if name.startswith("/") and not name.startswith(("/System/", "/usr/lib/")):
                if command.cmd == LC_RPATH and args.fix_rpaths:
                    obsolete_rpaths.add(name)
                else:
                    failures.append(f"{path.relative_to(root)}: {name}")
            if name.startswith("@loader_path/"):
                dependency = path.parent / name.removeprefix("@loader_path/")
                if not dependency.exists():
                    failures.append(f"{path.relative_to(root)}: missing {name}")
    if obsolete_rpaths:
        # Some scientific wheels retain unused compiler-machine search paths.
        # Remove those fallbacks, then renew the affected library signature.
        command = ["install_name_tool"]
        for name in sorted(obsolete_rpaths):
            command.extend(["-delete_rpath", name])
        subprocess.run(command + [str(path)], check=True)
        subprocess.run(["codesign", "--force", "--sign", "-", str(path)], check=True)
        modified = True
if failures:
    raise SystemExit("External/missing native dependencies:\n" + "\n".join(failures))
if modified:
    subprocess.run(["codesign", "--force", "--sign", "-", str(root)], check=True)
subprocess.run(["codesign", "--verify", "--deep", "--strict", str(root)], check=True)
print(f"Native dependency audit passed: {count} Mach-O files")
