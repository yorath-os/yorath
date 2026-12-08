"""The gateway package runs in its own image: Python 3.13, mitmproxy and nothing of the core."""

import ast
import sys
from pathlib import Path

from yorath.enforcement.nsgateway.__main__ import arguments

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "yorath" / "enforcement" / "nsgateway"
FILES = sorted(PACKAGE.glob("*.py"))


def test_the_package_is_written_in_the_syntax_of_python_3_12():
    assert [f.name for f in FILES] == [
        "__init__.py",
        "__main__.py",
        "addon.py",
        "rules.py",
        "sync.py",
    ]
    for file in FILES:
        ast.parse(file.read_text(), filename=str(file), feature_version=(3, 12))


def test_the_package_imports_the_standard_library_mitmproxy_and_itself_only():
    imported: set[str] = set()
    for file in FILES:
        for node in ast.walk(ast.parse(file.read_text())):
            if isinstance(node, ast.Import):
                imported |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, f"{file.name}: a relative import"
                imported.add(node.module or "")
    foreign = sorted(
        m for m in imported
        if m.split(".")[0] not in sys.stdlib_module_names
        and not m.startswith(("mitmproxy", "yorath.enforcement.nsgateway"))
    )  # fmt: skip
    assert foreign == []
    assert "yorath.enforcement.nsgateway.rules" in imported  # the anchor: imports were read


def test_only_the_adapter_imports_mitmproxy():
    for file in FILES:
        uses = "mitmproxy" in {
            (n.module or "").split(".")[0]
            for n in ast.walk(ast.parse(file.read_text()))
            if isinstance(n, ast.ImportFrom)
        }
        assert uses == (file.name == "addon.py"), file.name


def test_the_command_line_of_the_gateway():
    args = arguments({
        "YORATH_GW_MAIL": "993=tls://imap.example.com:993,1025=tcp://relay:25",
        "YORATH_GW_CONFDIR": "/ca",
    })  # fmt: skip
    assert args[:7] == [
        "mitmdump", "--mode", "regular@3128", "--mode", "reverse:tls://imap.example.com:993@993",
        "--mode", "reverse:tcp://relay:25@1025",
    ]  # fmt: skip
    assert args[7:15] == [
        "--set", "confdir=/ca", "--set", "block_global=false", "--set",
        "connection_strategy=lazy", "--set", "flow_detail=0",
    ]  # fmt: skip
    assert args[-3:-1] == ["-q", "-s"] and args[-1].endswith("/nsgateway/addon.py")
    assert arguments({})[:3] == ["mitmdump", "--mode", "regular@3128"]
