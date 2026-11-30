#!/usr/bin/env python3
"""Generate pre-gzipped C ROM assets (`cmodules/sys_web/webui_assets.h`) for the native C WebServer.

Produces a compact, self-contained, zero-CDN responsive PylotOS 2B-2 Web Dashboard SPA
that adapts automatically across Desktop, Tablet, and Mobile viewports and talks to
`/api/ui/state` + `/api/ui/event` served directly from Core 0 (or `:8266`).
"""

from __future__ import annotations

import gzip
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_HEADER = REPO_ROOT / "cmodules" / "sys_web" / "webui_assets.h"

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#0B1120"/>'
    '<path d="M6 26l14 4-4 10-10-4zM58 26l-14 4 4 10 10-4z" fill="#F59E0B"/>'
    '<rect x="18" y="16" width="28" height="32" rx="7" fill="#1E293B" stroke="#334155" stroke-width="2"/>'
    '<rect x="22" y="23" width="20" height="8" rx="4" fill="#38BDF8"/>'
    '<path d="M26 39c3 3 9 3 12 0" fill="none" stroke="#F8FAFC" stroke-width="2.5" stroke-linecap="round"/>'
    '<rect x="23" y="48" width="4" height="6" rx="1" fill="#F59E0B"/>'
    '<rect x="30" y="48" width="4" height="6" rx="1" fill="#F59E0B"/>'
    '<rect x="37" y="48" width="4" height="6" rx="1" fill="#F59E0B"/>'
    "</svg>"
)

INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0B1120">
<title>PylotOS Dashboard</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<style>
:root{--bg:#0B1120;--bg2:#0F172A;--sf:#1E293B;--bd:#334155;--cy:#38BDF8;--go:#F59E0B;--gh:#FBBF24;--wh:#F8FAFC;--tx:#CBD5E1;--mu:#94A3B8;--ok:#10B981;--er:#EF4444;--r:12px}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:var(--bg);color:var(--tx);font:15px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;min-height:100vh;padding-bottom:72px}
header{position:sticky;top:0;z-index:20;background:rgba(11,17,32,.9);backdrop-filter:blur(10px);border-bottom:1px solid var(--bd);padding:12px 16px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.brand{display:flex;align-items:center;gap:10px;min-width:0}
.brand h1{margin:0;font-size:1.05rem;color:var(--wh);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sub{font-size:.76rem;color:var(--mu)}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:.75rem;font-weight:700;background:var(--sf);border:1px solid var(--bd);color:var(--cy);white-space:nowrap}
.pill.ok{color:var(--ok);border-color:rgba(16,185,129,.45)}.pill.warn{color:var(--gh);border-color:rgba(245,158,11,.45)}.pill.err{color:var(--er);border-color:rgba(239,68,68,.45)}
.dot{width:8px;height:8px;border-radius:50%;background:currentColor}
main{max-width:1120px;margin:0 auto;padding:16px}
.tabs{display:flex;gap:8px;overflow-x:auto;padding-bottom:12px;margin-bottom:4px}
.tab{border:1px solid var(--bd);background:var(--bg2);color:var(--tx);padding:8px 14px;border-radius:10px;font-weight:600;cursor:pointer;white-space:nowrap}
.tab.active{background:rgba(56,189,248,.16);border-color:var(--cy);color:var(--wh)}
.stack{display:flex;flex-direction:column;gap:12px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(var(--cols,2),minmax(0,1fr))}
.row{display:flex;gap:10px;flex-wrap:wrap;align-items:center}
.row>*{flex:1 1 140px}
.card{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r);padding:14px}
.card.ac-cyan{border-top:2px solid var(--cy)}.card.ac-gold{border-top:2px solid var(--go)}.card.ac-green{border-top:2px solid var(--ok)}.card.ac-red{border-top:2px solid var(--er)}
.ctitle{font-size:.78rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mu);font-weight:700;margin:0 0 10px}
.mval{font-size:1.9rem;font-weight:800;color:var(--wh);line-height:1.15;display:flex;align-items:baseline;gap:6px}
.munit{font-size:.9rem;color:var(--cy);font-weight:600}
.mtrend{font-size:.8rem;color:var(--gh);margin-top:4px}
.kv{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:7px 0;border-bottom:1px solid rgba(51,65,85,.5)}
.kv:last-child{border-bottom:0}.kv-k{color:var(--mu);font-size:.88rem}.kv-v{color:var(--wh);font-weight:600;font-family:ui-monospace,Consolas,monospace}
.ctrl{display:flex;flex-direction:column;gap:6px;padding:4px 0}
.ctrl-top{display:flex;justify-content:space-between;align-items:center;gap:12px}
.ctrl-lbl{font-weight:600;color:var(--wh);font-size:.92rem}
.btn{border:1px solid var(--bd);background:var(--bg2);color:var(--wh);padding:10px 16px;border-radius:10px;font-weight:700;cursor:pointer;min-height:42px;font-size:.92rem;transition:transform .1s,border-color .15s}
.btn:active{transform:scale(.98)}.btn.primary{background:linear-gradient(135deg,var(--cy),#0284C7);color:#06101F;border-color:transparent}.btn.danger{background:rgba(239,68,68,.18);border-color:var(--er);color:#FCA5A5}
.sw{position:relative;width:52px;height:30px;border-radius:999px;background:var(--bg2);border:1px solid var(--bd);cursor:pointer;transition:.15s;flex:0 0 auto}
.sw::after{content:"";position:absolute;top:3px;left:3px;width:22px;height:22px;border-radius:50%;background:var(--mu);transition:.15s}
.sw.on{background:rgba(56,189,248,.28);border-color:var(--cy)}.sw.on::after{left:25px;background:var(--cy)}
input[type=range]{width:100%;accent-color:var(--cy);height:28px;cursor:pointer}
input[type=text],input[type=password],input[type=number],select{width:100%;background:var(--bg2);color:var(--wh);border:1px solid var(--bd);border-radius:8px;padding:9px 11px;font-size:.95rem;min-height:42px}
.pbar{height:10px;background:var(--bg2);border:1px solid var(--bd);border-radius:999px;overflow:hidden}
.pfill{height:100%;background:var(--cy);transition:width .2s}
.gauge{display:flex;flex-direction:column;align-items:center;gap:2px}
.spark svg{width:100%;height:56px;display:block}
.div{display:flex;align-items:center;gap:8px;color:var(--mu);font-size:.76rem;text-transform:uppercase;letter-spacing:.06em;margin:4px 0}
.div::before,.div::after{content:"";flex:1;height:1px;background:var(--bd)}
.toast{position:fixed;left:50%;bottom:74px;transform:translateX(-50%);background:var(--bg2);color:var(--gh);border:1px solid var(--go);padding:9px 16px;border-radius:999px;font-weight:700;z-index:40;box-shadow:0 8px 24px rgba(0,0,0,.45)}
.empty{text-align:center;padding:36px 16px;color:var(--mu);background:var(--sf);border:1px dashed var(--bd);border-radius:var(--r)}
@media(max-width:760px){.grid{grid-template-columns:1fr}.tabs{position:fixed;left:0;right:0;bottom:0;margin:0;padding:8px 10px calc(8px + env(safe-area-inset-bottom));background:rgba(11,17,32,.96);border-top:1px solid var(--bd);z-index:30}.tab{flex:1 0 auto;text-align:center}}
@media(min-width:761px)and(max-width:1024px){.grid{grid-template-columns:repeat(min(var(--cols,2),2),minmax(0,1fr))}}
</style>
</head>
<body>
<header>
  <div class="brand">
    <img src="/favicon.svg" width="28" height="28" alt="PylotOS">
    <div><h1 id="t">PylotOS</h1><div id="sub" class="sub">Connecting...</div></div>
  </div>
  <span id="st" class="pill"><span class="dot"></span><span id="stx">LIVE</span></span>
</header>
<main>
  <nav id="tabs" class="tabs" style="display:none"></nav>
  <section id="root" class="stack"><div class="empty">Loading PylotOS dashboard...</div></section>
</main>
<div id="toast" class="toast" style="display:none"></div>
<script>
(function(){
"use strict";
const $=id=>document.getElementById(id);
const AC={cyan:"#38BDF8",gold:"#F59E0B",green:"#10B981",red:"#EF4444",white:"#F8FAFC",muted:"#94A3B8"};
let rev=-1,model=null,busy=false,timer=null,activeTab=0;
function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c])}
function tone(t){return t==="ok"?"ok":t==="warn"?"warn":t==="err"?"err":""}
function col(a){return AC[a]||AC.cyan}
async function sendEvt(id,type,value){
  try{
    const r=await fetch("/api/ui/event",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({id,type,value})});
    if(r.ok){rev=-1;poll();}
  }catch(_e){}
}
function renderNode(n){
  if(!n||typeof n!=="object")return "";
  const k=n.type,id=esc(n.id||""),ac=n.accent||"cyan",c=col(ac);
  if(k==="grid")return '<div class="grid" style="--cols:'+Math.max(1,n.cols||2)+'">'+(n.children||[]).map(renderNode).join("")+"</div>";
  if(k==="row")return '<div class="row">'+(n.children||[]).map(renderNode).join("")+"</div>";
  if(k==="col")return '<div class="stack">'+(n.children||[]).map(renderNode).join("")+"</div>";
  if(k==="card")return '<div class="card'+(n.accent?" ac-"+esc(n.accent):"")+'">'+(n.title?'<div class="ctitle">'+esc(n.title)+"</div>":"")+'<div class="stack">'+(n.children||[]).map(renderNode).join("")+"</div></div>";
  if(k==="divider")return '<div class="div">'+esc(n.label||"")+"</div>";
  if(k==="metric")return '<div class="card ac-'+esc(ac)+'"><div class="ctitle">'+esc(n.label)+'</div><div class="mval">'+esc(n.value)+'<span class="munit">'+esc(n.unit||"")+'</span></div>'+(n.trend?'<div class="mtrend">'+esc(n.trend)+"</div>":"")+"</div>";
  if(k==="gauge"){
    const mn=Number(n.min||0),mx=Number(n.max||100),v=Number(n.value||0);
    const pct=Math.max(0,Math.min(1,(mx===mn?0:(v-mn)/(mx-mn))));
    const dash=Math.round(pct*126);
    return '<div class="card gauge ac-'+esc(ac)+'"><div class="ctitle">'+esc(n.label)+'</div><svg width="120" height="72" viewBox="0 0 120 72"><path d="M16 62 A44 44 0 0 1 104 62" fill="none" stroke="#334155" stroke-width="10" stroke-linecap="round"/><path d="M16 62 A44 44 0 0 1 104 62" fill="none" stroke="'+c+'" stroke-width="10" stroke-linecap="round" stroke-dasharray="'+dash+' 140"/></svg><div class="mval" style="font-size:1.35rem;margin-top:-18px">'+esc(n.value)+'<span class="munit">'+esc(n.unit||"")+"</span></div></div>";
  }
  if(k==="progress"){
    const pct=Math.max(0,Math.min(100,Math.round(100*(Number(n.value||0))/(Number(n.max||100)||1))));
    return '<div class="ctrl"><div class="ctrl-top"><span class="ctrl-lbl">'+esc(n.label)+'</span><span class="sub">'+pct+'%</span></div><div class="pbar"><div class="pfill" style="width:'+pct+'%;background:'+c+'"></div></div></div>';
  }
  if(k==="sparkline"){
    const pts=Array.isArray(n.data)?n.data.map(Number).filter(Number.isFinite):[];
    const mn=pts.length?Math.min(...pts):0,mx=pts.length?Math.max(...pts):1,sp=(mx-mn)||1;
    const d=pts.map((v,i)=>(i? "L":"M")+((pts.length>1?i/(pts.length-1):0.5)*200).toFixed(1)+","+(52-((v-mn)/sp)*44).toFixed(1)).join(" ");
    const last=pts.length?pts[pts.length-1]:"--";
    return '<div class="card spark"><div class="ctrl-top"><span class="ctitle" style="margin:0">'+esc(n.label)+'</span><span class="kv-v" style="color:'+c+'">'+esc(last)+" "+esc(n.unit||"")+'</span></div><svg viewBox="0 0 200 56" preserveAspectRatio="none"><path d="'+d+'" fill="none" stroke="'+c+'" stroke-width="2.5" stroke-linejoin="round"/></svg></div>';
  }
  if(k==="badge")return '<div class="kv"><span class="kv-k">'+esc(n.label)+'</span><span class="pill '+tone(n.tone)+'"><span class="dot"></span>'+esc(n.text)+"</span></div>";
  if(k==="kv")return '<div class="kv"><span class="kv-k">'+esc(n.label)+'</span><span class="kv-v">'+esc(n.value)+"</span></div>";
  if(k==="button")return '<button type="button" class="btn '+esc(n.variant||"primary")+'" data-act="click" data-id="'+id+'">'+esc(n.label)+"</button>";
  if(k==="switch")return '<div class="ctrl-top"><span class="ctrl-lbl">'+esc(n.label)+'</span><button type="button" class="sw'+(n.value?" on":"")+'" data-act="toggle" data-id="'+id+'" data-val="'+(n.value?0:1)+'" aria-pressed="'+(n.value?"true":"false")+'"></button></div>';
  if(k==="slider")return '<div class="ctrl"><div class="ctrl-top"><span class="ctrl-lbl">'+esc(n.label)+'</span><span class="kv-v" id="v_'+id+'">'+esc(n.value)+esc(n.unit||"")+'</span></div><input type="range" min="'+esc(n.min??0)+'" max="'+esc(n.max??100)+'" step="'+esc(n.step??1)+'" value="'+esc(n.value??0)+'" data-act="slider" data-id="'+id+'" data-unit="'+esc(n.unit||"")+'"></div>';
  if(k==="select"){
    const opts=(n.options||[]).map(o=>'<option value="'+esc(o)+'"'+(String(o)===String(n.value)?" selected":"")+">"+esc(o)+"</option>").join("");
    return '<div class="ctrl"><span class="ctrl-lbl">'+esc(n.label)+'</span><select data-act="change" data-id="'+id+'">'+opts+"</select></div>";
  }
  if(k==="number")return '<div class="ctrl"><span class="ctrl-lbl">'+esc(n.label)+'</span><input type="number" min="'+esc(n.min??0)+'" max="'+esc(n.max??100)+'" step="'+esc(n.step??1)+'" value="'+esc(n.value??0)+'" data-act="number" data-id="'+id+'"></div>';
  if(k==="text")return '<div class="ctrl"><span class="ctrl-lbl">'+esc(n.label)+'</span><input type="'+(n.password?"password":"text")+'" value="'+esc(n.value||"")+'" placeholder="'+esc(n.placeholder||"")+'" data-act="text" data-id="'+id+'"></div>';
  if(k==="list")return '<div class="stack">'+(n.items||[]).map((it,i)=>'<button type="button" class="btn" style="display:flex;justify-content:space-between" data-act="select" data-id="'+id+'" data-val="'+i+'"><span>'+esc(it.label||it)+'</span><span class="sub">'+esc(it.value||"")+"</span></button>").join("")+"</div>";
  return "";
}
function render(m){
  model=m;
  $("t").textContent=m.title||"PylotOS";
  const b=m.board||{};
  $("sub").textContent=[b.hostname||b.board_id||"ESP32",b.chip||"",b.display||""].filter(Boolean).join(" · ");
  const sc=Array.isArray(m.screens)?m.screens:[];
  if(typeof m.active_screen==="number")activeTab=m.active_screen;
  if(activeTab>=sc.length)activeTab=0;
  const tb=$("tabs");
  if(sc.length>1){
    tb.style.display="flex";
    tb.innerHTML=sc.map((s,i)=>'<button type="button" class="tab'+(i===activeTab?" active":"")+'" data-tab="'+i+'">'+esc(s.title||("Tab "+(i+1)))+"</button>").join("");
    tb.querySelectorAll("[data-tab]").forEach(el=>el.onclick=()=>{activeTab=Number(el.dataset.tab);sendEvt("__screen__","screen",activeTab);render(model);});
  }else tb.style.display="none";
  const cur=sc[activeTab];
  $("root").innerHTML=cur&&cur.children?cur.children.map(renderNode).join(""):'<div class="empty">No active UI widgets.</div>';
  $("root").querySelectorAll("[data-act]").forEach(el=>{
    const act=el.dataset.act,id=el.dataset.id;
    if(act==="click")el.onclick=()=>sendEvt(id,"click",true);
    else if(act==="toggle")el.onclick=()=>sendEvt(id,"change",el.dataset.val==="1");
    else if(act==="select")el.onclick=()=>sendEvt(id,"select",Number(el.dataset.val));
    else if(act==="slider"){
      el.oninput=()=>{const v=$("v_"+id);if(v)v.textContent=el.value+(el.dataset.unit||"");};
      el.onchange=()=>sendEvt(id,"change",Number(el.value));
    }else if(act==="number")el.onchange=()=>sendEvt(id,"change",Number(el.value));
    else if(act==="change"||act==="text")el.onchange=()=>sendEvt(id,"change",el.value);
  });
  const ts=$("toast");
  if(m.toast){ts.textContent=m.toast;ts.style.display="block";}else ts.style.display="none";
}
async function poll(){
  if(busy)return;busy=true;
  try{
    const r=await fetch("/api/ui/state"+(rev>=0?"?since="+rev:""),{cache:"no-store"});
    if(r.status===200){
      const d=await r.json();
      rev=typeof d.rev==="number"?d.rev:Number(r.headers.get("X-Pylot-UI-Rev")||0);
      render(d);
    }
    $("st").className="pill ok";$("stx").textContent="LIVE";
  }catch(_e){
    $("st").className="pill err";$("stx").textContent="OFFLINE";
  }finally{
    busy=false;clearTimeout(timer);timer=setTimeout(poll,1000);
  }
}
poll();
})();
</script>
</body>
</html>
"""


def _format_c_array(name: str, data: bytes) -> str:
    lines = [f"static const uint8_t {name}[{len(data)}] = {{"]
    for i in range(0, len(data), 16):
        chunk = ", ".join(f"0x{b:02x}" for b in data[i : i + 16])
        lines.append(f"    {chunk},")
    lines.append("};")
    return "\n".join(lines)


def generate_header(out_path: Path = OUT_HEADER) -> tuple[int, int]:
    """Compress the Web SPA and write `cmodules/sys_web/webui_assets.h`."""
    gz_html = gzip.compress(INDEX_HTML.encode("utf-8"), compresslevel=9, mtime=0)
    svg_bytes = FAVICON_SVG.encode("utf-8")
    header = "\n".join(
        [
            "/* Auto-generated by tools/gen_webui_asset.py — do not edit manually. */",
            "#pragma once",
            "#include <stddef.h>",
            "#include <stdint.h>",
            "",
            f"/* Uncompressed HTML: {len(INDEX_HTML.encode('utf-8'))} bytes, gzip: {len(gz_html)} bytes */",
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
