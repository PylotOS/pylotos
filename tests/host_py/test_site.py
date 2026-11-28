"""Host unit tests verifying the PylotOS Brand Kit assets and static site generator."""

from __future__ import annotations

import json
import re
from pathlib import Path

from build_site import build_site

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BRAND_DIR = REPO_ROOT / "docs" / "assets" / "brand"


def test_brand_kit_assets_present_and_valid() -> None:
    """Verify all required Brand Kit SVG, PNG, ICO, and guideline files exist."""
    expected_svgs = [
        "pylotos-mark.svg",
        "favicon.svg",
        "pylotos-lockup-dark.svg",
        "pylotos-lockup-light.svg",
        "pylotos-stacked-dark.svg",
        "pylotos-mono-white.svg",
        "pylotos-mono-black.svg",
        "readme-banner-dark.svg",
        "readme-banner-light.svg",
    ]
    for name in expected_svgs:
        path = BRAND_DIR / name
        assert path.is_file(), f"Missing Brand Kit SVG: {path}"
        content = path.read_text(encoding="utf-8")
        assert content.lstrip().startswith("<svg "), f"Invalid SVG header: {path}"
        assert "</svg>" in content, f"Unclosed SVG tag: {path}"

    expected_binaries = [
        "github-avatar-512.png",
        "social-preview-1280x640.png",
        "favicon.ico",
        "apple-touch-icon.png",
        "icon-192.png",
        "icon-512.png",
        "boot-cardputer-240x135.png",
        "boot-core2-320x240.png",
    ]
    for name in expected_binaries:
        path = BRAND_DIR / name
        assert path.is_file(), f"Missing Brand Kit binary asset: {path}"
        assert path.stat().st_size > 500, f"Suspiciously small asset: {path}"

    brand_doc = BRAND_DIR / "BRAND.md"
    assert brand_doc.is_file()
    assert "#0B1120" in brand_doc.read_text(encoding="utf-8")


def test_static_site_build_and_internal_links(tmp_path: Path) -> None:
    """Build the complete static site and check boards, docs, manifest, and relative links."""
    out_dir = tmp_path / "_site"
    summary = build_site(out_dir)

    assert summary["boards"] >= 12
    assert summary["docs"] >= 8

    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert "m5stack_cardputer_adv" in index_html
    assert "m5stack_core2" in index_html
    assert "m5stack_nanoc6" in index_html
    assert "./assets/brand/pylotos-mark.svg" in index_html
    assert "Brand Kit" not in index_html
    assert not (out_dir / "docs" / "Brand-Guidelines.html").exists()
    assert not (out_dir / "assets" / "brand" / "BRAND.md").exists()
    assert (out_dir / ".nojekyll").is_file()
    assert (out_dir / "favicon.ico").is_file()
    assert (out_dir / "favicon.svg").is_file()

    manifest = json.loads((out_dir / "site.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] == "PylotOS"
    assert len(manifest["icons"]) == 2

    # Verify every relative href/src in generated HTML pages resolves to a real file
    for html_file in [out_dir / "index.html", *(out_dir / "docs").glob("*.html")]:
        content = html_file.read_text(encoding="utf-8")
        for attr_val in re.findall(r'(?:href|src)="([^"]+)"', content):
            if attr_val.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target_path = attr_val.split("#", 1)[0]
            if not target_path:
                continue
            resolved = (html_file.parent / target_path).resolve()
            assert resolved.is_file(), (
                f"Broken relative asset/page link {attr_val!r} in {html_file} -> {resolved}"
            )
