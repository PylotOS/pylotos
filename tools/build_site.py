#!/usr/bin/env python3
"""Static site generator for the PylotOS GitHub Pages website (pylotos.org).

Builds the complete static website from single-source-of-truth repository files
with zero third-party Python dependencies:

1. Reads all ``boards/*/board.json`` profiles to populate the interactive
   multi-board compatibility matrix on the landing page.
2. Converts all ``docs/wiki/*.md`` tutorials and ``docs/assets/brand/BRAND.md``
   into styled, sidebar-navigated, searchable HTML documentation pages.
3. Copies all vector/raster Brand Kit assets, favicons, OpenGraph card, and
   ``site.webmanifest`` into the output directory using relative paths so the
   site works identically on both ``pylotos.github.io/pylotos/`` and
   ``pylotos.org``.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOARDS_DIR = REPO_ROOT / "boards"
WIKI_DIR = REPO_ROOT / "docs" / "wiki"
BRAND_DIR = REPO_ROOT / "docs" / "assets" / "brand"
WEBSITE_DIR = REPO_ROOT / "website"

REFERENCE_BOARDS = {"m5stack_cardputer_adv", "m5stack_core2"}


@dataclass(frozen=True)
class BoardRecord:
    """Normalized metadata for a single PylotOS board profile."""

    board_id: str
    name: str
    chip: str
    flash_mib: int
    psram_mib: int
    partition_profile: str
    flash_offset: str
    is_reference: bool


@dataclass(frozen=True)
class SidebarItem:
    """Navigation link entry parsed from ``docs/wiki/_Sidebar.md``."""

    label: str
    href: str
    slug: str | None
    external: bool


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
        records.append(
            BoardRecord(
                board_id=board_id,
                name=data.get("board_name") or data.get("name") or board_id,
                chip=data["chip"],
                flash_mib=int(data.get("flash_mb", data.get("flash_mib", 4))),
                psram_mib=int(data.get("psram_mb", data.get("psram_mib", 0))),
                partition_profile=data.get(
                    "partition_table", data.get("partition_profile", "")
                ),
                flash_offset=data["flash_offset"],
                is_reference=board_id in REFERENCE_BOARDS,
            )
        )

    records.sort(key=lambda r: (0 if r.is_reference else 1, r.board_id))
    return records


def slugify_heading(text: str) -> str:
    """Create a URL-safe anchor ID from a Markdown heading string."""
    plain = re.sub(r"`([^`]+)`", r"\1", text)
    plain = re.sub(r"[^a-zA-Z0-9\s-]", "", plain).strip().lower()
    return re.sub(r"[\s-]+", "-", plain) or "section"


def rewrite_doc_href(raw_href: str, known_wiki_slugs: set[str]) -> str:
    """Rewrite GitHub Wiki and repository-relative links for rendered HTML docs.

    Args:
        raw_href: Target URL from a Markdown link.
        known_wiki_slugs: Set of available Wiki page stems (e.g. ``Home``).

    Returns:
        Resolved URL suitable for a page served from ``docs/<slug>.html``.
    """
    if raw_href.startswith(("http://", "https://", "mailto:", "#")):
        return raw_href

    # Strip optional anchor fragment so we can inspect the base target
    base, _, frag = raw_href.partition("#")
    suffix = f"#{frag}" if frag else ""

    stem = base.removesuffix(".md")
    if stem in known_wiki_slugs:
        return f"./{stem}.html{suffix}"
    if stem.startswith("docs/wiki/") and stem.removeprefix("docs/wiki/") in known_wiki_slugs:
        return f"./{stem.removeprefix('docs/wiki/')}.html{suffix}"
    if base.endswith("BRAND.md"):
        return f"./Brand-Guidelines.html{suffix}"

    return raw_href


def render_inline_markdown(text: str, known_wiki_slugs: set[str]) -> str:
    """Render inline Markdown formatting (code, links, bold, italic) to safe HTML."""
    # Protect inline code spans first so characters inside backticks stay untouched
    code_tokens: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        idx = len(code_tokens)
        code_tokens.append(f"<code>{html.escape(match.group(1))}</code>")
        return f"\x00CODE{idx}\x00"

    escaped = re.sub(r"`([^`]+)`", _stash_code, text)
    escaped = html.escape(escaped, quote=False)

    # Links: [label](url)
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
    """Convert GitHub-Flavored Markdown documentation into clean semantic HTML.

    Supports headings, fenced code blocks, tables, blockquotes (including
    GitHub ``[!NOTE]`` / ``[!TIP]`` / ``[!WARNING]`` alerts), bullet/ordered
    lists, horizontal rules, and inline formatting.

    Args:
        md_text: Raw Markdown text.
        known_wiki_slugs: Set of Wiki page stems for internal link rewriting.

    Returns:
        Rendered HTML fragment.
    """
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

        # Fenced code block
        if stripped.startswith("```"):
            lang = stripped[3:].strip()
            code_lines: list[str] = []
            i += 1
            while i < total and not lines[i].strip().startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1  # consume closing fence
            cls = f' class="language-{html.escape(lang, quote=True)}"' if lang else ""
            out.append(f"<pre><code{cls}>{html.escape(chr(10).join(code_lines))}</code></pre>")
            continue

        # Horizontal rule
        if re.fullmatch(r"[-*_]{3,}", stripped):
            out.append("<hr>")
            i += 1
            continue

        # Heading
        heading_match = re.match(r"^(#{1,4})\s+(.*)$", stripped)
        if heading_match:
            level = len(heading_match.group(1))
            raw_title = heading_match.group(2).strip()
            anchor = slugify_heading(raw_title)
            rendered = render_inline_markdown(raw_title, known_wiki_slugs)
            out.append(f'<h{level} id="{anchor}">{rendered}</h{level}>')
            i += 1
            continue

        # Blockquote / GitHub Alert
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

        # Markdown Table
        if "|" in stripped and i + 1 < total and re.match(r"^\|?[\s:-]+\|", lines[i + 1].strip()):
            header_cells = [c.strip() for c in stripped.strip("|").split("|")]
            i += 2  # skip header + separator line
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

        # Unordered list
        if re.match(r"^[-*]\s+", stripped):
            items: list[str] = []
            while i < total and re.match(r"^[-*]\s+", lines[i].strip()):
                item_text = re.sub(r"^[-*]\s+", "", lines[i].strip())
                items.append(f"<li>{render_inline_markdown(item_text, known_wiki_slugs)}</li>")
                i += 1
            out.append(f"<ul>{''.join(items)}</ul>")
            continue

        # Ordered list
        if re.match(r"^\d+\.\s+", stripped):
            items = []
            while i < total and re.match(r"^\d+\.\s+", lines[i].strip()):
                item_text = re.sub(r"^\d+\.\s+", "", lines[i].strip())
                items.append(f"<li>{render_inline_markdown(item_text, known_wiki_slugs)}</li>")
                i += 1
            out.append(f"<ol>{''.join(items)}</ol>")
            continue

        # Paragraph (collect consecutive plain lines)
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
            if "pylotos.github.io/pylotos" in target:
                continue
            if target.endswith("BRAND.md"):
                current_items.append(
                    SidebarItem(
                        label=label,
                        href="./Brand-Guidelines.html",
                        slug="Brand-Guidelines",
                        external=False,
                    )
                )
                continue
            external = target.startswith(("http://", "https://"))
            href = target if external else rewrite_doc_href(target, known_wiki_slugs)
            slug = None if external else target.removesuffix(".md")
            current_items.append(SidebarItem(label=label, href=href, slug=slug, external=external))

    if current_items:
        groups.append((current_title, current_items))

    has_brand = any(
        item.slug == "Brand-Guidelines" for _, items in groups for item in items
    )
    if not has_brand:
        brand_item = SidebarItem(
            label="Brand Guidelines",
            href="./Brand-Guidelines.html",
            slug="Brand-Guidelines",
            external=False,
        )
        if groups:
            groups[-1][1].append(brand_item)
        else:
            groups.append(("Brand", [brand_item]))
    return groups


def render_head(title: str, description: str, root_prefix: str) -> str:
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
  <link rel="stylesheet" href="{root_prefix}style.css">
</head>"""


