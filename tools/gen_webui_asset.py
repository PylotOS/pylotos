#!/usr/bin/env python3
"""Generate pre-gzipped C ROM assets (`cmodules/sys_web/webui_assets.h`) for the native C WebServer.

Embeds the canonical shared `libs/pylotos-sdk/web/ui_renderer.js` renderer (supporting
ThemeManager CSS tokens, Screen(icon=...) SVG tab badges, and leveled NotificationManager
banners) into a single zero-CDN responsive SPA gzipped into flash ROM.
"""

from __future__ import annotations

import gzip
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_HEADER = REPO_ROOT / "cmodules" / "sys_web" / "webui_assets.h"
SDK_RENDERER_JS = REPO_ROOT / "libs" / "pylotos-sdk" / "web" / "ui_renderer.js"

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#0B1120"/>'
    '<path d="M6 26l14 4-4 10-10-4zm52 0l-14 4 4 10 10-4zM23 48h4v6h-4zm7 0h4v6h-4zm7 0h4v6h-4z" fill="#F59E0B"/>'
    '<rect x="18" y="16" width="28" height="32" rx="7" fill="#1E293B" stroke="#334155" stroke-width="2"/>'
    '<rect x="22" y="23" width="20" height="8" rx="4" fill="#38BDF8"/>'
    '<path d="M26 39c3 3 9 3 12 0" fill="none" stroke="#F8FAFC" stroke-width="2.5" stroke-linecap="round"/>'
    "</svg>"
)

