#!/usr/bin/env python3
"""Generate pre-gzipped C ROM asset (`cmodules/sys_web/admin_assets.h`) for the Core 0 `:8080`/`:8443` Admin Server.

Produces a compact, zero-CDN, responsive PylotOS 2B-2 Device Control Center SPA
covering all 7 unified admin modules with pure-JS SHA-256 challenge-response auth
(so login works securely over plain LAN HTTP `:8080`, Rescue AP `192.168.4.1:8080`,
AND HTTPS `:8443`), Wi-Fi scanning, Static IPv4, Let's Encrypt ACME / PEM upload,
Native C SSHv2 configuration, Dual-OTA drag-and-drop firmware upload, and JSON Backup.
"""

from __future__ import annotations

import gzip
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
OUT_HEADER = REPO_ROOT / "cmodules" / "sys_web" / "admin_assets.h"

ADMIN_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0B1120">
<title>PylotOS Control Center</title>
<link rel="icon" type="image/svg+xml" href="/favicon.svg">
<style>
:root{--bg:#0B1120;--bg2:#0F172A;--sf:#1E293B;--bd:#334155;--cy:#38BDF8;--go:#F59E0B;--gh:#FBBF24;--wh:#F8FAFC;--tx:#CBD5E1;--mu:#94A3B8;--ok:#10B981;--er:#EF4444;--r:12px}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;min-height:100vh}
header{position:sticky;top:0;z-index:20;background:rgba(11,17,32,.92);backdrop-filter:blur(10px);border-bottom:1px solid var(--bd);padding:10px 16px;display:flex;align-items:center;justify-content:space-between;gap:12px}
.brand{display:flex;align-items:center;gap:10px;min-width:0}
.brand h1{margin:0;font-size:1rem;color:var(--wh);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sub{font-size:.76rem;color:var(--mu)}
.pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:.74rem;font-weight:700;background:var(--sf);border:1px solid var(--bd);color:var(--cy)}
.pill.ok{color:var(--ok);border-color:rgba(16,185,129,.45)}.pill.warn{color:var(--gh);border-color:rgba(245,158,11,.45)}.pill.err{color:var(--er);border-color:rgba(239,68,68,.45)}
.shell{display:grid;grid-template-columns:220px minmax(0,1fr);min-height:calc(100vh - 54px)}
aside{background:var(--bg2);border-right:1px solid var(--bd);padding:12px;display:flex;flex-direction:column;gap:6px}
.navbtn{width:100%;text-align:left;background:transparent;border:1px solid transparent;color:var(--tx);padding:9px 12px;border-radius:9px;font-weight:600;cursor:pointer;font-size:.88rem}
.navbtn:hover{background:rgba(56,189,248,.08)}.navbtn.active{background:rgba(56,189,248,.16);border-color:var(--cy);color:var(--wh)}
main{padding:18px;max-width:1040px;width:100%;margin:0 auto;padding-bottom:84px}
.stack{display:flex;flex-direction:column;gap:14px}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr))}
.grid2{display:grid;gap:12px;grid-template-columns:repeat(2,minmax(0,1fr))}
.card{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r);padding:15px}
.card h2{margin:0 0 10px;font-size:.82rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mu)}
.mval{font-size:1.65rem;font-weight:800;color:var(--wh)}
.kv{display:flex;justify-content:space-between;gap:10px;padding:6px 0;border-bottom:1px solid rgba(51,65,85,.5)}
.kv:last-child{border-bottom:0}.kv-v{color:var(--wh);font-weight:600;font-family:ui-monospace,Consolas,monospace;text-align:right;word-break:break-all}
.fld{display:flex;flex-direction:column;gap:4px;margin-bottom:8px}
.fld label{font-size:.8rem;color:var(--mu);font-weight:600}
input[type=text],input[type=password],input[type=number],select,textarea{width:100%;background:var(--bg2);color:var(--wh);border:1px solid var(--bd);border-radius:8px;padding:8px 10px;font-size:.9rem}
textarea{min-height:84px;font-family:ui-monospace,Consolas,monospace;font-size:.78rem}
.chk{display:flex;align-items:center;justify-content:space-between;padding:7px 0;border-bottom:1px solid rgba(51,65,85,.35)}
.chk input{width:18px;height:18px;accent-color:var(--cy)}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.btn{border:1px solid var(--bd);background:var(--bg2);color:var(--wh);padding:8px 14px;border-radius:9px;font-weight:700;cursor:pointer;font-size:.85rem}
.btn.primary{background:linear-gradient(135deg,var(--cy),#0284C7);color:#06101F;border-color:transparent}
.btn.gold{background:rgba(245,158,11,.18);border-color:var(--go);color:var(--gh)}
.btn.danger{background:rgba(239,68,68,.18);border-color:var(--er);color:#FCA5A5}
.pbar{height:9px;background:var(--bg2);border:1px solid var(--bd);border-radius:999px;overflow:hidden;margin-top:6px}
.pfill{height:100%;background:var(--cy)}
table{width:100%;border-collapse:collapse;font-size:.84rem}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid rgba(51,65,85,.5)}
th{color:var(--mu);font-size:.75rem;text-transform:uppercase}
.drop{border:2px dashed var(--bd);border-radius:10px;padding:18px;text-align:center;background:var(--bg2);cursor:pointer}
.drop.over{border-color:var(--cy);background:rgba(56,189,248,.08)}
.logbox{background:var(--bg);border:1px solid var(--bd);border-radius:8px;padding:10px;max-height:220px;overflow:auto;font:12px/1.4 ui-monospace,Consolas,monospace;white-space:pre-wrap}
.modalbg{position:fixed;inset:0;background:rgba(6,10,20,.84);display:flex;align-items:center;justify-content:center;padding:16px;z-index:50}
.modal{background:var(--sf);border:1px solid var(--cy);border-radius:14px;padding:20px;max-width:400px;width:100%}
.toast{position:fixed;right:16px;bottom:16px;background:var(--bg2);color:var(--gh);border:1px solid var(--go);padding:10px 16px;border-radius:10px;font-weight:700;z-index:60;box-shadow:0 8px 24px rgba(0,0,0,.5)}
@media(max-width:780px){.shell{grid-template-columns:1fr}.grid2{grid-template-columns:1fr}aside{position:fixed;left:0;right:0;bottom:0;flex-direction:row;overflow-x:auto;border-right:0;border-top:1px solid var(--bd);padding:8px;z-index:30}.navbtn{white-space:nowrap;width:auto;padding:7px 11px;font-size:.8rem}}
</style>
</head>
<body>
<header>
  <div class="brand">
    <img src="/favicon.svg" width="26" height="26" alt="PylotOS">
    <div><h1 id="hdrTitle">PylotOS Control Center</h1><div id="hdrSub" class="sub">Loading device state...</div></div>
  </div>
  <div class="row">
    <span id="hdrAuth" class="pill warn">LOCKED</span>
    <button id="btnRefresh" class="btn" type="button">Refresh</button>
    <button id="btnUnlock" class="btn primary" type="button">Sign In</button>
  </div>
</header>
<div class="shell">
  <aside id="nav"></aside>
  <main id="content" class="stack"><div class="card">Loading device snapshot...</div></main>
</div>
<div id="authModal" class="modalbg" style="display:none">
  <div class="modal stack">
    <h2 style="margin:0;color:var(--wh)">Device Admin Authentication</h2>
    <div id="authHint" class="sub">Sign in with your unified Admin Password / PIN (SHA-256 nonce challenge).</div>
    <div id="authPwWrap" class="fld"><label>Admin Password / PIN</label><input id="authPass" type="password" autocomplete="current-password"></div>
    <div id="authErr" class="sub" style="color:var(--er)"></div>
    <div class="row" style="justify-content:flex-end">
      <button id="authCancel" class="btn" type="button">Cancel</button>
      <button id="authSubmit" class="btn primary" type="button">Authenticate</button>
    </div>
  </div>
</div>
<div id="toast" class="toast" style="display:none"></div>
<script>
(function(){
"use strict";
const $=id=>document.getElementById(id);
const TABS=[
  ["dash","1. Dashboard"],["net","2. Network & IP"],["svc","3. Ports, SSL, SSH"],
  ["sec","4. Security"],["fw","5. Firmware & OTA"],["hw","6. Hardware & Apps"],["diag","7. System & Backup"]
];
let tab="dash",snap=null,token=sessionStorage.getItem("pylot_adm_tok")||"",scanRes=[],i2cRes=[];
function esc(s){return String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c])}
function toast(msg,err){const el=$("toast");el.textContent=msg;el.style.borderColor=err?"var(--er)":"var(--go)";el.style.color=err?"#FCA5A5":"var(--gh)";el.style.display="block";clearTimeout(el._t);el._t=setTimeout(()=>el.style.display="none",3400);}
/* Pure-JS SHA-256 so challenge-response works over plain HTTP :8080 / 192.168.4.1 AND HTTPS :8443 */
function sha256Hex(bytes){
  if(typeof bytes==="string")bytes=new TextEncoder().encode(bytes);
  const K=[0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2];
  const H=[0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19];
  const l=bytes.length,bl=((l+9+63)&~63),buf=new Uint8Array(bl),dv=new DataView(buf.buffer);
  buf.set(bytes);buf[l]=0x80;dv.setUint32(bl-4,(l*8)>>>0,false);dv.setUint32(bl-8,Math.floor(l*8/4294967296),false);
  const W=new Uint32Array(64);
  for(let o=0;o<bl;o+=64){
    for(let i=0;i<16;i++)W[i]=dv.getUint32(o+i*4,false);
    for(let i=16;i<64;i++){const s0=((W[i-15]>>>7)|(W[i-15]<<25))^((W[i-15]>>>18)|(W[i-15]<<14))^(W[i-15]>>>3);const s1=((W[i-2]>>>17)|(W[i-2]<<15))^((W[i-2]>>>19)|(W[i-2]<<13))^(W[i-2]>>>10);W[i]=(W[i-16]+s0+W[i-7]+s1)>>>0;}
    let [a,b,c,d,e,f,g,h]=H;
    for(let i=0;i<64;i++){const S1=((e>>>6)|(e<<26))^((e>>>11)|(e<<21))^((e>>>25)|(e<<7));const ch=(e&f)^((~e)&g);const t1=(h+S1+ch+K[i]+W[i])>>>0;const S0=((a>>>2)|(a<<30))^((a>>>13)|(a<<19))^((a>>>22)|(a<<10));const maj=(a&b)^(a&c)^(b&c);const t2=(S0+maj)>>>0;h=g;g=f;f=e;e=(d+t1)>>>0;d=c;c=b;b=a;a=(t1+t2)>>>0;}
    H[0]=(H[0]+a)>>>0;H[1]=(H[1]+b)>>>0;H[2]=(H[2]+c)>>>0;H[3]=(H[3]+d)>>>0;H[4]=(H[4]+e)>>>0;H[5]=(H[5]+f)>>>0;H[6]=(H[6]+g)>>>0;H[7]=(H[7]+h)>>>0;
  }
  return H.map(x=>x.toString(16).padStart(8,"0")).join("");
}
async function api(path,opts={}){
  const hdrs=Object.assign({"Content-Type":"application/json"},opts.headers||{});
  if(token)hdrs["X-Pylot-Token"]=token;
  const r=await fetch(path,{method:opts.method||"GET",headers:hdrs,body:opts.body?JSON.stringify(opts.body):undefined,cache:"no-store"});
  const j=await r.json().catch(()=>({error:"HTTP "+r.status}));
  if(r.status===401){token="";sessionStorage.removeItem("pylot_adm_tok");updateAuthPill();openAuth();throw new Error(j.error||"Sign in required");}
  if(!r.ok)throw new Error(j.error||("HTTP "+r.status));
  return j;
}
function updateAuthPill(){
  const p=$("hdrAuth");
  if(token){p.className="pill ok";p.textContent="UNLOCKED";$("btnUnlock").textContent="Sign Out";}
  else{p.className="pill warn";p.textContent="LOCKED";$("btnUnlock").textContent="Sign In";}
}
function openAuth(){
  const hasPass=snap&&snap.secrets&&snap.secrets.has_admin_pass;
  $("authPwWrap").style.display=hasPass?"flex":"none";
  $("authHint").textContent=hasPass?"Enter unified Admin Password / PIN.":"Virgin / Setup mode (no Admin Password set yet). Click Authenticate to unlock.";
  $("authErr").textContent="";$("authPass").value="";$("authModal").style.display="flex";
}
async function doAuth(){
  try{
    if(!snap)await loadState();
    const hasPass=snap&&snap.secrets&&snap.secrets.has_admin_pass;
    let body={virgin_setup:!hasPass};
    if(hasPass){
      const pw=$("authPass").value;
      if(!pw){$("authErr").textContent="Password required";return;}
      const st=await api("/api/admin/state");snap=st;
      body={nonce:st.nonce||"",auth_digest:sha256Hex((st.nonce||"")+":"+pw+":admin-session")};
    }
    const res=await api("/api/admin/auth",{method:"POST",body});
    token=res.token||"";sessionStorage.setItem("pylot_adm_tok",token);
    $("authModal").style.display="none";updateAuthPill();toast("Authenticated");render();
  }catch(e){$("authErr").textContent=e.message;}
}
async function savePatch(patch){
  try{const res=await api("/api/admin/config",{method:"POST",body:patch});if(res.snapshot)snap=res.snapshot;toast("Saved & applied ("+(res.updated||[]).length+" keys)");render();}
  catch(e){toast(e.message,true);}
}
async function runAct(action,args){
  try{const res=await api("/api/admin/action",{method:"POST",body:{action,args:args||{}}});toast(res.message||("Action "+action+" OK"));await loadState();return res;}
  catch(e){toast(e.message,true);return null;}
}
async function loadState(){
  try{
    snap=await api("/api/admin/state?logs=1");
    const b=snap.board||{},c=snap.config||{},w=snap.wifi||{};
    $("hdrTitle").textContent=(c.hostname||b.board_name||"PylotOS")+" — Control Center";
    $("hdrSub").textContent=[b.board_name,snap.version,w.ip||"Offline",w.ap_active?"RESCUE AP":""].filter(Boolean).join(" · ");
    updateAuthPill();render();
  }catch(e){toast(e.message,true);}
}
function renderNav(){
  $("nav").innerHTML=TABS.map(([id,lbl])=>'<button type="button" class="navbtn'+(tab===id?" active":"")+'" data-tab="'+id+'">'+lbl+"</button>").join("");
  $("nav").querySelectorAll("[data-tab]").forEach(el=>el.onclick=()=>{tab=el.dataset.tab;renderNav();render();});
}
function inp(id,lbl,val,type="text",ph=""){return '<div class="fld"><label for="'+id+'">'+lbl+'</label><input id="'+id+'" type="'+type+'" value="'+esc(val||"")+'" placeholder="'+esc(ph)+'"></div>';}
function chk(id,lbl,val){return '<label class="chk"><span>'+lbl+'</span><input id="'+id+'" type="checkbox"'+(val?" checked":"")+'></label>';}
function sel(id,lbl,val,opts){return '<div class="fld"><label for="'+id+'">'+lbl+'</label><select id="'+id+'">'+opts.map(o=>'<option value="'+esc(o)+'"'+(String(o)===String(val)?" selected":"")+">"+esc(o)+"</option>").join("")+"</select></div>";}
function render(){
  if(!snap)return;
  const c=snap.config||{},b=snap.board||{},m=snap.memory||{},p=snap.power||{},w=snap.wifi||{},ws=(snap.web&&snap.web.web)||{},ac=(snap.web&&snap.web.acme)||{},ad=(snap.web&&snap.web.admin)||{},sh=(snap.web&&snap.web.ssh)||{},ot=snap.ota||{};
  const root=$("content");
  if(tab==="dash"){
    root.innerHTML=`<div class="grid">
      <div class="card"><h2>Free Heap / PSRAM</h2><div class="mval">${esc(m.heap_free_kb||0)} KB</div><div class="sub">Min ${esc(m.heap_min_kb||0)} KB · PSRAM ${esc(m.psram_kb||0)} KB</div></div>
      <div class="card"><h2>Network</h2><div class="mval">${esc(w.ip||"Offline")}</div><div class="sub">${esc(w.ap_active?("Rescue AP: "+w.ap_ssid):(w.ssid||"No SSID"))} · ${esc(c.ip_mode||"dhcp").toUpperCase()}</div></div>
      <div class="card"><h2>Power</h2><div class="mval">${p.present?esc(p.battery_pct+"%"):"USB"}</div><div class="sub">${p.present?esc(p.battery_mv+" mV · "+(p.pmic||"")):"External Power"}</div></div>
      <div class="card"><h2>Firmware & Dual-OTA</h2><div class="mval">${esc(ot.running_slot||"ota_0")}</div><div class="sub">v${esc(snap.version||"")} · ${esc(c.ota_channel||"stable")}</div></div>
    </div>
    <div class="card"><h2>Active Ports & Core 0 Services</h2>
      <div class="kv"><span>Admin Panel (HTTP / HTTPS)</span><span class="kv-v">:${esc(ad.http_port||8080)} ${ad.http_running?"ON":"OFF"} / :${esc(ad.https_port||8443)} ${ad.https_running?"ON":"OFF"}</span></div>
      <div class="kv"><span>App Web UI (HTTP / HTTPS)</span><span class="kv-v">:${esc(ws.http_port||80)} ${ws.http_running?"ON":"OFF"} / :${esc(ws.https_port||443)} ${ws.https_running?"ON":"OFF"}</span></div>
      <div class="kv"><span>Native C SSHv2 Server</span><span class="kv-v">:${esc(sh.port||22)} ${sh.running?"ON":"OFF"} (${esc(c.ssh_user||"admin")})</span></div>
      <div class="kv"><span>Fleet REST / OTA API</span><span class="kv-v">:8266 ${c.lan_ota?"ON":"OFF"}</span></div>
      <div class="kv"><span>TLS Certificate / ACME</span><span class="kv-v">${ws.has_cert?(ws.cert_self_signed?"Self-Signed":"CA Valid"):"None"} · ACME ${esc(ac.state||"idle")}</span></div>
      <div class="row" style="margin-top:12px">
        <button class="btn gold" id="actLoc" type="button">Locate Device</button>
        <button class="btn" id="actNtp" type="button">Sync NTP</button>
        <button class="btn danger" id="actReb" type="button">Reboot</button>
      </div>
    </div>`;
    $("actLoc").onclick=()=>runAct("locate");
    $("actNtp").onclick=()=>runAct("ntp_sync");
    $("actReb").onclick=()=>{if(confirm("Reboot device now?"))runAct("reboot");};
  }else if(tab==="net"){
    const rows=scanRes.map(n=>'<tr><td>'+esc(n.ssid)+'</td><td>'+esc(n.rssi)+' dBm</td><td>Ch '+esc(n.channel)+'</td><td>'+(n.open?"Open":"WPA2")+'</td><td><button class="btn" data-join="'+esc(n.ssid)+'">Use</button></td></tr>').join("");
    root.innerHTML=`<div class="card"><h2>2.4 GHz Wi-Fi Scanner</h2>
      <div class="row"><button class="btn primary" id="btnScan" type="button">Scan Nearby Networks</button><button class="btn" id="btnReconn" type="button">Reconnect Wi-Fi</button></div>
      ${scanRes.length?'<table style="margin-top:10px"><thead><tr><th>SSID</th><th>RSSI</th><th>Ch</th><th>Sec</th><th></th></tr></thead><tbody>'+rows+"</tbody></table>":""}
    </div>
    <div class="card"><h2>Wi-Fi, Static IPv4 & NTP</h2>
      <div class="grid2">
        ${inp("n_s1","Primary SSID",c.wifi_ssid)}${inp("n_p1","Primary Password","","password",snap.secrets&&snap.secrets.has_wifi_pass?"(unchanged)":"")}
        ${inp("n_s2","Backup SSID",c.wifi2_ssid)}${inp("n_p2","Backup Password","","password",snap.secrets&&snap.secrets.has_wifi2_pass?"(unchanged)":"")}
        ${sel("n_mode","IPv4 Mode",c.ip_mode,["dhcp","static"])}${inp("n_hn","Hostname (.local)",c.hostname)}
        ${inp("n_ip","Static IPv4 Address",c.ip_addr,"text","192.168.1.50")}${inp("n_mask","Subnet Mask",c.ip_mask,"text","255.255.255.0")}
        ${inp("n_gw","Default Gateway",c.ip_gw,"text","192.168.1.1")}${inp("n_d1","Primary DNS",c.ip_dns1,"text","1.1.1.1")}
        ${inp("n_d2","Secondary DNS",c.ip_dns2,"text","8.8.8.8")}${inp("n_ntp","NTP Server",c.ntp_server,"text","pool.ntp.org")}
        ${inp("n_tz","POSIX Timezone",c.tz,"text","UTC0")}
      </div>
      ${chk("n_auto","Auto-connect Wi-Fi on boot",c.wifi_auto)}
      ${chk("n_ap","First-Boot Rescue AP (only when no SSID saved)",c.ap_setup_enabled)}
      <div class="row" style="margin-top:10px"><button class="btn primary" id="saveNet" type="button">Save & Apply Network</button></div>
    </div>`;
    $("btnScan").onclick=async()=>{const r=await runAct("wifi_scan");if(r&&r.networks){scanRes=r.networks;render();}};
    $("btnReconn").onclick=()=>runAct("wifi_reconnect");
    root.querySelectorAll("[data-join]").forEach(el=>el.onclick=()=>{$("n_s1").value=el.dataset.join;$("n_p1").focus();});
    $("saveNet").onclick=()=>{
      const p={wifi_ssid:$("n_s1").value.trim(),wifi2_ssid:$("n_s2").value.trim(),ip_mode:$("n_mode").value,hostname:$("n_hn").value.trim(),ip_addr:$("n_ip").value.trim(),ip_mask:$("n_mask").value.trim(),ip_gw:$("n_gw").value.trim(),ip_dns1:$("n_d1").value.trim(),ip_dns2:$("n_d2").value.trim(),ntp_server:$("n_ntp").value.trim(),tz:$("n_tz").value.trim(),wifi_auto:$("n_auto").checked,ap_setup_enabled:$("n_ap").checked};
      if($("n_p1").value)p.wifi_pass=$("n_p1").value;
      if($("n_p2").value)p.wifi2_pass=$("n_p2").value;
      savePatch(p);
    };
  }else if(tab==="svc"){
    root.innerHTML=`<div class="card"><h2>Service Ports (Core 0 Native C)</h2>
      <div class="grid2">
        ${inp("s_ahp","Admin HTTP Port",c.admin_http_port,"number")}${inp("s_asp","Admin HTTPS Port",c.admin_https_port,"number")}
        ${inp("s_whp","App UI HTTP Port",c.web_http_port,"number")}${inp("s_wsp","App UI HTTPS Port",c.web_https_port,"number")}
        ${inp("s_sp","Native C SSHv2 Port",c.ssh_port,"number")}${inp("s_su","SSH Username",c.ssh_user)}
      </div>
      ${chk("s_ae","Enable Device Web Admin (:8080)",c.admin_enabled)}
      ${chk("s_ahs","Enable Admin HTTPS (:8443)",c.admin_https)}
      ${chk("s_ard","Redirect Admin HTTP -> HTTPS",c.admin_redirect_https)}
      ${chk("s_we","Enable App UI WebServer (:80)",c.web_ui)}
      ${chk("s_whs","Enable App UI HTTPS (:443)",c.web_https)}
      ${chk("s_lo","Enable Fleet REST API (:8266)",c.lan_ota)}
      ${chk("s_se","Enable Native C SSHv2 (:22)",c.ssh_enabled)}
    </div>
    <div class="card"><h2>Let's Encrypt ACME v2 & TLS Certificates</h2>
      <div class="kv"><span>Active Cert</span><span class="kv-v">${ws.has_cert?(esc(ws.cert_subject||"Installed")+" ("+esc(ws.cert_days_left)+"d)"):"None"}</span></div>
      <div class="kv"><span>ACME Status</span><span class="kv-v">${esc(ac.state||"idle")} ${ac.last_error?"· "+esc(ac.last_error):""}</span></div>
      <div class="grid2" style="margin-top:8px">
        ${inp("a_dom","Domain (FQDN)",c.acme_domain)}${inp("a_em","ACME Email",c.acme_email)}
        ${sel("a_ch","Challenge",c.acme_challenge,["dns-01","http-01"])}${sel("a_pr","DNS Provider",c.acme_dns_provider,["duckdns","cloudflare","webhook"])}
        ${inp("a_tok","DNS API Token","","password",snap.secrets&&snap.secrets.has_dns_token?"(saved)":"")}${inp("a_zn","Cloudflare Zone ID",c.acme_dns_zone_id)}
      </div>
      ${inp("a_wh","Custom DNS Webhook URL",c.acme_dns_webhook)}
      ${chk("a_en","Enable Let's Encrypt Auto-Renewal",c.acme_enabled)}
      ${chk("a_st","Use Staging CA (Testing)",c.acme_staging)}
      <div class="row" style="margin-top:10px">
        <button class="btn primary" id="saveSvc" type="button">Save Ports & ACME</button>
        <button class="btn gold" id="actRenew" type="button">Renew SSL Now</button>
        <button class="btn" id="actSS" type="button">Gen Self-Signed</button>
      </div>
    </div>
    <div class="card"><h2>Upload Custom PEM Certificate & Key</h2>
      <div class="grid2">
        <div class="fld"><label>Certificate Chain PEM</label><textarea id="pemCert" placeholder="-----BEGIN CERTIFICATE-----"></textarea></div>
        <div class="fld"><label>Private Key PEM</label><textarea id="pemKey" placeholder="-----BEGIN PRIVATE KEY-----"></textarea></div>
      </div>
      <button class="btn" id="btnPem" type="button">Install PEM Certificate</button>
    </div>`;
    $("saveSvc").onclick=()=>{
      const p={admin_enabled:$("s_ae").checked,admin_http_port:+$("s_ahp").value,admin_https:$("s_ahs").checked,admin_https_port:+$("s_asp").value,admin_redirect_https:$("s_ard").checked,web_ui:$("s_we").checked,web_http_port:+$("s_whp").value,web_https:$("s_whs").checked,web_https_port:+$("s_wsp").value,lan_ota:$("s_lo").checked,ssh_enabled:$("s_se").checked,ssh_port:+$("s_sp").value,ssh_user:$("s_su").value.trim(),acme_enabled:$("a_en").checked,acme_staging:$("a_st").checked,acme_domain:$("a_dom").value.trim(),acme_email:$("a_em").value.trim(),acme_challenge:$("a_ch").value,acme_dns_provider:$("a_pr").value,acme_dns_zone_id:$("a_zn").value.trim(),acme_dns_webhook:$("a_wh").value.trim()};
      if($("a_tok").value)p.acme_dns_token=$("a_tok").value;
      savePatch(p);
    };
    $("actRenew").onclick=()=>runAct("acme_renew");
    $("actSS").onclick=()=>runAct("self_signed",{domain:$("a_dom").value.trim()});
    $("btnPem").onclick=()=>runAct("install_cert",{cert_pem:$("pemCert").value,key_pem:$("pemKey").value});
  }else if(tab==="sec"){
    root.innerHTML=`<div class="card"><h2>Unified Security & Authentication</h2>
      <p class="sub">One unified password/PIN protects Web Admin (:8080/:8443), Fleet REST API (:8266), Native C SSHv2 (:22), and optional Display PIN Lock.</p>
      <div class="grid2">
        ${inp("sec_pw","New Admin Password / PIN","","password",snap.secrets&&snap.secrets.has_admin_pass?"(set — leave blank to keep)":"(unset)")}
        ${inp("sec_pw2","Confirm Password / PIN","","password")}
      </div>
      ${chk("sec_pin","Require PIN/Password to open Control Center on Display",c.ui_pin_lock)}
      <div class="fld"><label>SSH Authorized Public Key (ecdsa-sha2-nistp256 ...)</label><textarea id="sec_pk">${esc(c.ssh_pubkey||"")}</textarea></div>
      <div class="row">
        <button class="btn primary" id="saveSec" type="button">Save Security</button>
        <button class="btn danger" id="btnRev" type="button">Revoke All Sessions</button>
      </div>
    </div>`;
    $("saveSec").onclick=()=>{
      const p1=$("sec_pw").value,p2=$("sec_pw2").value;
      if(p1&&p1!==p2){toast("Passwords do not match",true);return;}
      const patch={ui_pin_lock:$("sec_pin").checked,ssh_pubkey:$("sec_pk").value.trim()};
      if(p1)patch.admin_pass=p1;
      savePatch(patch);
    };
    $("btnRev").onclick=()=>runAct("revoke_sessions");
  }else if(tab==="fw"){
    root.innerHTML=`<div class="card"><h2>Dual-OTA Status & Boot Settings</h2>
      <div class="kv"><span>Running Slot / Next</span><span class="kv-v">${esc(ot.running_slot||"ota_0")} -> ${esc(ot.next_slot||"ota_1")}</span></div>
      <div class="kv"><span>Rollback Pending</span><span class="kv-v">${ot.rollback_pending?"YES":"No"}</span></div>
      <div class="grid2" style="margin-top:8px">
        ${sel("f_ch","OTA Channel",c.ota_channel,["stable","beta","dev"])}${inp("f_rp","GitHub OTA Repo",c.ota_repo)}
        ${sel("f_bm","Boot Mode",c.boot_mode,["launcher","app","repl"])}${inp("f_ba","Boot App",c.boot_app)}
        ${sel("f_pm","Boot Self-Test (POST)",c.post_mode,["quick","full"])}
      </div>
      <div class="row" style="margin-top:10px">
        <button class="btn primary" id="saveFw" type="button">Save Boot Config</button>
        <button class="btn" id="actChk" type="button">Check GitHub OTA</button>
        <button class="btn gold" id="actUpd" type="button">Update from GitHub</button>
        <button class="btn danger" id="actRb" type="button">Rollback OTA Slot</button>
      </div>
    </div>
    <div class="card"><h2>Direct Firmware Upload (*-ota.bin)</h2>
      <div id="otaDrop" class="drop">Drop <strong>*-ota.bin</strong> here or click to select<input id="otaFile" type="file" accept=".bin" style="display:none"></div>
      <div id="otaStat" class="sub" style="margin-top:8px">Ready (SHA-256 verified on device Core 0)</div>
      <div class="pbar"><div id="otaBar" class="pfill" style="width:0%"></div></div>
    </div>`;
    $("saveFw").onclick=()=>savePatch({ota_channel:$("f_ch").value,ota_repo:$("f_rp").value.trim(),boot_mode:$("f_bm").value,boot_app:$("f_ba").value.trim(),post_mode:$("f_pm").value});
    $("actChk").onclick=async()=>{const r=await runAct("ota_check");if(r&&r.release)toast("Latest: "+r.release.release_version);};
    $("actUpd").onclick=()=>{if(confirm("Download and install latest GitHub firmware?"))runAct("ota_update");};
    $("actRb").onclick=()=>{if(confirm("Rollback to previous OTA partition and reboot?"))runAct("ota_rollback");};
    const drop=$("otaDrop"),fi=$("otaFile");
    drop.onclick=()=>fi.click();
    drop.ondragover=e=>{e.preventDefault();drop.classList.add("over");};
    drop.ondragleave=()=>drop.classList.remove("over");
    drop.ondrop=e=>{e.preventDefault();drop.classList.remove("over");if(e.dataTransfer.files[0])uploadOta(e.dataTransfer.files[0]);};
    fi.onchange=()=>{if(fi.files[0])uploadOta(fi.files[0]);};
  }else if(tab==="hw"){
    const st=(snap.apps&&snap.apps.storage)||{},alist=(snap.apps&&snap.apps.apps)||[];
    root.innerHTML=`<div class="card"><h2>Display, Audio & PMIC Power</h2>
      <div class="grid2">
        ${inp("h_br","Backlight Brightness (5-100%)",c.brightness,"number")}
        ${inp("h_sl","Sleep Timeout (sec)",c.sleep_sec,"number")}
        ${inp("h_cm","PMIC Charge Limit (mA, 0=default)",c.charge_ma,"number")}
      </div>
      ${chk("h_snd","System Sound / Audio",c.sound)}
      <div class="row" style="margin-top:8px">
        <button class="btn primary" id="saveHw" type="button">Save Hardware</button>
        <button class="btn" id="actBp" type="button">Test Beep</button>
        <button class="btn" id="actVb" type="button">Test Vibrate</button>
      </div>
    </div>
    <div class="card"><h2>Installed /apps (${esc(st.free_kb||0)} KB free / ${esc(st.total_kb||0)} KB)</h2>
      <div class="pbar"><div class="pfill" style="width:${st.total_kb?Math.round(100*(st.total_kb-st.free_kb)/st.total_kb):0}%"></div></div>
      ${alist.length?'<table style="margin-top:8px"><thead><tr><th>App</th><th>Size</th><th>Flags</th></tr></thead><tbody>'+alist.map(a=>'<tr><td>'+esc(a.entry)+'</td><td>'+esc(a.size)+' B</td><td>'+(a.running?"RUN ":"")+(a.autostart?"BOOT":"")+"</td></tr>").join("")+"</tbody></table>":'<div class="sub" style="margin-top:8px">No user apps installed.</div>'}
    </div>
    <div class="card"><h2>Git Auto-Pull</h2>
      <div class="grid2">
        ${inp("g_rp","Git Repo (owner/repo)",c.git_sync_repo)}${inp("g_rf","Branch / Ref",c.git_sync_ref)}
        ${inp("g_sp","Subpath",c.git_sync_subpath)}${inp("g_ap","Target App Name",c.git_sync_app)}
        ${inp("g_iv","Interval (sec)",c.git_sync_interval_s,"number")}${inp("g_tk","GitHub PAT","","password",snap.secrets&&snap.secrets.has_gh_token?"(saved)":"")}
      </div>
      ${chk("g_en","Enable Git Auto-Pull",c.git_sync_enabled)}
      ${chk("g_ob","Sync On Boot",c.git_sync_on_boot)}
      ${chk("g_ar","Auto-Run Synced App",c.git_sync_auto_run)}
      <div class="row" style="margin-top:8px">
        <button class="btn primary" id="saveGit" type="button">Save Git Config</button>
        <button class="btn gold" id="actGit" type="button">Sync Now</button>
      </div>
    </div>`;
    $("saveHw").onclick=()=>savePatch({brightness:+$("h_br").value,sleep_sec:+$("h_sl").value,charge_ma:+$("h_cm").value,sound:$("h_snd").checked});
    $("actBp").onclick=()=>runAct("beep");
    $("actVb").onclick=()=>runAct("vibrate");
    $("saveGit").onclick=()=>{const p={git_sync_enabled:$("g_en").checked,git_sync_repo:$("g_rp").value.trim(),git_sync_ref:$("g_rf").value.trim(),git_sync_subpath:$("g_sp").value.trim(),git_sync_app:$("g_ap").value.trim(),git_sync_interval_s:+$("g_iv").value,git_sync_on_boot:$("g_ob").checked,git_sync_auto_run:$("g_ar").checked};if($("g_tk").value)p.gh_token=$("g_tk").value;savePatch(p);};
    $("actGit").onclick=()=>runAct("git_sync",{force:true});
  }else if(tab==="diag"){
    const logs=(snap.logs||[]).map(l=>"["+l.level+"] "+l.text).join("\\n")||"(no recent app log lines)";
    root.innerHTML=`<div class="card"><h2>I2C Bus Diagnostics</h2>
      <div class="row"><button class="btn primary" id="dI2c" type="button">Scan I2C Bus 0</button><button class="btn" id="dRec" type="button">Recover I2C Bus 0</button></div>
      ${i2cRes.length?'<table style="margin-top:8px"><thead><tr><th>Addr</th><th>Detected Chip</th></tr></thead><tbody>'+i2cRes.map(d=>'<tr><td>'+esc(d.addr)+'</td><td>'+esc(d.name)+"</td></tr>").join("")+"</tbody></table>":""}
    </div>
    <div class="card"><h2>Config JSON Backup & Restore</h2>
      <div class="row"><button class="btn" id="btnExp" type="button">Download Backup JSON</button><button class="btn gold" id="btnImp" type="button">Import JSON Below</button></div>
      <textarea id="cfgJson" style="margin-top:8px" placeholder='{"hostname":"pylot-node-01","ip_mode":"static",...}'></textarea>
    </div>
    <div class="card"><h2>System Logs & Power</h2>
      <div class="logbox">${esc(logs)}</div>
      <div class="row" style="margin-top:10px">
        <button class="btn" id="dReb" type="button">Reboot</button>
        <button class="btn" id="dPwr" type="button">Power Off</button>
        <button class="btn danger" id="dRst" type="button">Factory Reset NVS</button>
      </div>
    </div>`;
    $("dI2c").onclick=async()=>{const r=await runAct("i2c_scan",{port:0});if(r&&r.devices){i2cRes=r.devices;render();}};
    $("dRec").onclick=()=>runAct("i2c_recover",{port:0});
    $("btnExp").onclick=()=>{const bl=new Blob([JSON.stringify(c,null,2)],{type:"application/json"});const a=document.createElement("a");a.href=URL.createObjectURL(bl);a.download=(c.hostname||"pylotos")+"-config.json";a.click();};
    $("btnImp").onclick=()=>{try{const obj=JSON.parse($("cfgJson").value);savePatch(obj);}catch(e){toast("Invalid JSON: "+e.message,true);}};
    $("dReb").onclick=()=>{if(confirm("Reboot device?"))runAct("reboot");};
    $("dPwr").onclick=()=>{if(confirm("Power off device?"))runAct("power_off");};
    $("dRst").onclick=()=>{if(confirm("Erase ALL NVS settings?")&&confirm("Confirm Factory Reset?"))runAct("factory_reset");};
  }
}
async function uploadOta(file){
  if(!token){openAuth();return;}
  const st=$("otaStat"),bar=$("otaBar");
  st.textContent="Validating & hashing "+file.name+" ("+file.size+" B)...";bar.style.width="10%";
  const ab=await file.arrayBuffer();
  const u8=new Uint8Array(ab);
  if(u8.length<36||u8[0]!==0xe9||(new DataView(ab)).getUint32(32,true)!==0xabcd5432){
    bar.style.width="0%";st.textContent="Error: Expected *-ota.bin ESP-IDF app image";toast("Invalid *-ota.bin header",true);return;
  }
  const digest=sha256Hex(u8);
  st.textContent="Staging Asymmetric Recovery (sha256="+digest.slice(0,12)+"...)";bar.style.width="20%";
  try{
    const sr=await api("/api/admin/ota/stage",{method:"POST",body:JSON.stringify({sha256:digest,size:u8.length})});
    const recPort=sr.port||8266,recTok=sr.token||"",recBase="http://"+location.hostname+":"+recPort;
    st.textContent="Rebooting into Recovery (ota_1) on :"+recPort+"...";bar.style.width="30%";
    const deadline=Date.now()+25000;let ready=false;
    await new Promise(r=>setTimeout(r,2000));
    while(Date.now()<deadline){
      try{
        const p=await fetch(recBase+"/api/ota/status",{mode:"cors",cache:"no-store"});
        if(p.ok){const j=await p.json().catch(()=>({}));if(j.stage==="recovery_ready"){ready=true;break;}}
      }catch(_){}
      await new Promise(r=>setTimeout(r,700));
    }
    if(!ready)throw new Error("Recovery did not become ready on :"+recPort);
    st.textContent="Streaming to Recovery ota_0 ("+file.name+")...";bar.style.width="35%";
    const xhr=new XMLHttpRequest();
    xhr.open("POST",recBase+"/api/ota/push");
    xhr.setRequestHeader("X-Pylot-Token",recTok);
    xhr.setRequestHeader("X-Pylot-SHA256",digest);
    xhr.setRequestHeader("Content-Type","application/octet-stream");
    xhr.upload.onprogress=e=>{if(e.lengthComputable)bar.style.width=Math.round(35+60*(e.loaded/e.total))+"%";};
    const res=await new Promise((ok,fail)=>{
      xhr.onload=()=>{try{const j=JSON.parse(xhr.responseText);if(xhr.status>=200&&xhr.status<300)ok(j);else fail(new Error(j.error||"HTTP "+xhr.status));}catch(_){fail(new Error("HTTP "+xhr.status));}};
      xhr.onerror=()=>fail(new Error("Upload network error"));
      xhr.send(ab);
    });
    bar.style.width="100%";st.textContent="Firmware flashed! Rebooting ("+(res.slot||"ota_0")+")...";toast("OTA complete — rebooting!");
  }catch(e){bar.style.width="0%";st.textContent="Error: "+e.message;toast(e.message,true);}
}
$("btnRefresh").onclick=loadState;
$("btnUnlock").onclick=()=>{if(token){token="";sessionStorage.removeItem("pylot_adm_tok");updateAuthPill();toast("Signed out");}else openAuth();};
$("authCancel").onclick=()=>$("authModal").style.display="none";
$("authSubmit").onclick=doAuth;
$("authPass").onkeydown=e=>{if(e.key==="Enter")doAuth();};
renderNav();loadState();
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
    """Compress the Admin Control Center SPA and write `cmodules/sys_web/admin_assets.h`."""
    raw = ADMIN_HTML.encode("utf-8")
    gz_html = gzip.compress(raw, compresslevel=9, mtime=0)
    header = "\n".join(
        [
            "/* Auto-generated by tools/gen_admin_asset.py — do not edit manually. */",
            "#pragma once",
            "#include <stddef.h>",
            "#include <stdint.h>",
            "",
            f"/* Uncompressed HTML: {len(raw)} bytes, gzip: {len(gz_html)} bytes */",
            _format_c_array("PYLOT_ADMIN_INDEX_GZ", gz_html),
            f"static const size_t PYLOT_ADMIN_INDEX_GZ_LEN = {len(gz_html)}u;",
            "",
        ]
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(header, encoding="utf-8")
    return len(raw), len(gz_html)


if __name__ == "__main__":
    raw_len, gz_len = generate_header()
    print(f"Generated {OUT_HEADER} (raw={raw_len} B, gzip={gz_len} B)")