def render_navbar(root_prefix: str, active_nav: str) -> str:
    """Render the shared top navigation bar."""
    docs_cls = ' class="active"' if active_nav == "docs" else ""
    brand_cls = ' class="active"' if active_nav == "brand" else ""
    return f"""<header class="site-header">
  <div class="nav-inner">
    <a class="brand-link" href="{root_prefix}index.html" aria-label="PylotOS Home">
      <img src="{root_prefix}assets/brand/pylotos-lockup-dark.svg" alt="PylotOS">
    </a>
    <nav class="nav-links" aria-label="Primary Navigation">
      <a href="{root_prefix}index.html#features">Architecture</a>
      <a href="{root_prefix}index.html#boards">Boards</a>
      <a href="{root_prefix}docs/Home.html"{docs_cls}>Docs &amp; Tutorials</a>
      <a href="{root_prefix}docs/Brand-Guidelines.html"{brand_cls}>Brand Kit</a>
      <a class="btn btn-secondary btn-sm" href="https://github.com/PylotOS/pylotos" target="_blank" rel="noopener noreferrer">GitHub</a>
    </nav>
  </div>
</header>"""


def render_footer(root_prefix: str) -> str:
    """Render the shared site footer."""
    return f"""<footer class="site-footer">
  <div class="container">
    <div class="footer-inner">
      <div>
        <strong>PylotOS</strong> &mdash; Open-source ESP32 MicroPython OS &amp; Dual-OTA Kernel (MIT License).
      </div>
      <div class="nav-links">
        <a href="{root_prefix}docs/Getting-Started.html">Getting Started</a>
        <a href="{root_prefix}docs/Supported-Boards.html">Supported Boards</a>
        <a href="{root_prefix}docs/Brand-Guidelines.html">Brand Kit</a>
        <a href="https://github.com/PylotOS/pylotos" target="_blank" rel="noopener noreferrer">Repository</a>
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
            '<a href="./docs/Tutorial-First-Flash-Cardputer-ADV.html">Flash Guide &rarr;</a>'
            if board.board_id == "m5stack_cardputer_adv"
            else '<a href="./docs/Tutorial-First-Flash-Core2.html">Flash Guide &rarr;</a>'
            if board.board_id == "m5stack_core2"
            else '<a href="./docs/Supported-Boards.html">Board Spec &rarr;</a>'
        )
        rows_html.append(
            f'<tr data-chip="{html.escape(board.chip)}">'
            f"<td><code>{html.escape(board.board_id)}</code>{ref_html}</td>"
            f"<td>{html.escape(board.name)}</td>"
            f'<td><span class="chip-tag {chip_cls}">{html.escape(board.chip.upper())}</span></td>'
            f"<td>{board.flash_mib} MiB / {psram_str}</td>"
            f"<td><code>{html.escape(board.flash_offset)}</code></td>"
            f"<td>{guide_link}</td>"
            "</tr>"
        )

    s3_count = sum(1 for b in boards if b.chip == "esp32s3")
    esp32_count = sum(1 for b in boards if b.chip == "esp32")
    c6_count = sum(1 for b in boards if b.chip == "esp32c6")

    head = render_head(
        "PylotOS — Modular ESP32 MicroPython OS & Dual-OTA Kernel",
        "Open-source multi-board ESP32 MicroPython OS featuring a pure-C modular HAL, GitHub Releases Dual-OTA with rollback, and a cloud-free LAN dev bridge.",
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
        <span class="eyebrow">Open-Source · MIT License · ESP-IDF v5.5.2 + MicroPython v1.29</span>
        <h1>Fly <span class="accent-cyan">MicroPython</span> on ESP32 with a <span class="accent-gold">Pure-C Kernel</span>.</h1>
        <p class="hero-subtitle">
          <strong>PylotOS</strong> separates time-critical hardware drivers and anti-brick Dual-OTA firmware updates into a reusable pure-C HAL while giving you an effortless Python runtime across <strong>{len(boards)} M5Stack &amp; ESP32 boards</strong>.
        </p>
        <div class="hero-actions">
          <a class="btn btn-primary" href="./docs/Getting-Started.html">Get Started &rarr;</a>
          <a class="btn btn-gold" href="./docs/Tutorial-First-Flash-Cardputer-ADV.html">Cardputer ADV Guide</a>
          <a class="btn btn-secondary" href="./docs/Tutorial-First-Flash-Core2.html">Core2 Guide</a>
        </div>
        <div class="hero-stats">
          <span class="stat-pill"><strong>{len(boards)}</strong> CI-Verified Boards</span>
          <span class="stat-pill"><strong>ESP32 / S3 / C6</strong> Architectures</span>
          <span class="stat-pill"><strong>Zero</strong> Cloud Lock-In</span>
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
<span class="t-comment"># Outputs: *-full.bin (USB 0x0) + *-ota.bin (Dual-OTA)</span></pre>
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
          <p>Every Pull Request builds all {len(boards)} board targets in parallel on ESP-IDF v5.5.2, runs host pytest suites, and automatically syncs tutorials to Wiki and Pages.</p>
        </article>
      </div>
    </div>
  </section>

  <section id="boards" class="section" style="padding-top: 16px;">
    <div class="container">
      <div class="section-header">
        <span class="eyebrow">Hardware Portfolio</span>
        <h2 class="section-title">Supported Boards ({len(boards)} CI-Verified Profiles)</h2>
        <p class="section-lead">
          Generated automatically from <code>boards/*/board.json</code>. Filter by Espressif SoC family:
        </p>
      </div>

      <div class="filter-bar" role="group" aria-label="Filter boards by chip family">
        <button class="filter-btn active" type="button" data-filter="all">All ({len(boards)})</button>
        <button class="filter-btn" type="button" data-filter="esp32s3">ESP32-S3 ({s3_count})</button>
        <button class="filter-btn" type="button" data-filter="esp32">ESP32 ({esp32_count})</button>
        <button class="filter-btn" type="button" data-filter="esp32c6">ESP32-C6 RISC-V ({c6_count})</button>
      </div>

      <div class="table-wrap">
        <table id="boards-table">
          <thead>
            <tr>
              <th>Board ID</th>
              <th>Hardware Name</th>
              <th>SoC</th>
              <th>Flash / PSRAM</th>
              <th>USB Offset</th>
              <th>Documentation</th>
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
          <span class="eyebrow">Roadmap · Phase 5</span>
          <h2 class="section-title" style="margin-top: 12px;">Zero-Touch Web Flasher &amp; Embedded Boot Splashes</h2>
          <p class="section-lead" style="margin-bottom: 22px;">
            Soon you will be able to flash any supported M5Stack board directly from Chrome/Edge via WebSerial at <code>flash.pylotos.org</code> with client-side NVS Wi-Fi provisioning. Today you can already flash our CI binaries over USB-C in 60 seconds.
          </p>
          <div class="hero-actions" style="margin-bottom: 0;">
            <a class="btn btn-primary" href="./docs/Home.html">Browse Full Tutorials</a>
            <a class="btn btn-secondary" href="./docs/Brand-Guidelines.html">View Brand Kit &amp; Assets</a>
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

    active_nav = "brand" if slug == "Brand-Guidelines" else "docs"
    head = render_head(
        f"{title} — PylotOS Docs",
        f"PylotOS documentation: {title}. Modular ESP32 MicroPython OS and Dual-OTA kernel.",
        "../",
    )
    navbar = render_navbar("../", active_nav)
    footer = render_footer("../")

    return f"""{head}