_HTML_HEAD = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
    '<meta name="theme-color" content="#0B1120"><title>PylotOS Dashboard</title>'
    '<link rel="icon" type="image/svg+xml" href="/favicon.svg"><style>'
    ":root{--pui-bg:#0B1120;--pui-bar:#0F172A;--pui-surface:#1E293B;--pui-border:#334155;"
    "--pui-accent:#38BDF8;--pui-focus:#F59E0B;--pui-title:#F8FAFC;--pui-text:#CBD5E1;"
    "--pui-muted:#94A3B8;--ok:#10B981;--er:#EF4444;--r:12px}"
    "*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}"
    "body{margin:0;background:var(--pui-bg);color:var(--pui-text);font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;min-height:100vh;padding-bottom:72px}"
    "header,.pui-hdr,.pui-kv,.pui-ctrl-top{display:flex;justify-content:space-between;align-items:center;gap:12px}"
    "header{position:sticky;top:0;z-index:20;background:var(--pui-bar);border-bottom:1px solid var(--pui-border);padding:12px 16px}"
    ".brand{display:flex;align-items:center;gap:10px;min-width:0}"
    ".brand h1{margin:0;font-size:1.05rem;color:var(--pui-title);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
    ".pui-pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:.75rem;font-weight:700;background:var(--pui-surface);border:1px solid var(--pui-border);color:var(--pui-accent);white-space:nowrap}"
    ".pui-pill.ok{color:var(--ok);border-color:rgba(16,185,129,.45)}.pui-pill.err{color:var(--er);border-color:rgba(239,68,68,.45)}"
    ".dot{width:8px;height:8px;border-radius:50%;background:currentColor}"
    "main{max-width:1120px;margin:0 auto;padding:16px}"
    ".pui-shell{background:var(--pui-bg);color:var(--pui-text)}.pui-hdr{margin-bottom:12px}"
    ".pui-title{font-size:1.15rem;font-weight:800;color:var(--pui-title)}.pui-sub{font-size:.78rem;color:var(--pui-muted)}"
    ".pui-tabs{display:flex;gap:8px;overflow-x:auto;padding-bottom:12px;margin-bottom:4px}"
    ".pui-tab{border:1px solid var(--pui-border);background:var(--pui-bar);color:var(--pui-text);padding:8px 14px;border-radius:10px;font-weight:600;cursor:pointer;white-space:nowrap;display:inline-flex;align-items:center}"
    ".pui-tab.active{background:rgba(56,189,248,.16);border-color:var(--pui-accent);color:var(--pui-title)}"
    ".pui-stack,.pui-ctrl,.pui-gauge{display:flex;flex-direction:column}"
    ".pui-stack{gap:12px}.pui-ctrl{gap:6px;padding:4px 0}.pui-gauge{align-items:center;gap:2px}"
    ".pui-grid{display:grid;gap:12px;grid-template-columns:repeat(var(--pui-cols,2),minmax(0,1fr))}"
    ".pui-row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}.pui-row>*{flex:1 1 140px}"
    ".pui-card{background:var(--pui-surface);border:1px solid var(--pui-border);border-radius:var(--r);padding:14px}"
    ".pui-ctitle{font-size:.78rem;text-transform:uppercase;letter-spacing:.06em;color:var(--pui-muted);font-weight:700;margin:0 0 10px}"
    ".pui-mval{font-size:1.9rem;font-weight:800;color:var(--pui-title);line-height:1.15;display:flex;align-items:baseline;gap:6px}"
    ".pui-munit{font-size:.9rem;color:var(--pui-accent);font-weight:600}.pui-mtrend{font-size:.8rem;color:var(--pui-focus);margin-top:4px}"
    ".pui-kv{padding:7px 0;border-bottom:1px solid rgba(51,65,85,.35)}.pui-kv:last-child{border-bottom:0}"
    ".pui-kv-k{color:var(--pui-muted);font-size:.88rem}.pui-kv-v{color:var(--pui-title);font-weight:600;font-family:ui-monospace,Consolas,monospace}"
    ".pui-lbl{font-weight:600;color:var(--pui-title);font-size:.92rem}"
    ".pui-btn{border:1px solid var(--pui-border);background:var(--pui-bar);color:var(--pui-title);padding:10px 16px;border-radius:10px;font-weight:700;cursor:pointer;min-height:42px;font-size:.92rem}"
    ".pui-btn-primary{background:linear-gradient(135deg,var(--pui-accent),#0284C7);color:#06101F;border-color:transparent}"
    ".pui-btn-danger{background:rgba(239,68,68,.18);border-color:var(--er);color:#FCA5A5}"
    ".pui-sw{position:relative;width:52px;height:30px;border-radius:999px;background:var(--pui-bar);border:1px solid var(--pui-border);cursor:pointer;flex:0 0 auto}"
    '.pui-sw::after{content:"";position:absolute;top:3px;left:3px;width:22px;height:22px;border-radius:50%;background:var(--pui-muted);transition:.15s}'
    ".pui-sw.on{background:rgba(56,189,248,.28);border-color:var(--pui-accent)}.pui-sw.on::after{left:25px;background:var(--pui-accent)}"
    "input[type=range]{width:100%;accent-color:var(--pui-accent);height:28px;cursor:pointer}"
    "input[type=text],input[type=password],input[type=number],select{width:100%;background:var(--pui-bar);color:var(--pui-title);border:1px solid var(--pui-border);border-radius:8px;padding:9px 11px;font-size:.95rem;min-height:42px}"
    ".pui-pbar{height:10px;background:var(--pui-bar);border:1px solid var(--pui-border);border-radius:999px;overflow:hidden}"
    ".pui-pfill{height:100%;background:var(--pui-accent);transition:width .2s}"
    ".pui-div{display:flex;align-items:center;gap:8px;color:var(--pui-muted);font-size:.76rem;text-transform:uppercase;letter-spacing:.06em;margin:4px 0}"
    '.pui-div::before,.pui-div::after{content:"";flex:1;height:1px;background:var(--pui-border)}'
    ".pui-toast{position:fixed;left:50%;bottom:74px;transform:translateX(-50%);background:var(--pui-bar);border:1px solid var(--pui-focus);padding:9px 16px;border-radius:999px;font-weight:700;z-index:40;box-shadow:0 8px 24px rgba(0,0,0,.45)}"
    ".pui-empty{text-align:center;padding:36px 16px;color:var(--pui-muted);background:var(--pui-surface);border:1px dashed var(--pui-border);border-radius:var(--r)}"
    "@media(max-width:760px){.pui-grid{grid-template-columns:1fr}.pui-tabs{position:fixed;left:0;right:0;bottom:0;margin:0;padding:8px 10px calc(8px + env(safe-area-inset-bottom));background:var(--pui-bar);border-top:1px solid var(--pui-border);z-index:30}.pui-tab{flex:1 0 auto;justify-content:center}}"
    "@media(min-width:761px)and(max-width:1024px){.pui-grid{grid-template-columns:repeat(min(var(--pui-cols,2),2),minmax(0,1fr))}}"
    "</style></head><body>"
    '<header><div class="brand"><img src="/favicon.svg" width="28" height="28" alt="PylotOS">'
    '<div><h1 id="t">PylotOS</h1><div id="sub" class="pui-sub">Connecting...</div></div></div>'
    '<span id="st" class="pui-pill"><span class="dot"></span><span id="stx">LIVE</span></span></header>'
    '<main id="host"><div class="pui-empty">Loading PylotOS dashboard...</div></main><script>\n'
)

