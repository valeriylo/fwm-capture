"""Text files in CSBS are UTF-8 on every platform.

Without an explicit encoding Python uses the Windows code page (cp1252 on most
machines), so profiles, metadata and logs with Russian text fail to load or
save there. The packaged Windows app also runs in UTF-8 mode
(packaging/windows.spec), but running from source does not, so the code
itself must name the encoding.
"""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_DIRS = ("services", "shared", "desktop", "tis_camera")
FILE_HANDLERS = {"FileHandler", "RotatingFileHandler", "TimedRotatingFileHandler", "WatchedFileHandler"}
# .open() calls on objects that are not files: zip members, serial ports.
NOT_FILES = {
    ("services/dark_current/store.py", "archive.open('mean.npy')"),
    ("services/hsi/export.py", "archive.open(info, 'w')"),
    ("services/zifon/service.py", "connection.open()"),
}


def _keyword(call: ast.Call, name: str):
    return next((item for item in call.keywords if item.arg == name), None)


def _text_mode(call: ast.Call, position: int) -> bool:
    keyword = _keyword(call, "mode")
    node = keyword.value if keyword else (call.args[position] if len(call.args) > position else None)
    if node is None:
        return True
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return "b" not in node.value
    return True  # a computed mode may be text: name the encoding


def default_encoding_calls(source: str, relative: str) -> list[str]:
    tree = ast.parse(source, filename=relative)
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or _keyword(node, "encoding") is not None:
            continue
        function = node.func
        name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", None)
        owner = ast.unparse(function.value) if isinstance(function, ast.Attribute) else ""
        text = ast.unparse(node)
        if name == "open" and isinstance(function, ast.Name):
            problem = _text_mode(node, 1)
        elif name == "open" and owner not in {"os", "tarfile", "zipfile"}:
            problem = _text_mode(node, 0) and (relative, text) not in NOT_FILES
        elif name == "read_text":
            problem = not node.args
        elif name == "write_text":
            problem = len(node.args) < 2
        elif name in FILE_HANDLERS:
            problem = True
        elif owner == "subprocess" and name in {"run", "check_output", "Popen", "call", "check_call"}:
            flag = _keyword(node, "text") or _keyword(node, "universal_newlines")
            problem = flag is not None and not (isinstance(flag.value, ast.Constant) and flag.value.value is False)
        else:
            problem = False
        if problem:
            found.append(f"{relative}:{node.lineno}: {text[:120]}")
    return found


def test_runtime_text_io_names_its_encoding():
    found = []
    for directory in RUNTIME_DIRS:
        for path in sorted((ROOT / directory).rglob("*.py")):
            found += default_encoding_calls(path.read_text(encoding="utf-8"), path.relative_to(ROOT).as_posix())
    assert not found, "Text IO without encoding= (cp1252 on Windows):\n" + "\n".join(found)


def test_the_check_sees_default_encoding_calls():
    source = (
        "from pathlib import Path\n"
        "import subprocess\n"
        "Path('a').read_text()\n"
        "Path('a').write_text('x')\n"
        "open('a', 'w')\n"
        "Path('a').open()\n"
        "subprocess.run(['x'], text=True)\n"
        "Path('a').read_text(encoding='utf-8')\n"
        "open('a', 'rb')\n"
    )
    found = default_encoding_calls(source, "services/sample.py")
    assert [line.split(":")[1] for line in found] == ["3", "4", "5", "6", "7"]
