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

    assert summary["boards"] >= 30
    assert summary["docs"] >= 8

    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert "m5stack_cardputer_adv" in index_html
    assert "m5stack_core2" in index_html
    assert "m5stack_nanoc6" in index_html
    assert "m5stack_stamp_c3" in index_html
    assert "generic_esp32c3" in index_html
    assert "generic_esp32c3_oled_042" in index_html
    assert "seeed_xiao_esp32c6" in index_html
    assert "waveshare_esp32s3_zero" in index_html
    assert "cyd_esp32_2432s028" in index_html
    assert "lilygo_t_deck" in index_html
    assert "adafruit_feather_esp32s3_tft" in index_html
    assert "heltec_wifi_lora_32_v3" in index_html
    assert "github.com/sponsors/PylotOS" in index_html
    assert "patreon.com/PylotOS" in index_html
    assert "./assets/brand/pylotos-mark.svg" in index_html
    assert "Brand Kit" not in index_html
    assert not (out_dir / "docs" / "Brand-Guidelines.html").exists()
    assert not (out_dir / "assets" / "brand" / "BRAND.md").exists()
    assert (out_dir / ".nojekyll").is_file()
    assert (out_dir / "favicon.ico").is_file()
    assert (out_dir / "favicon.svg").is_file()

    flash_html = (out_dir / "flash" / "index.html").read_text(encoding="utf-8")
    assert "pylotos_flash_prov_v1" in flash_html
    assert "prov-remember" in flash_html
    assert "prov-ota-key" in flash_html
    assert "lan-ota" in flash_html
    assert "ota-fleet-table" in flash_html
    assert "lcd-canvas" in flash_html
    assert "lcd-stream-btn" in flash_html
    assert "lcd-shot-btn" in flash_html
    assert "vendor-filter-bar" in flash_html
    assert "board-search" in flash_html
    assert 'data-chip-filter="esp32c3"' in flash_html
    assert 'data-vendor-filter="Generic"' in flash_html
    assert 'data-vendor-filter="Seeed Studio"' in flash_html
    assert 'data-vendor-filter="Waveshare"' in flash_html
    assert 'data-vendor-filter="LilyGO"' in flash_html
    assert 'data-vendor-filter="Sunton / CYD"' in flash_html
    assert 'data-vendor-filter="Adafruit"' in flash_html
    assert 'data-vendor-filter="Heltec"' in flash_html
    assert (out_dir / "flash" / "fb_stream.js").is_file()
    assert (out_dir / "flash" / "ota_lan.js").is_file()
    assert (out_dir / "apps" / "index.html").is_file()
    assert (out_dir / "app" / "index.html").is_file()
    assert (out_dir / "apps" / "app_mgr.js").is_file()
    assert (out_dir / "apps" / "github_source.js").is_file()
    assert (out_dir / "apps" / "apps_ui.js").is_file()
    assert (out_dir / "apps" / "ota_lan.js").is_file()
    assert (out_dir / "apps" / "fb_stream.js").is_file()
    assert "apps/index.html" in index_html
    assert "../apps/index.html" in flash_html
    apps_html = (out_dir / "apps" / "index.html").read_text(encoding="utf-8")
    assert "studio-overrides-list" in apps_html
    assert "insp-logs-pre" in apps_html
    assert "studio-panel-github" in apps_html
    assert "gh-watch-btn" in apps_html
    assert "local-watch-btn" in apps_html
    assert "devhooks-card" in apps_html
    assert "apps-sel-outdated-commit" in apps_html
    assert "dev-git-panel" in apps_html
    assert "dev-git-save-btn" in apps_html
    assert "sdk:smart_thermostat.py" in apps_html
    assert "sdk-import-banner" in apps_html
    assert "sdk-import-deploy-btn" in apps_html

    manifest = json.loads((out_dir / "site.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] == "PylotOS"
    assert len(manifest["icons"]) == 2

    # Verify mobile-responsive navbar toggle, collapsible docs sidebar, and CSS breakpoints
    assert 'id="nav-toggle"' in index_html
    assert 'id="nav-toggle"' in flash_html
    assert 'id="nav-toggle"' in apps_html
    getting_started = (out_dir / "docs" / "Getting-Started.html").read_text(encoding="utf-8")
    assert 'id="nav-toggle"' in getting_started
    assert 'id="docs-nav-toggle"' in getting_started
    assert 'id="docs-sidebar-body"' in getting_started
    css_text = (out_dir / "style.css").read_text(encoding="utf-8")
    assert "@media (max-width: 920px)" in css_text
    assert "@media (max-width: 640px)" in css_text
    assert ".nav-toggle" in css_text
    assert ".docs-nav-toggle" in css_text

    # Verify every relative href/src in generated HTML pages resolves to a real file
    for html_file in [
        out_dir / "index.html",
        out_dir / "flash" / "index.html",
        out_dir / "apps" / "index.html",
        *(out_dir / "docs").glob("*.html"),
    ]:
        content = html_file.read_text(encoding="utf-8")
        for attr_val in re.findall(r'(?:href|src)="([^"]+)"', content):
            if attr_val.startswith(("http://", "https://", "mailto:", "#")):
                continue
            target_path = attr_val.split("#", 1)[0].split("?", 1)[0]
            if not target_path:
                continue
            resolved = (html_file.parent / target_path).resolve()
            assert resolved.is_file(), (
                f"Broken relative asset/page link {attr_val!r} in {html_file} -> {resolved}"
            )


def test_web_flasher_manifests_and_offsets(tmp_path: Path) -> None:
    """Verify Web Flasher stages *-full.bin images and writes valid ESP Web Tools manifests."""
    fw_dir = tmp_path / "firmware_bundle"
    samples = [
        ("m5stack_cardputer_adv", "ESP32-S3", 0),
        ("m5stack_core2", "ESP32", 4096),
        ("m5stack_nanoc6", "ESP32-C6", 0),
        ("generic_esp32c3", "ESP32-C3", 0),
        ("generic_esp32", "ESP32", 4096),
    ]
    for board_id, _, _ in samples:
        art_dir = fw_dir / f"pylotos-{board_id}-firmware"
        art_dir.mkdir(parents=True)
        (art_dir / f"pylotos-{board_id}-0.1.0-test-full.bin").write_bytes(b"\xe9\x00\x00\x00" * 64)
        (art_dir / f"pylotos-{board_id}-0.1.0-test-ota.bin").write_bytes(
            (b"\xe9" + b"\x00" * 31 + b"\x32\x54\xcd\xab" + b"\x00" * 28) * 16
        )

    out_dir = tmp_path / "_site"
    summary = build_site(out_dir, firmware_dir=fw_dir)
    assert summary["flasher_manifests"] == len(samples)

    for board_id, expected_family, expected_offset in samples:
        manifest_path = out_dir / "flash" / "manifests" / f"{board_id}.json"
        assert manifest_path.is_file(), f"Missing ESP Web Tools manifest for {board_id}"
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        assert data["version"] == "0.1.0-test"
        assert data["new_install_prompt_erase"] is True
        assert len(data["builds"]) == 1
        build = data["builds"][0]
        assert build["chipFamily"] == expected_family
        assert len(build["parts"]) == 1
        part = build["parts"][0]
        assert part["offset"] == expected_offset
        bin_target = (manifest_path.parent / part["path"]).resolve()
        assert bin_target.is_file(), f"Manifest binary target missing: {bin_target}"

    catalog = json.loads((out_dir / "flash" / "catalog.json").read_text(encoding="utf-8"))
    assert catalog["staged_boards"] == len(samples)
    assert catalog["release_version"] == "0.1.0-test"
    ota_entries = [b for b in catalog["boards"] if b["ota_ready"]]
    assert len(ota_entries) == len(samples)
    for entry in ota_entries:
        assert len(entry["ota_sha256"]) == 64
        ota_path = out_dir / "flash" / entry["ota_download"].removeprefix("./")
        assert ota_path.is_file()
