"""Static AST guard ensuring frozen `kernel/` Python avoids CPython-only `str` methods."""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
KERNEL_DIR = REPO_ROOT / "kernel"

FORBIDDEN_STR_METHODS = frozenset(
    {
        "isalnum",
        "isascii",
        "isdecimal",
        "isnumeric",
        "isidentifier",
        "isprintable",
        "istitle",
        "removeprefix",
        "removesuffix",
        "splitlines",
        "title",
        "capitalize",
        "swapcase",
        "casefold",
        "zfill",
        "ljust",
        "rjust",
        "expandtabs",
        "maketrans",
        "translate",
    }
)


def test_kernel_avoids_cpython_only_str_methods() -> None:
    """Reject CPython-only `str` methods missing or optional in MicroPython ESP32."""
    violations: list[str] = []
    scan_dirs = [KERNEL_DIR]
    sdk_ui_dir = REPO_ROOT / "libs" / "pylotos-sdk" / "src" / "pylotos" / "ui"
    if sdk_ui_dir.is_dir():
        scan_dirs.append(sdk_ui_dir)
    for base_dir in scan_dirs:
        for py_path in sorted(base_dir.rglob("*.py")):
            tree = ast.parse(py_path.read_text(encoding="utf-8"), str(py_path))
            rel = py_path.relative_to(REPO_ROOT).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in FORBIDDEN_STR_METHODS:
                        violations.append(f"{rel}:{node.lineno}: .{node.func.attr}()")
    assert violations == [], f"Unsupported MicroPython str method(s): {violations}"