<body>
{navbar}

<div class="docs-shell">
  <aside class="docs-sidebar" aria-label="Documentation Navigation">
    {"".join(sidebar_parts)}
  </aside>
  <article class="doc-article">
    {body_html}
  </article>
</div>

{footer}

<script>
(() => {{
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


def build_site(output_dir: Path) -> dict[str, int]:
    """Build the complete static PylotOS website into ``output_dir``.

    Args:
        output_dir: Destination directory for the static site artifacts.

    Returns:
        Summary dictionary with counts of rendered boards and documentation pages.
    """
    if output_dir.exists():
        shutil.rmtree(output_dir)
    docs_out = output_dir / "docs"
    brand_out = output_dir / "assets" / "brand"
    docs_out.mkdir(parents=True, exist_ok=True)
    brand_out.mkdir(parents=True, exist_ok=True)

    # 1. Copy Brand Kit assets & root favicons / manifest
    for asset in BRAND_DIR.iterdir():
        if asset.is_file():
            shutil.copy2(asset, brand_out / asset.name)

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

    # 2. Build Landing Page from boards/*/board.json
    boards = load_boards(BOARDS_DIR)
    (output_dir / "index.html").write_text(build_landing_page(boards), encoding="utf-8")

    # 3. Build Documentation Pages from docs/wiki/*.md + docs/assets/brand/BRAND.md
    wiki_files = sorted(p for p in WIKI_DIR.glob("*.md") if not p.name.startswith("_"))
    known_slugs = {p.stem for p in wiki_files} | {"Brand-Guidelines"}
    sidebar_groups = parse_sidebar(WIKI_DIR / "_Sidebar.md", known_slugs)

    doc_count = 0
    for md_path in wiki_files:
        raw_md = md_path.read_text(encoding="utf-8")
        title = extract_markdown_title(raw_md, md_path.stem)
        body_html = markdown_to_html(raw_md, known_slugs)
        page_html = build_doc_page(md_path.stem, title, body_html, sidebar_groups)
        (docs_out / f"{md_path.stem}.html").write_text(page_html, encoding="utf-8")
        doc_count += 1

    # Brand Guidelines doc page
    brand_md = (BRAND_DIR / "BRAND.md").read_text(encoding="utf-8")
    brand_hero = (
        '<div style="display:flex;flex-wrap:wrap;align-items:center;gap:24px;'
        'padding:20px;margin-bottom:24px;border-radius:14px;background:#0B1120;'
        'border:1px solid #334155;">'
        '<img src="../assets/brand/pylotos-mark.svg" alt="PylotOS Mark" width="96" height="96">'
        '<img src="../assets/brand/pylotos-lockup-dark.svg" alt="PylotOS Lockup" height="64">'
        "</div>"
    )
    brand_body = brand_hero + markdown_to_html(brand_md, known_slugs)
    (docs_out / "Brand-Guidelines.html").write_text(
        build_doc_page("Brand-Guidelines", "Brand Guidelines", brand_body, sidebar_groups),
        encoding="utf-8",
    )
    doc_count += 1

    # Convenience /docs/index.html redirecting to Home.html
    (docs_out / "index.html").write_text(
        '<!doctype html><meta charset="utf-8">'
        '<meta http-equiv="refresh" content="0; url=./Home.html">'
        '<link rel="canonical" href="./Home.html">',
        encoding="utf-8",
    )

    return {"boards": len(boards), "docs": doc_count}


def main() -> int:
    """CLI entrypoint for building the PylotOS static site."""
    parser = argparse.ArgumentParser(description="Build the PylotOS GitHub Pages static site.")
    parser.add_argument(
        "--out",
        type=Path,
        default=REPO_ROOT / "_site",
        help="Destination directory for generated HTML/CSS/asset files (default: _site).",
    )
    args = parser.parse_args()
    summary = build_site(args.out.resolve())
    print(
        f"Built PylotOS site in {args.out}: "
        f"{summary['boards']} boards, {summary['docs']} documentation pages."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
