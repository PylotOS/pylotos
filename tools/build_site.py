#!/usr/bin/env python3
"""Static site and Web Flasher generator for PylotOS (pylotos.org).

Builds the complete static website from single-source-of-truth repository files
with zero third-party Python dependencies:

1. Reads all ``boards/*/board.json`` profiles to populate the interactive
   multi-board compatibility matrix on the landing page and Web Flasher.
2. Converts all ``docs/wiki/*.md`` tutorials into styled, sidebar-navigated,
   searchable HTML documentation pages.
3. Generates a zero-CORS browser Web Flasher at ``flash/index.html`` powered by
   ESP Web Tools (WebSerial) with per-board ``flash/manifests/<board>.json``
   files and same-origin ``*-full.bin`` firmware images when ``--firmware-dir``
   is supplied.
4. Copies only the required runtime web icons, logo lockup, OpenGraph card,
   boot-splash previews, and ``site.webmanifest`` into the output directory
   using relative paths so the site works identically on both
   ``pylotos.github.io/pylotos/`` and ``pylotos.org``.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from modules_registry import export_web_catalog  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
BOARDS_DIR = REPO_ROOT / "boards"
WIKI_DIR = REPO_ROOT / "docs" / "wiki"
BRAND_DIR = REPO_ROOT / "docs" / "assets" / "brand"
WEBSITE_DIR = REPO_ROOT / "website"

REFERENCE_BOARDS = {"m5stack_cardputer_adv", "m5stack_core2"}

CHIP_FAMILY_MAP: dict[str, str] = {
    "esp32": "ESP32",
    "esp32s2": "ESP32-S2",
    "esp32s3": "ESP32-S3",
    "esp32c3": "ESP32-C3",
    "esp32c6": "ESP32-C6",
}

BOARD_BOOT_HINTS: dict[str, str] = {
    "m5stack_cardputer_adv": (
        "Slide the power switch OFF, hold the G0 (Boot) button, connect USB-C "
        "(or turn power ON), wait 1 second, then release G0."
    ),
    "m5stack_cardputer": (
        "Slide the power switch OFF, hold the G0 (Boot) button, connect USB-C "
        "(or turn power ON), wait 1 second, then release G0."
    ),
    "m5stack_cores3": (
        "Connect USB-C and hold the Reset button for ~2 seconds until the green "
        "LED turns on to enter ESP32-S3 ROM download mode."
    ),
    "m5stack_atoms3": (
        "Connect USB-C and hold the side Reset button for ~2 seconds until the "
        "green LED lights to enter ESP32-S3 download mode."
    ),
    "m5stack_atoms3r": (
        "Connect USB-C and hold the side Reset button for ~2 seconds until the "
        "green LED lights to enter ESP32-S3 download mode."
    ),
    "m5stack_dial": (
        "Connect USB-C and hold the rear Reset/Boot button for ~2 seconds to "
        "enter ESP32-S3 ROM download mode."
    ),
    "m5stack_nanoc6": (
        "Hold down the front button while plugging the USB-C cable into your "
        "computer to enter ESP32-C6 ROM download mode."
    ),
}

DEFAULT_ESP32_BOOT_HINT = (
    "Connect via USB-C. Classic ESP32 boards enter download mode automatically "
    "over the USB-UART bridge (install CP210x / CH9102 drivers if no serial port appears)."
)


@dataclass(frozen=True)
class BoardRecord:
    """Normalized metadata for a single PylotOS board profile."""

    board_id: str
    name: str
    vendor: str
    category: str
    chip: str
    flash_mib: int
    psram_mib: int
    partition_profile: str
    flash_offset: str
    is_reference: bool
    boot_hint_override: str = ""

    @property
    def chip_family(self) -> str:
        """Return the ESP Web Tools ``chipFamily`` identifier for this board."""
        return CHIP_FAMILY_MAP.get(self.chip.lower(), self.chip.upper())

    @property
    def flash_offset_int(self) -> int:
        """Return the integer flash start offset (e.g. ``0`` or ``4096``)."""
        return int(self.flash_offset, 16)

    @property
    def boot_hint(self) -> str:
        """Return hardware-specific USB download mode instructions."""
        if self.boot_hint_override:
            return self.boot_hint_override
        return BOARD_BOOT_HINTS.get(self.board_id, DEFAULT_ESP32_BOOT_HINT)


@dataclass(frozen=True)
class FirmwareAsset:
    """Staged ``*-full.bin`` firmware image discovered for the Web Flasher."""

    board_id: str
    version: str
    filename: str
    source_path: Path
    size_bytes: int
    sha256: str


@dataclass(frozen=True)
class SidebarItem:
    """Navigation link entry parsed from ``docs/wiki/_Sidebar.md``."""

    label: str
    href: str
    slug: str | None
    external: bool


def sha256_file(path: Path) -> str:
    """Compute the lowercase hex SHA-256 checksum of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_boards(boards_dir: Path = BOARDS_DIR) -> list[BoardRecord]:
    """Load and sort all board profiles from ``boards/*/board.json``.

    Active reference boards (Cardputer ADV and Core2) are listed first,
    followed by remaining boards sorted alphabetically by ``board_id``.

    Args:
        boards_dir: Directory containing per-board profile subdirectories.

    Returns:
        Sorted list of ``BoardRecord`` entries.
    """
    records: list[BoardRecord] = []
    for manifest_path in sorted(boards_dir.glob("*/board.json")):
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        board_id = data["board_id"]
        default_vendor = "Generic" if board_id.startswith("generic_") else "M5Stack"
        records.append(
            BoardRecord(
                board_id=board_id,
                name=data.get("board_name") or data.get("name") or board_id,
                vendor=str(data.get("vendor") or default_vendor),
                category=str(data.get("category") or "board"),
                chip=data["chip"],
                flash_mib=int(data.get("flash_mb", data.get("flash_mib", 4))),
                psram_mib=int(data.get("psram_mb", data.get("psram_mib", 0))),
                partition_profile=data.get(
                    "partition_table", data.get("partition_profile", "")
                ),
                flash_offset=data["flash_offset"],
                is_reference=board_id in REFERENCE_BOARDS,
                boot_hint_override=str(data.get("boot_hint") or ""),
            )
        )

    records.sort(key=lambda r: (0 if r.is_reference else (1 if r.vendor == "Generic" else 2), r.vendor, r.board_id))
    return records


def discover_firmware_bundles(
    firmware_dir: Path | None,
    boards: list[BoardRecord],
) -> tuple[dict[str, FirmwareAsset], str, list[Path]]:
    """Discover staged ``*-full.bin`` images from a Release or CI artifact folder.

    Supports both flat GitHub Release downloads and nested CI artifact
    subdirectories (``pylotos-<board>-firmware/*.bin``).

    Args:
        firmware_dir: Optional directory containing downloaded firmware files.
        boards: Known board profiles used to match filenames reliably.

    Returns:
        Tuple of ``(board_id -> FirmwareAsset, release_version, extra_files)``.
    """
    if firmware_dir is None or not firmware_dir.is_dir():
        return {}, "unreleased", []

    release_version = "dev"
    extra_files: list[Path] = []
    for meta_name in ("manifest.json", "SHA256SUMS.txt"):
        matches = sorted(firmware_dir.rglob(meta_name))
        if matches:
            extra_files.append(matches[0])
            if meta_name == "manifest.json":
                try:
                    manifest_data = json.loads(matches[0].read_text(encoding="utf-8"))
                    release_version = str(manifest_data.get("release_version", release_version))
                except (OSError, json.JSONDecodeError):
                    pass

    # Match longest board_id first so `m5stack_cardputer_adv` beats `m5stack_cardputer`.
    sorted_ids = sorted((b.board_id for b in boards), key=len, reverse=True)
    discovered: dict[str, FirmwareAsset] = {}

    def _is_variant_suffix(rest: str) -> bool:
        return bool(
            re.match(
                r"^(minimal|vision_camera|headless_iot|industrial|full|(?:default|minimal|vision_camera|headless_iot|industrial|full)-[0-9a-f]{6})-",
                rest,
            )
        )

    for bin_path in sorted(firmware_dir.rglob("*-full.bin")):
        fname = bin_path.name
        matched_id: str | None = None
        for board_id in sorted_ids:
            if fname.startswith(f"pylotos-{board_id}-"):
                matched_id = board_id
                break
        if matched_id is None:
            continue

        rest = fname.removeprefix(f"pylotos-{matched_id}-").removesuffix("-full.bin")
        is_var = _is_variant_suffix(rest)
        if matched_id in discovered and is_var:
            continue
        if matched_id in discovered and not is_var:
            # Prefer canonical default over previously matched variant
            pass

        version = rest
        if release_version == "dev" and version and not is_var:
            release_version = version

        discovered[matched_id] = FirmwareAsset(
            board_id=matched_id,
            version=version or release_version,
            filename=fname,
            source_path=bin_path,
            size_bytes=bin_path.stat().st_size,
            sha256=sha256_file(bin_path),
        )

    return discovered, release_version, extra_files


def discover_ota_bundles(
    firmware_dir: Path | None,
    boards: list[BoardRecord],
) -> dict[str, FirmwareAsset]:
    """Discover staged ``*-ota.bin`` images from a Release or CI artifact folder."""
    if firmware_dir is None or not firmware_dir.is_dir():
        return {}

    sorted_ids = sorted((b.board_id for b in boards), key=len, reverse=True)
    discovered: dict[str, FirmwareAsset] = {}

    def _is_variant_suffix(rest: str) -> bool:
        return bool(
            re.match(
                r"^(minimal|vision_camera|headless_iot|industrial|full|(?:default|minimal|vision_camera|headless_iot|industrial|full)-[0-9a-f]{6})-",
                rest,
            )
        )

    for bin_path in sorted(firmware_dir.rglob("*-ota.bin")):
        fname = bin_path.name
        matched_id: str | None = None
        for board_id in sorted_ids:
            if fname.startswith(f"pylotos-{board_id}-"):
                matched_id = board_id
                break
        if matched_id is None:
            continue

        rest = fname.removeprefix(f"pylotos-{matched_id}-").removesuffix("-ota.bin")
        if matched_id in discovered and _is_variant_suffix(rest):
            continue

        discovered[matched_id] = FirmwareAsset(
            board_id=matched_id,
            version=rest or "dev",
            filename=fname,
            source_path=bin_path,
            size_bytes=bin_path.stat().st_size,
            sha256=sha256_file(bin_path),
        )

    return discovered


def slugify_heading(text: str) -> str:
    """Create a URL-safe anchor ID from a Markdown heading string."""
    plain = re.sub(r"`([^`]+)`", r"\1", text)
    plain = re.sub(r"[^a-zA-Z0-9\s-]", "", plain).strip().lower()
    return re.sub(r"[\s-]+", "-", plain) or "section"


def rewrite_doc_href(raw_href: str, known_wiki_slugs: set[str]) -> str:
    """Rewrite GitHub Wiki and repository-relative links for rendered HTML docs."""
    if raw_href.startswith(("http://", "https://", "mailto:", "#")):
        return raw_href

    base, _, frag = raw_href.partition("#")
    suffix = f"#{frag}" if frag else ""

    stem = base.removesuffix(".md")
    if stem in known_wiki_slugs:
        return f"./{stem}.html{suffix}"
    if stem.startswith("docs/wiki/") and stem.removeprefix("docs/wiki/") in known_wiki_slugs:
        return f"./{stem.removeprefix('docs/wiki/')}.html{suffix}"

    return raw_href


def render_inline_markdown(text: str, known_wiki_slugs: set[str]) -> str:
    """Render inline Markdown formatting (code, links, bold, italic) to safe HTML."""
    code_tokens: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_tokens)
        code_tokens.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\x00CODE{idx}\x00"

    escaped = re.sub(r"`([^`]+)`", _stash_code, text)
    escaped = html.escape(escaped, quote=False)

    def _replace_link(match: re.Match[str]) -> str:
        label = match.group(1)
        href = rewrite_doc_href(match.group(2).strip(), known_wiki_slugs)
        attrs = ' target="_blank" rel="noopener noreferrer"' if href.startswith("http") else ""
        return f'<a href="{html.escape(href, quote=True)}"{attrs}>{label}</a>'

    escaped = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _replace_link, escaped)
    escaped = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", escaped)

    for idx, snippet in enumerate(code_tokens):
        escaped = escaped.replace(f"\x00CODE{idx}\x00", snippet)
    return escaped