_HTML_BOOT_JS = (
    '\n;(function(){"use strict";'
    "const $=id=>document.getElementById(id);let rev=-1,busy=0,tm=0;"
    'function sync(m){const r=document.documentElement.style,R=window.PylotUIRenderer,tok=(m&&m.theme_tokens)||(R&&R.THEMES&&R.THEMES[m&&m.theme||"dark"]);if(tok)for(const k of Object.keys(tok))r.setProperty("--pui-"+k,tok[k]);}'
    'async function send(ev){try{const r=await fetch("/api/ui/event",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(ev)});if(r.ok){rev=-1;poll();}}catch(_){}}'
    'function ren(m){sync(m);$("t").textContent=(m&&m.title)||"PylotOS";const b=(m&&m.board)||{};$("sub").textContent=[b.hostname||b.board_id||"ESP32",b.chip||"",b.display||""].filter(Boolean).join(" · ");window.PylotUIRenderer.mount($("host"),m,send);}'
    'async function poll(){if(busy)return;busy=1;try{const r=await fetch("/api/ui/state"+(rev>=0?"?since="+rev:""),{cache:"no-store"});if(r.status===200){const d=await r.json();rev=typeof d.rev==="number"?d.rev:Number(r.headers.get("X-Pylot-UI-Rev")||0);ren(d);}$("st").className="pui-pill ok";$("stx").textContent="LIVE";}catch(_){$("st").className="pui-pill err";$("stx").textContent="OFFLINE";}finally{busy=0;clearTimeout(tm);tm=setTimeout(poll,1e3);}}'
    "poll();})();</script></body></html>"
)


def _minify_js(src: str) -> str:
    """Safe zero-dependency line-level JS minifier preserving newlines for ASI safety."""
    out: list[str] = []
    in_block = False
    for raw_line in src.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if in_block:
            if "*/" in line:
                in_block = False
            continue
        if line.startswith("//"):
            continue
        if line.startswith("/*"):
            if "*/" not in line:
                in_block = True
            continue
        out.append(line)
    return "\n".join(out)


def build_index_html(renderer_path: Path = SDK_RENDERER_JS) -> str:
    """Assemble the complete zero-CDN Web Dashboard SPA embedding `ui_renderer.js`."""
    if not renderer_path.is_file():
        raise FileNotFoundError(f"Canonical SDK ui_renderer.js not found: {renderer_path}")
    renderer_src = _minify_js(renderer_path.read_text(encoding="utf-8"))
    return _HTML_HEAD + renderer_src + _HTML_BOOT_JS


def _format_c_array(name: str, data: bytes) -> str:
    lines = [f"static const uint8_t {name}[{len(data)}] = {{"]
    for i in range(0, len(data), 16):
        chunk = ", ".join(f"0x{b:02x}" for b in data[i : i + 16])
        lines.append(f"    {chunk},")
    lines.append("};")
    return "\n".join(lines)


def generate_header(
    out_path: Path = OUT_HEADER,
    renderer_path: Path = SDK_RENDERER_JS,
) -> tuple[int, int]:
    """Compress the unified Web SPA and write `cmodules/sys_web/webui_assets.h`."""
    index_html = build_index_html(renderer_path)
    gz_html = gzip.compress(index_html.encode("utf-8"), compresslevel=9, mtime=0)
    svg_bytes = FAVICON_SVG.encode("utf-8")
    header = "\n".join(
        [
            "/* Auto-generated by tools/gen_webui_asset.py from libs/pylotos-sdk/web/ui_renderer.js — do not edit manually. */",
            "#pragma once",
            "#include <stddef.h>",
            "#include <stdint.h>",
            "",
            f"/* Uncompressed HTML: {len(index_html.encode('utf-8'))} bytes, gzip: {len(gz_html)} bytes */",
            _format_c_array("PYLOT_WEBUI_INDEX_GZ", gz_html),
            f"static const size_t PYLOT_WEBUI_INDEX_GZ_LEN = {len(gz_html)}u;",
            "",
            _format_c_array("PYLOT_WEBUI_FAVICON_SVG", svg_bytes),
            f"static const size_t PYLOT_WEBUI_FAVICON_SVG_LEN = {len(svg_bytes)}u;",
            "",
        ]
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header, encoding="utf-8")
    return len(gz_html), len(svg_bytes)


if __name__ == "__main__":
    gz_len, svg_len = generate_header()
    print(f"Generated {OUT_HEADER} (index.html.gz={gz_len} B, favicon.svg={svg_len} B)")
