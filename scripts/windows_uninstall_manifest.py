"""Generate exact NSIS uninstall commands, preserving every unknown file."""
from __future__ import annotations

import argparse
from pathlib import Path


def nsis_path(relative: Path) -> str:
    text = str(relative).replace("/", "\\")
    if any(character in text for character in ('"', "\n", "\r")):
        raise ValueError(f"Unsupported installer filename: {relative}")
    return text.replace("$", "$$")


def generate(stage: Path, output: Path) -> None:
    stage = stage.resolve(strict=True)
    files = []
    directories = set()
    for path in stage.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Installer staging may not contain symlinks: {path}")
        relative = path.relative_to(stage)
        if path.is_file():
            files.append(relative)
        elif path.is_dir():
            directories.add(relative)
    files = sorted((set(files) | {Path("CSBS.exe")}) - {Path("uninstall.exe")},
                   key=lambda path: (0 if str(path) == "CSBS.exe" else 1, str(path)))
    lines = ["; Generated from this exact payload; never recursively remove directories."]
    for relative in files:
        filename = "$INSTDIR\\" + nsis_path(relative)
        lines += [f'IfFileExists "{filename}" 0 +4', "ClearErrors", f'Delete "{filename}"',
                  "IfErrors uninstall_failed"]
    for relative in sorted(directories, key=lambda path: (-len(path.parts), str(path))):
        lines.append(f'RMDir "$INSTDIR\\{nsis_path(relative)}"')
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", type=Path)
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    generate(arguments.stage, arguments.output)