def markdown_to_html(md_text: str, known_wiki_slugs: set[str]) -> str:
    """Convert GitHub-Flavored Markdown documentation into clean semantic HTML."""
    lines = md_text.splitlines()
    out: list[str] = []
    i = 0
    total = len(lines)

    while i < total:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < total and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            cls = f' class="language-{html.escape(lang, quote=True)}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_lines))}</code></pre>")
            continue

        if re.fullmatch(r"[-*_]{3,}", stripped):
            out.append("<hr>")
            i += 1
            continue

        heading_match = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            raw_title = heading_match.group(2).strip()
            anchor = slugify_heading(raw_title)
            rendered = render_inline_markdown(raw_title, known_wiki_slugs)
            out.append(f'<h{level} id="{anchor}">{rendered}</h{level}>')
            i += 1
            continue

        if stripped.startswith(">"):
            quote_lines: list[str] = []
            while i < total and lines[i].strip().startswith(">"):
                quote_lines.append(lines[i].strip().lstrip(">").strip())
                i += 1
            alert_cls = ""
            if quote_lines and re.match(r"^\[!(WARNING|CAUTION|IMPORTANT)\]$", quote_lines[0]):
                alert_cls = ' class="alert-warning"'
                quote_lines = quote_lines[1:]
            elif quote_lines and re.match(r"^\[!(NOTE|TIP)\]$", quote_lines[0]):
                quote_lines = quote_lines[1:]
            body = "<br>".join(
                render_inline_markdown(ql, known_wiki_slugs) for ql in quote_lines if ql
            )
            out.append(f"<blockquote{alert_cls}><p>{body}</p></blockquote>")
            continue

        if "|" in stripped and i + 1 < total and re.match(r"^\|?[\s:-]+\|", lines[i + 1].strip()):
            header_cells = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < total and "|" in lines[i].strip() and lines[i].strip():
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1

            thead = "".join(
                f"<th>{render_inline_markdown(c, known_wiki_slugs)}</th>" for c in header_cells
            )
            tbody_rows = []
            for row in rows:
                tds = "".join(
                    f"<td>{render_inline_markdown(c, known_wiki_slugs)}</td>" for c in row
                )
                tbody_rows.append(f"<tr>{tds}</tr>")
            out.append(
                f'<div class="table-wrap"><table><thead><tr>{thead}</tr></thead>'
                f'<tbody>{"".join(tbody_rows)}</tbody></table></div>'
            )
            continue

        if re.match(r"^[-*]\s+", stripped):
            items: list[str] = []
            while i < total and re.match(r"^[-*]\s+", lines[i].strip()):
                item_text = re.sub(r"^[-*]\s+", "", lines[i].strip())
                items.append(f"<li>{render_inline_markdown(item_text, known_wiki_slugs)}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue

        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < total and re.match(r"^\d+\.\s+", lines[i].strip()):
                item_text = re.sub(r"^\d+\.\s+", "", lines[i].strip())
                items.append(f"<li>{render_inline_markdown(item_text, known_wiki_slugs)}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        para_lines: list[str] = []
        while i < total:
            cur = lines[i].strip()
            if (
                not cur
                or cur.startswith(("```", "#", ">"))
                or re.fullmatch(r"[-*_]{3,}", cur)
                or re.match(r"^([-*]|\d+\.)\s+", cur)
                or ("|" in cur and i + 1 < total and re.match(r"^\|?[\s:-]+\|", lines[i + 1].strip()))
            ):
                break
            para_lines.append(cur)
            i += 1
        out.append(f"<p>{render_inline_markdown(' '.join(para_lines), known_wiki_slugs)}</p>")

    return "\n".join(out)


def parse_sidebar(sidebar_path: Path, known_wiki_slugs: set[str]) -> list[tuple[str, list[SidebarItem]]]:
    """Parse ``docs/wiki/_Sidebar.md`` into titled sidebar navigation groups."""
    groups: list[tuple[str, list[SidebarItem]]] = []
    current_title = "Documentation"
    current_items: list[SidebarItem] = []

    for raw_line in sidebar_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if line.startswith("#"):
            if current_items:
                groups.append((current_title, current_items))
                current_items = []
            current_title = line.lstrip("#").strip()
            continue
        link_match = re.match(r"^[-*]\s+\[([^\]]+)\]\(([^)]+)\)", line)
        if link_match:
            label, target = link_match.group(1), link_match.group(2).strip()
            if any(
                skip in target
                for skip in ("pylotos.github.io/pylotos", "://pylotos.org", "BRAND.md")
            ):
                continue
            external = target.startswith(("http://", "https://"))
            href = target if external else rewrite_doc_href(target, known_wiki_slugs)
            slug = None if external else target.removesuffix(".md")
            current_items.append(SidebarItem(label=label, href=href, slug=slug, external=external))

    if current_items:
        groups.append((current_title, current_items))
    return groups


def render_head(title: str, description: str, root_prefix: str, extra_head: str = "") -> str:
    """Render shared HTML ``<head>`` tags with favicons, OpenGraph metadata, and styles."""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
  <meta name="description" content="{html.escape(description)}">
  <meta name="theme-color" content="#0B1120">
  <meta property="og:title" content="{html.escape(title)}">
  <meta property="og:description" content="{html.escape(description)}">
  <meta property="og:type" content="website">
  <meta property="og:image" content="https://pylotos.org/assets/brand/social-preview-1280x640.png">
  <meta name="twitter:card" content="summary_large_image">
  <link rel="icon" type="image/svg+xml" href="{root_prefix}favicon.svg">
  <link rel="icon" href="{root_prefix}favicon.ico" sizes="any">
  <link rel="apple-touch-icon" href="{root_prefix}apple-touch-icon.png">
  <link rel="manifest" href="{root_prefix}site.webmanifest">
  <link rel="stylesheet" href="{root_prefix}style.css">{extra_head}
</head>"""


def render_navbar(root_prefix: str, active_nav: str) -> str:
    """Render the shared responsive top navigation bar with mobile hamburger drawer."""
    docs_cls = ' class="active"' if active_nav == "docs" else ""
    flash_cls = ' class="active"' if active_nav == "flash" else ""
    apps_cls = ' class="active"' if active_nav == "apps" else ""
    return f"""<header class="site-header" id="site-header">
  <div class="nav-inner">
    <a class="brand-link" href="{root_prefix}index.html" aria-label="PylotOS Home">
      <img src="{root_prefix}assets/brand/pylotos-lockup-dark.svg" alt="PylotOS">
    </a>
    <button class="nav-toggle" id="nav-toggle" type="button" aria-label="Toggle navigation menu" aria-expanded="false" aria-controls="primary-nav">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true">
        <line x1="3" y1="6" x2="21" y2="6"></line>
        <line x1="3" y1="12" x2="21" y2="12"></line>
        <line x1="3" y1="18" x2="21" y2="18"></line>
      </svg>
    </button>
    <nav class="nav-links" id="primary-nav" aria-label="Primary Navigation">
      <a href="{root_prefix}index.html#features">Architecture</a>
      <a href="{root_prefix}index.html#boards">Boards</a>
      <a href="{root_prefix}flash/index.html"{flash_cls}>Web Flasher</a>
      <a href="{root_prefix}apps/index.html"{apps_cls}>App Manager</a>
      <a href="{root_prefix}docs/Home.html"{docs_cls}>Docs &amp; Tutorials</a>
      <a href="https://sdk.pylotos.org/" target="_blank" rel="noopener noreferrer">SDK Docs</a>
      <a class="btn btn-secondary btn-sm" href="https://github.com/PylotOS/pylotos" target="_blank" rel="noopener noreferrer">GitHub</a>
    </nav>
  </div>
</header>
<script>
(() => {{
  const hdr = document.getElementById('site-header');
  const btn = document.getElementById('nav-toggle');
  if (!hdr || !btn) return;
  const setOpen = (open) => {{
    hdr.classList.toggle('nav-open', open);
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  }};
  btn.addEventListener('click', () => setOpen(!hdr.classList.contains('nav-open')));
  hdr.querySelectorAll('.nav-links a').forEach((a) => a.addEventListener('click', () => setOpen(false)));
  document.addEventListener('keydown', (e) => {{ if (e.key === 'Escape') setOpen(false); }});
}})();
</script>"""


def render_footer(root_prefix: str) -> str:
    """Render the shared site footer."""
    return f"""<footer class="site-footer">
  <div class="container">
    <div class="footer-inner">
      <div>
        <strong>PylotOS</strong> &mdash; Open-source ESP32 MicroPython OS &amp; Asymmetric Recovery-OTA Kernel (MIT License).
      </div>
      <div class="nav-links">
        <a href="{root_prefix}flash/index.html">Web Flasher</a>
        <a href="{root_prefix}apps/index.html">App Manager</a>
        <a href="https://sdk.pylotos.org/" target="_blank" rel="noopener noreferrer">Developer SDK (sdk.pylotos.org)</a>
        <a href="{root_prefix}docs/Getting-Started.html">Getting Started</a>
        <a href="{root_prefix}docs/Supported-Boards.html">Supported Boards</a>
        <a href="{root_prefix}docs/Porting-a-New-Board.html">Port a Board</a>
        <a href="https://github.com/PylotOS/pylotos" target="_blank" rel="noopener noreferrer">Repository</a>
        <a href="https://github.com/sponsors/PylotOS" target="_blank" rel="noopener noreferrer">GitHub Sponsors</a>
        <a href="https://www.patreon.com/PylotOS" target="_blank" rel="noopener noreferrer">Patreon</a>
      </div>
    </div>
    <p class="footer-disclaimer">
      M5Stack and ESP32 are trademarks of their respective owners. PylotOS is an independent open-source project and is not affiliated with or endorsed by M5Stack or Espressif.
    </p>
  </div>
</footer>"""


def build_landing_page(boards: list[BoardRecord]) -> str:
    """Render the flagship ``index.html`` landing page for PylotOS."""
    rows_html: list[str] = []
    for board in boards:
        chip_cls = f"chip-{board.chip}"
        psram_str = f"{board.psram_mib} MiB" if board.psram_mib else "—"
        ref_html = '<span class="ref-badge">Reference</span>' if board.is_reference else ""
        guide_link = (
            "./docs/Tutorial-First-Flash-Cardputer-ADV.html"
            if board.board_id == "m5stack_cardputer_adv"
            else "./docs/Tutorial-First-Flash-Core2.html"
            if board.board_id == "m5stack_core2"
            else "./docs/Supported-Boards.html"
        )
        rows_html.append(
            f'<tr data-chip="{html.escape(board.chip)}" data-vendor="{html.escape(board.vendor)}">'
            f"<td><code>{html.escape(board.board_id)}</code>{ref_html}</td>"
            f'<td><span class="vendor-tag">{html.escape(board.vendor)}</span></td>'
            f"<td>{html.escape(board.name)}</td>"
            f'<td><span class="chip-tag {chip_cls}">{html.escape(board.chip_family)}</span></td>'
            f"<td>{board.flash_mib} MiB / {psram_str}</td>"
            f"<td><code>{html.escape(board.flash_offset)}</code></td>"
            f'<td><a href="./flash/index.html?board={html.escape(board.board_id)}">Flash &rarr;</a>'
            f' &middot; <a href="{guide_link}">Guide</a></td>'
            "</tr>"
        )

    chip_order = ["esp32s3", "esp32", "esp32c3", "esp32c6", "esp32s2", "esp32p4"]
    chip_filter_btns = [f'<button class="filter-btn active" type="button" data-filter="all">All ({len(boards)})</button>']
    for chip_key in chip_order:
        cnt = sum(1 for b in boards if b.chip == chip_key)
        if cnt > 0:
            label = CHIP_FAMILY_MAP.get(chip_key, chip_key.upper())
            chip_filter_btns.append(
                f'<button class="filter-btn" type="button" data-filter="{chip_key}">{html.escape(label)} ({cnt})</button>'
            )

    head = render_head(
        "PylotOS — Modular ESP32 MicroPython OS & Dual-OTA Kernel",
        "Open-source multi-board ESP32 MicroPython OS featuring a pure-C modular HAL, 1-click WebSerial Flasher, GitHub Releases Dual-OTA with rollback, and a cloud-free LAN dev bridge.",
        "./",
    )
    navbar = render_navbar("./", "home")
    footer = render_footer("./")

    return f"""{head}
<body>
{navbar}

<main>
  <section class="hero">
    <div class="hero-grid-bg"></div>
    <div class="container hero-inner">
      <div>
        <span class="eyebrow">Open-Source · MIT License · ESP-IDF v5.5.6 + MicroPython v1.29</span>
        <h1>Fly <span class="accent-cyan">MicroPython</span> on ESP32 with a <span class="accent-gold">Pure-C Kernel</span>.</h1>
        <p class="hero-subtitle">
          <strong>PylotOS</strong> separates time-critical hardware &amp; wireless drivers and anti-brick Asymmetric Recovery-OTA updates into a reusable pure-C HAL while giving you an effortless Python runtime across <strong>{len(boards)} M5Stack &amp; ESP32 boards</strong>.
        </p>
        <div class="hero-actions">
          <a class="btn btn-primary" href="./flash/index.html">&#9889; Web Flasher &rarr;</a>
          <a class="btn btn-gold" href="./apps/index.html">&#9881; App Manager</a>
          <a class="btn btn-secondary" href="https://sdk.pylotos.org/" target="_blank" rel="noopener noreferrer">&#128218; SDK Docs (sdk.pylotos.org)</a>
          <a class="btn btn-secondary" href="./docs/Getting-Started.html">Get Started</a>
        </div>
        <div class="hero-stats">
          <span class="stat-pill"><strong>{len(boards)}</strong> ESP32 Board Profiles</span>
          <span class="stat-pill"><strong>ESP32 / S3 / C3 / C6</strong> Architectures</span>
          <span class="stat-pill"><strong>1-Click</strong> Browser WebSerial</span>
        </div>
      </div>

      <div class="hero-visual">
        <div class="mascot-stage">
          <img src="./assets/brand/pylotos-mark.svg" alt="PylotOS Winged Microchip Aviator Mascot">
        </div>
        <div class="terminal-card">
          <div class="terminal-bar">
            <span class="dot dot-red"></span>
            <span class="dot dot-gold"></span>
            <span class="dot dot-cyan"></span>
            <span>pylotos · quickstart</span>
          </div>
          <pre><span class="t-comment"># Clone &amp; build for Cardputer ADV or Core2</span>
<span class="t-prompt">$</span> <span class="t-cmd">git clone --recursive</span> https://github.com/PylotOS/pylotos.git
<span class="t-prompt">$</span> <span class="t-cmd">python3 tools/build.py</span> --board m5stack_cardputer_adv
<span class="t-comment"># Or install in 1 click at https://pylotos.org/flash/</span></pre>
        </div>
      </div>
    </div>
  </section>

  <section id="features" class="section">
    <div class="container">
      <div class="section-header">
        <span class="eyebrow">Architecture</span>
        <h2 class="section-title">Classic OS Separation, Built for Real Hardware</h2>
        <p class="section-lead">
          Upstream MicroPython remains an untouched submodule while every board profile, C driver, and frozen OS module lives cleanly out-of-tree.
        </p>
      </div>
      <div class="cards-grid">
        <article class="card">
          <span class="card-badge">Pure-C HAL</span>
          <h3>Zero Driver Duplication</h3>
          <p>Reusable ESP-IDF drivers behind strict C vtables (<code>hal_pmic_ops_t</code>, <code>hal_display_ops_t</code>) with thin declarative board profiles and runtime hardware probing.</p>
        </article>
        <article class="card">
          <span class="card-badge gold">Dual-OTA + Rollback</span>
          <h3>Anti-Brick GitHub Releases</h3>
          <p>Native C <code>esp_https_ota</code> with full root CA bundle, SHA-256 verification, dual <code>ota_0</code>/<code>ota_1</code> partitions, and automatic bootloader rollback on crash.</p>
        </article>
        <article class="card">
          <span class="card-badge">Cloud-Free Bridge</span>
          <h3>LAN Dev &amp; AI Ready</h3>
          <p>Designed for local mDNS discovery, ephemeral 6-digit PIN WebSocket JSON-RPC control, self-describing <code>hal.describe()</code>, and local AI coding agent skills.</p>
        </article>
        <article class="card">
          <span class="card-badge gold">Open Source First</span>
          <h3>Docs-as-Code &amp; CI Matrix</h3>
          <p>Every Pull Request runs host pytest suites and ESP-IDF v5.5.2 firmware verification, while releases and full-matrix workflows build all {len(boards)} board targets and deploy the Web Flasher and docs.</p>
        </article>
      </div>
    </div>
  </section>

  <section id="boards" class="section" style="padding-top: 16px;">
    <div class="container">
      <div class="section-header">
        <span class="eyebrow">Hardware Portfolio</span>
        <h2 class="section-title">Supported Boards ({len(boards)} Board Profiles)</h2>
        <p class="section-lead">
          Generated automatically from <code>boards/*/board.json</code>. Filter by Espressif SoC family or jump straight to the Web Flasher:
        </p>
      </div>

      <div class="filter-bar" role="group" aria-label="Filter boards by chip family">
        {"".join(chip_filter_btns)}
      </div>

      <div class="table-wrap">
        <table id="boards-table">
          <thead>
            <tr>
              <th>Board ID</th>
              <th>Brand</th>
              <th>Hardware Name</th>
              <th>SoC</th>
              <th>Flash / PSRAM</th>
              <th>USB Offset</th>
              <th>Install / Docs</th>
            </tr>
          </thead>
          <tbody>
            {"".join(rows_html)}
          </tbody>
        </table>
      </div>
    </div>
  </section>

  <section class="section" style="padding-top: 16px;">
    <div class="container">
      <div class="flasher-panel">
        <div>
          <span class="eyebrow">Live · WebSerial Installer</span>
          <h2 class="section-title" style="margin-top: 12px;">1-Click Browser Web Flasher for All {len(boards)} Boards</h2>
          <p class="section-lead" style="margin-bottom: 22px;">
            Flash PylotOS directly from Chrome or Edge over USB-C — no Python, no <code>esptool</code>, and no toolchain setup required. Includes a built-in browser Serial Console to verify the MicroPython REPL immediately after boot.
          </p>
          <div class="hero-actions" style="margin-bottom: 0;">
            <a class="btn btn-primary" href="./flash/index.html">&#9889; Open Web Flasher &rarr;</a>
            <a class="btn btn-secondary" href="./docs/Porting-a-New-Board.html">Port a New Board</a>
          </div>
        </div>
        <div class="boot-previews">
          <div class="boot-frame">
            <img src="./assets/brand/boot-cardputer-240x135.png" alt="M5Stack Cardputer ADV 240x135 Boot Splash" width="240" height="135">
            <span>Cardputer ADV · 240&times;135 TFT</span>
          </div>
          <div class="boot-frame">
            <img src="./assets/brand/boot-core2-320x240.png" alt="M5Stack Core2 320x240 Boot Splash" width="200" height="150">
            <span>Core2 / CoreS3 · 320&times;240 TFT</span>
          </div>
        </div>
      </div>
    </div>
  </section>
</main>

{footer}

<script>
(() => {{
  const buttons = document.querySelectorAll('.filter-btn');
  const rows = document.querySelectorAll('#boards-table tbody tr');
  buttons.forEach((btn) => {{
    btn.addEventListener('click', () => {{
      buttons.forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      const filter = btn.dataset.filter;
      rows.forEach((row) => {{
        row.style.display = (filter === 'all' || row.dataset.chip === filter) ? '' : 'none';
      }});
    }});
  }});
}})();
</script>
</body>
</html>
"""


def write_web_flasher(
    output_dir: Path,
    boards: list[BoardRecord],
    firmware_assets: dict[str, FirmwareAsset],
    release_version: str,
    extra_files: list[Path],
    ota_assets: dict[str, FirmwareAsset] | None = None,
) -> int:
    """Generate the browser Web Flasher (``flash/index.html``) and ESP Web Tools manifests.

    Copies each discovered ``*-full.bin`` and ``*-ota.bin`` image into
    ``flash/firmware/`` for zero-CORS same-origin WebSerial & LAN OTA flashing
    and writes one ESP Web Tools manifest per available board under
    ``flash/manifests/<board_id>.json``.
    """
    flash_dir = output_dir / "flash"
    manifests_dir = flash_dir / "manifests"
    firmware_out = flash_dir / "firmware"
    manifests_dir.mkdir(parents=True, exist_ok=True)
    firmware_out.mkdir(parents=True, exist_ok=True)

    for extra in extra_files:
        shutil.copy2(extra, firmware_out / extra.name)

    for js_name in ("nvs_gen.js", "fb_stream.js", "ota_lan.js", "fleet_bulk.js", "module_builder.js"):
        js_src = WEBSITE_DIR / js_name
        if js_src.is_file():
            shutil.copy2(js_src, flash_dir / js_name)

    (flash_dir / "modules_catalog.json").write_text(
        json.dumps(export_web_catalog(), indent=2) + "\n",
        encoding="utf-8",
    )

    ota_map = ota_assets or {}
    manifest_count = 0
    catalog_entries: list[dict[str, object]] = []
    board_cards_html: list[str] = []

    for idx, board in enumerate(boards):
        fw = firmware_assets.get(board.board_id)
        ota_fw = ota_map.get(board.board_id)
        manifest_rel: str | None = None
        bin_rel: str | None = None
        ota_rel: str | None = None

        if fw is not None:
            shutil.copy2(fw.source_path, firmware_out / fw.filename)
            esp_manifest = {
                "name": f"PylotOS ({board.name})",
                "version": fw.version,
                "new_install_prompt_erase": True,
                "builds": [
                    {
                        "chipFamily": board.chip_family,
                        "parts": [
                            {
                                "path": f"../firmware/{fw.filename}",
                                "offset": board.flash_offset_int,
                            }
                        ],
                    }
                ],
            }
            (manifests_dir / f"{board.board_id}.json").write_text(
                json.dumps(esp_manifest, indent=2) + "\n", encoding="utf-8"
            )
            manifest_rel = f"./manifests/{board.board_id}.json"
            bin_rel = f"./firmware/{fw.filename}"
            manifest_count += 1

        if ota_fw is not None:
            shutil.copy2(ota_fw.source_path, firmware_out / ota_fw.filename)
            ota_rel = f"./firmware/{ota_fw.filename}"

        guide_rel = (
            "../docs/Tutorial-First-Flash-Cardputer-ADV.html"
            if board.board_id == "m5stack_cardputer_adv"
            else "../docs/Tutorial-First-Flash-Core2.html"
            if board.board_id == "m5stack_core2"
            else "../docs/Supported-Boards.html"
        )

        entry = {
            "board_id": board.board_id,
            "name": board.name,
            "vendor": board.vendor,
            "category": board.category,
            "chip": board.chip,
            "chip_family": board.chip_family,
            "flash_mib": board.flash_mib,
            "psram_mib": board.psram_mib,
            "flash_offset": board.flash_offset,
            "flash_offset_int": board.flash_offset_int,
            "boot_hint": board.boot_hint,
            "guide_href": guide_rel,
            "ready": fw is not None,
            "version": fw.version if fw is not None else (ota_fw.version if ota_fw is not None else release_version),
            "filename": fw.filename if fw is not None else f"pylotos-{board.board_id}-full.bin",
            "size_bytes": fw.size_bytes if fw is not None else 0,
            "sha256": fw.sha256 if fw is not None else "",
            "manifest": manifest_rel,
            "download": bin_rel,
            "ota_ready": ota_fw is not None,
            "ota_filename": ota_fw.filename if ota_fw is not None else f"pylotos-{board.board_id}-ota.bin",
            "ota_size_bytes": ota_fw.size_bytes if ota_fw is not None else 0,
            "ota_sha256": ota_fw.sha256 if ota_fw is not None else "",
            "ota_download": ota_rel,
        }
        catalog_entries.append(entry)

        selected_cls = " selected" if idx == 0 else ""
        chip_cls = f"chip-{board.chip}"
        psram_lbl = f"{board.psram_mib}M PSRAM" if board.psram_mib else "No PSRAM"
        status_cls = "status-dot" if fw is not None else "status-dot offline"
        status_txt = "Ready" if fw is not None else "CI Only"
        ref_badge = '<span class="ref-badge">Ref</span>' if board.is_reference else ""
        search_blob = f"{board.board_id} {board.name} {board.vendor} {board.chip} {board.chip_family}".lower()

        board_cards_html.append(
            f'<button type="button" class="board-card{selected_cls}" '
            f'data-board="{html.escape(board.board_id)}" '
            f'data-chip="{html.escape(board.chip)}" '
            f'data-vendor="{html.escape(board.vendor)}" '
            f'data-search="{html.escape(search_blob)}">'
            f'<div class="board-card-top">'
            f'<div class="board-card-tags">'
            f'<span class="vendor-tag">{html.escape(board.vendor)}</span>'
            f'<span class="chip-tag {chip_cls}">{html.escape(board.chip_family)}</span>'
            f"</div>"
            f'<span class="{status_cls}">{status_txt}</span>'
            f"</div>"
            f'<div class="board-card-title">{html.escape(board.name)}{ref_badge}</div>'
            f'<div class="board-card-meta">{board.flash_mib} MiB Flash &middot; {psram_lbl} &middot; {html.escape(board.flash_offset)}</div>'
            f"</button>"
        )

    (flash_dir / "catalog.json").write_text(
        json.dumps(
            {
                "release_version": release_version,
                "staged_boards": manifest_count,
                "boards": catalog_entries,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    vendor_counts: dict[str, int] = {}
    for b in boards:
        vendor_counts[b.vendor] = vendor_counts.get(b.vendor, 0) + 1
    vendor_order = sorted(
        vendor_counts.keys(),
        key=lambda v: (0 if v == "M5Stack" else (1 if v == "Generic" else 2), v),
    )
    vendor_filter_btns = [
        f'<button class="filter-btn active" type="button" data-vendor-filter="all">All Brands ({len(boards)})</button>'
    ]
    for vendor_name in vendor_order:
        vendor_filter_btns.append(
            f'<button class="filter-btn" type="button" data-vendor-filter="{html.escape(vendor_name)}">'
            f"{html.escape(vendor_name)} ({vendor_counts[vendor_name]})</button>"
        )

    chip_order = ["esp32s3", "esp32", "esp32c3", "esp32c6", "esp32s2", "esp32p4"]
    soc_filter_btns = [
        '<button class="filter-btn active" type="button" data-chip-filter="all">All SoCs</button>'
    ]
    for chip_key in chip_order:
        cnt = sum(1 for b in boards if b.chip == chip_key)
        if cnt > 0:
            label = CHIP_FAMILY_MAP.get(chip_key, chip_key.upper())
            soc_filter_btns.append(
                f'<button class="filter-btn" type="button" data-chip-filter="{chip_key}">'
                f"{html.escape(label)} ({cnt})</button>"
            )

    default_entry = catalog_entries[0]
    default_manifest_attr = (
        f' manifest="{html.escape(str(default_entry["manifest"]), quote=True)}"'
        if default_entry["manifest"]
        else ""
    )

    esp_script = (
        '\n  <script src="./nvs_gen.js"></script>'
        '\n  <script src="./fb_stream.js"></script>'
        '\n  <script src="./ota_lan.js"></script>'
        '\n  <script src="./fleet_bulk.js"></script>'
        '\n  <script src="./module_builder.js"></script>'
        '\n  <script type="module" '
        'src="https://unpkg.com/esp-web-tools@10/dist/web/install-button.js?module"></script>'
    )
    head = render_head(
        "PylotOS Web Flasher — 1-Click USB Installer for ESP32 & M5Stack",
        "Flash PylotOS directly from Chrome or Edge over USB-C onto Generic ESP32 / S3 / C3 / C6 and M5Stack boards with Wi-Fi pre-configuration and live USB display streaming.",
        "../",
        extra_head=esp_script,
    )
    navbar = render_navbar("../", "flash")
    footer = render_footer("../")

    catalog_json_safe = json.dumps(catalog_entries).replace("</", "<\\/")
    version_pill = (
        f"Firmware Build: {html.escape(release_version)} ({manifest_count}/{len(boards)} ready)"
        if manifest_count
        else "Local Preview Mode (stage binaries via --firmware-dir)"
    )

    flash_html = f"""{head}
<body>
{navbar}

<main>
  <section class="flasher-hero">
    <div class="container">
      <span class="eyebrow">&#9889; WebSerial Installer &middot; {version_pill}</span>
      <h1>PylotOS Web Flasher</h1>
      <p class="section-lead">
        Install PylotOS on your M5Stack or ESP32 board directly from <strong>Chrome</strong> or <strong>Edge</strong> over USB-C — zero Python or <code>esptool</code> setup required.
      </p>
      <div class="browser-warning" id="browser-warning">
        <strong>WebSerial not detected in this browser.</strong> Please open <code>https://pylotos.org/flash/</code> in desktop <strong>Google Chrome</strong>, <strong>Microsoft Edge</strong>, or <strong>Opera</strong> — or download the <code>*-full.bin</code> file below and flash with <code>esptool</code>.
      </div>
    </div>
  </section>

  <section class="container">
    <div class="flasher-layout">
      <div>
        <div class="flasher-filters">
          <input id="board-search" class="board-search-input" type="search" autocomplete="off" placeholder="Search boards by brand, name, or SoC (e.g. Generic, Cardputer, C3, Core2)...">
          <div class="filter-bar" id="vendor-filter-bar" role="group" aria-label="Filter flasher boards by brand">
            {"".join(vendor_filter_btns)}
          </div>
          <div class="filter-bar" id="soc-filter-bar" role="group" aria-label="Filter flasher boards by SoC">
            {"".join(soc_filter_btns)}
          </div>
        </div>

        <div class="board-picker-grid" id="board-picker">
          {"".join(board_cards_html)}
        </div>
      </div>

      <aside class="flash-station" aria-live="polite">
        <span class="eyebrow" id="sel-chip-badge">{html.escape(str(default_entry["vendor"]))} &middot; {html.escape(str(default_entry["chip_family"]))}</span>
        <h2 id="sel-name">{html.escape(str(default_entry["name"]))}</h2>
        <div class="board-card-meta" id="sel-board-id"><code>{html.escape(str(default_entry["board_id"]))}</code></div>

        <div class="filter-bar" id="channel-selector" role="group" aria-label="Firmware release channel" style="margin:10px 0 6px 0;">
          <button type="button" class="filter-chip active" data-channel="stable">Stable</button>
          <button type="button" class="filter-chip" data-channel="beta">Beta</button>
          <button type="button" class="filter-chip" data-channel="devel">Devel</button>
        </div>
        <details id="custom-branch-details" style="margin:4px 0 8px 0;">
          <summary style="cursor:pointer;font-size:12px;color:var(--muted);">Developer: Custom branch OTA</summary>
          <div style="display:flex;gap:6px;margin-top:6px;">
            <input id="custom-branch-input" type="text" placeholder="feat/asym-ota" style="flex:1;padding:6px 8px;border-radius:6px;border:1px solid var(--border);background:var(--bg);color:var(--text);font-size:12px;">
            <button type="button" class="filter-chip" id="custom-branch-load">Load Branch</button>
          </div>
        </details>
        <div id="channel-warning" class="boot-hint" style="display:none;border-color:#f59e0b;color:#fde68a;margin-bottom:8px;"></div>

        <div class="spec-grid">
          <div class="spec-box">
            <span>Version</span>
            <strong id="sel-version">{html.escape(str(default_entry["version"]))}</strong>
          </div>
          <div class="spec-box">
            <span>Flash Offset</span>
            <strong id="sel-offset">{html.escape(str(default_entry["flash_offset"]))}</strong>
          </div>
          <div class="spec-box">
            <span>Memory</span>
            <strong id="sel-memory">{default_entry["flash_mib"]} MiB / {f'{default_entry["psram_mib"]} MiB PSRAM' if default_entry["psram_mib"] else 'No PSRAM'}</strong>
          </div>
          <div class="spec-box">
            <span>Image Size</span>
            <strong id="sel-size">{f'{int(default_entry["size_bytes"]) / 1048576:.2f} MiB' if default_entry["size_bytes"] else 'Not staged'}</strong>
          </div>
        </div>

        <div class="boot-hint">
          <strong>Download Mode Tip:</strong>
          <span id="sel-boot-hint">{html.escape(str(default_entry["boot_hint"]))}</span>
        </div>

        <details class="prov-panel" id="prov-panel">
          <summary class="prov-summary">
            <span>&#9881; Pre-Configure Wi-Fi &amp; Device Settings</span>
            <span class="prov-pill" id="prov-badge">Optional</span>
          </summary>
          <div class="prov-body">
            <p class="prov-note">
              100% client-side: packed into a 24 KiB ESP-IDF NVS v2 image in your browser RAM. Passwords never leave your device.
            </p>
            <div class="prov-grid">
              <label class="prov-field">
                <span>Primary Wi-Fi SSID (2.4 GHz)</span>
                <input id="prov-ssid1" type="text" maxlength="32" autocomplete="off" placeholder="Home / Lab Wi-Fi">
              </label>
              <label class="prov-field">
                <span>Primary Wi-Fi Password</span>
                <input id="prov-pass1" type="password" maxlength="63" autocomplete="new-password" placeholder="WPA2 password">
              </label>
              <label class="prov-field">
                <span>Backup / Hotspot SSID</span>
                <input id="prov-ssid2" type="text" maxlength="32" autocomplete="off" placeholder="Optional mobile hotspot">
              </label>
              <label class="prov-field">
                <span>Backup Password</span>
                <input id="prov-pass2" type="password" maxlength="63" autocomplete="new-password" placeholder="Optional">
              </label>
              <label class="prov-field">
                <span>Device Hostname</span>
                <input id="prov-hostname" type="text" maxlength="30" autocomplete="off" placeholder="pylot-cardputer-adv">
              </label>
              <label class="prov-field">
                <span>Timezone (POSIX TZ)</span>
                <input id="prov-tz" type="text" maxlength="40" value="UTC0" placeholder="CET-1CEST,M3.5.0,M10.5.0/3">
              </label>
              <label class="prov-field">
                <span>Display Brightness (<strong id="prov-bri-lbl">80%</strong>)</span>
                <input id="prov-brightness" type="range" min="20" max="100" step="10" value="80">
              </label>
              <label class="prov-field">
                <span>Startup Mode</span>
                <select id="prov-boot">
                  <option value="launcher" selected>PylotOS Launcher UI</option>
                  <option value="app">Apps Menu (/apps)</option>
                  <option value="repl">USB REPL Only</option>
                </select>
              </label>
              <label class="prov-field" style="grid-column:1 / -1;">
                <span>Unified Admin Password / Fleet OTA Key (protects :8080/:8443, :8266, :22 SSH &amp; PIN)</span>
                <input id="prov-ota-key" type="password" maxlength="48" autocomplete="new-password" placeholder="Leave empty for on-device confirmation">
              </label>
              <label class="prov-field">
                <span>IPv4 Mode</span>
                <select id="prov-ip-mode">
                  <option value="dhcp" selected>DHCP (Automatic)</option>
                  <option value="static">Static IPv4</option>
                </select>
              </label>
              <label class="prov-field">
                <span>Static IPv4 (or Batch Start IP)</span>
                <input id="prov-ip-addr" type="text" maxlength="16" placeholder="192.168.1.101">
              </label>
              <label class="prov-field">
                <span>Subnet Mask</span>
                <input id="prov-ip-mask" type="text" maxlength="16" value="255.255.255.0" placeholder="255.255.255.0">
              </label>
              <label class="prov-field">
                <span>Gateway IPv4</span>
                <input id="prov-ip-gw" type="text" maxlength="16" placeholder="192.168.1.1">
              </label>
              <label class="prov-field">
                <span>Primary DNS</span>
                <input id="prov-ip-dns1" type="text" maxlength="16" value="1.1.1.1" placeholder="1.1.1.1">
              </label>
              <label class="prov-field">
                <span>NTP Server</span>
                <input id="prov-ntp" type="text" maxlength="48" value="pool.ntp.org" placeholder="pool.ntp.org">
              </label>
              <label class="prov-field">
                <span>Let&rsquo;s Encrypt Domain (Optional)</span>
                <input id="prov-acme-domain" type="text" maxlength="64" placeholder="node-{{{{index02}}}}.duckdns.org">
              </label>
              <label class="prov-field">
                <span>ACME DNS-01 Token (Write-Only)</span>
                <input id="prov-acme-token" type="password" maxlength="96" autocomplete="new-password" placeholder="DuckDNS / Cloudflare token">
              </label>
              <label class="prov-field" style="grid-column:1 / -1;">
                <span>SSH Authorized Public Key (Optional, ecdsa-sha2-nistp256)</span>
                <input id="prov-ssh-pubkey" type="text" maxlength="240" autocomplete="off" placeholder="ecdsa-sha2-nistp256 AAAA... admin@host">
              </label>
            </div>
            <label class="prov-check">
              <input id="prov-lan-ota" type="checkbox" checked>
              <span>Enable LAN Wireless OTA &amp; REST API (:8266)</span>
            </label>
            <label class="prov-check" style="margin-top:-4px;">
              <input id="prov-admin-enabled" type="checkbox" checked>
              <span>Enable Device Web Admin (:8080) &amp; Native C SSHv2 (:22)</span>
            </label>
            <label class="prov-check" style="margin-top:-4px;">
              <input id="prov-admin-https" type="checkbox">
              <span>Enable Admin HTTPS (:8443) + Display PIN Lock</span>
            </label>
            <label class="prov-check" style="margin-top:-4px;">
              <input id="prov-sound" type="checkbox" checked>
              <span>Enable boot &amp; UI feedback tones</span>
            </label>
            <label class="prov-check" style="margin-top:-4px;">
              <input id="prov-remember" type="checkbox" checked>
              <span>Remember settings locally in this browser</span>
            </label>
            <div style="margin-top:8px;padding:10px;border:1px solid rgba(56,189,248,0.35);border-radius:10px;background:rgba(15,23,42,0.55);">
              <label class="prov-check" style="margin:0 0 6px 0;">
                <input id="prov-batch-enable" type="checkbox">
                <span><strong>Sequential USB Batch Flash Mode</strong> (auto-increment <code>{{{{index02}}}}</code> &amp; Static IP)</span>
              </label>
              <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
                <label style="font-size:0.8rem;color:var(--pylot-muted);">Next Unit #
                  <input id="prov-batch-index" type="number" min="1" max="250" value="1" style="width:68px;margin-left:4px;">
                </label>
                <button type="button" class="btn btn-secondary btn-sm" id="prov-batch-next">Next Unit +1</button>
                <span id="prov-batch-preview" style="font-size:0.78rem;color:var(--pylot-cyan);font-family:monospace;"></span>
              </div>
            </div>
            <div class="prov-actions">
              <button type="button" class="btn btn-gold btn-sm" id="prov-apply-btn" style="flex:1;">
                Apply Settings to Firmware
              </button>
              <button type="button" class="btn btn-secondary btn-sm" id="prov-clear-btn">
                Reset
              </button>
            </div>
            <div class="prov-status" id="prov-status" aria-live="polite"></div>
          </div>
        </details>

        <details class="prov-panel" id="mod-builder-panel">
          <summary class="prov-summary">
            <span>&#129513; Custom Firmware Wizard &amp; Module Configurator</span>
            <span class="prov-pill" id="mod-builder-badge">default</span>
          </summary>
          <div class="prov-body">
            <div class="mod-wiz-intro">
              <p class="prov-note" style="margin:0;">
                Pick a preset or toggle individual C/Python modules to shrink <code>ota_0</code> or enable features like <code>camera</code> / <code>lvgl</code>.
                Protected Core (<code>core_hal</code>, <code>sys_ota</code>, <code>core_os</code>) is always kept so OTA recovery cannot brick your board.
                <a href="../docs/Tutorial-Custom-Firmware-and-Modules.html" target="_blank" rel="noopener noreferrer">Full Module Reference &rarr;</a>
              </p>
            </div>

            <div class="mod-wiz-steps" role="tablist" aria-label="Custom Firmware Wizard steps">
              <button type="button" class="mod-wiz-step active" data-wiz-step="1"><span>1</span> Preset</button>
              <button type="button" class="mod-wiz-step" data-wiz-step="2"><span>2</span> Modules</button>
              <button type="button" class="mod-wiz-step" data-wiz-step="3"><span>3</span> Build</button>
              <button type="button" class="mod-wiz-step" data-wiz-step="4"><span>4</span> Flash</button>
            </div>

            <div class="mod-budget-bar-card">
              <div style="display:flex;justify-content:space-between;align-items:center;font-size:0.75rem;color:var(--pylot-muted);margin-bottom:4px;gap:8px;">
                <span>Target: <strong id="mod-board-lbl" style="color:var(--pylot-white);">--</strong></span>
                <span>Est. <code>ota_0</code>: <strong id="mod-budget-lbl" style="color:var(--pylot-white);">--</strong></span>
              </div>
              <div class="ota-progress-wrap" style="height:8px;">
                <div class="ota-progress-bar" id="mod-budget-fill" style="width:45%;"></div>
              </div>
            </div>
            <div id="mod-builder-warn" class="ota-custom-info warn" style="display:none;margin-bottom:8px;"></div>

            <!-- Wizard Step 1: Preset & Build Options -->
            <div class="mod-wiz-pane" data-wiz-pane="1">
              <div class="mod-wiz-heading">Step 1 &mdash; Choose a Starting Profile</div>
              <p class="prov-note" style="margin-top:2px;">Click a preset card that best matches your project. You can fine-tune individual modules in Step 2.</p>
              <div id="mod-preset-cards" class="mod-preset-cards"></div>
              <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;">
                <label class="prov-field" style="flex:1;min-width:140px;">
                  <span>Preset Profile</span>
                  <select id="mod-preset-select">
                    <option value="default" selected>default (Standard)</option>
                    <option value="minimal">minimal (Core + mDNS)</option>
                    <option value="vision_camera">vision_camera (Camera + UI + Web + SD)</option>
                    <option value="headless_iot">headless_iot (MQTT + Modbus + SSH)</option>
                    <option value="industrial">industrial (CAN + RS485 + W5500)</option>
                    <option value="full">full (All Compatible)</option>
                  </select>
                </label>
                <label class="prov-field" style="flex:1;min-width:130px;">
                  <span>Security Profile</span>
                  <select id="mod-sec-select">
                    <option value="none" selected>none (Default)</option>
                    <option value="secure_boot_v2">secure_boot_v2</option>
                    <option value="flash_enc_dev">flash_enc_dev</option>
                    <option value="flash_enc_release">flash_enc_release</option>
                  </select>
                </label>
                <label class="prov-field" style="flex:1;min-width:130px;">
                  <span>USB Mode (S3)</span>
                  <select id="mod-usb-select">
                    <option value="jtag" selected>jtag (Default)</option>
                    <option value="cdc_msc_hid">cdc_msc_hid (TinyUSB)</option>
                    <option value="host">host (USB Host)</option>
                    <option value="ncm">ncm (USB Ethernet)</option>
                  </select>
                </label>
              </div>
              <div class="mod-wiz-nav">
                <span></span>
                <button type="button" class="btn btn-primary btn-sm" data-wiz-goto="2">Next: Customize Modules &rarr;</button>
              </div>
            </div>

            <!-- Wizard Step 2: Modules & Live Inspector -->
            <div class="mod-wiz-pane" data-wiz-pane="2" style="display:none;">
              <div class="mod-wiz-heading">Step 2 &mdash; Toggle Modules &amp; Inspect Details</div>
              <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px;">
                <input type="search" id="mod-search-input" class="mod-search-input" placeholder="Filter modules (e.g. camera, mqtt, ssh, can)...">
                <button type="button" class="btn btn-secondary btn-sm" id="mod-reset-preset">Reset to Preset</button>
              </div>
              <div id="mod-inspector" class="mod-inspector">
                <strong>Module Inspector:</strong> Click or hover over any module below to see what it does, its dependencies, and hardware requirements.
              </div>
              <div id="mod-builder-grid" class="mod-builder-grid"></div>
              <div class="mod-wiz-nav">
                <button type="button" class="btn btn-secondary btn-sm" data-wiz-goto="1">&larr; Back: Preset</button>
                <button type="button" class="btn btn-primary btn-sm" data-wiz-goto="3">Next: How to Build &rarr;</button>
              </div>
            </div>

            <!-- Wizard Step 3: Build Method (Cloud Browser vs Local CLI/TUI) -->
            <div class="mod-wiz-pane" data-wiz-pane="3" style="display:none;">
              <div class="mod-wiz-heading">Step 3 &mdash; Build Your Custom Firmware</div>
              <div class="mod-build-tabs" role="tablist">
                <button type="button" class="mod-build-tab active" data-build-tab="cloud">&#9729; Cloud Build (GitHub Browser)</button>
                <button type="button" class="mod-build-tab" data-build-tab="local">&#128187; Local Build (CLI / TUI)</button>
              </div>

              <div class="mod-build-pane" data-build-pane="cloud">
                <ol class="mod-guide-list">
                  <li>Click <a class="btn btn-gold btn-sm" style="padding:2px 8px;font-size:0.74rem;" href="https://github.com/PylotOS/pylotos/actions/workflows/custom-firmware.yml" target="_blank" rel="noopener noreferrer">Open Custom Firmware Builder &nearr;</a> (opens GitHub Actions in a new tab).</li>
                  <li>Click the <strong>Run workflow</strong> dropdown button on the right side of the page.</li>
                  <li>Paste these exact values into the workflow form (click <strong>Copy</strong> on each row):</li>
                </ol>
                <div class="mod-form-table" id="mod-gh-fields"></div>
                <ol class="mod-guide-list" start="4">
                  <li>Click the green <strong>Run workflow</strong> button and wait ~2&ndash;3 minutes.</li>
                  <li>Open the completed run &rarr; scroll to <strong>Artifacts</strong> &rarr; download <code>pylotos-custom-*.zip</code>.</li>
                </ol>
                <div style="font-size:0.75rem;color:var(--pylot-muted);margin:8px 0 4px;">Or trigger the exact same Cloud Build from your terminal with GitHub CLI (<code>gh</code>):</div>
                <pre class="cli-box" id="mod-gh-preview" style="margin:0;">gh workflow run custom-firmware.yml ...</pre>
                <div class="prov-actions" style="margin-top:6px;">
                  <button type="button" class="btn btn-gold btn-sm" id="mod-copy-gh">Copy Cloud Build CLI</button>
                </div>
              </div>

              <div class="mod-build-pane" data-build-pane="local" style="display:none;">
                <ol class="mod-guide-list">
                  <li>Source ESP-IDF <code>v5.5.6</code> in your terminal (<code>. $IDF_PATH/export.sh</code>), then run this command inside the <code>pylotos</code> repo:</li>
                </ol>
                <pre class="cli-box" id="mod-cli-preview" style="margin:0;">python3 tools/build.py --board m5stack_cardputer_adv</pre>
                <div class="prov-actions" style="margin-top:6px;flex-wrap:wrap;">
                  <button type="button" class="btn btn-secondary btn-sm" id="mod-copy-cli">Copy build.py CLI</button>
                  <button type="button" class="btn btn-secondary btn-sm" id="mod-download-cfg">Download JSON Config</button>
                </div>
                <div style="font-size:0.75rem;color:var(--pylot-muted);margin:10px 0 4px;">Or launch the interactive terminal configurator (Windows &amp; POSIX):</div>
                <pre class="cli-box" id="mod-tui-preview" style="margin:0;">python3 tools/build.py --board m5stack_cardputer_adv --configure</pre>
                <div style="font-size:0.75rem;color:var(--pylot-muted);margin:8px 0 4px;">Or rebuild anytime from the downloaded JSON config file:</div>
                <pre class="cli-box" id="mod-cfg-preview" style="margin:0;">python3 tools/build.py --build-config pylotos-build-m5stack_cardputer_adv.json</pre>
              </div>

              <div class="mod-wiz-nav">
                <button type="button" class="btn btn-secondary btn-sm" data-wiz-goto="2">&larr; Back: Modules</button>
                <button type="button" class="btn btn-primary btn-sm" data-wiz-goto="4">Next: Flash Binary &rarr;</button>
              </div>
            </div>

            <!-- Wizard Step 4: Flash Your Built Binary -->
            <div class="mod-wiz-pane" data-wiz-pane="4" style="display:none;">
              <div class="mod-wiz-heading">Step 4 &mdash; Flash Your Custom Binary</div>
              <div class="mod-flash-cards">
                <div class="mod-flash-card">
                  <strong>Option A &mdash; Wireless LAN OTA (Recommended if PylotOS is already installed)</strong>
                  <ol class="mod-guide-list">
                    <li>Extract <code>pylotos-&lt;board&gt;-...-ota.bin</code> from the ZIP (or <code>dist/&lt;board&gt;/</code>).</li>
                    <li>Scroll down to the <strong>LAN OTA Fleet Updater</strong> section on this page and click <strong>Scan LAN</strong>.</li>
                    <li>Click <strong>Upload Custom *-ota.bin</strong> and pick your file &mdash; the browser automatically reads <code>@@PYLOT_FW_META_V1</code> and warns you if any active modules would be removed.</li>
                  </ol>
                </div>
                <div class="mod-flash-card">
                  <strong>Option B &mdash; USB First Flash (New board or full partition layout)</strong>
                  <ol class="mod-guide-list">
                    <li>Extract <code>pylotos-&lt;board&gt;-...-full.bin</code> from the ZIP (or <code>dist/&lt;board&gt;/</code>).</li>
                    <li>Flash at offset <code>0x0</code> (S3/C3/C6) or <code>0x1000</code> (classic ESP32) via <code>esptool</code>:</li>
                  </ol>
                  <pre class="cli-box" id="mod-esptool-preview" style="margin:4px 0 0;">esptool.py write_flash 0x0 pylotos-*-full.bin</pre>
                </div>
              </div>
              <p class="prov-note" style="margin-top:8px;">
                Verify compiled modules anytime over USB serial with <code>pylot&gt; modules</code>.
                <a href="../docs/Tutorial-Custom-Firmware-and-Modules.html" target="_blank" rel="noopener noreferrer">Read Full Documentation &rarr;</a>
              </p>
              <div class="mod-wiz-nav">
                <button type="button" class="btn btn-secondary btn-sm" data-wiz-goto="3">&larr; Back: Build</button>
                <button type="button" class="btn btn-secondary btn-sm" data-wiz-goto="1">Start Over</button>
              </div>
            </div>
          </div>
        </details>

        <div class="flash-cta-wrap">
          <esp-web-install-button id="install-btn"{default_manifest_attr}>
            <button slot="activate" class="btn btn-primary btn-flash-lg" id="activate-btn" type="button">
              &#9889; Connect &amp; Flash PylotOS
            </button>
            <span slot="unsupported" class="btn btn-secondary btn-flash-lg">
              Open in Chrome or Edge for 1-Click USB Flash
            </span>
            <span slot="not-allowed" class="btn btn-secondary btn-flash-lg">
              WebSerial requires HTTPS (https://pylotos.org/flash/)
            </span>
          </esp-web-install-button>

          <div id="not-staged-msg" style="display:none;font-size:0.86rem;color:#fbbf24;">
            This preview was built without staged binaries. Download from <a href="https://github.com/PylotOS/pylotos/actions" target="_blank" rel="noopener noreferrer">GitHub Actions</a>.
          </div>

          <div style="font-size:0.8rem;color:var(--pylot-muted);line-height:1.4;">
            Updating PylotOS over USB? Uncheck <strong>Erase device</strong> to keep your <code>/apps</code> &amp; NVS settings (wireless LAN OTA below never touches <code>/apps</code>).
          </div>
          <div style="display:flex;gap:10px;flex-wrap:wrap;">
            <a id="sel-download" class="btn btn-secondary btn-sm" style="flex:1;" href="{html.escape(str(default_entry["download"] or 'https://github.com/PylotOS/pylotos/actions'))}">
              Download *-full.bin
            </a>
            <a id="sel-guide" class="btn btn-gold btn-sm" style="flex:1;" href="{html.escape(str(default_entry["guide_href"]))}">
              Board Tutorial &rarr;
            </a>
          </div>
        </div>

        <div style="font-size:0.78rem;color:var(--pylot-muted);">
          <div>SHA-256: <code id="sel-sha">{html.escape(str(default_entry["sha256"])[:24] + '…' if default_entry["sha256"] else 'available in CI / Release')}</code></div>
          <pre class="cli-box" id="sel-cli">esptool --chip {html.escape(str(default_entry["chip"]))} erase_flash
esptool --chip {html.escape(str(default_entry["chip"]))} write_flash {html.escape(str(default_entry["flash_offset"]))} {html.escape(str(default_entry["filename"]))}</pre>
        </div>
      </aside>
    </div>

    <section style="padding-bottom: 64px;">
      <h2 class="section-title" style="font-size: 1.55rem;">After Flashing: Verify in MicroPython REPL</h2>
      <div class="step-list">
        <div class="step-card">
          <span class="step-num">1</span>
          <h3 style="margin:0 0 6px;color:var(--pylot-white);font-size:1.05rem;">Erase &amp; Install</h3>
          <p style="margin:0;font-size:0.9rem;color:var(--pylot-muted);">When switching from UIFlow or Arduino, tick <strong>Erase device</strong> in the installer dialog so the Dual-OTA partition table starts cleanly.</p>
        </div>
        <div class="step-card">
          <span class="step-num">2</span>
          <h3 style="margin:0 0 6px;color:var(--pylot-white);font-size:1.05rem;">Reboot into PylotOS</h3>
          <p style="margin:0;font-size:0.9rem;color:var(--pylot-muted);">Toggle power or press Reset. On ESP32-S3 (Cardputer ADV), USB switches from ROM bootloader to native MicroPython USB-CDC.</p>
        </div>
        <div class="step-card">
          <span class="step-num">3</span>
          <h3 style="margin:0 0 6px;color:var(--pylot-white);font-size:1.05rem;">Boot Splash, POST &amp; USB TTY</h3>
          <p style="margin:0;font-size:0.9rem;color:var(--pylot-muted);">Watch the 2B-2 Aviator splash + 7-stage Self-Test on screen, navigate <strong>Settings</strong> &amp; <strong>Diagnostics</strong>, or open the Web USB Console below.</p>
        </div>
      </div>
    </section>

    <section class="ota-section" id="lan-ota">
      <div class="ota-card">
        <div class="tty-header">
          <div>
            <span class="eyebrow">&#128246; Wireless Dual-OTA &middot; Local Network Fleet Manager (:8266)</span>
            <h2 class="section-title" style="font-size:1.45rem;margin:8px 0 4px;">LAN Firmware OTA (Single &amp; Bulk Fleet Update)</h2>
            <p style="margin:0;font-size:0.88rem;color:var(--pylot-muted);">
              Discover PylotOS devices on your local Wi-Fi directly from your browser and update them individually or in parallel &mdash; preserving NVS Wi-Fi credentials and <code>/apps</code> user scripts.
            </p>
          </div>
        </div>

        <div class="ota-https-banner" id="ota-https-banner" style="display:none;">
          <span>
            <strong>LAN Permission Needed:</strong> Chrome/Edge blocked <code>http://&lt;device-ip&gt;:8266</code> from <code>https://</code>. Open the address-bar site icon &rarr; allow <strong>Insecure content</strong> &amp; <strong>Local network access</strong>, then click Scan.
          </span>
          <button type="button" class="ota-banner-close" id="ota-banner-close" aria-label="Dismiss notice">&times;</button>
        </div>

        <div class="ota-toolbar">
          <div class="prov-field">
            <div class="ota-field-head">
              <span>Subnet Prefix (/24)</span>
              <span class="ota-sub-tag" id="ota-subnet-hint"></span>
            </div>
            <div class="ota-input-row">
              <input id="ota-subnet" type="text" list="ota-subnet-presets" value="192.168.1" placeholder="192.168.1">
              <button type="button" class="btn btn-primary btn-sm" id="ota-scan-btn">&#128269; Scan</button>
              <button type="button" class="btn btn-secondary btn-sm" id="ota-stop-btn" style="display:none;" disabled>Stop</button>
            </div>
            <datalist id="ota-subnet-presets">
              <option value="192.168.1"></option>
              <option value="192.168.0"></option>
              <option value="10.0.0"></option>
            </datalist>
          </div>
          <label class="prov-field">
            <span>Add Device IP or .local</span>
            <div class="ota-input-row">
              <input id="ota-manual-host" type="text" placeholder="192.168.1.42 or pylot-cardputer-adv.local">
              <button type="button" class="btn btn-secondary btn-sm" id="ota-add-btn">Add</button>
            </div>
          </label>
          <label class="prov-field">
            <span>Fleet OTA Key</span>
            <div class="ota-input-row">
              <input id="ota-fleet-key" type="password" autocomplete="off" placeholder="Optional challenge-response key">
              <button type="button" class="btn btn-secondary btn-sm" id="ota-key-toggle">Show</button>
            </div>
          </label>
        </div>

        <div class="ota-source-bar">
          <div class="ota-source-tabs" role="radiogroup" aria-label="OTA Firmware Source">
            <label class="ota-src-tab active">
              <input type="radio" name="ota-source" value="staged" checked>
              <span>Staged Release (Auto-match by Board)</span>
            </label>
            <label class="ota-src-tab">
              <input type="radio" name="ota-source" value="custom">
              <span>Custom Local <code>*-ota.bin</code></span>
            </label>
            <label class="ota-src-tab">
              <input type="radio" name="ota-source" value="github">
              <span>Device Pull (GitHub Releases HTTPS)</span>
            </label>
          </div>
          <div id="ota-custom-wrap" class="ota-custom-wrap" style="display:none;">
            <input type="file" id="ota-custom-file" accept=".bin">
            <span id="ota-custom-info" class="ota-custom-info">Select a compiled <code>*-ota.bin</code> app image (checked for 0xE9 + ESP-IDF app magic).</span>
          </div>
        </div>

        <div class="ota-scan-bar">
          <span id="ota-scan-status" class="ota-scan-status">Ready. Set subnet &amp; click <strong>Scan</strong>, or add a device IP / <code>.local</code>.</span>
          <div class="ota-bulk-actions">
            <button type="button" class="filter-btn" id="ota-sel-all">Select All</button>
            <button type="button" class="filter-btn" id="ota-sel-outdated">Select Outdated</button>
            <button type="button" class="filter-btn" id="ota-clear-btn">Clear Offline</button>
            <label class="ota-conc-lbl">Parallel
              <select id="ota-concurrency" class="lcd-scale-select">
                <option value="1">1</option>
                <option value="3" selected>3</option>
                <option value="5">5</option>
              </select>
            </label>
            <button type="button" class="btn btn-gold btn-sm" id="ota-bulk-btn" disabled>Update Selected (0)</button>
          </div>
        </div>

        <details class="prov-panel" id="bulk-drawer" style="margin:12px 0;">
          <summary class="prov-summary">
            <span>&#128736; Fleet Bulk Settings, Static IPv4, SSL / ACME, SSH &amp; CSV/JSON Inventory</span>
            <span class="prov-pill" id="bulk-inv-badge">Bulk Admin</span>
          </summary>
          <div class="prov-body">
            <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:10px;">
              <label class="btn btn-secondary btn-sm" style="cursor:pointer;">
                Import CSV / JSON Inventory
                <input id="bulk-inv-file" type="file" accept=".csv,.json,text/csv,application/json" style="display:none;">
              </label>
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-export-csv">Export Fleet CSV</button>
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-export-json">Export Fleet JSON</button>
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-copy-usb">Copy from USB Pre-Config</button>
              <span id="bulk-inv-status" style="font-size:0.8rem;color:var(--pylot-muted);"></span>
            </div>
            <div class="prov-grid">
              <label class="prov-field">
                <span>Hostname Template</span>
                <input id="bulk-hostname" type="text" placeholder="pylot-node-{{{{index02}}}}">
              </label>
              <label class="prov-field">
                <span>Wi-Fi SSID (Optional Bulk Update)</span>
                <input id="bulk-ssid1" type="text" placeholder="Leave blank to keep">
              </label>
              <label class="prov-field">
                <span>Wi-Fi Password</span>
                <input id="bulk-pass1" type="password" autocomplete="new-password" placeholder="Leave blank to keep">
              </label>
              <label class="prov-field">
                <span>IPv4 Mode</span>
                <select id="bulk-ip-mode">
                  <option value="">(Keep Existing)</option>
                  <option value="dhcp">DHCP</option>
                  <option value="static">Static IPv4 Range</option>
                </select>
              </label>
              <label class="prov-field">
                <span>Static Start IP (Auto +1 / Device)</span>
                <input id="bulk-ip-start" type="text" placeholder="192.168.1.101">
              </label>
              <label class="prov-field">
                <span>Subnet Mask</span>
                <input id="bulk-ip-mask" type="text" value="255.255.255.0">
              </label>
              <label class="prov-field">
                <span>Gateway IPv4</span>
                <input id="bulk-ip-gw" type="text" placeholder="192.168.1.1">
              </label>
              <label class="prov-field">
                <span>Primary DNS</span>
                <input id="bulk-ip-dns1" type="text" value="1.1.1.1">
              </label>
              <label class="prov-field">
                <span>Rotate Unified Admin Password / PIN</span>
                <input id="bulk-admin-pass" type="password" autocomplete="new-password" placeholder="Leave blank to keep current">
              </label>
              <label class="prov-field">
                <span>OTA Release Channel</span>
                <select id="bulk-ota-channel">
                  <option value="">(Keep Existing)</option>
                  <option value="stable">stable</option>
                  <option value="beta">beta</option>
                  <option value="devel">devel</option>
                </select>
              </label>
              <label class="prov-field">
                <span>Let&rsquo;s Encrypt Domain Template</span>
                <input id="bulk-acme-domain" type="text" placeholder="node-{{{{index02}}}}.duckdns.org">
              </label>
              <label class="prov-field">
                <span>ACME DNS-01 Token</span>
                <input id="bulk-acme-token" type="password" autocomplete="new-password" placeholder="Write-only DNS token">
              </label>
              <label class="prov-field" style="grid-column:1 / -1;">
                <span>SSH Authorized Public Key (Fleet-Wide)</span>
                <input id="bulk-ssh-pubkey" type="text" placeholder="ecdsa-sha2-nistp256 AAAA... ops@fleet">
              </label>
            </div>
            <div style="display:flex;gap:14px;flex-wrap:wrap;margin:8px 0;">
              <label class="prov-check" style="margin:0;"><input id="bulk-admin-en" type="checkbox" checked><span>Admin Web :8080</span></label>
              <label class="prov-check" style="margin:0;"><input id="bulk-admin-https" type="checkbox"><span>Admin HTTPS :8443</span></label>
              <label class="prov-check" style="margin:0;"><input id="bulk-ssh-en" type="checkbox" checked><span>Native C SSHv2 :22</span></label>
              <label class="prov-check" style="margin:0;"><input id="bulk-acme-en" type="checkbox"><span>ACME Auto-Renew</span></label>
              <label class="prov-check" style="margin:0;"><input id="bulk-ui-pin" type="checkbox"><span>Display PIN Lock</span></label>
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px;padding-top:10px;border-top:1px solid rgba(51,65,85,0.6);">
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-pull-btn">Pull &amp; Check Drift</button>
              <button type="button" class="btn btn-primary btn-sm" id="bulk-push-btn">Push Config to Selected</button>
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-act-locate">Bulk Locate</button>
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-act-renew-ssl">Bulk Renew SSL</button>
              <button type="button" class="btn btn-gold btn-sm" id="bulk-act-reboot">Bulk Reboot</button>
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-act-rollback">Bulk Rollback Slot</button>
              <button type="button" class="btn btn-secondary btn-sm" id="bulk-act-reset" style="border-color:#ef4444;color:#fca5a5;">Bulk Factory Reset</button>
            </div>
            <div id="bulk-status" class="prov-status" aria-live="polite"></div>
          </div>
        </details>

        <div class="table-wrap">
          <table class="ota-table" id="ota-fleet-table">
            <thead>
              <tr>
                <th style="width:36px;"><input type="checkbox" id="ota-master-chk" aria-label="Toggle all devices"></th>
                <th>Device</th>
                <th>Board / SoC</th>
                <th>Firmware &amp; Slot</th>
                <th>Auth</th>
                <th>Progress / Status</th>
                <th style="width:225px;">Actions</th>
              </tr>
            </thead>
            <tbody id="ota-fleet-tbody">
              <tr><td colspan="7" class="ota-empty">No LAN devices discovered yet. Set subnet above and click <strong>Scan</strong>.</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </section>

    <section class="tty-section" id="web-tty">
      <div class="tty-card">
        <div class="tty-header">
          <div>
            <span class="eyebrow">USB WebSerial &amp; Wi-Fi :8266 &middot; Live Display Stream</span>
            <h2 class="section-title" style="font-size:1.4rem;margin:8px 0 4px;">Live LCD Mirror (USB &amp; Wi-Fi), Screenshots &amp; <code>pylot&gt;</code> TTY</h2>
            <p style="margin:0;font-size:0.88rem;color:var(--pylot-muted);">
              Mirror your board&rsquo;s LCD and run <code>pylot&gt;</code> shell commands live over <strong>Wi-Fi (<code>:8266</code>)</strong> (click <em>Live</em> in Fleet Manager or pick below) or <strong>USB-C</strong>, capture crisp PNG screenshots, or send remote navigation keys.
            </p>
          </div>
          <div class="tty-controls">
            <button type="button" class="btn btn-primary btn-sm" id="tty-connect-btn">Connect USB TTY</button>
            <button type="button" class="btn btn-secondary btn-sm" id="tty-disconnect-btn" disabled>Disconnect</button>
          </div>
        </div>

        <div class="tty-workspace">
          <div class="lcd-mirror-card">
            <div class="lcd-mirror-head">
              <span class="lcd-mirror-title" id="lcd-mirror-title">Live Display</span>
              <span class="lcd-badge" id="lcd-badge">OFFLINE</span>
            </div>
            <div class="lcd-source-row">
              <select id="lcd-wlan-select" class="lcd-scale-select" aria-label="LCD Mirror Source">
                <option value="usb">USB Serial (Connect USB TTY above)</option>
              </select>
            </div>
            <div class="lcd-bezel" id="lcd-bezel">
              <canvas id="lcd-canvas" width="240" height="135"></canvas>
            </div>
            <div class="lcd-actions">
              <button type="button" class="btn btn-primary btn-sm" id="lcd-stream-btn" disabled style="flex:1;">Live Stream</button>
              <button type="button" class="btn btn-gold btn-sm" id="lcd-shot-btn" disabled style="flex:1;">Screenshot (PNG)</button>
              <button type="button" class="btn btn-secondary btn-sm" id="lcd-save-btn" disabled title="Save current mirrored frame as PNG">Save</button>
              <select id="lcd-scale" class="lcd-scale-select" title="PNG export scale">
                <option value="1">1x</option>
                <option value="2" selected>2x</option>
                <option value="3">3x</option>
              </select>
            </div>
            <div class="lcd-remotekeys" role="group" aria-label="Remote UI Navigation">
              <button type="button" class="filter-btn lcd-key-btn" data-key="up" disabled title="Up">&#8593;</button>
              <button type="button" class="filter-btn lcd-key-btn" data-key="down" disabled title="Down">&#8595;</button>
              <button type="button" class="filter-btn lcd-key-btn" data-key="left" disabled title="Left">&#8592;</button>
              <button type="button" class="filter-btn lcd-key-btn" data-key="right" disabled title="Right">&#8594;</button>
              <button type="button" class="filter-btn lcd-key-btn" data-key="enter" disabled>Enter</button>
              <button type="button" class="filter-btn lcd-key-btn" data-key="esc" disabled>Esc</button>
              <button type="button" class="filter-btn lcd-key-btn" data-key="home" disabled>Home</button>
            </div>
          </div>

          <div>
            <div class="tty-quickbar" role="group" aria-label="Quick TTY Commands">
              <button type="button" class="filter-btn tty-qbtn" data-cmd="help">help</button>
              <button type="button" class="filter-btn tty-qbtn" data-cmd="status">status</button>
              <button type="button" class="filter-btn tty-qbtn" data-cmd="selftest">selftest</button>
              <button type="button" class="filter-btn tty-qbtn" data-cmd="splash">splash</button>
              <button type="button" class="filter-btn tty-qbtn" data-cmd="i2c">i2c</button>
              <button type="button" class="filter-btn tty-qbtn" data-cmd="wifi scan">wifi scan</button>
              <button type="button" class="filter-btn tty-qbtn" data-cmd="config">config</button>
              <button type="button" class="filter-btn tty-qbtn" id="tty-repl-btn" data-cmd="repl">repl (&gt;&gt;&gt;)</button>
              <button type="button" class="filter-btn" id="tty-ctrlc-btn">Ctrl+C</button>
              <button type="button" class="filter-btn" id="tty-clear-btn">Clear</button>
            </div>

            <pre class="tty-screen" id="tty-screen">Disconnected. Connect USB TTY above, or select a discovered Wi-Fi board on the left (or click "Live" in Fleet Manager).
</pre>

            <form class="tty-input-row" id="tty-form">
              <span class="tty-prompt-lbl offline" id="tty-prompt-lbl">OFFLINE &gt;</span>
              <input id="tty-input" type="text" autocomplete="off" spellcheck="false" placeholder="Type a pylot> command (e.g. status, mem, i2c, wifi scan, apps list, set brightness 80) and press Enter...">
              <button type="submit" class="btn btn-gold btn-sm">Send</button>
            </form>
          </div>
        </div>
      </div>
    </section>
  </section>
</main>

{footer}

<script>
(() => {{
  const catalog = {catalog_json_safe};
  const byId = Object.fromEntries(catalog.map((b) => [b.board_id, b]));
  const cards = document.querySelectorAll('.board-card');
  const vendorFilterBtns = document.querySelectorAll('#vendor-filter-bar .filter-btn');
  const socFilterBtns = document.querySelectorAll('#soc-filter-bar .filter-btn');
  const boardSearchInput = document.getElementById('board-search');
  const installBtn = document.getElementById('install-btn');
  const notStaged = document.getElementById('not-staged-msg');

  let activeVendorFilter = 'all';
  let activeChipFilter = 'all';
  let activeEntry = catalog[0];
  let activeBlobUrls = [];
  let customSettingsActive = false;
  const rawFwCache = new Map();

  if (!('serial' in navigator)) {{
    const warn = document.getElementById('browser-warning');
    if (warn) warn.style.display = 'block';
  }}

  function revokeBlobs() {{
    activeBlobUrls.forEach((u) => URL.revokeObjectURL(u));
    activeBlobUrls = [];
  }}

  const briSlider = document.getElementById('prov-brightness');
  const briLbl = document.getElementById('prov-bri-lbl');
  if (briSlider && briLbl) {{
    briSlider.addEventListener('input', () => {{
      briLbl.textContent = briSlider.value + '%';
    }});
  }}

  function readRawProvisioningFields() {{
    const keyVal = document.getElementById('prov-ota-key').value;
    const admEn = document.getElementById('prov-admin-enabled').checked;
    const admHttps = document.getElementById('prov-admin-https').checked;
    const acmeDom = document.getElementById('prov-acme-domain').value.trim();
    const acmeTok = document.getElementById('prov-acme-token').value;
    const ipMode = document.getElementById('prov-ip-mode').value || 'dhcp';
    const raw = {{
      wifi_ssid: document.getElementById('prov-ssid1').value.trim(),
      wifi_pass: document.getElementById('prov-pass1').value,
      wifi2_ssid: document.getElementById('prov-ssid2').value.trim(),
      wifi2_pass: document.getElementById('prov-pass2').value,
      wifi_auto: true,
      hostname: document.getElementById('prov-hostname').value.trim(),
      tz: document.getElementById('prov-tz').value.trim() || 'UTC0',
      brightness: parseInt(document.getElementById('prov-brightness').value, 10) || 80,
      sound: document.getElementById('prov-sound').checked,
      boot_mode: document.getElementById('prov-boot').value || 'launcher',
      lan_ota: document.getElementById('prov-lan-ota').checked,
      ota_key: keyVal,
      admin_pass: keyVal,
      ip_mode: ipMode,
      ip_addr: document.getElementById('prov-ip-addr').value.trim(),
      ip_mask: document.getElementById('prov-ip-mask').value.trim() || '255.255.255.0',
      ip_gw: document.getElementById('prov-ip-gw').value.trim(),
      ip_dns1: document.getElementById('prov-ip-dns1').value.trim() || '1.1.1.1',
      ntp_server: document.getElementById('prov-ntp').value.trim() || 'pool.ntp.org',
      admin_enabled: admEn,
      admin_https: admHttps,
      ui_pin_lock: admHttps && Boolean(keyVal),
      ssh_enabled: admEn,
      ssh_pubkey: document.getElementById('prov-ssh-pubkey').value.trim(),
      acme_enabled: Boolean(acmeDom),
      acme_domain: acmeDom,
      acme_dns_token: acmeTok,
      ota_channel: activeChannel || 'stable',
      ota_branch: activeChannel === 'custom' ? (activeCustomBranch || '') : '',
    }};
    return raw;
  }}

  function readProvisioningFields() {{
    const raw = readRawProvisioningFields();
    const batchOn = document.getElementById('prov-batch-enable') && document.getElementById('prov-batch-enable').checked;
    const idx1 = Math.max(1, parseInt((document.getElementById('prov-batch-index') || {{ value: '1' }}).value, 10) || 1);
    if (batchOn && window.PylotBulk) {{
      const base = Object.assign({{}}, raw, {{ ip_start: raw.ip_addr }});
      return window.PylotBulk.resolveBulkProfile(base, idx1 - 1, {{
        board_id: activeEntry ? activeEntry.board_id : 'esp32',
      }}, window._pylotFleetInventory || []);
    }}
    return raw;
  }}

  function updateBatchPreview() {{
    const prevEl = document.getElementById('prov-batch-preview');
    if (!prevEl) return;
    const batchOn = document.getElementById('prov-batch-enable') && document.getElementById('prov-batch-enable').checked;
    if (!batchOn) {{
      prevEl.textContent = '';
      return;
    }}
    try {{
      const resolved = readProvisioningFields();
      const idx1 = Math.max(1, parseInt(document.getElementById('prov-batch-index').value, 10) || 1);
      prevEl.textContent =
        'Unit #' + String(idx1).padStart(2, '0') + ': ' +
        (resolved.hostname || '(default)') +
        (resolved.ip_mode === 'static' && resolved.ip_addr ? ' · ' + resolved.ip_addr : ' · DHCP');
    }} catch (err) {{
      prevEl.textContent = err.message;
    }}
  }}

  async function applyProvisioningToBoard(entry) {{
    const statusEl = document.getElementById('prov-status');
    const badgeEl = document.getElementById('prov-badge');
    const dl = document.getElementById('sel-download');
    updateBatchPreview();
    if (!entry || !entry.ready || !entry.download || !window.PylotNVS) {{
      if (statusEl) {{
        statusEl.textContent = 'Staged firmware binary required to inject NVS settings.';
        statusEl.className = 'prov-status warn';
      }}
      return;
    }}

    try {{
      statusEl.textContent = 'Building 24 KiB NVS v2 image & patching firmware in browser RAM...';
      statusEl.className = 'prov-status';

      let baseBytes = rawFwCache.get(entry.download);
      if (!baseBytes) {{
        const resp = await fetch(entry.download);
        if (!resp.ok) throw new Error('HTTP ' + resp.status + ' fetching ' + entry.download);
        baseBytes = new Uint8Array(await resp.arrayBuffer());
        rawFwCache.set(entry.download, baseBytes);
      }}

      const resolvedFields = readProvisioningFields();
      const cfgJson = window.PylotNVS.buildConfigJson(resolvedFields);
      let lkgUrl = '';
      let lkgSha = '';
      if (activeChannel !== 'stable' && entry && entry.board_id) {{
        try {{
          let stMan = channelCache.get('stable');
          if (!stMan) {{
            const stResp = await fetch('../channels/stable.json', {{ cache: 'no-store' }});
            if (stResp.ok) {{
              stMan = await stResp.json();
              channelCache.set('stable', stMan);
            }}
          }}
          const stBoard = stMan && stMan.boards ? stMan.boards[entry.board_id] : null;
          if (stBoard && stBoard.ota_url && stBoard.sha256) {{
            lkgUrl = stBoard.ota_url;
            lkgSha = stBoard.sha256;
          }}
        }} catch (_e) {{}}
      }}
      const nvsBytes = window.PylotNVS.generateNvsPartition(cfgJson, 'pylotos', 'cfg', {{
        ota_channel: activeChannel || 'stable',
        ota_branch: activeChannel === 'custom' ? (activeCustomBranch || '') : '',
        lkg_url: lkgUrl,
        lkg_sha: lkgSha,
      }});
      const patched = window.PylotNVS.patchFullFirmwareImage(
        baseBytes,
        nvsBytes,
        entry.flash_offset_int || 0
      );

      revokeBlobs();
      const binBlobUrl = URL.createObjectURL(new Blob([patched], {{ type: 'application/octet-stream' }}));
      const dynManifest = {{
        name: 'PylotOS (' + entry.name + ' · Configured)',
        version: entry.version,
        new_install_prompt_erase: true,
        builds: [
          {{
            chipFamily: entry.chip_family,
            parts: [{{ path: binBlobUrl, offset: entry.flash_offset_int || 0 }}],
          }},
        ],
      }};
      const manifestBlobUrl = URL.createObjectURL(
        new Blob([JSON.stringify(dynManifest)], {{ type: 'application/json' }})
      );
      activeBlobUrls.push(binBlobUrl, manifestBlobUrl);

      installBtn.setAttribute('manifest', manifestBlobUrl);
      const outName = entry.filename.replace('-full.bin', '-configured-full.bin');
      dl.href = binBlobUrl;
      dl.setAttribute('download', outName);
      dl.textContent = 'Download Configured *-full.bin';

      customSettingsActive = true;
      badgeEl.textContent = 'Active';
      badgeEl.classList.add('active');
      statusEl.textContent =
        'Ready! Custom NVS v2 (0x9000) injected: ' +
        (resolvedFields.hostname || entry.board_id) +
        (resolvedFields.ip_mode === 'static' && resolvedFields.ip_addr ? ' (' + resolvedFields.ip_addr + ')' : '');
      statusEl.className = 'prov-status ok';
    }} catch (err) {{
      statusEl.textContent = 'Provisioning error: ' + err.message;
      statusEl.className = 'prov-status warn';
    }}
  }}

  const PROV_STORAGE_KEY = 'pylotos_flash_prov_v1';
  const BOARD_STORAGE_KEY = 'pylotos_flash_board_v1';

  function saveProvisioningLocal() {{
    const rem = document.getElementById('prov-remember');
    try {{
      if (rem && rem.checked) {{
        const data = readRawProvisioningFields();
        data._batch_en = Boolean(document.getElementById('prov-batch-enable') && document.getElementById('prov-batch-enable').checked);
        data._batch_idx = parseInt((document.getElementById('prov-batch-index') || {{ value: '1' }}).value, 10) || 1;
        localStorage.setItem(PROV_STORAGE_KEY, JSON.stringify(data));
      }} else {{
        localStorage.removeItem(PROV_STORAGE_KEY);
      }}
    }} catch (_e) {{}}
  }}

  function restoreProvisioningLocal() {{
    try {{
      const raw = localStorage.getItem(PROV_STORAGE_KEY);
      if (!raw) return false;
      const d = JSON.parse(raw);
      if (!d || typeof d !== 'object') return false;
      if (d.wifi_ssid) document.getElementById('prov-ssid1').value = d.wifi_ssid;
      if (d.wifi_pass) document.getElementById('prov-pass1').value = d.wifi_pass;
      if (d.wifi2_ssid) document.getElementById('prov-ssid2').value = d.wifi2_ssid;
      if (d.wifi2_pass) document.getElementById('prov-pass2').value = d.wifi2_pass;
      if (d.hostname) document.getElementById('prov-hostname').value = d.hostname;
      if (d.tz) document.getElementById('prov-tz').value = d.tz;
      if (d.brightness) {{
        document.getElementById('prov-brightness').value = String(d.brightness);
        if (briLbl) briLbl.textContent = d.brightness + '%';
      }}
      if (typeof d.sound === 'boolean') document.getElementById('prov-sound').checked = d.sound;
      if (d.boot_mode) document.getElementById('prov-boot').value = d.boot_mode;
      if (typeof d.lan_ota === 'boolean') document.getElementById('prov-lan-ota').checked = d.lan_ota;
      if (d.ota_key || d.admin_pass) document.getElementById('prov-ota-key').value = d.ota_key || d.admin_pass;
      if (d.ip_mode) document.getElementById('prov-ip-mode').value = d.ip_mode;
      if (d.ip_addr) document.getElementById('prov-ip-addr').value = d.ip_addr;
      if (d.ip_mask) document.getElementById('prov-ip-mask').value = d.ip_mask;
      if (d.ip_gw) document.getElementById('prov-ip-gw').value = d.ip_gw;
      if (d.ip_dns1) document.getElementById('prov-ip-dns1').value = d.ip_dns1;
      if (d.ntp_server) document.getElementById('prov-ntp').value = d.ntp_server;
      if (typeof d.admin_enabled === 'boolean') document.getElementById('prov-admin-enabled').checked = d.admin_enabled;
      if (typeof d.admin_https === 'boolean') document.getElementById('prov-admin-https').checked = d.admin_https;
      if (d.ssh_pubkey) document.getElementById('prov-ssh-pubkey').value = d.ssh_pubkey;
      if (d.acme_domain) document.getElementById('prov-acme-domain').value = d.acme_domain;
      if (d.acme_dns_token) document.getElementById('prov-acme-token').value = d.acme_dns_token;
      if (typeof d._batch_en === 'boolean') document.getElementById('prov-batch-enable').checked = d._batch_en;
      if (d._batch_idx) document.getElementById('prov-batch-index').value = String(d._batch_idx);
      updateBatchPreview();
      return Boolean(
        d.wifi_ssid || d.wifi2_ssid || d.hostname || d.ota_key || d.admin_pass || d.ip_addr || d.acme_domain ||
        (typeof d.lan_ota === 'boolean' && d.lan_ota === false) ||
        (d.tz && d.tz !== 'UTC0') ||
        (d.brightness && d.brightness !== 85) ||
        d.sound === false ||
        (d.boot_mode && d.boot_mode !== 'launcher')
      );
    }} catch (_e) {{
      return false;
    }}
  }}

  function clearProvisioning() {{
    customSettingsActive = false;
    revokeBlobs();
    try {{ localStorage.removeItem(PROV_STORAGE_KEY); }} catch (_e) {{}}
    document.getElementById('prov-ssid1').value = '';
    document.getElementById('prov-pass1').value = '';
    document.getElementById('prov-ssid2').value = '';
    document.getElementById('prov-pass2').value = '';
    document.getElementById('prov-hostname').value = '';
    document.getElementById('prov-tz').value = 'UTC0';
    document.getElementById('prov-brightness').value = '80';
    document.getElementById('prov-bri-lbl').textContent = '80%';
    document.getElementById('prov-boot').value = 'launcher';
    document.getElementById('prov-sound').checked = true;
    document.getElementById('prov-lan-ota').checked = true;
    document.getElementById('prov-ota-key').value = '';
    document.getElementById('prov-ip-mode').value = 'dhcp';
    document.getElementById('prov-ip-addr').value = '';
    document.getElementById('prov-ip-mask').value = '255.255.255.0';
    document.getElementById('prov-ip-gw').value = '';
    document.getElementById('prov-ip-dns1').value = '1.1.1.1';
    document.getElementById('prov-ntp').value = 'pool.ntp.org';
    document.getElementById('prov-admin-enabled').checked = true;
    document.getElementById('prov-admin-https').checked = false;
    document.getElementById('prov-ssh-pubkey').value = '';
    document.getElementById('prov-acme-domain').value = '';
    document.getElementById('prov-acme-token').value = '';
    document.getElementById('prov-batch-enable').checked = false;
    document.getElementById('prov-batch-index').value = '1';
    updateBatchPreview();
    const badgeEl = document.getElementById('prov-badge');
    badgeEl.textContent = 'Optional';
    badgeEl.classList.remove('active');
    const statusEl = document.getElementById('prov-status');
    statusEl.textContent = '';
    selectBoard(activeEntry.board_id, false);
  }}

  function advanceUsbBatchUnit() {{
    const idxIn = document.getElementById('prov-batch-index');
    if (!idxIn) return;
    idxIn.value = String((parseInt(idxIn.value, 10) || 1) + 1);
    saveProvisioningLocal();
    updateBatchPreview();
    if (activeEntry && activeEntry.ready) applyProvisioningToBoard(activeEntry);
  }}

  document.getElementById('prov-apply-btn').addEventListener('click', () => {{
    saveProvisioningLocal();
    applyProvisioningToBoard(activeEntry);
  }});
  document.getElementById('prov-clear-btn').addEventListener('click', clearProvisioning);
  if (document.getElementById('prov-batch-next')) {{
    document.getElementById('prov-batch-next').addEventListener('click', advanceUsbBatchUnit);
  }}
  if (installBtn) {{
    installBtn.addEventListener('state-changed', (ev) => {{
      const st = ev && ev.detail && ev.detail.state;
      if (st === 'finished' && document.getElementById('prov-batch-enable') && document.getElementById('prov-batch-enable').checked) {{
        advanceUsbBatchUnit();
      }}
    }});
  }}

  // Auto-save to localStorage & auto-apply provisioning settings (debounced) on edit
  let provDebounce = null;
  document.querySelectorAll('#prov-panel input, #prov-panel select').forEach((el) => {{
    const sched = () => {{
      saveProvisioningLocal();
      updateBatchPreview();
      if (!activeEntry || !activeEntry.ready) return;
      clearTimeout(provDebounce);
      provDebounce = setTimeout(() => applyProvisioningToBoard(activeEntry), 350);
    }};
    el.addEventListener('input', sched);
    el.addEventListener('change', sched);
  }});

  let activeChannel = 'stable';
  let activeCustomBranch = '';
  const channelCache = new Map();

  function _cleanBranchName(raw) {{
    const s = String(raw || '').trim();
    if (!s || s.length > 64 || s.startsWith('/') || s.endsWith('/') || s.includes('//') || s.includes('..')) return '';
    return /^[A-Za-z0-9._-]+(\\/[A-Za-z0-9._-]+)*$/.test(s) ? s : '';
  }}

  async function selectReleaseChannel(ch, customBranch) {{
    let norm = (ch === 'beta' || ch === 'devel' || ch === 'custom') ? ch : 'stable';
    let branchName = '';
    if (norm === 'custom') {{
      branchName = _cleanBranchName(customBranch !== undefined ? customBranch : activeCustomBranch);
      if (!branchName) norm = 'stable';
    }}
    activeChannel = norm;
    activeCustomBranch = norm === 'custom' ? branchName : '';
    document.querySelectorAll('#channel-selector [data-channel]').forEach((btn) => {{
      btn.classList.toggle('active', btn.dataset.channel === norm);
    }});
    const warnEl = document.getElementById('channel-warning');
    const cacheKey = norm === 'custom' ? ('custom:' + branchName) : norm;
    const manUrl = norm === 'custom' ? ('../channels/branches/' + branchName + '.json') : ('../channels/' + norm + '.json');
    let man = channelCache.get(cacheKey);
    if (!man) {{
      try {{
        const resp = await fetch(manUrl, {{ cache: 'no-store' }});
        if (resp.ok) {{
          man = await resp.json();
          channelCache.set(cacheKey, man);
        }}
      }} catch (_e) {{}}
    }}
    if (warnEl) {{
      if (norm === 'stable') {{
        warnEl.style.display = 'none';
      }} else if (norm === 'custom') {{
        const pub = man && man.published_at ? man.published_at : 'not published yet';
        const sha = man && man.commit ? (' · ' + man.commit) : '';
        warnEl.innerHTML = '<strong>CUSTOM BRANCH (' + branchName + '):</strong> Developer preview (' + pub + sha + '). NVS <code>ota_channel=custom</code>, <code>ota_branch=' + branchName + '</code> + LKG anchor will be pre-configured.';
        warnEl.style.display = 'block';
      }} else {{
        const pub = man && man.published_at ? man.published_at : 'unreleased';
        const sha = man && man.commit ? (' · ' + man.commit) : '';
        warnEl.innerHTML = '<strong>' + norm.toUpperCase() + ' Channel:</strong> Pre-release build (' + pub + sha + '). May contain experimental changes; NVS <code>ota_channel=' + norm + '</code> will be pre-configured.';
        warnEl.style.display = 'block';
      }}
    }}
    const baseEntry = (activeEntry && catalog.find((x) => x.board_id === activeEntry.board_id)) || activeEntry;
    if (man && man.boards && baseEntry && man.boards[baseEntry.board_id]) {{
      const b = man.boards[baseEntry.board_id];
      const sameOriginFull = b.pages_full_url || (b.full_url && !/^https?:/i.test(b.full_url) ? b.full_url : '');
      const merged = Object.assign({{}}, baseEntry, {{
        version: man.version || baseEntry.version,
        download: sameOriginFull || baseEntry.download,
        ota_download: b.ota_url || baseEntry.ota_download,
        size_bytes: b.full_size || b.size || baseEntry.size_bytes,
        ota_sha256: b.sha256 || baseEntry.ota_sha256,
      }});
      const verEl = document.getElementById('sel-version');
      if (verEl) verEl.textContent = merged.version;
      const sizeEl = document.getElementById('sel-size');
      if (sizeEl) sizeEl.textContent = merged.size_bytes ? (merged.size_bytes / 1048576).toFixed(2) + ' MiB' : 'Not staged';
      activeEntry = merged;
    }} else if (baseEntry) {{
      activeEntry = baseEntry;
      const verEl = document.getElementById('sel-version');
      if (verEl) verEl.textContent = baseEntry.version;
      const sizeEl = document.getElementById('sel-size');
      if (sizeEl) sizeEl.textContent = baseEntry.size_bytes ? (baseEntry.size_bytes / 1048576).toFixed(2) + ' MiB' : 'Not staged';
      if (norm === 'custom' && man && man.boards && !man.boards[baseEntry.board_id] && warnEl) {{
        warnEl.innerHTML += ' <span style="opacity:0.9;">(Board not included in this preview build; flashing bundled fallback with NVS <code>ota_branch=' + branchName + '</code>.)</span>';
      }}
    }}
    if (activeEntry && (customSettingsActive || norm !== 'stable')) {{
      await applyProvisioningToBoard(activeEntry);
    }} else if (activeEntry) {{
      selectBoard(activeEntry.board_id, false);
    }}
  }}

  document.querySelectorAll('#channel-selector [data-channel]').forEach((btn) => {{
    btn.addEventListener('click', () => selectReleaseChannel(btn.dataset.channel));
  }});
  const customBrBtn = document.getElementById('custom-branch-load');
  const customBrInp = document.getElementById('custom-branch-input');
  if (customBrBtn && customBrInp) {{
    customBrBtn.addEventListener('click', () => {{
      const cleaned = _cleanBranchName(customBrInp.value);
      if (!cleaned) {{
        customBrInp.focus();
        return;
      }}
      selectReleaseChannel('custom', cleaned);
    }});
  }}
  const initBranchParam = new URLSearchParams(window.location.search).get('branch');
  if (initBranchParam && _cleanBranchName(initBranchParam)) {{
    const cleanedInit = _cleanBranchName(initBranchParam);
    if (customBrInp) customBrInp.value = cleanedInit;
    const det = document.getElementById('custom-branch-details');
    if (det) det.open = true;
    selectReleaseChannel('custom', cleanedInit);
  }}

  function selectBoard(boardId, pushUrl) {{
    const entry = byId[boardId] || catalog[0];
    if (!entry) return;
    activeEntry = entry;

    cards.forEach((card) => {{
      card.classList.toggle('selected', card.dataset.board === entry.board_id);
    }});

    document.getElementById('sel-chip-badge').textContent = entry.vendor + ' · ' + entry.chip_family;
    document.getElementById('sel-name').textContent = entry.name;
    document.getElementById('sel-board-id').innerHTML = '<code>' + entry.board_id + '</code>';
    document.getElementById('sel-version').textContent = entry.version;
    document.getElementById('sel-offset').textContent = entry.flash_offset;
    document.getElementById('sel-memory').textContent =
      entry.flash_mib + ' MiB / ' + (entry.psram_mib ? entry.psram_mib + ' MiB PSRAM' : 'No PSRAM');
    document.getElementById('sel-size').textContent =
      entry.size_bytes ? (entry.size_bytes / 1048576).toFixed(2) + ' MiB' : 'Not staged';
    document.getElementById('sel-boot-hint').textContent = entry.boot_hint;
    document.getElementById('sel-guide').href = entry.guide_href;
    document.getElementById('sel-sha').textContent =
      entry.sha256 ? entry.sha256.slice(0, 24) + '…' : 'available in CI / Release';
    document.getElementById('sel-cli').textContent =
      'esptool --chip ' + entry.chip + ' erase_flash\\n' +
      'esptool --chip ' + entry.chip + ' write_flash ' + entry.flash_offset + ' ' + entry.filename;

    const hnInput = document.getElementById('prov-hostname');
    if (hnInput) {{
      hnInput.placeholder = 'pylot-' + entry.board_id.replace('m5stack_', '').replace(/_/g, '-');
    }}

    const dl = document.getElementById('sel-download');
    if (entry.ready && entry.manifest) {{
      installBtn.setAttribute('manifest', entry.manifest);
      installBtn.style.display = 'block';
      notStaged.style.display = 'none';
      dl.href = entry.download;
      dl.setAttribute('download', entry.filename);
      dl.setAttribute('title', entry.filename);
      dl.textContent = 'Download *-full.bin';
      if (customSettingsActive) {{
        applyProvisioningToBoard(entry);
      }}
    }} else {{
      installBtn.removeAttribute('manifest');
      installBtn.style.display = 'none';
      notStaged.style.display = 'block';
      dl.href = 'https://github.com/PylotOS/pylotos/actions';
      dl.removeAttribute('download');
      dl.textContent = 'Download from Actions';
    }}

    if (pushUrl) {{
      try {{ localStorage.setItem(BOARD_STORAGE_KEY, entry.board_id); }} catch (_e) {{}}
      const url = new URL(window.location.href);
      url.searchParams.set('board', entry.board_id);
      window.history.replaceState(null, '', url.toString());
    }}
    if (window.PylotModuleBuilder && window.PylotModuleBuilder._controller) {{
      window.PylotModuleBuilder._controller.setBoard(entry);
    }}
  }}

  cards.forEach((card) => {{
    card.addEventListener('click', () => selectBoard(card.dataset.board, true));
  }});

  function applyBoardFilters() {{
    const q = (boardSearchInput ? boardSearchInput.value : '').trim().toLowerCase();
    cards.forEach((card) => {{
      const okVendor = (activeVendorFilter === 'all' || card.dataset.vendor === activeVendorFilter);
      const okChip = (activeChipFilter === 'all' || card.dataset.chip === activeChipFilter);
      const okSearch = (!q || (card.dataset.search || '').includes(q));
      card.style.display = (okVendor && okChip && okSearch) ? '' : 'none';
    }});
  }}

  vendorFilterBtns.forEach((btn) => {{
    btn.addEventListener('click', () => {{
      vendorFilterBtns.forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      activeVendorFilter = btn.dataset.vendorFilter || 'all';
      applyBoardFilters();
    }});
  }});

  socFilterBtns.forEach((btn) => {{
    btn.addEventListener('click', () => {{
      socFilterBtns.forEach((b) => b.classList.remove('active'));
      btn.classList.add('active');
      activeChipFilter = btn.dataset.chipFilter || 'all';
      applyBoardFilters();
    }});
  }});

  if (boardSearchInput) {{
    boardSearchInput.addEventListener('input', applyBoardFilters);
  }}

  if (window.PylotModuleBuilder && typeof window.PylotModuleBuilder.init === 'function') {{
    window.PylotModuleBuilder.init(activeEntry);
  }}

  // --- Built-In WebSerial USB TTY Console & Live LCD Mirror (USB + WLAN) ---
  let ttyPort = null;
  let ttyReader = null;
  let ttyWriter = null;
  let lcdSource = 'none'; // 'none' | 'usb' | 'wlan'
  let lcdStreamActive = false;
  let lcdHasFrame = false;
  let pendingAutoShot = false;
  let frameTimestamps = [];

  const OTA_DEVICES_KEY = 'pylotos_lan_devices_v1';
  const OTA_SUBNET_KEY = 'pylotos_lan_subnet_v1';
  const fleetMap = new Map();
  const otaCache = new Map();
  let customOtaFile = null;
  let scanAbortCtrl = null;
  let subnetTouchedByUser = false;
  let activeWlanKey = '';
  let wlanPollTimer = null;
  let wlanPollAbort = null;
  let wlanFrameSeq = null;
  let wlanErrCount = 0;
  let lastWlanTtyKey = '';
  const ttyHistory = [];
  let ttyHistIdx = -1;
  let ttyBusy = false;

  const ttyScreen = document.getElementById('tty-screen');
  const ttyConnectBtn = document.getElementById('tty-connect-btn');
  const ttyDisconnectBtn = document.getElementById('tty-disconnect-btn');
  const ttyInput = document.getElementById('tty-input');
  const ttyPromptLbl = document.getElementById('tty-prompt-lbl');
  const ttyReplBtn = document.getElementById('tty-repl-btn');
  const ttyCtrlcBtn = document.getElementById('tty-ctrlc-btn');
  const lcdCanvas = document.getElementById('lcd-canvas');
  const lcdCtx = lcdCanvas ? lcdCanvas.getContext('2d') : null;
  const lcdBezel = document.getElementById('lcd-bezel');
  const lcdMirrorTitle = document.getElementById('lcd-mirror-title');
  const lcdWlanSelect = document.getElementById('lcd-wlan-select');
  const lcdBadge = document.getElementById('lcd-badge');
  const lcdStreamBtn = document.getElementById('lcd-stream-btn');
  const lcdShotBtn = document.getElementById('lcd-shot-btn');
  const lcdSaveBtn = document.getElementById('lcd-save-btn');
  const lcdScaleSel = document.getElementById('lcd-scale');
  const lcdKeyBtns = document.querySelectorAll('.lcd-key-btn');

  function drawLcdPlaceholder() {{
    if (!lcdCanvas || !lcdCtx) return;
    lcdCtx.fillStyle = '#0B1120';
    lcdCtx.fillRect(0, 0, lcdCanvas.width, lcdCanvas.height);
    lcdCtx.strokeStyle = '#1E293B';
    lcdCtx.strokeRect(4.5, 4.5, lcdCanvas.width - 9, lcdCanvas.height - 9);
    lcdCtx.fillStyle = '#38BDF8';
    lcdCtx.font = 'bold 12px monospace';
    lcdCtx.textAlign = 'center';
    lcdCtx.fillText('PylotOS USB & Wi-Fi Mirror', lcdCanvas.width / 2, lcdCanvas.height / 2 - 8);
    lcdCtx.fillStyle = '#94A3B8';
    lcdCtx.font = '10px monospace';
    lcdCtx.fillText('Click Live on a LAN card or Connect USB', lcdCanvas.width / 2, lcdCanvas.height / 2 + 12);
  }}
  drawLcdPlaceholder();

  function setLcdControlsReady(ready, modeLabel) {{
    if (lcdStreamBtn) lcdStreamBtn.disabled = !ready;
    if (lcdShotBtn) lcdShotBtn.disabled = !ready;
    lcdKeyBtns.forEach((b) => {{ b.disabled = !ready; }});
    if (lcdMirrorTitle && modeLabel) {{
      lcdMirrorTitle.textContent = modeLabel;
    }}
    if (!ready) {{
      lcdStreamActive = false;
      pendingAutoShot = false;
      if (lcdStreamBtn) {{
        lcdStreamBtn.textContent = 'Live Stream';
        lcdStreamBtn.classList.remove('btn-live-on');
      }}
      if (lcdBadge) {{
        lcdBadge.textContent = lcdHasFrame ? 'SAVED FRAME' : 'OFFLINE';
        lcdBadge.className = lcdHasFrame ? 'lcd-badge snap' : 'lcd-badge';
      }}
    }} else if (lcdBadge && !lcdStreamActive) {{
      lcdBadge.textContent = 'READY';
      lcdBadge.className = 'lcd-badge snap';
    }}
  }}

  function downloadCanvasPng() {{
    if (!lcdCanvas || !lcdHasFrame) return;
    const scale = parseInt((lcdScaleSel && lcdScaleSel.value) || '2', 10) || 2;
    const out = document.createElement('canvas');
    out.width = lcdCanvas.width * scale;
    out.height = lcdCanvas.height * scale;
    const octx = out.getContext('2d');
    octx.imageSmoothingEnabled = false;
    octx.drawImage(lcdCanvas, 0, 0, out.width, out.height);
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    const stamp =
      now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + '-' +
      pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds());
    const wDev = (lcdSource === 'wlan' && activeWlanKey) ? fleetMap.get(activeWlanKey) : null;
    const srcBoard = (wDev && wDev.board_id) || (activeEntry && activeEntry.board_id) || 'device';
    const bid = srcBoard.replace('m5stack_', '');
    const a = document.createElement('a');
    a.download = 'pylotos-' + bid + '-' + stamp + '.png';
    a.href = out.toDataURL('image/png');
    document.body.appendChild(a);
    a.click();
    a.remove();
  }}

  function ensureCanvasSize(w, h) {{
    if (!lcdCanvas || !w || !h) return;
    if (lcdCanvas.width !== w || lcdCanvas.height !== h) {{
      lcdCanvas.width = w;
      lcdCanvas.height = h;
    }}
  }}

  function handleFramePacket(pkt) {{
    if (!pkt || !lcdCanvas || !lcdCtx) return;
    if (pkt.type === 'R') {{
      ensureCanvasSize(pkt.scrW, pkt.scrH);
      const img = new ImageData(pkt.rgba, pkt.w, pkt.h);
      lcdCtx.putImageData(img, pkt.x, pkt.y);
      lcdHasFrame = true;
      if (lcdSaveBtn) lcdSaveBtn.disabled = false;
      if (pkt.y + pkt.h >= pkt.scrH) {{
        const now = performance.now();
        frameTimestamps.push(now);
        while (frameTimestamps.length > 0 && now - frameTimestamps[0] > 2000) {{
          frameTimestamps.shift();
        }}
        if (lcdBadge) {{
          const tag = lcdSource === 'wlan' ? 'WIFI' : 'LIVE';
          if (lcdStreamActive) {{
            const fps = (frameTimestamps.length / 2).toFixed(1);
            lcdBadge.textContent = tag + ' · ' + pkt.scrW + 'x' + pkt.scrH + ' · ' + fps + ' fps';
            lcdBadge.className = 'lcd-badge live';
          }} else {{
            lcdBadge.textContent = 'FRAME · ' + pkt.scrW + 'x' + pkt.scrH;
            lcdBadge.className = 'lcd-badge snap';
          }}
        }}
      }}
    }} else if (pkt.type === 'F') {{
      ensureCanvasSize(pkt.scrW, pkt.scrH);
      lcdCtx.fillStyle = 'rgb(' + pkt.rgba[0] + ',' + pkt.rgba[1] + ',' + pkt.rgba[2] + ')';
      lcdCtx.fillRect(0, 0, pkt.scrW, pkt.scrH);
      lcdHasFrame = true;
      if (lcdSaveBtn) lcdSaveBtn.disabled = false;
    }} else if (pkt.type === 'S') {{
      if (lcdBezel) {{
        lcdBezel.classList.add('flash');
        setTimeout(() => lcdBezel.classList.remove('flash'), 240);
      }}
      if (lcdBadge && !lcdStreamActive) {{
        lcdBadge.textContent = 'SNAPSHOT · ' + pkt.scrW + 'x' + pkt.scrH;
        lcdBadge.className = 'lcd-badge snap';
      }}
      if (pendingAutoShot) {{
        pendingAutoShot = false;
        downloadCanvasPng();
      }}
    }}
  }}

  function appendTty(text) {{
    ttyScreen.textContent += text;
    if (ttyScreen.textContent.length > 24000) {{
      ttyScreen.textContent = ttyScreen.textContent.slice(-18000);
    }}
    ttyScreen.scrollTop = ttyScreen.scrollHeight;
    const ipMatch = ttyScreen.textContent.slice(-1200).match(/IP=(\\d+\\.\\d+\\.\\d+\\.\\d+)/);
    if (ipMatch) {{
      const ip = ipMatch[1];
      const sub = ip.split('.').slice(0, 3).join('.');
      if (typeof syncSubnetUi === 'function') {{
        syncSubnetUi(sub, 'USB TTY');
      }} else {{
        const subIn = document.getElementById('ota-subnet');
        if (subIn) subIn.value = sub;
        try {{ localStorage.setItem(OTA_SUBNET_KEY, sub); }} catch (_e) {{}}
      }}
      const hostIn = document.getElementById('ota-manual-host');
      if (hostIn && !hostIn.value.trim()) hostIn.value = ip;
    }}
  }}

  const streamSplitter = window.PylotFB
    ? window.PylotFB.createStreamSplitter(appendTty, handleFramePacket)
    : {{ push: appendTty, reset: () => {{}} }};

  async function sendTtyRaw(str) {{
    if (!ttyWriter) {{
      appendTty('\\n[Not connected — click Connect USB TTY above or select a Wi-Fi board on the left]\\n');
      return;
    }}
    await ttyWriter.write(new TextEncoder().encode(str));
  }}

  function getActiveTtyMode() {{
    if (lcdSource === 'wlan' && activeWlanKey && fleetMap.has(activeWlanKey)) {{
      return {{ mode: 'wlan', dev: fleetMap.get(activeWlanKey) }};
    }}
    if (ttyWriter) {{
      return {{ mode: 'usb', dev: null }};
    }}
    return {{ mode: 'none', dev: null }};
  }}

  function updateTtyModeUi() {{
    const active = getActiveTtyMode();
    if (ttyPromptLbl) {{
      ttyPromptLbl.classList.remove('wlan', 'offline');
      if (active.mode === 'wlan') {{
        const lbl = active.dev.hostname || active.dev.ip || active.dev._host || 'WLAN';
        ttyPromptLbl.textContent = 'WIFI (' + lbl + ') >';
        ttyPromptLbl.classList.add('wlan');
      }} else if (active.mode === 'usb') {{
        ttyPromptLbl.textContent = 'USB >';
      }} else {{
        ttyPromptLbl.textContent = 'OFFLINE >';
        ttyPromptLbl.classList.add('offline');
      }}
    }}
    const isWlan = active.mode === 'wlan';
    if (ttyReplBtn) {{
      ttyReplBtn.disabled = isWlan;
      ttyReplBtn.title = isWlan
        ? 'Raw >>> REPL stops the Wi-Fi event loop and requires USB Serial'
        : 'Enter interactive MicroPython >>> REPL';
    }}
    if (ttyCtrlcBtn) {{
      ttyCtrlcBtn.disabled = isWlan;
      ttyCtrlcBtn.title = isWlan
        ? 'Ctrl+C interrupts the event loop and requires USB Serial'
        : 'Send Ctrl+C to drop to >>> REPL';
    }}
  }}

  async function runTtyCommand(rawCmd) {{
    const active = getActiveTtyMode();
    const cmd = String(rawCmd || '').trim();
    if (cmd) {{
      if (ttyHistory.length === 0 || ttyHistory[ttyHistory.length - 1] !== cmd) {{
        ttyHistory.push(cmd);
        if (ttyHistory.length > 50) ttyHistory.shift();
      }}
      ttyHistIdx = -1;
    }}
    if (active.mode === 'usb') {{
      await sendTtyRaw(cmd + '\\r\\n');
      return;
    }}
    if (active.mode === 'none') {{
      appendTty('\\n[Not connected — click Connect USB TTY above or select a Wi-Fi board on the left]\\n');
      return;
    }}
    if (!cmd) return;
    if (ttyBusy) {{
      appendTty('\\n[Previous Wi-Fi command still running — please wait]\\n');
      return;
    }}
    const dev = active.dev;
    const devLabel = dev.hostname || dev.ip || dev._host || 'WLAN';
    const host = dev._host || dev.ip || dev._query_host || '';
    const port = dev._port || 8266;
    const hasDisplay = !(dev.display && dev.display.present === false);
    const keyEl = document.getElementById('ota-fleet-key');
    const otaKey = (keyEl && keyEl.value.trim()) || '';

    ttyBusy = true;
    appendTty('\\nWIFI (' + devLabel + ')> ' + cmd + '\\n');
    try {{
      if (!window.PylotOTA || typeof window.PylotOTA.execTtyCommand !== 'function') {{
        throw new Error('PylotOTA.execTtyCommand unavailable');
      }}
      const res = await window.PylotOTA.execTtyCommand(dev, cmd, {{
        otaKey,
        onState: (_st, msg) => appendTty('[' + msg + ']\\n'),
      }});
      const outText = res && res.output ? String(res.output) : '';
      if (outText) {{
        appendTty(outText.endsWith('\\n') ? outText : outText + '\\n');
      }} else if (res && res.ok) {{
        appendTty('[OK]\\n');
      }}
      const lower = cmd.toLowerCase();
      if (hasDisplay && !lcdStreamActive && (lower === 'splash' || lower.startsWith('key '))) {{
        fetchWlanFrameOnce(dev, true).catch(() => {{}});
      }}
      if (res && res.rebooting) {{
        appendTty('[Device rebooting... waiting for reconnect]\\n');
        window.PylotOTA.clearTtySession(dev);
        try {{
          const updated = await window.PylotOTA.waitForReboot(host, port, null, 38000);
          upsertDevice(updated);
          updateTtyModeUi();
          appendTty('[Back online: v' + (updated.version || '?') + ' (' + (updated.ip || host) + ')]\\n');
        }} catch (rebErr) {{
          appendTty('[Reboot wait: ' + rebErr.message + ']\\n');
        }}
      }}
    }} catch (err) {{
      appendTty('[Wi-Fi TTY error: ' + (err.message || err) + ']\\n');
    }} finally {{
      ttyBusy = false;
    }}
  }}

  function stopWlanStream() {{
    if (wlanPollTimer) {{
      clearTimeout(wlanPollTimer);
      wlanPollTimer = null;
    }}
    if (wlanPollAbort) {{
      wlanPollAbort.abort();
      wlanPollAbort = null;
    }}
    if (lcdSource === 'wlan') {{
      lcdStreamActive = false;
      if (lcdStreamBtn) {{
        lcdStreamBtn.textContent = 'Live Stream';
        lcdStreamBtn.classList.remove('btn-live-on');
      }}
      if (lcdBadge) {{
        lcdBadge.textContent = lcdHasFrame ? 'PAUSED' : 'READY';
        lcdBadge.className = 'lcd-badge snap';
      }}
    }}
  }}

  function applyWlanPayloadText(text) {{
    if (!text || !window.PylotFB) return;
    const lines = String(text).split(/\\r?\\n/);
    for (const line of lines) {{
      const s = line.trim();
      if (!s) continue;
      const pkt = window.PylotFB.parsePacketLine(s);
      if (pkt) handleFramePacket(pkt);
    }}
  }}

  async function fetchWlanFrameOnce(dev, force) {{
    if (!window.PylotOTA || !dev) return false;
    if (wlanPollAbort) wlanPollAbort.abort();
    wlanPollAbort = new AbortController();
    const res = await window.PylotOTA.fetchDisplayFrame(dev, {{
      since: wlanFrameSeq,
      force: Boolean(force),
      timeoutMs: 3500,
      signal: wlanPollAbort.signal,
    }});
    if (res.frameSeq !== null && res.frameSeq !== undefined) {{
      wlanFrameSeq = res.frameSeq;
    }}
    if (res.changed && res.text) {{
      applyWlanPayloadText(res.text);
    }}
    wlanErrCount = 0;
    return true;
  }}

  async function wlanPollLoop() {{
    if (!lcdStreamActive || lcdSource !== 'wlan') return;
    const dev = fleetMap.get(activeWlanKey);
    if (!dev || dev._busy) {{
      stopWlanStream();
      return;
    }}
    let delayMs = 190;
    try {{
      await fetchWlanFrameOnce(dev, wlanFrameSeq === null);
    }} catch (err) {{
      if (err && err.name === 'AbortError') return;
      wlanErrCount++;
      delayMs = 850;
      if (wlanErrCount >= 6) {{
        stopWlanStream();
        if (lcdBadge) {{
          lcdBadge.textContent = 'WIFI OFFLINE';
          lcdBadge.className = 'lcd-badge';
        }}
        return;
      }}
    }}
    if (lcdStreamActive && lcdSource === 'wlan') {{
      wlanPollTimer = setTimeout(wlanPollLoop, delayMs);
    }}
  }}

  async function startWlanMirror(dev, autoStream) {{
    if (!dev) return;
    if (lcdSource === 'usb' && lcdStreamActive && ttyWriter) {{
      try {{ await sendTtyRaw('stream off\\r\\n'); }} catch (_e) {{}}
    }}
    stopWlanStream();
    lcdSource = 'wlan';
    activeWlanKey = deviceKey(dev);
    wlanFrameSeq = null;
    wlanErrCount = 0;
    frameTimestamps = [];
    if (lcdWlanSelect) lcdWlanSelect.value = activeWlanKey;
    const devLabel = dev.hostname || dev.ip || dev._host || 'Device';
    const hasDisplay = !(dev.display && dev.display.present === false);
    if (!hasDisplay) {{
      lcdStreamActive = false;
      setLcdControlsReady(false, 'Wi-Fi · ' + devLabel + ' (no LCD)');
      if (lcdBadge) {{
        lcdBadge.textContent = 'WIFI · TTY ONLY';
        lcdBadge.className = 'lcd-badge snap';
      }}
    }} else {{
      lcdStreamActive = Boolean(autoStream);
      setLcdControlsReady(true, 'Wi-Fi · ' + devLabel);
      if (lcdStreamActive) {{
        if (lcdStreamBtn) {{
          lcdStreamBtn.textContent = 'Stop Stream';
          lcdStreamBtn.classList.add('btn-live-on');
        }}
        if (lcdBadge) {{
          lcdBadge.textContent = 'WIFI · CONNECTING';
          lcdBadge.className = 'lcd-badge live';
        }}
        wlanPollLoop();
      }} else {{
        try {{
          await fetchWlanFrameOnce(dev, true);
        }} catch (err) {{
          if (lcdBadge) {{
            lcdBadge.textContent = 'ERR: ' + (err.message || 'Fetch failed').slice(0, 18);
            lcdBadge.className = 'lcd-badge';
          }}
        }}
      }}
    }}
    updateTtyModeUi();
    if (activeWlanKey !== lastWlanTtyKey) {{
      lastWlanTtyKey = activeWlanKey;
      appendTty(
        '\\n[Wi-Fi TTY connected to ' + devLabel + ' (' + (dev.ip || dev._host || '?') + ') — type any pylot> command or click a quick button]\\n'
      );
      runTtyCommand('status').catch(() => {{}});
    }}
  }}

  if (lcdWlanSelect) {{
    lcdWlanSelect.addEventListener('change', async () => {{
      const val = lcdWlanSelect.value;
      if (val === 'usb') {{
        stopWlanStream();
        activeWlanKey = '';
        lastWlanTtyKey = '';
        if (ttyWriter) {{
          lcdSource = 'usb';
          setLcdControlsReady(true, 'Live USB Display');
        }} else {{
          lcdSource = 'none';
          setLcdControlsReady(false, 'Live Display');
        }}
        updateTtyModeUi();
        return;
      }}
      const dev = fleetMap.get(val);
      if (dev) await startWlanMirror(dev, true);
    }});
  }}

  ttyConnectBtn.addEventListener('click', async () => {{
    if (!('serial' in navigator)) {{
      appendTty('\\n[WebSerial requires desktop Chrome, Edge, or Opera]\\n');
      return;
    }}
    try {{
      ttyPort = await navigator.serial.requestPort();
      await ttyPort.open({{ baudRate: 115200 }});
      try {{
        await ttyPort.setSignals({{ dataTerminalReady: true, requestToSend: false }});
      }} catch (_sigErr) {{}}
      ttyWriter = ttyPort.writable.getWriter();
      streamSplitter.reset();
      stopWlanStream();
      activeWlanKey = '';
      lastWlanTtyKey = '';
      lcdSource = 'usb';
      if (lcdWlanSelect) lcdWlanSelect.value = 'usb';
      ttyConnectBtn.disabled = true;
      ttyDisconnectBtn.disabled = false;
      setLcdControlsReady(true, 'Live USB Display');
      updateTtyModeUi();
      ttyScreen.textContent = '[Connected at 115200 baud — requesting PylotOS status...]\\n';
      await sendTtyRaw('\\r\\nstatus\\r\\n');
      const decoder = new TextDecoder();
      while (ttyPort && ttyPort.readable) {{
        ttyReader = ttyPort.readable.getReader();
        try {{
          while (true) {{
            const {{ value, done }} = await ttyReader.read();
            if (done) break;
            if (value) streamSplitter.push(decoder.decode(value, {{ stream: true }}));
          }}
        }} finally {{
          ttyReader.releaseLock();
          ttyReader = null;
        }}
      }}
    }} catch (err) {{
      appendTty('\\n[Serial status: ' + err.message + ']\\n');
      ttyConnectBtn.disabled = false;
      ttyDisconnectBtn.disabled = true;
      if (lcdSource === 'usb') {{
        lcdSource = 'none';
        setLcdControlsReady(false, 'Live Display');
      }}
      updateTtyModeUi();
    }}
  }});

  ttyDisconnectBtn.addEventListener('click', async () => {{
    try {{
      if (lcdSource === 'usb' && lcdStreamActive && ttyWriter) {{
        await sendTtyRaw('stream off\\r\\n');
      }}
      if (ttyReader) await ttyReader.cancel();
      if (ttyWriter) {{ ttyWriter.releaseLock(); ttyWriter = null; }}
      if (ttyPort) {{ await ttyPort.close(); ttyPort = null; }}
    }} catch (_e) {{}}
    ttyConnectBtn.disabled = false;
    ttyDisconnectBtn.disabled = true;
    if (lcdSource === 'usb') {{
      lcdSource = 'none';
      setLcdControlsReady(false, 'Live Display');
    }}
    updateTtyModeUi();
    appendTty('\\n[Disconnected]\\n');
  }});

  if (lcdStreamBtn) {{
    lcdStreamBtn.addEventListener('click', async () => {{
      if (lcdSource === 'wlan') {{
        const dev = fleetMap.get(activeWlanKey);
        if (!dev) return;
        lcdStreamActive = !lcdStreamActive;
        frameTimestamps = [];
        if (lcdStreamActive) {{
          lcdStreamBtn.textContent = 'Stop Stream';
          lcdStreamBtn.classList.add('btn-live-on');
          if (lcdBadge) {{
            lcdBadge.textContent = 'WIFI · CONNECTING';
            lcdBadge.className = 'lcd-badge live';
          }}
          wlanPollLoop();
        }} else {{
          stopWlanStream();
        }}
        return;
      }}

      if (lcdSource !== 'usb') return;
      lcdStreamActive = !lcdStreamActive;
      frameTimestamps = [];
      if (lcdStreamActive) {{
        lcdStreamBtn.textContent = 'Stop Stream';
        lcdStreamBtn.classList.add('btn-live-on');
        if (lcdBadge) {{
          lcdBadge.textContent = 'LIVE · CONNECTING';
          lcdBadge.className = 'lcd-badge live';
        }}
        await sendTtyRaw('stream on\\r\\n');
      }} else {{
        lcdStreamBtn.textContent = 'Live Stream';
        lcdStreamBtn.classList.remove('btn-live-on');
        if (lcdBadge) {{
          lcdBadge.textContent = lcdHasFrame ? 'PAUSED' : 'READY';
          lcdBadge.className = 'lcd-badge snap';
        }}
        await sendTtyRaw('stream off\\r\\n');
      }}
    }});
  }}

  if (lcdShotBtn) {{
    lcdShotBtn.addEventListener('click', async () => {{
      pendingAutoShot = true;
      if (lcdSource === 'wlan') {{
        const dev = fleetMap.get(activeWlanKey);
        if (!dev) {{
          pendingAutoShot = false;
          return;
        }}
        try {{
          await fetchWlanFrameOnce(dev, true);
        }} catch (_e) {{
          pendingAutoShot = false;
        }}
      }} else if (lcdSource === 'usb') {{
        await sendTtyRaw('screenshot\\r\\n');
      }} else {{
        pendingAutoShot = false;
      }}
    }});
  }}

  if (lcdSaveBtn) {{
    lcdSaveBtn.addEventListener('click', downloadCanvasPng);
  }}

  lcdKeyBtns.forEach((btn) => {{
    btn.addEventListener('click', async () => {{
      const key = btn.dataset.key;
      if (lcdSource === 'wlan') {{
        const dev = fleetMap.get(activeWlanKey);
        if (!dev || !window.PylotOTA) return;
        try {{
          await window.PylotOTA.sendDisplayKey(dev, key);
          await fetchWlanFrameOnce(dev, true);
        }} catch (_e) {{}}
      }} else if (lcdSource === 'usb') {{
        await sendTtyRaw('key ' + key + '\\r\\n');
      }}
    }});
  }});

  document.getElementById('tty-form').addEventListener('submit', async (ev) => {{
    ev.preventDefault();
    const cmd = ttyInput.value;
    ttyInput.value = '';
    await runTtyCommand(cmd);
  }});

  ttyInput.addEventListener('keydown', (ev) => {{
    if (ev.key === 'ArrowUp') {{
      if (ttyHistory.length === 0) return;
      ev.preventDefault();
      if (ttyHistIdx < 0) ttyHistIdx = ttyHistory.length - 1;
      else if (ttyHistIdx > 0) ttyHistIdx--;
      ttyInput.value = ttyHistory[ttyHistIdx];
    }} else if (ev.key === 'ArrowDown') {{
      if (ttyHistIdx < 0) return;
      ev.preventDefault();
      if (ttyHistIdx < ttyHistory.length - 1) {{
        ttyHistIdx++;
        ttyInput.value = ttyHistory[ttyHistIdx];
      }} else {{
        ttyHistIdx = -1;
        ttyInput.value = '';
      }}
    }}
  }});

  document.querySelectorAll('.tty-qbtn').forEach((btn) => {{
    btn.addEventListener('click', () => runTtyCommand(btn.dataset.cmd));
  }});
  if (ttyCtrlcBtn) {{
    ttyCtrlcBtn.addEventListener('click', () => {{
      if (getActiveTtyMode().mode === 'wlan') {{
        appendTty('\\n[Ctrl+C / raw >>> REPL requires USB Serial]\\n');
        return;
      }}
      sendTtyRaw('\\x03');
    }});
  }}
  document.getElementById('tty-clear-btn').addEventListener('click', () => {{
    ttyScreen.textContent = '';
  }});
  updateTtyModeUi();

  const hadSavedProv = restoreProvisioningLocal();
  let savedBoard = null;
  try {{ savedBoard = localStorage.getItem(BOARD_STORAGE_KEY); }} catch (_e) {{}}
  const initial = new URLSearchParams(window.location.search).get('board') || savedBoard;
  selectBoard(initial && byId[initial] ? initial : catalog[0].board_id, false);
  if (hadSavedProv && activeEntry && activeEntry.ready) {{
    applyProvisioningToBoard(activeEntry);
  }}

  // --- LAN Wireless OTA Discovery & Bulk Fleet Manager ---
  const otaScanBtn = document.getElementById('ota-scan-btn');
  const otaStopBtn = document.getElementById('ota-stop-btn');
  const otaSubnetIn = document.getElementById('ota-subnet');
  const otaSubnetHint = document.getElementById('ota-subnet-hint');
  const otaManualIn = document.getElementById('ota-manual-host');
  const otaAddBtn = document.getElementById('ota-add-btn');
  const otaKeyIn = document.getElementById('ota-fleet-key');
  const otaKeyToggle = document.getElementById('ota-key-toggle');
  const otaHttpsBanner = document.getElementById('ota-https-banner');
  const otaBannerClose = document.getElementById('ota-banner-close');
  const otaScanStatus = document.getElementById('ota-scan-status');
  const otaFleetBody = document.getElementById('ota-fleet-tbody');
  const otaMasterChk = document.getElementById('ota-master-chk');
  const otaBulkBtn = document.getElementById('ota-bulk-btn');
  const otaConcSel = document.getElementById('ota-concurrency');
  const otaCustomWrap = document.getElementById('ota-custom-wrap');
  const otaCustomIn = document.getElementById('ota-custom-file');
  const otaCustomInfo = document.getElementById('ota-custom-info');

  function syncSubnetUi(sub, sourceLabel) {{
    if (!sub) return;
    if (otaSubnetIn) otaSubnetIn.value = sub;
    try {{ localStorage.setItem(OTA_SUBNET_KEY, sub); }} catch (_e) {{}}
    if (otaManualIn && !otaManualIn.value) {{
      otaManualIn.placeholder = sub + '.42 or pylot-cardputer-adv.local';
    }}
    if (otaSubnetHint && sourceLabel !== undefined) {{
      otaSubnetHint.textContent = sourceLabel;
    }}
  }}

  function showMixedBannerIfBlocked() {{
    if (otaHttpsBanner && fleetMap.size === 0) {{
      otaHttpsBanner.style.display = 'flex';
    }}
  }}

  if (otaBannerClose && otaHttpsBanner) {{
    otaBannerClose.addEventListener('click', () => {{
      otaHttpsBanner.style.display = 'none';
    }});
  }}

  if (otaSubnetIn) {{
    let hadSavedSub = false;
    try {{
      const savedSub = localStorage.getItem(OTA_SUBNET_KEY);
      if (savedSub) {{
        syncSubnetUi(savedSub, '');
        hadSavedSub = true;
      }}
    }} catch (_e) {{}}
    otaSubnetIn.addEventListener('keydown', (ev) => {{
      if (ev.key === 'Enter' && otaScanBtn) {{
        ev.preventDefault();
        otaScanBtn.click();
      }}
    }});
    otaSubnetIn.addEventListener('input', () => {{
      subnetTouchedByUser = true;
      const v = otaSubnetIn.value.trim();
      try {{ localStorage.setItem(OTA_SUBNET_KEY, v); }} catch (_e) {{}}
      if (otaSubnetHint) otaSubnetHint.textContent = '';
      if (otaManualIn && /^\\d+\\.\\d+\\.\\d+$/.test(v)) {{
        otaManualIn.placeholder = v + '.42 or pylot-cardputer-adv.local';
      }}
    }});
    if (window.PylotOTA && typeof window.PylotOTA.detectLocalSubnetViaWebRtc === 'function') {{
      window.PylotOTA.detectLocalSubnetViaWebRtc(1200).then((sub) => {{
        if (sub && !subnetTouchedByUser && fleetMap.size === 0) {{
          syncSubnetUi(sub, 'PC IP');
        }} else if (!sub && !hadSavedSub && fleetMap.size === 0 && otaSubnetHint) {{
          otaSubnetHint.textContent = '';
        }}
      }});
    }}
  }}

  if (otaKeyIn && document.getElementById('prov-ota-key')) {{
    const provKey = document.getElementById('prov-ota-key').value;
    if (provKey && !otaKeyIn.value) otaKeyIn.value = provKey;
  }}

  if (otaKeyToggle && otaKeyIn) {{
    otaKeyToggle.addEventListener('click', () => {{
      const isPw = otaKeyIn.type === 'password';
      otaKeyIn.type = isPw ? 'text' : 'password';
      otaKeyToggle.textContent = isPw ? 'Hide' : 'Show';
    }});
  }}

  function escHtml(s) {{
    return String(s || '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }}

  function getSelectedOtaSource() {{
    const el = document.querySelector('input[name="ota-source"]:checked');
    return el ? el.value : 'staged';
  }}

  document.querySelectorAll('input[name="ota-source"]').forEach((radio) => {{
    radio.addEventListener('change', () => {{
      document.querySelectorAll('.ota-src-tab').forEach((lbl) => {{
        lbl.classList.toggle('active', lbl.contains(radio) && radio.checked);
      }});
      if (otaCustomWrap) {{
        otaCustomWrap.style.display = getSelectedOtaSource() === 'custom' ? 'flex' : 'none';
      }}
      renderFleetTable();
    }});
  }});

  if (otaCustomIn) {{
    otaCustomIn.addEventListener('change', async () => {{
      const file = otaCustomIn.files && otaCustomIn.files[0];
      customOtaFile = null;
      if (!file || !window.PylotOTA) {{
        otaCustomInfo.textContent = 'Select a compiled *-ota.bin app image.';
        otaCustomInfo.className = 'ota-custom-info';
        return;
      }}
      try {{
        const buf = new Uint8Array(await file.arrayBuffer());
        const val = window.PylotOTA.validateOtaAppImage(buf);
        if (!val.ok) {{
          otaCustomInfo.textContent = val.error;
          otaCustomInfo.className = 'ota-custom-info warn';
          renderFleetTable();
          return;
        }}
        const sha = await window.PylotOTA.sha256Hex(buf);
        const fwMeta = window.PylotOTA.parseFirmwareMetadata
          ? window.PylotOTA.parseFirmwareMetadata(buf)
          : null;
        const inferredBoard =
          (fwMeta && fwMeta.board_id) ||
          window.PylotOTA.inferBoardFromFilename(
            file.name,
            catalog.map((b) => b.board_id)
          );
        customOtaFile = {{
          name: file.name,
          bytes: buf,
          sha256: sha,
          board_id: inferredBoard,
          version: (fwMeta && fwMeta.version) || file.name.replace(/\\.bin$/i, ''),
          meta: fwMeta,
        }};
        const modSummary = fwMeta && Array.isArray(fwMeta.modules)
          ? ', profile: ' + (fwMeta.profile || 'custom') + ' (' + fwMeta.modules.length + ' mods)'
          : '';
        otaCustomInfo.textContent =
          'Valid *-ota.bin (' +
          (buf.length / 1024).toFixed(0) +
          ' KiB' +
          (inferredBoard ? ', board: ' + inferredBoard : '') +
          modSummary +
          ', sha256: ' +
          sha.slice(0, 12) +
          '...)';
        otaCustomInfo.className = 'ota-custom-info ok';
      }} catch (err) {{
        otaCustomInfo.textContent = 'Error reading file: ' + err.message;
        otaCustomInfo.className = 'ota-custom-info warn';
      }}
      renderFleetTable();
    }});
  }}

  function saveFleetHosts() {{
    try {{
      const hosts = Array.from(fleetMap.values()).map((d) => ({{
        host: d._host || d.ip || d._query_host,
        port: d._port || 8266,
      }}));
      localStorage.setItem(OTA_DEVICES_KEY, JSON.stringify(hosts));
    }} catch (_e) {{}}
  }}

  function loadSavedHosts() {{
    try {{
      const raw = localStorage.getItem(OTA_DEVICES_KEY);
      const arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr : [];
    }} catch (_e) {{
      return [];
    }}
  }}

  function deviceKey(dev) {{
    return dev.device_id || dev.mac || dev._host || dev.ip;
  }}

  function refreshWlanSourceSelect() {{
    if (!lcdWlanSelect) return;
    const prev = lcdWlanSelect.value;
    lcdWlanSelect.innerHTML = '<option value="usb">USB Serial (Connect USB TTY above)</option>';
    fleetMap.forEach((dev, key) => {{
      const opt = document.createElement('option');
      opt.value = key;
      const noLcd = (dev.display && dev.display.present === false) ? ' (no LCD)' : '';
      opt.textContent = 'Wi-Fi · ' + (dev.hostname || dev.board_id) + ' (' + (dev.ip || dev._host || '?') + ')' + noLcd;
      lcdWlanSelect.appendChild(opt);
    }});
    if (activeWlanKey && fleetMap.has(activeWlanKey) && lcdSource === 'wlan') {{
      lcdWlanSelect.value = activeWlanKey;
    }} else if (prev === 'usb') {{
      lcdWlanSelect.value = 'usb';
    }}
  }}

  function upsertDevice(info) {{
    const key = deviceKey(info);
    const prev = fleetMap.get(key);
    const merged = Object.assign({{
      _selected: prev ? prev._selected : true,
      _pct: 0,
      _state: 'idle',
      _msg: 'Online',
      _busy: false,
    }}, info);
    fleetMap.set(key, merged);
    if (otaHttpsBanner) otaHttpsBanner.style.display = 'none';
    if (info.ip && /^\\d+\\.\\d+\\.\\d+\\.\\d+$/.test(info.ip)) {{
      const sub = info.ip.split('.').slice(0, 3).join('.');
      syncSubnetUi(sub, info.hostname || info.ip);
    }}
    saveFleetHosts();
    refreshWlanSourceSelect();
    renderFleetTable();
    return merged;
  }}

  function targetInfoForDevice(dev) {{
    const src = getSelectedOtaSource();
    const cat = byId[dev.board_id];
    if (src === 'custom') {{
      if (!customOtaFile) return {{ ready: false, label: 'Select *-ota.bin' }};
      if (customOtaFile.board_id && customOtaFile.board_id !== dev.board_id) {{
        return {{ ready: false, label: 'File for ' + customOtaFile.board_id }};
      }}
      return {{ ready: true, label: customOtaFile.name, version: customOtaFile.version }};
    }}
    if (src === 'github') {{
      return {{ ready: true, label: 'GitHub Releases', version: 'latest' }};
    }}
    if (cat && cat.ota_ready && cat.ota_download) {{
      return {{
        ready: true,
        label: cat.version,
        version: cat.version,
        outdated: String(dev.version || '') !== String(cat.version || ''),
        cat,
      }};
    }}
    return {{ ready: false, label: 'No staged *-ota.bin' }};
  }}

  function updateBulkButton() {{
    let count = 0;
    fleetMap.forEach((d) => {{
      if (d._selected && !d._busy) count++;
    }});
    if (otaBulkBtn) {{
      otaBulkBtn.textContent = 'Update Selected (' + count + ')';
      otaBulkBtn.disabled = count === 0;
    }}
  }}

  function renderFleetTable() {{
    if (!otaFleetBody) return;
    const devs = Array.from(fleetMap.values());
    if (devs.length === 0) {{
      otaFleetBody.innerHTML =
        '<tr><td colspan="7" class="ota-empty">No LAN devices discovered yet. Set subnet above and click <strong>Scan</strong>.</td></tr>';
      updateBulkButton();
      return;
    }}

    otaFleetBody.innerHTML = devs.map((dev) => {{
      const key = escHtml(deviceKey(dev));
      const host = escHtml(dev._host || dev.ip || dev._query_host || '-');
      const tgt = targetInfoForDevice(dev);
      const slot = escHtml((dev.ota && dev.ota.running_slot) || 'ota_0');
      const authLbl = dev.auth_mode === 'key' ? 'Key' : 'Confirm';
      const authCls = dev.auth_mode === 'key' ? 'ota-pill key' : 'ota-pill ask';
      const stateCls =
        dev._state === 'done' ? 'ok' :
        dev._state === 'error' ? 'err' :
        dev._busy ? 'busy' : '';
      const tgtBadge = tgt.ready
        ? '<span class="ota-tgt">' + escHtml(tgt.label) + '</span>'
        : '<span class="ota-tgt muted">' + escHtml(tgt.label) + '</span>';
      const runApp = dev.apps_summary && dev.apps_summary.running ? String(dev.apps_summary.running) : '';
      const appBadge = runApp
        ? ' &middot; <span class="apps-badge run">&#9654; ' + escHtml(runApp) + '</span>'
        : '';
      const driftBadge = dev._drift
        ? (dev._drift.inSync
            ? ' <span class="ota-pill key">IN SYNC</span>'
            : ' <span class="ota-pill ask">DRIFT: ' + escHtml((dev._drift.groups || []).join(', ')) + '</span>')
        : '';
      const rescueBadge = dev._recovery_mode
        ? ' <span class="ota-pill ask">RECOVERY RESCUE</span>'
        : '';
      const adminUrl = window.PylotBulk ? window.PylotBulk.adminPanelUrl(dev) : '';
      const adminLink = adminUrl
        ? '<a class="btn btn-secondary btn-sm ota-admin-link" data-url="' + escHtml(adminUrl) + '" target="_blank" rel="noopener noreferrer">Admin</a>'
        : '';

      return (
        '<tr data-dev="' + key + '">' +
        '<td><input type="checkbox" class="ota-row-chk" data-dev="' + key + '"' +
        (dev._selected ? ' checked' : '') + (dev._busy ? ' disabled' : '') + '></td>' +
        '<td><div class="ota-dev-name">' + escHtml(dev.hostname || dev.device_id) + rescueBadge + driftBadge + '</div>' +
        '<div class="ota-dev-sub"><code>' + host + '</code> &middot; ' + escHtml(dev.mac || '') + '</div></td>' +
        '<td><div>' + escHtml(dev.board_name || dev.board_id) + '</div>' +
        '<div class="ota-dev-sub"><code>' + escHtml(dev.board_id) + '</code> &middot; ' + escHtml((dev.chip || '').toUpperCase()) + appBadge + '</div></td>' +
        '<td><div><code>' + escHtml(dev.version || '?') + '</code> &rarr; ' + tgtBadge + '</div>' +
        '<div class="ota-dev-sub">Slot: <code>' + slot + '</code> (' + escHtml((dev.ota && dev.ota.state) || 'valid') + ')</div></td>' +
        '<td><span class="' + authCls + '">' + authLbl + '</span></td>' +
        '<td><div class="ota-progress-wrap"><div class="ota-progress-bar ' + stateCls + '" style="width:' + (dev._pct || 0) + '%;"></div></div>' +
        '<div class="ota-row-msg ' + stateCls + '">' + escHtml(dev._msg || 'Online') + '</div></td>' +
        '<td><div style="display:flex;gap:6px;flex-wrap:nowrap;">' +
        adminLink +
        '<a class="btn btn-secondary btn-sm" href="../apps/index.html?device=' + encodeURIComponent(dev._host || dev.ip || dev._query_host || '') + '">Apps</a>' +
        '<button type="button" class="btn btn-secondary btn-sm ota-live-btn" data-dev="' + key + '"' +
        (dev._busy ? ' disabled' : '') + '>' +
        ((dev.display && dev.display.present === false) ? 'TTY' : 'Live') + '</button>' +
        '<button type="button" class="btn btn-secondary btn-sm ota-beep-btn" data-dev="' + key + '"' + (dev._busy ? ' disabled' : '') + '>Beep</button>' +
        '<button type="button" class="btn btn-primary btn-sm ota-up-btn" data-dev="' + key + '"' + (dev._busy || !tgt.ready ? ' disabled' : '') + '>Update</button>' +
        '</div></td>' +
        '</tr>'
      );
    }}).join('');

    otaFleetBody.querySelectorAll('.ota-admin-link').forEach((a) => {{
      if (a.dataset.url) a.setAttribute('href', a.dataset.url);
    }});

    otaFleetBody.querySelectorAll('.ota-row-chk').forEach((chk) => {{
      chk.addEventListener('change', () => {{
        const d = fleetMap.get(chk.dataset.dev);
        if (d) d._selected = chk.checked;
        updateBulkButton();
      }});
    }});

    otaFleetBody.querySelectorAll('.ota-live-btn').forEach((btn) => {{
      btn.addEventListener('click', async () => {{
        const d = fleetMap.get(btn.dataset.dev);
        if (!d) return;
        const ttyCard = document.getElementById('web-tty');
        if (ttyCard && typeof ttyCard.scrollIntoView === 'function') {{
          ttyCard.scrollIntoView({{ behavior: 'smooth', block: 'nearest' }});
        }}
        await startWlanMirror(d, true);
      }});
    }});

    otaFleetBody.querySelectorAll('.ota-beep-btn').forEach((btn) => {{
      btn.addEventListener('click', async () => {{
        const d = fleetMap.get(btn.dataset.dev);
        if (!d || !window.PylotOTA) return;
        try {{
          await window.PylotOTA.identifyDevice(d);
          d._msg = 'Beeped!';
          renderFleetTable();
        }} catch (err) {{
          d._msg = err.message;
          d._state = 'error';
          renderFleetTable();
        }}
      }});
    }});

    otaFleetBody.querySelectorAll('.ota-up-btn').forEach((btn) => {{
      btn.addEventListener('click', () => {{
        const d = fleetMap.get(btn.dataset.dev);
        if (d) runDeviceUpdate(d);
      }});
    }});

    updateBulkButton();
  }}

  async function loadStagedOtaBytes(catEntry) {{
    if (otaCache.has(catEntry.ota_download)) {{
      return otaCache.get(catEntry.ota_download);
    }}
    const resp = await fetch(catEntry.ota_download);
    if (!resp.ok) throw new Error('HTTP ' + resp.status + ' loading ' + catEntry.ota_filename);
    const bytes = new Uint8Array(await resp.arrayBuffer());
    const val = window.PylotOTA.validateOtaAppImage(bytes);
    if (!val.ok) throw new Error(val.error);
    const sha = await window.PylotOTA.sha256Hex(bytes);
    if (catEntry.ota_sha256 && sha !== catEntry.ota_sha256.toLowerCase()) {{
      throw new Error('SHA-256 mismatch on staged ' + catEntry.ota_filename);
    }}
    const item = {{ bytes, sha256: sha, version: catEntry.version }};
    otaCache.set(catEntry.ota_download, item);
    return item;
  }}

  async function runDeviceUpdate(dev) {{
    if (!window.PylotOTA || dev._busy) return;
    const src = getSelectedOtaSource();
    const otaKey = otaKeyIn ? otaKeyIn.value : '';
    const tgt = targetInfoForDevice(dev);
    if (!tgt.ready) {{
      dev._state = 'error';
      dev._msg = tgt.label;
      renderFleetTable();
      return;
    }}

    if (lcdSource === 'wlan' && activeWlanKey === deviceKey(dev)) {{
      stopWlanStream();
    }}
    dev._busy = true;
    dev._state = 'busy';
    dev._pct = 4;
    dev._msg = 'Starting...';
    renderFleetTable();

    const onState = (_st, msg) => {{
      dev._msg = msg;
      renderFleetTable();
    }};
    const onProgress = (pct, _loaded, _total, kbps) => {{
      dev._pct = pct;
      dev._msg = 'Uploading ' + pct + '% (' + kbps + ' KB/s)';
      renderFleetTable();
    }};

    try {{
      let res;
      if (src === 'github') {{
        res = await window.PylotOTA.triggerPullOtaOnDevice(dev, {{
          otaKey,
          onState,
        }});
      }} else {{
        const fw = src === 'custom'
          ? {{ bytes: customOtaFile.bytes, sha256: customOtaFile.sha256, version: customOtaFile.version, meta: customOtaFile.meta || null }}
          : await loadStagedOtaBytes(tgt.cat);
        res = await window.PylotOTA.uploadOtaToDevice(dev, {{
          bytes: fw.bytes,
          sha256: fw.sha256,
          version: fw.version,
          boardId: dev.board_id,
          meta: fw.meta || null,
          otaKey,
          onState,
          onProgress,
        }});
      }}
      dev._busy = false;
      const updated = res && res.device ? upsertDevice(res.device) : dev;
      updated._busy = false;
      updated._pct = 100;
      updated._state = 'done';
      updated._msg = 'Updated to v' + (updated.version || tgt.version || '?') + '!';
      renderFleetTable();
    }} catch (err) {{
      dev._busy = false;
      dev._state = 'error';
      dev._msg = err.message;
      if (err.likelyMixedContent) showMixedBannerIfBlocked();
      renderFleetTable();
    }}
  }}

  if (otaScanBtn) {{
    otaScanBtn.addEventListener('click', async () => {{
      if (!window.PylotOTA) return;
      if (scanAbortCtrl) scanAbortCtrl.abort();
      scanAbortCtrl = new AbortController();
      const signal = scanAbortCtrl.signal;
      otaScanBtn.disabled = true;
      otaScanBtn.style.display = 'none';
      if (otaStopBtn) {{
        otaStopBtn.disabled = false;
        otaStopBtn.style.display = '';
      }}

      let mixedWarning = false;
      try {{
        otaScanStatus.textContent = 'Probing saved devices & mDNS (.local) hostnames...';
        const saved = loadSavedHosts().map((h) => h.host);
        const mdns = window.PylotOTA.defaultMdnsHosts(catalog);
        const provHn = document.getElementById('prov-hostname') && document.getElementById('prov-hostname').value.trim();
        if (provHn) mdns.unshift(provHn.endsWith('.local') ? provHn : provHn + '.local');
        const initialHosts = Array.from(new Set([...saved, ...mdns]));

        await Promise.all(initialHosts.map(async (h) => {{
          if (signal.aborted) return;
          try {{
            const info = await window.PylotOTA.probeDevice(h, 8266, 1800, signal);
            upsertDevice(info);
          }} catch (err) {{
            if (err && err.likelyMixedContent) mixedWarning = true;
          }}
        }}));

        let rawPrefix = (otaSubnetIn && otaSubnetIn.value.trim()) || '192.168.1';
        if (!subnetTouchedByUser && fleetMap.size === 0 && rawPrefix === '192.168.1' &&
            typeof window.PylotOTA.detectLocalSubnetViaWebRtc === 'function') {{
          const autoSub = await window.PylotOTA.detectLocalSubnetViaWebRtc(1000);
          if (autoSub) rawPrefix = autoSub;
        }}
        const prefix = window.PylotOTA.normalizeSubnetPrefix(rawPrefix);
        syncSubnetUi(prefix);
        if (!signal.aborted) {{
          await window.PylotOTA.scanSubnet(prefix, {{
            port: 8266,
            concurrency: 16,
            timeoutMs: 1800,
            signal,
            onDevice: (info) => upsertDevice(info),
            onProgress: (done, total) => {{
              otaScanStatus.textContent =
                'Scanning ' + prefix + '.1..254 (' + done + '/' + total + ') — ' +
                fleetMap.size + ' device(s) online';
            }},
          }});
        }}
        otaScanStatus.textContent =
          'Scan complete: ' + fleetMap.size + ' PylotOS device(s) found on LAN.';
      }} catch (err) {{
        otaScanStatus.textContent = 'Scan notice: ' + err.message;
      }} finally {{
        if (mixedWarning) showMixedBannerIfBlocked();
        otaScanBtn.disabled = false;
        otaScanBtn.style.display = '';
        if (otaStopBtn) {{
          otaStopBtn.disabled = true;
          otaStopBtn.style.display = 'none';
        }}
      }}
    }});
  }}

  if (otaStopBtn) {{
    otaStopBtn.addEventListener('click', () => {{
      if (scanAbortCtrl) scanAbortCtrl.abort();
    }});
  }}

  if (otaAddBtn && otaManualIn) {{
    const addManualHost = async () => {{
      if (!window.PylotOTA) return;
      const parsed = window.PylotOTA.cleanHostInput(otaManualIn.value);
      if (!parsed.host) return;
      otaScanStatus.textContent = 'Probing ' + parsed.host + ':' + parsed.port + '...';
      try {{
        const info = await window.PylotOTA.probeDevice(parsed.host, parsed.port, 2500);
        upsertDevice(info);
        otaManualIn.value = '';
        otaScanStatus.textContent = 'Added ' + (info.hostname || info.ip) + ' (' + info.board_id + ').';
      }} catch (err) {{
        if (err && err.likelyMixedContent) showMixedBannerIfBlocked();
        otaScanStatus.textContent = 'Could not reach ' + parsed.host + ': ' + err.message;
      }}
    }};
    otaAddBtn.addEventListener('click', addManualHost);
    otaManualIn.addEventListener('keydown', (ev) => {{
      if (ev.key === 'Enter') {{
        ev.preventDefault();
        addManualHost();
      }}
    }});
  }}

  if (otaMasterChk) {{
    otaMasterChk.addEventListener('change', () => {{
      fleetMap.forEach((d) => {{ if (!d._busy) d._selected = otaMasterChk.checked; }});
      renderFleetTable();
    }});
  }}
  document.getElementById('ota-sel-all').addEventListener('click', () => {{
    fleetMap.forEach((d) => {{ if (!d._busy) d._selected = true; }});
    renderFleetTable();
  }});
  document.getElementById('ota-sel-outdated').addEventListener('click', () => {{
    fleetMap.forEach((d) => {{
      if (!d._busy) d._selected = Boolean(targetInfoForDevice(d).outdated);
    }});
    renderFleetTable();
  }});
  document.getElementById('ota-clear-btn').addEventListener('click', () => {{
    stopWlanStream();
    fleetMap.clear();
    saveFleetHosts();
    refreshWlanSourceSelect();
    renderFleetTable();
  }});

  if (otaBulkBtn) {{
    otaBulkBtn.addEventListener('click', async () => {{
      if (!window.PylotOTA) return;
      const targets = Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
      if (!targets.length) return;
      const conc = parseInt((otaConcSel && otaConcSel.value) || '3', 10) || 3;
      otaBulkBtn.disabled = true;
      otaScanStatus.textContent = 'Running bulk OTA on ' + targets.length + ' device(s)...';
      const results = await window.PylotOTA.runFleetBatch(targets, (dev) => runDeviceUpdate(dev), {{
        concurrency: conc,
      }});
      const okCount = results.filter((r) => r.device && r.device._state === 'done').length;
      otaScanStatus.textContent =
        'Bulk OTA finished: ' + okCount + '/' + targets.length + ' device(s) updated.';
      updateBulkButton();
    }});
  }}

  // --- Fleet Bulk Settings, CSV/JSON Inventory, Drift Check & Bulk Actions ---
  window._pylotFleetInventory = [];
  const bulkStatusEl = document.getElementById('bulk-status');
  const bulkInvStatusEl = document.getElementById('bulk-inv-status');
  const bulkInvBadgeEl = document.getElementById('bulk-inv-badge');

  function setBulkStatus(msg, cls) {{
    if (!bulkStatusEl) return;
    bulkStatusEl.textContent = msg || '';
    bulkStatusEl.className = 'prov-status' + (cls ? ' ' + cls : '');
  }}

  function readBulkBaseProfile() {{
    const p = {{}};
    const v = (id) => (document.getElementById(id) ? document.getElementById(id).value.trim() : '');
    const chk = (id) => Boolean(document.getElementById(id) && document.getElementById(id).checked);
    if (v('bulk-hostname')) p.hostname = v('bulk-hostname');
    if (v('bulk-ssid1')) p.wifi_ssid = v('bulk-ssid1');
    if (document.getElementById('bulk-pass1') && document.getElementById('bulk-pass1').value) {{
      p.wifi_pass = document.getElementById('bulk-pass1').value;
    }}
    const ipm = v('bulk-ip-mode');
    if (ipm) {{
      p.ip_mode = ipm;
      if (ipm === 'static') {{
        if (v('bulk-ip-start')) p.ip_start = v('bulk-ip-start');
        if (v('bulk-ip-mask')) p.ip_mask = v('bulk-ip-mask');
        if (v('bulk-ip-gw')) p.ip_gw = v('bulk-ip-gw');
        if (v('bulk-ip-dns1')) p.ip_dns1 = v('bulk-ip-dns1');
      }}
    }}
    if (document.getElementById('bulk-admin-pass') && document.getElementById('bulk-admin-pass').value) {{
      p.admin_pass = document.getElementById('bulk-admin-pass').value;
    }}
    if (v('bulk-ota-channel')) p.ota_channel = v('bulk-ota-channel');
    if (v('bulk-acme-domain')) p.acme_domain = v('bulk-acme-domain');
    if (document.getElementById('bulk-acme-token') && document.getElementById('bulk-acme-token').value) {{
      p.acme_dns_token = document.getElementById('bulk-acme-token').value;
    }}
    if (v('bulk-ssh-pubkey')) p.ssh_pubkey = v('bulk-ssh-pubkey');
    p.admin_enabled = chk('bulk-admin-en');
    p.admin_https = chk('bulk-admin-https');
    p.ssh_enabled = chk('bulk-ssh-en');
    p.acme_enabled = chk('bulk-acme-en');
    p.ui_pin_lock = chk('bulk-ui-pin');
    return p;
  }}

  function selectedFleetTargets() {{
    return Array.from(fleetMap.values()).filter((d) => d._selected && !d._busy);
  }}

  function downloadTextFile(filename, content, mime) {{
    const blob = new Blob([content], {{ type: mime || 'text/plain;charset=utf-8' }});
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
  }}

  if (document.getElementById('bulk-inv-file')) {{
    document.getElementById('bulk-inv-file').addEventListener('change', async (ev) => {{
      const file = ev.target.files && ev.target.files[0];
      if (!file || !window.PylotBulk) return;
      try {{
        const text = await file.text();
        const rows = window.PylotBulk.parseFleetInventory(text);
        window._pylotFleetInventory = rows;
        if (bulkInvStatusEl) bulkInvStatusEl.textContent = 'Loaded ' + rows.length + ' row(s) from ' + file.name;
        if (bulkInvBadgeEl) {{
          bulkInvBadgeEl.textContent = rows.length + ' Rows';
          bulkInvBadgeEl.classList.add('active');
        }}
        updateBatchPreview();
        setBulkStatus('Imported ' + rows.length + ' fleet inventory rows (MAC + sequential fallback).', 'ok');
      }} catch (err) {{
        setBulkStatus('Inventory import error: ' + err.message, 'warn');
      }}
    }});
  }}

  if (document.getElementById('bulk-export-csv')) {{
    document.getElementById('bulk-export-csv').addEventListener('click', () => {{
      if (!window.PylotBulk) return;
      const csv = window.PylotBulk.exportFleetCsv(Array.from(fleetMap.values()));
      downloadTextFile('pylotos-fleet-inventory.csv', csv, 'text/csv;charset=utf-8');
    }});
  }}

  if (document.getElementById('bulk-export-json')) {{
    document.getElementById('bulk-export-json').addEventListener('click', () => {{
      const list = Array.from(fleetMap.values()).map((d) => ({{
        mac: d.mac || (d._admin_snap && d._admin_snap.mac) || '',
        hostname: d.hostname || '',
        board_id: d.board_id || '',
        ip: d._host || d.ip || '',
        config: (d._admin_snap && d._admin_snap.config) || {{}},
      }}));
      downloadTextFile('pylotos-fleet-inventory.json', JSON.stringify({{ devices: list }}, null, 2), 'application/json');
    }});
  }}

  if (document.getElementById('bulk-copy-usb')) {{
    document.getElementById('bulk-copy-usb').addEventListener('click', () => {{
      const u = readRawProvisioningFields();
      if (u.hostname) document.getElementById('bulk-hostname').value = u.hostname;
      if (u.wifi_ssid) document.getElementById('bulk-ssid1').value = u.wifi_ssid;
      if (u.wifi_pass) document.getElementById('bulk-pass1').value = u.wifi_pass;
      if (u.ip_mode) document.getElementById('bulk-ip-mode').value = u.ip_mode;
      if (u.ip_addr) document.getElementById('bulk-ip-start').value = u.ip_addr;
      if (u.ip_mask) document.getElementById('bulk-ip-mask').value = u.ip_mask;
      if (u.ip_gw) document.getElementById('bulk-ip-gw').value = u.ip_gw;
      if (u.ip_dns1) document.getElementById('bulk-ip-dns1').value = u.ip_dns1;
      if (u.acme_domain) document.getElementById('bulk-acme-domain').value = u.acme_domain;
      if (u.acme_dns_token) document.getElementById('bulk-acme-token').value = u.acme_dns_token;
      if (u.ssh_pubkey) document.getElementById('bulk-ssh-pubkey').value = u.ssh_pubkey;
      document.getElementById('bulk-admin-en').checked = Boolean(u.admin_enabled);
      document.getElementById('bulk-admin-https').checked = Boolean(u.admin_https);
      document.getElementById('bulk-ssh-en').checked = Boolean(u.ssh_enabled);
      document.getElementById('bulk-acme-en').checked = Boolean(u.acme_enabled);
      setBulkStatus('Copied fields from USB Pre-Config panel.', 'ok');
    }});
  }}

  if (document.getElementById('bulk-pull-btn')) {{
    document.getElementById('bulk-pull-btn').addEventListener('click', async () => {{
      if (!window.PylotBulk) return;
      const targets = selectedFleetTargets();
      if (!targets.length) {{ setBulkStatus('Select at least one LAN device first.', 'warn'); return; }}
      const conc = parseInt((otaConcSel && otaConcSel.value) || '3', 10) || 3;
      setBulkStatus('Pulling /api/admin/state & computing config drift for ' + targets.length + ' device(s)...');
      const res = await window.PylotBulk.bulkPullFleet(targets, readBulkBaseProfile(), window._pylotFleetInventory, {{ concurrency: conc }});
      const okN = res.filter((r) => r.ok).length;
      const driftN = res.filter((r) => r.ok && r.result && !r.result.drift.inSync).length;
      res.forEach((r) => {{
        if (r.ok && r.device) {{
          r.device._msg = r.result.drift.inSync ? 'Config IN SYNC' : 'Drift: ' + r.result.drift.groups.join(', ');
          r.device._state = r.result.drift.inSync ? 'done' : 'idle';
        }} else if (r.device && r.error) {{
          r.device._msg = r.error.message;
          r.device._state = 'error';
        }}
      }});
      renderFleetTable();
      setBulkStatus('Pulled ' + okN + '/' + targets.length + ' device(s) (' + driftN + ' with config drift).', driftN ? 'warn' : 'ok');
    }});
  }}

  if (document.getElementById('bulk-push-btn')) {{
    document.getElementById('bulk-push-btn').addEventListener('click', async () => {{
      if (!window.PylotBulk) return;
      const targets = selectedFleetTargets();
      if (!targets.length) {{ setBulkStatus('Select at least one LAN device first.', 'warn'); return; }}
      const conc = parseInt((otaConcSel && otaConcSel.value) || '3', 10) || 3;
      const adminPass = (otaKeyIn && otaKeyIn.value) || '';
      setBulkStatus('Pushing bulk config to ' + targets.length + ' device(s)...');
      try {{
        const res = await window.PylotBulk.bulkPushFleet(
          targets,
          readBulkBaseProfile(),
          window._pylotFleetInventory,
          {{ concurrency: conc, adminPass }}
        );
        const okN = res.filter((r) => r.ok).length;
        res.forEach((r) => {{
          if (r.ok && r.device) {{
            r.device._msg = 'Config applied (' + ((r.result && r.result.updated) || []).length + ' keys)';
            r.device._state = 'done';
            r.device._pct = 100;
          }} else if (r.device && r.error) {{
            r.device._msg = r.error.message;
            r.device._state = 'error';
          }}
        }});
        renderFleetTable();
        setBulkStatus('Bulk Push complete: ' + okN + '/' + targets.length + ' device(s) updated.', okN === targets.length ? 'ok' : 'warn');
      }} catch (err) {{
        setBulkStatus('Bulk Push blocked: ' + err.message, 'warn');
      }}
    }});
  }}

  async function runBulkToolbarAction(action, label, confirmLevel) {{
    if (!window.PylotBulk) return;
    const targets = selectedFleetTargets();
    if (!targets.length) {{ setBulkStatus('Select at least one LAN device first.', 'warn'); return; }}
    if (confirmLevel >= 1 && !confirm(label + ' on ' + targets.length + ' selected device(s)?')) return;
    if (confirmLevel >= 2 && !confirm('FINAL CONFIRMATION: Erase NVS factory settings on ' + targets.length + ' device(s)?')) return;
    const conc = parseInt((otaConcSel && otaConcSel.value) || '3', 10) || 3;
    const adminPass = (otaKeyIn && otaKeyIn.value) || '';
    setBulkStatus('Running ' + label + ' on ' + targets.length + ' device(s)...');
    const res = await window.PylotBulk.bulkActionFleet(targets, action, {{}}, {{ concurrency: conc, adminPass }});
    const okN = res.filter((r) => r.ok).length;
    res.forEach((r) => {{
      if (r.ok && r.device) {{
        r.device._msg = label + ' OK';
        r.device._state = 'done';
      }} else if (r.device && r.error) {{
        r.device._msg = r.error.message;
        r.device._state = 'error';
      }}
    }});
    renderFleetTable();
    setBulkStatus(label + ' complete: ' + okN + '/' + targets.length + ' succeeded.', okN === targets.length ? 'ok' : 'warn');
  }}

  if (document.getElementById('bulk-act-locate')) {{
    document.getElementById('bulk-act-locate').addEventListener('click', () => runBulkToolbarAction('locate', 'Bulk Locate', 0));
  }}
  if (document.getElementById('bulk-act-renew-ssl')) {{
    document.getElementById('bulk-act-renew-ssl').addEventListener('click', () => runBulkToolbarAction('acme_renew', 'Bulk Renew SSL', 0));
  }}
  if (document.getElementById('bulk-act-reboot')) {{
    document.getElementById('bulk-act-reboot').addEventListener('click', () => runBulkToolbarAction('reboot', 'Bulk Reboot', 1));
  }}
  if (document.getElementById('bulk-act-rollback')) {{
    document.getElementById('bulk-act-rollback').addEventListener('click', () => runBulkToolbarAction('ota_rollback', 'Bulk Rollback Slot', 1));
  }}
  if (document.getElementById('bulk-act-reset')) {{
    document.getElementById('bulk-act-reset').addEventListener('click', () => runBulkToolbarAction('factory_reset', 'Bulk Factory Reset', 2));
  }}

  // Quiet background auto-probe on page load (saved devices + .local mDNS) to pre-populate Fleet & subnet
  if (window.PylotOTA) {{
    const autoSaved = loadSavedHosts().map((h) => h.host);
    const autoMdns = window.PylotOTA.defaultMdnsHosts(catalog);
    const provHnEl = document.getElementById('prov-hostname');
    if (provHnEl && provHnEl.value.trim()) {{
      const hn = provHnEl.value.trim();
      autoMdns.unshift(hn.endsWith('.local') ? hn : hn + '.local');
    }}
    const autoHosts = Array.from(new Set([...autoSaved, ...autoMdns]));
    Promise.all(autoHosts.map(async (h) => {{
      try {{
        const info = await window.PylotOTA.probeDevice(h, 8266, 1800);
        upsertDevice(info);
      }} catch (_e) {{}}
    }})).then(() => {{
      if (fleetMap.size > 0 && otaScanStatus) {{
        otaScanStatus.textContent =
          'Auto-discovered ' + fleetMap.size + ' PylotOS device(s) on LAN.';
      }}
    }});
  }}
}})();
</script>
</body>
</html>
"""
    (flash_dir / "index.html").write_text(flash_html, encoding="utf-8")
    return manifest_count


def write_app_manager_page(output_dir: Path, boards: list[BoardRecord]) -> None:
    """Generate the dedicated ``apps/index.html`` LAN Fleet App & Config Studio (plus ``/app/`` alias)."""
    apps_dir = output_dir / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)
    for asset_js in ("ota_lan.js", "fb_stream.js", "app_mgr.js", "github_source.js", "apps_ui.js"):
        src = WEBSITE_DIR / asset_js
        if src.is_file():
            shutil.copy2(src, apps_dir / asset_js)
    sdk_renderer = REPO_ROOT / "libs" / "pylotos-sdk" / "web" / "ui_renderer.js"
    has_ui_renderer = sdk_renderer.is_file()
    if has_ui_renderer:
        shutil.copy2(sdk_renderer, apps_dir / "ui_renderer.js")

    board_list = [
        {"board_id": b.board_id, "name": b.name, "chip": b.chip}
        for b in boards
    ]
    board_json_safe = json.dumps(board_list).replace("</", "<\\/")

    head = render_head(
        "PylotOS App Manager — LAN Fleet /apps & Config Studio",
        "Deploy Python /apps and per-device JSON configurations across your PylotOS LAN fleet, connect GitHub repos with ETag auto-deploy, monitor multi-board logs & Dev Hooks, and control Live LCD.",
        "../",
        extra_head=(
            f'\n  <script>window.PYLOT_CATALOG_BOARDS = {board_json_safe};</script>'
            '\n  <script defer src="./ota_lan.js"></script>'
            '\n  <script defer src="./fb_stream.js"></script>'
            + ('\n  <script defer src="./ui_renderer.js"></script>' if has_ui_renderer else "")
            + '\n  <script defer src="./app_mgr.js"></script>'
            '\n  <script defer src="./github_source.js"></script>'
            '\n  <script defer src="./apps_ui.js"></script>'
        ),
    )
    navbar = render_navbar("../", "apps")
    footer = render_footer("../")

    apps_html = f"""{head}
<body>
{navbar}

<main class="container">
  <section class="page-head">
    <span class="eyebrow">Phase 6.4 &middot; Wireless Fleet /apps Studio (:8266)</span>
    <h1>LAN Fleet App &amp; Config Manager</h1>
    <p>
      Deploy shared MicroPython code from Local IDE Folders or GitHub (public &amp; private PAT repos) with per-device JSON configs (<code>{{{{hostname}}}}</code>, <code>{{{{ip}}}}</code>), ETag auto-watch, color-coded multi-board logs, and interactive <code>TELEMETRY</code>/<code>ACTIONS</code> Dev Hooks.
    </p>
  </section>

  <section class="ota-card" id="apps-fleet-card">
    <div class="ota-https-banner" id="apps-https-banner" style="display:none;">
      <span>
        <strong>LAN Permission Needed:</strong> Chrome/Edge blocked <code>http://&lt;device-ip&gt;:8266</code> from <code>https://</code>. Click the address-bar site icon &rarr; allow <strong>Insecure content</strong> &amp; <strong>Local network access</strong>, then Scan again.
      </span>
      <button type="button" class="ota-banner-close" id="apps-banner-close" aria-label="Dismiss notice">&times;</button>
    </div>

    <div class="ota-toolbar">
      <div class="prov-field">
        <div class="ota-field-head">
          <span>Subnet Prefix (/24)</span>
          <span class="ota-sub-tag" id="apps-subnet-hint"></span>
        </div>
        <div class="ota-input-row">
          <input id="apps-subnet" type="text" value="192.168.1" placeholder="192.168.1">
          <button type="button" class="btn btn-primary btn-sm" id="apps-scan-btn">&#128269; Scan</button>
          <button type="button" class="btn btn-secondary btn-sm" id="apps-stop-btn" style="display:none;" disabled>Stop</button>
        </div>
      </div>
      <label class="prov-field">
        <span>Add Device IP or .local</span>
        <div class="ota-input-row">
          <input id="apps-manual-host" type="text" placeholder="192.168.1.42 or pylot-cardputer-adv.local">
          <button type="button" class="btn btn-secondary btn-sm" id="apps-add-btn">Add</button>
        </div>
      </label>
      <label class="prov-field">
        <span>Fleet Key (if configured)</span>
        <div class="ota-input-row">
          <input id="apps-fleet-key" type="password" autocomplete="off" placeholder="Same as OTA Key">
          <button type="button" class="btn btn-secondary btn-sm" id="apps-key-toggle">Show</button>
        </div>
      </label>
    </div>

    <div class="apps-group-bar">
      <div class="apps-group-chips" id="apps-group-chips"></div>
      <div class="ota-bulk-actions">
        <span id="apps-scan-status" class="ota-scan-status">Auto-probing saved LAN boards&hellip;</span>
        <button type="button" class="filter-btn" id="apps-sel-all">Select Visible</button>
        <button type="button" class="filter-btn" id="apps-sel-outdated-commit" disabled title="Select boards whose installed commit differs from loaded GitHub commit">Select Outdated Commit</button>
        <button type="button" class="filter-btn" id="apps-clear-btn">Clear</button>
        <label class="ota-conc-lbl">Parallel
          <select id="apps-concurrency" class="lcd-scale-select">
            <option value="1">1</option>
            <option value="3" selected>3</option>
            <option value="5">5</option>
          </select>
        </label>
      </div>
    </div>

    <div class="table-wrap">
      <table class="ota-table" id="apps-fleet-table">
        <thead>
          <tr>
            <th style="width:34px;"><input type="checkbox" id="apps-master-chk" aria-label="Toggle visible devices"></th>
            <th>Device</th>
            <th>Group</th>
            <th>Running App / Space</th>
            <th>Auth</th>
            <th>Status</th>
            <th style="width:190px;">Actions</th>
          </tr>
        </thead>
        <tbody id="apps-fleet-tbody">
          <tr><td colspan="7" class="ota-empty">No LAN devices found yet. Set subnet above and click <strong>Scan</strong>.</td></tr>
        </tbody>
      </table>
    </div>
  </section>

  <section class="apps-studio-grid">
    <div class="studio-card">
      <div class="studio-top-row">
        <label class="prov-field">
          <span>App Name (<code>/apps/&lt;name&gt;.py</code>)</span>
          <input id="studio-app-name" type="text" placeholder="fleet_demo">
        </label>
        <label class="prov-field">
          <span>Starter Template / SDK Example</span>
          <div class="ota-input-row">
            <select id="studio-template" class="lcd-scale-select" style="flex:1;">
              <optgroup label="Starter Templates">
                <option value="fleet_telemetry_demo">Fleet Config + Telemetry Demo</option>
                <option value="hello_pylot">Hello PylotOS Starter</option>
              </optgroup>
              <optgroup label="Official SDK Examples (18)">
                <option value="sdk:smart_thermostat.py">Smart Thermostat</option>
                <option value="sdk:hmi_themes_and_alerts.py">HMI Themes, Fonts &amp; Alerts</option>
                <option value="sdk:pubsub_service_monitor.py">OS EventBus &amp; Services</option>
                <option value="sdk:background_env_service.py">Background Service Daemon</option>
                <option value="sdk:app_config_and_policy_demo.py">App Config, Policy &amp; Quota</option>
                <option value="sdk:ota_and_coredump_diagnostics.py">Asym-OTA &amp; CoreDump Diag</option>
                <option value="sdk:power_sleep_and_ulp_monitor.py">esp_pm Sleep &amp; ULP Monitor</option>
                <option value="sdk:lora_mesh_messenger.py">LoRa SX1262 Zero-Copy Mesh</option>
                <option value="sdk:subghz_cc1101_and_overlays.py">Sub-GHz CC1101 &amp; Overlays</option>
                <option value="sdk:espnow_swarm_radar.py">ESP-NOW P2P Swarm Radar</option>
                <option value="sdk:c6_wifi6_twt_and_802154.py">C6 Wi-Fi 6 iTWT &amp; 802.15.4</option>
                <option value="sdk:nfc_badge_scanner.py">NFC / RFID &amp; NDEF Scanner</option>
                <option value="sdk:ir_universal_remote.py">RMT IR Remote &amp; GNSS</option>
                <option value="sdk:audio_synth_and_industrial.py">Core 0 DMA Audio, ULP &amp; CAN</option>
                <option value="sdk:mqtt_home_assistant_dashboard.py">MQTT + Home Assistant</option>
                <option value="sdk:modbus_plc_and_can_gateway.py">Modbus RTU/TCP &amp; CAN PLC</option>
                <option value="sdk:ethernet_failover_and_usb_ncm.py">Ethernet Failover &amp; USB-NCM</option>
                <option value="sdk:rs485_modbus_and_dmx512.py">RS-485 DE/RE, DMX512 &amp; CAN OBD-II</option>
              </optgroup>
            </select>
            <button type="button" class="btn btn-secondary btn-sm" id="studio-load-tpl">Load</button>
          </div>
        </label>
        <div class="ota-input-row" style="padding-bottom:2px;">
          <input type="file" id="studio-file-in" multiple accept=".py,.json" style="display:none;">
          <button type="button" class="btn btn-secondary btn-sm" id="studio-import-btn">Open / Bundle</button>
          <button type="button" class="btn btn-secondary btn-sm" id="studio-export-btn">Export</button>
        </div>
      </div>

      <div id="sdk-import-banner" class="watcher-banner" style="display:none;background:rgba(56,189,248,0.12);border-color:rgba(56,189,248,0.45);color:#e0f2fe;">
        <span class="watcher-dot" style="background:#38BDF8;box-shadow:0 0 8px #38BDF8;"></span>
        <span id="sdk-import-text" style="flex:1;">Loaded official SDK example.</span>
        <button type="button" class="btn btn-primary btn-sm" id="sdk-import-deploy-btn">&#9889; Deploy &amp; Run Now</button>
      </div>

      <div class="studio-tabs" role="tablist">
        <button type="button" class="filter-btn active" data-studio-tab="code">Python Code (.py)</button>
        <button type="button" class="filter-btn" data-studio-tab="base">Base Config (.json)</button>
        <button type="button" class="filter-btn" data-studio-tab="overrides">Per-Device Overrides</button>
        <button type="button" class="filter-btn" data-studio-tab="preview">Resolved Preview</button>
        <button type="button" class="filter-btn" data-studio-tab="github">GitHub Repo</button>
        <span class="apps-badge git" id="studio-source-pill" style="margin-left:auto;">Draft</span>
      </div>

      <div id="studio-watcher-banner" class="watcher-banner" style="display:none;">
        <span class="watcher-dot"></span>
        <span id="studio-watcher-text" style="flex:1;">Watcher active</span>
        <button type="button" class="btn btn-secondary btn-sm" id="studio-watcher-stop-btn">Stop Watch</button>
      </div>

      <div id="studio-panel-code">
        <div class="studio-file-tabs">
          <div id="studio-file-tabs" style="display:flex;gap:6px;flex-wrap:wrap;"></div>
          <button type="button" class="btn btn-secondary btn-sm" id="studio-add-file-btn">+ Module</button>
          <button type="button" class="btn btn-secondary btn-sm" id="studio-del-file-btn" title="Remove active module">&times;</button>
          <button type="button" class="btn btn-secondary btn-sm" id="local-watch-btn" style="margin-left:auto;" title="Auto-deploy on Ctrl+S from a local IDE folder">&#128194; Watch Folder (IDE)</button>
        </div>
        <textarea id="studio-code-editor" class="studio-editor" spellcheck="false" placeholder="# Write or drop MicroPython /apps/*.py script here (Ctrl+S to deploy)..."></textarea>
      </div>

      <div id="studio-panel-base" style="display:none;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
          <span class="ota-pill key" id="studio-base-valid">Valid JSON</span>
          <button type="button" class="btn btn-secondary btn-sm" id="studio-format-base">Format JSON</button>
        </div>
        <div class="var-chips" aria-label="Template Variables">
          <button type="button" class="var-chip" data-var="{{{{hostname}}}}">{{{{hostname}}}}</button>
          <button type="button" class="var-chip" data-var="{{{{ip}}}}">{{{{ip}}}}</button>
          <button type="button" class="var-chip" data-var="{{{{mac}}}}">{{{{mac}}}}</button>
          <button type="button" class="var-chip" data-var="{{{{board_id}}}}">{{{{board_id}}}}</button>
          <button type="button" class="var-chip" data-var="{{{{index1}}}}">{{{{index1}}}}</button>
        </div>
        <textarea id="studio-base-editor" class="studio-editor" spellcheck="false"></textarea>
      </div>

      <div id="studio-panel-overrides" style="display:none;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px;">
          <span style="font-size:0.82rem;color:var(--pylot-muted);">JSON keys here override Base Config per device during deploy.</span>
          <button type="button" class="btn btn-secondary btn-sm" id="studio-pull-all-cfg">Pull Live Configs</button>
        </div>
        <div id="studio-overrides-list"></div>
      </div>

      <div id="studio-panel-preview" style="display:none;">
        <div style="display:flex;align-items:center;gap:10px;margin-bottom:10px;">
          <span style="font-size:0.84rem;color:var(--pylot-muted);">Preview resolved <code>/apps/&lt;app&gt;.json</code> for:</span>
          <select id="studio-preview-dev" class="lcd-scale-select" style="flex:1;"></select>
        </div>
        <pre id="studio-preview-json" class="app-log-console" style="min-height:240px;"></pre>
      </div>

      <div id="studio-panel-github" style="display:none;">
        <div class="gh-grid">
          <label class="prov-field">
            <span>Saved Repositories</span>
            <div class="ota-input-row">
              <select id="gh-saved-repos" class="lcd-scale-select" style="flex:1;">
                <option value="">-- Recent GitHub repos --</option>
              </select>
              <button type="button" class="btn btn-secondary btn-sm" id="gh-del-repo-btn" title="Forget saved repo">&times;</button>
            </div>
          </label>
          <label class="prov-field">
            <span>GitHub Repo (<code>owner/repo</code> or URL)</span>
            <div class="ota-input-row">
              <input id="gh-repo-input" type="text" placeholder="owner/my-pylot-app or https://github.com/...">
              <button type="button" class="btn btn-primary btn-sm" id="gh-connect-btn">Connect</button>
            </div>
          </label>
        </div>

        <div class="gh-grid" style="margin-top:10px;">
          <label class="prov-field">
            <span>Branch / Tag</span>
            <select id="gh-ref-select" class="lcd-scale-select"></select>
          </label>
          <label class="prov-field">
            <span>Commit SHA</span>
            <select id="gh-commit-select" class="lcd-scale-select"></select>
          </label>
          <label class="prov-field">
            <span>App Subfolder</span>
            <select id="gh-subpath-select" class="lcd-scale-select">
              <option value="">/ (Repo Root)</option>
            </select>
          </label>
        </div>

        <div class="override-row" style="margin-top:12px;">
          <div class="override-head">
            <span style="font-size:0.8rem;color:var(--pylot-muted);">
              <strong>Private Repos:</strong> Browser GitHub PAT (sent directly to <code>api.github.com</code> only, never stored on devices)
            </span>
          </div>
          <div class="ota-input-row" style="flex-wrap:wrap;">
            <input id="gh-pat-input" type="password" autocomplete="off" placeholder="github_pat_... (optional for public repos)" style="flex:1;min-width:200px;">
            <button type="button" class="btn btn-secondary btn-sm" id="gh-pat-toggle">Show</button>
            <label style="font-size:0.78rem;color:var(--pylot-muted);display:flex;align-items:center;gap:4px;">
              <input type="checkbox" id="gh-pat-remember"> Remember
            </label>
            <button type="button" class="btn btn-secondary btn-sm" id="gh-pat-clear">Clear</button>
          </div>
        </div>

        <div class="studio-deploy-bar" style="margin-top:12px;padding-top:12px;">
          <label style="font-size:0.82rem;color:var(--pylot-text);display:flex;align-items:center;gap:6px;">
            <input type="checkbox" id="gh-load-cfg-chk" checked> Load repo <code>config.json</code> into Base Config
          </label>
          <div style="display:flex;gap:8px;flex-wrap:wrap;">
            <button type="button" class="btn btn-secondary btn-sm" id="gh-load-btn" disabled>Load into Editor</button>
            <button type="button" class="btn btn-gold btn-sm" id="gh-load-deploy-btn" disabled>Load &amp; Deploy Selected</button>
          </div>
        </div>

        <div class="override-row" style="margin-top:12px;margin-bottom:0;">
          <div class="override-head" style="margin-bottom:4px;">
            <strong style="font-size:0.84rem;color:var(--pylot-cyan);">&#9889; Watch Git Branch (ETag Auto-Deploy)</strong>
            <div style="display:flex;gap:6px;align-items:center;">
              <select id="gh-watch-interval" class="lcd-scale-select" aria-label="Watch poll interval">
                <option value="15">15s</option>
                <option value="30" selected>30s</option>
                <option value="60">60s</option>
                <option value="120">120s</option>
              </select>
              <button type="button" class="btn btn-primary btn-sm" id="gh-watch-btn" disabled>Start Watch</button>
            </div>
          </div>
          <div id="gh-watch-status" style="font-size:0.78rem;color:var(--pylot-muted);">
            Connect a repo branch above to auto-deploy new commits with 0-quota ETag <code>304</code> polling.
          </div>
        </div>

        <div class="override-row" id="dev-git-panel" style="margin-top:12px;margin-bottom:0;">
          <div class="override-head" style="margin-bottom:6px;">
            <strong style="font-size:0.84rem;color:var(--pylot-gold-hi);">&#128274; Autonomous Device Git Auto-Pull (ESP32 On-Device)</strong>
            <span class="apps-badge" id="dev-git-status-lbl">Not synced</span>
          </div>
          <div style="font-size:0.78rem;color:var(--pylot-muted);margin-bottom:8px;">
            Let the ESP32 pull updates directly from GitHub over TLS (with write-only NVS <code>gh_token</code> &amp; 5s <code>.bak</code> crash rollback).
          </div>
          <div class="studio-deploy-opts" style="margin-bottom:10px;">
            <label><input type="checkbox" id="dev-git-enabled"> Enable Auto-Pull</label>
            <label><input type="checkbox" id="dev-git-boot" checked> Pull on Boot</label>
            <label><input type="checkbox" id="dev-git-merge" checked> Merge Repo Config</label>
            <label><input type="checkbox" id="dev-git-autorun" checked> Auto-Run + 5s Rollback</label>
            <label>Interval
              <select id="dev-git-interval" class="lcd-scale-select">
                <option value="0">Boot Only</option>
                <option value="60">1 min</option>
                <option value="300" selected>5 min</option>
                <option value="900">15 min</option>
                <option value="3600">1 hour</option>
              </select>
            </label>
            <label><input type="checkbox" id="dev-git-send-pat"> Store PAT in Device NVS (Write-Only)</label>
          </div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
            <button type="button" class="btn btn-gold btn-sm" id="dev-git-save-btn">Save Policy to Selected</button>
            <button type="button" class="btn btn-primary btn-sm" id="dev-git-sync-btn">Pull Now on Selected</button>
            <button type="button" class="btn btn-secondary btn-sm" id="dev-git-status-btn">Read Inspected</button>
            <button type="button" class="btn btn-secondary btn-sm" id="dev-git-clear-pat">Clear Device Token</button>
          </div>
        </div>
      </div>

      <div class="studio-deploy-bar">
        <div class="studio-deploy-opts">
          <select id="studio-deploy-mode" class="lcd-scale-select" aria-label="Deploy Mode">
            <option value="code_merge">Code + Merge Config</option>
            <option value="code_only">Code Only (Keep Device Config)</option>
            <option value="config_only">Config Only</option>
            <option value="code_replace">Code + Overwrite Config</option>
          </select>
          <label><input type="checkbox" id="studio-opt-run" checked> Run after deploy</label>
          <label><input type="checkbox" id="studio-opt-guard" checked> 5s Crash Rollback</label>
          <label><input type="checkbox" id="studio-opt-auto"> Boot Auto-Start</label>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;">
          <button type="button" class="btn btn-gold btn-sm" id="studio-deploy-btn" disabled>Deploy to Selected (0)</button>
          <button type="button" class="btn btn-primary btn-sm" id="studio-run-sel-btn" disabled>Run</button>
          <button type="button" class="btn btn-secondary btn-sm" id="studio-stop-sel-btn" disabled>Stop</button>
        </div>
      </div>
    </div>

    <div style="display:flex;flex-direction:column;gap:18px;">
      <div class="studio-card">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
          <strong style="color:var(--pylot-white);">Device <code>/apps</code> Inspector</strong>
          <div style="display:flex;gap:6px;align-items:center;">
            <span class="ota-pill ask" id="insp-run-badge">IDLE</span>
            <button type="button" class="btn btn-secondary btn-sm" id="insp-refresh-btn">Refresh</button>
          </div>
        </div>
        <select id="insp-device-sel" class="lcd-scale-select" style="width:100%;" aria-label="Inspected Device"></select>
        <div class="storage-wrap"><div class="storage-bar" id="insp-storage-bar" style="width:0%;"></div></div>
        <div id="insp-storage-lbl" style="font-size:0.76rem;color:var(--pylot-muted);margin-bottom:10px;">Select or scan a board</div>
        <div class="table-wrap">
          <table class="ota-table">
            <tbody id="insp-apps-tbody">
              <tr><td class="ota-empty">No device inspected yet.</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="studio-card" id="devhooks-card">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px;">
          <strong style="color:var(--pylot-white);">Live Dev Hooks (<code>TELEMETRY</code> &amp; <code>ACTIONS</code>)</strong>
          <div style="display:flex;gap:6px;align-items:center;">
            <span class="heap-pill" id="devhooks-heap-badge">Heap &Delta; --</span>
            <label style="font-size:0.76rem;color:var(--pylot-muted);"><input type="checkbox" id="devhooks-poll-chk" checked> Poll</label>
            <button type="button" class="btn btn-secondary btn-sm" id="devhooks-refresh-btn">State</button>
          </div>
        </div>
        <div id="devhooks-telemetry-grid" class="devhooks-grid">
          <div class="ota-empty">Run an app exposing <code>TELEMETRY</code> / <code>ACTIONS</code> to inspect live state.</div>
        </div>
        <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin-top:10px;">
          <input id="devhooks-arg-input" type="text" placeholder="Optional arg (string or JSON)" style="flex:1;min-width:140px;font-size:0.8rem;">
          <label style="font-size:0.76rem;color:var(--pylot-muted);white-space:nowrap;">
            <input type="checkbox" id="devhooks-fleet-chk"> Run on Selected Fleet
          </label>
        </div>
        <div id="devhooks-actions-wrap" class="devhooks-actions"></div>
        <pre id="devhooks-result" class="devhooks-result" style="display:none;"></pre>
      </div>

      <div class="studio-card">
        <div class="lcd-mirror-head">
          <span class="lcd-mirror-title">Wi-Fi Live LCD Mirror</span>
          <span class="lcd-badge" id="insp-lcd-badge">READY</span>
        </div>
        <div class="lcd-bezel">
          <canvas id="insp-lcd-canvas" width="240" height="135"></canvas>
        </div>
        <div class="lcd-actions">
          <button type="button" class="btn btn-primary btn-sm" id="insp-lcd-stream-btn" style="flex:1;">Live Stream</button>
          <button type="button" class="btn btn-gold btn-sm" id="insp-lcd-shot-btn" style="flex:1;">Snap LCD</button>
        </div>
        <div class="lcd-remotekeys">
          <button type="button" class="filter-btn insp-key-btn" data-key="up">&#8593;</button>
          <button type="button" class="filter-btn insp-key-btn" data-key="down">&#8595;</button>
          <button type="button" class="filter-btn insp-key-btn" data-key="left">&#8592;</button>
          <button type="button" class="filter-btn insp-key-btn" data-key="right">&#8594;</button>
          <button type="button" class="filter-btn insp-key-btn" data-key="enter">Enter</button>
          <button type="button" class="filter-btn insp-key-btn" data-key="esc">Esc</button>
          <button type="button" class="filter-btn insp-key-btn" data-key="home">Home</button>
        </div>
      </div>
    </div>
  </section>

  <section class="studio-card" id="multi-logs-card" style="margin-bottom:56px;">
    <div class="logs-toolbar">
      <strong style="color:var(--pylot-white);">Multi-Board Console &amp; Heap Monitor</strong>
      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
        <select id="logs-scope-sel" class="lcd-scale-select" aria-label="Log Scope">
          <option value="inspected">Inspected Device</option>
          <option value="selected">All Selected Fleet (Color-Coded)</option>
        </select>
        <select id="logs-level-sel" class="lcd-scale-select" aria-label="Log Level Filter">
          <option value="all">All Levels</option>
          <option value="warn_err">Warn / Error Only</option>
          <option value="stdout">Stdout / Info</option>
        </select>
        <input id="logs-filter-input" type="search" placeholder="Filter text..." style="width:160px;font-size:0.8rem;">
        <label style="font-size:0.78rem;color:var(--pylot-text);"><input type="checkbox" id="logs-autoscroll-chk" checked> Auto-scroll</label>
        <label style="font-size:0.78rem;color:var(--pylot-text);"><input type="checkbox" id="insp-logs-poll-chk" checked> Live Poll</label>
        <button type="button" class="btn btn-secondary btn-sm" id="insp-logs-refresh">Fetch</button>
        <button type="button" class="btn btn-secondary btn-sm" id="insp-logs-download">Save .log</button>
        <button type="button" class="btn btn-secondary btn-sm" id="insp-logs-clear">Clear</button>
      </div>
    </div>
    <div id="logs-heap-strip" class="logs-heap-strip"></div>
    <div id="insp-logs-pre" class="app-log-console multi-log-console"></div>
  </section>
</main>

{footer}
</body>
</html>
"""
    (apps_dir / "index.html").write_text(apps_html, encoding="utf-8")

    # Alias `/app/` -> `../apps/` preserving optional `?device=` query parameters
    alias_dir = output_dir / "app"
    alias_dir.mkdir(parents=True, exist_ok=True)
    (alias_dir / "index.html").write_text(
        '<!doctype html><meta charset="utf-8">'
        '<meta http-equiv="refresh" content="0; url=../apps/index.html">'
        '<link rel="canonical" href="../apps/index.html">'
        "<script>window.location.replace('../apps/index.html'+window.location.search);</script>",
        encoding="utf-8",
    )


def build_doc_page(
    slug: str,
    title: str,
    body_html: str,
    sidebar_groups: list[tuple[str, list[SidebarItem]]],
) -> str:
    """Wrap rendered Markdown HTML inside the PylotOS docs shell with sidebar navigation."""
    sidebar_parts: list[str] = [
        '<input class="docs-search" id="docs-filter" type="search" placeholder="Filter guides..." aria-label="Filter documentation pages">'
    ]
    for group_title, items in sidebar_groups:
        sidebar_parts.append(f'<div class="sidebar-group">{html.escape(group_title)}</div>')
        sidebar_parts.append('<ul class="sidebar-list">')
        for item in items:
            cls = ' class="active"' if item.slug == slug else ""
            ext = ' target="_blank" rel="noopener noreferrer"' if item.external else ""
            sidebar_parts.append(
                f'<li><a href="{html.escape(item.href, quote=True)}"{cls}{ext}>'
                f"{html.escape(item.label)}</a></li>"
            )
        sidebar_parts.append("</ul>")

    head = render_head(
        f"{title} — PylotOS Docs",
        f"PylotOS documentation: {title}. Modular ESP32 MicroPython OS and Dual-OTA kernel.",
        "../",
    )
    navbar = render_navbar("../", "docs")
    footer = render_footer("../")

    total_guides = sum(len(items) for _, items in sidebar_groups)
    return f"""{head}
<body>
{navbar}

<div class="docs-shell">
  <aside class="docs-sidebar" id="docs-sidebar" aria-label="Documentation Navigation">
    <button type="button" class="docs-nav-toggle" id="docs-nav-toggle" aria-expanded="false" aria-controls="docs-sidebar-body">
      <span>&#9776; Guides &amp; Wiki ({total_guides})</span>
      <span class="docs-nav-chevron" aria-hidden="true">&#9662;</span>
    </button>
    <div class="docs-sidebar-body" id="docs-sidebar-body">
      {"".join(sidebar_parts)}
    </div>
  </aside>
  <article class="doc-article">
    {body_html}
  </article>
</div>

{footer}

<script>
(() => {{
  const aside = document.getElementById('docs-sidebar');
  const toggle = document.getElementById('docs-nav-toggle');
  if (aside && toggle) {{
    toggle.addEventListener('click', () => {{
      const open = aside.classList.toggle('open');
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    }});
  }}
  const input = document.getElementById('docs-filter');
  if (!input) return;
  const links = document.querySelectorAll('.sidebar-list li');
  input.addEventListener('input', () => {{
    const q = input.value.trim().toLowerCase();
    links.forEach((li) => {{
      li.style.display = li.textContent.toLowerCase().includes(q) ? '' : 'none';
    }});
  }});
}})();
</script>
</body>
</html>
"""


def extract_markdown_title(md_text: str, fallback: str) -> str:
    """Extract the first level-1 Markdown heading as the page title."""
    for line in md_text.splitlines():
        match = re.match(r"^#\s+(.*)$", line.strip())
        if match:
            return re.sub(r"[`*_]", "", match.group(1)).strip()
    return fallback.replace("-", " ")


def build_site(output_dir: Path, firmware_dir: Path | None = None) -> dict[str, int]:
    """Build the complete static PylotOS website and Web Flasher into ``output_dir``.

    Args:
        output_dir: Destination directory for the static site artifacts.
        firmware_dir: Optional folder of downloaded ``*-full.bin`` images for
            the zero-CORS Web Flasher under ``flash/``.

    Returns:
        Summary dictionary with counts of rendered boards, docs, and flasher manifests.
    """
    if output_dir.exists():
        shutil.rmtree(output_dir)
    docs_out = output_dir / "docs"
    brand_out = output_dir / "assets" / "brand"
    docs_out.mkdir(parents=True, exist_ok=True)
    brand_out.mkdir(parents=True, exist_ok=True)

    web_brand_assets = (
        "pylotos-mark.svg",
        "pylotos-lockup-dark.svg",
        "social-preview-1280x640.png",
        "icon-192.png",
        "icon-512.png",
        "boot-cardputer-240x135.png",
        "boot-core2-320x240.png",
    )
    for asset_name in web_brand_assets:
        src = BRAND_DIR / asset_name
        if src.is_file():
            shutil.copy2(src, brand_out / asset_name)

    for root_icon in ("favicon.svg", "favicon.ico", "apple-touch-icon.png"):
        src = BRAND_DIR / root_icon
        if src.is_file():
            shutil.copy2(src, output_dir / root_icon)

    shutil.copy2(WEBSITE_DIR / "style.css", output_dir / "style.css")
    (output_dir / ".nojekyll").write_text("", encoding="utf-8")

    manifest = {
        "name": "PylotOS",
        "short_name": "PylotOS",
        "description": "Modular ESP32 MicroPython OS & Dual-OTA Kernel",
        "theme_color": "#0B1120",
        "background_color": "#0B1120",
        "display": "standalone",
        "icons": [
            {"src": "./assets/brand/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "./assets/brand/icon-512.png", "sizes": "512x512", "type": "image/png"},
        ],
    }
    (output_dir / "site.webmanifest").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )

    boards = load_boards(BOARDS_DIR)
    (output_dir / "index.html").write_text(build_landing_page(boards), encoding="utf-8")

    firmware_assets, release_version, extra_files = discover_firmware_bundles(firmware_dir, boards)
    ota_assets = discover_ota_bundles(firmware_dir, boards)
    flasher_count = write_web_flasher(
        output_dir,
        boards,
        firmware_assets,
        release_version,
        extra_files,
        ota_assets=ota_assets,
    )
    write_app_manager_page(output_dir, boards)

    wiki_files = sorted(p for p in WIKI_DIR.glob("*.md") if not p.name.startswith("_"))
    known_slugs = {p.stem for p in wiki_files}
    sidebar_groups = parse_sidebar(WIKI_DIR / "_Sidebar.md", known_slugs)

    doc_count = 0
    for md_path in wiki_files:
        raw_md = md_path.read_text(encoding="utf-8")
        title = extract_markdown_title(raw_md, md_path.stem)
        body_html = markdown_to_html(raw_md, known_slugs)
        page_html = build_doc_page(md_path.stem, title, body_html, sidebar_groups)
        (docs_out / f"{md_path.stem}.html").write_text(page_html, encoding="utf-8")
        doc_count += 1

    (docs_out / "index.html").write_text(
        '<!doctype html><meta charset="utf-8">'
        '<meta http-equiv="refresh" content="0; url=./Home.html">'
        '<link rel="canonical" href="./Home.html">',
        encoding="utf-8",
    )

    return {"boards": len(boards), "docs": doc_count, "flasher_manifests": flasher_count}


def main() -> int:
    """CLI entrypoint for building the PylotOS static site and Web Flasher."""
    parser = argparse.ArgumentParser(
        description="Build the PylotOS GitHub Pages static site and Web Flasher."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "_site",
        help="Destination directory for generated HTML/CSS/asset files (default: _site).",
    )
    parser.add_argument(
        "--firmware-dir",
        type=Path,
        default=None,
        help="Optional directory of downloaded *-full.bin images for the Web Flasher.",
    )
    args = parser.parse_args()
    summary = build_site(
        args.out.resolve(),
        firmware_dir=args.firmware_dir.resolve() if args.firmware_dir else None,
    )
    print(
        f"Built PylotOS site in {args.out}: "
        f"{summary['boards']} boards, {summary['docs']} docs, "
        f"{summary['flasher_manifests']} Web Flasher manifests."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
