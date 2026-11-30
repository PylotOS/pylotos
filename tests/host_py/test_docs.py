"""Host unit tests verifying PylotOS Wiki pages and internal tutorial links."""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
WIKI_DIR = REPO_ROOT / "docs" / "wiki"


def test_wiki_core_pages_exist() -> None:
    """Verify core Wiki entry points and tutorials exist and are non-empty."""
    required = [
        "Home.md",
        "_Sidebar.md",
        "Getting-Started.md",
        "Supported-Boards.md",
        "Tutorial-First-Flash-Cardputer-ADV.md",
        "Tutorial-First-Flash-Core2.md",
        "Tutorial-LAN-App-and-Config-Manager.md",
        "Tutorial-Architecture-C-and-Python.md",
        "Tutorial-GitHub-PR-Workflow.md",
        "Porting-a-New-Board.md",
    ]
    for name in required:
        path = WIKI_DIR / name
        assert path.is_file(), f"Missing required Wiki page: {path}"
        assert len(path.read_text(encoding="utf-8").strip()) > 100


def test_wiki_sidebar_links_resolve() -> None:
    """Ensure every internal Wiki link in `_Sidebar.md` points to an existing `.md` file."""
    sidebar = (WIKI_DIR / "_Sidebar.md").read_text(encoding="utf-8")
    for target in re.findall(r"\[[^\]]+\]\(([^)]+)\)", sidebar):
        if target.startswith(("http://", "https://")):
            continue
        expected_file = WIKI_DIR / f"{target}.md"
        assert expected_file.is_file(), f"Broken Wiki sidebar link: {target!r} -> {expected_file}"
