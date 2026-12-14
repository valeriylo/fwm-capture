"""Inspect Windows PE files without executing them or requiring Windows."""
from __future__ import annotations

import argparse
import json
import struct
from pathlib import Path


SYSTEM_DLLS = {
    "advapi32.dll", "avicap32.dll", "bcrypt.dll", "bcryptprimitives.dll", "cabinet.dll", "cfgmgr32.dll", "comctl32.dll",
    "comdlg32.dll", "crypt32.dll", "d3d11.dll", "dbghelp.dll", "dnsapi.dll",
    "dwmapi.dll", "dxgi.dll", "gdi32.dll", "gdiplus.dll", "imm32.dll",
    "iphlpapi.dll", "kernel32.dll", "mf.dll", "mfplat.dll", "mfreadwrite.dll",
    "mscoree.dll", "msi.dll", "msimg32.dll", "msvcrt.dll", "ncrypt.dll", "netapi32.dll",
    "normaliz.dll", "ntdll.dll", "ole32.dll", "oleacc.dll", "oleaut32.dll", "opengl32.dll", "powrprof.dll",
    "psapi.dll", "rpcrt4.dll", "secur32.dll", "setupapi.dll", "shell32.dll",
    "shlwapi.dll", "ucrtbase.dll", "user32.dll", "userenv.dll", "uxtheme.dll",
    "version.dll", "winhttp.dll", "wininet.dll", "winmm.dll", "winspool.drv",
    "wintrust.dll", "wldap32.dll", "ws2_32.dll", "wsock32.dll", "wtsapi32.dll",
}


def inspect_pe(path: Path) -> dict:
    data = path.read_bytes()
    if len(data) < 64 or data[:2] != b"MZ":
        raise ValueError(f"Not a Windows executable: {path}")
    pe = struct.unpack_from("<I", data, 60)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError(f"Invalid PE header: {path}")
    machine, count = struct.unpack_from("<HH", data, pe + 4)
    optional_size = struct.unpack_from("<H", data, pe + 20)[0]
    optional = pe + 24
    magic = struct.unpack_from("<H", data, optional)[0]
    directories = optional + {0x10B: 96, 0x20B: 112}[magic]
    sections = []
    for index in range(count):
        start = optional + optional_size + index * 40
        virtual_size, address, raw_size, raw_start = struct.unpack_from("<IIII", data, start + 8)
        sections.append((address, max(virtual_size, raw_size), raw_start))

    def offset(rva):
        for address, size, start in sections:
            if address <= rva < address + size:
                return start + rva - address
        raise ValueError(f"Invalid PE address in {path}: {rva}")

    def name(rva):
        start = offset(rva)
        end = data.index(b"\0", start)
        return data[start:end].decode("ascii").lower()

    imports = set()
    import_rva, _ = struct.unpack_from("<II", data, directories + 8)
    if import_rva:
        cursor = offset(import_rva)
        while any(data[cursor:cursor + 20]):
            imports.add(name(struct.unpack_from("<I", data, cursor + 12)[0]))
            cursor += 20
    delay_rva, _ = struct.unpack_from("<II", data, directories + 13 * 8)
    if delay_rva:
        cursor = offset(delay_rva)
        image_base = struct.unpack_from("<I" if magic == 0x10B else "<Q", data,
                                        optional + (28 if magic == 0x10B else 24))[0]
        while any(data[cursor:cursor + 32]):
            attributes, name_address = struct.unpack_from("<II", data, cursor)
            imports.add(name(name_address if attributes & 1 else name_address - image_base))
            cursor += 32
    clr_rva, _ = struct.unpack_from("<II", data, directories + 14 * 8)
    managed = bool(clr_rva)
    requires_32bit = bool(struct.unpack_from("<I", data, offset(clr_rva) + 16)[0] & 2) if managed else False
    return {"machine": hex(machine), "managed": managed,
            "requires_32bit": requires_32bit, "imports": sorted(imports)}


def audit_bundle(root: Path) -> dict:
    if not root.is_dir():
        raise ValueError(f"Windows bundle directory does not exist: {root}")
    binaries = sorted(path for path in root.rglob("*")
                      if path.is_file() and path.suffix.lower() in {".exe", ".dll", ".pyd"})
    if not binaries:
        raise ValueError(f"Windows bundle contains no PE files: {root}")
    available = {path.name.lower() for path in binaries}
    missing = {}
    incompatible = []
    for path in binaries:
        info = inspect_pe(path)
        relative = str(path.relative_to(root))
        # NSIS uses a 32-bit launcher/installer to start the 64-bit Python process.
        nsis_launcher = path == root / "CSBS.exe"
        if info["machine"] != "0x8664" and not nsis_launcher:
            if not (info["managed"] and not info["requires_32bit"]):
                incompatible.append(relative)
        unresolved = [name for name in info["imports"] if name not in available
                      and name not in SYSTEM_DLLS
                      and not name.startswith(("api-ms-win-", "ext-ms-win-"))]
        if unresolved:
            missing[relative] = unresolved
    return {"pe_files": len(binaries), "incompatible_architectures": incompatible,
            "unresolved_imports": missing, "execution_tested": False}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    try:
        report = audit_bundle(args.bundle.resolve())
    except (OSError, ValueError, KeyError, struct.error) as exc:
        parser.error(str(exc))
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return int(bool(report["incompatible_architectures"] or report["unresolved_imports"]))


if __name__ == "__main__":
    raise SystemExit(main())
