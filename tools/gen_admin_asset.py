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

_ADMIN_CSS = (
    ":root{--bg:#0B1120;--bg2:#0F172A;--sf:#1E293B;--bd:#334155;--cy:#38BDF8;--go:#F59E0B;"
    "--gh:#FBBF24;--wh:#F8FAFC;--tx:#CBD5E1;--mu:#94A3B8;--ok:#10B981;--er:#EF4444;--r:12px}"
    "*{box-sizing:border-box}"
    "body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;min-height:100vh}"
    "header,.kv,.chk{display:flex;justify-content:space-between;align-items:center}"
    "header{position:sticky;top:0;z-index:20;background:rgba(11,17,32,.92);backdrop-filter:blur(10px);border-bottom:1px solid var(--bd);padding:10px 16px;gap:12px}"
    ".brand{display:flex;align-items:center;gap:10px;min-width:0}"
    ".brand h1{margin:0;font-size:1rem;color:var(--wh);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}"
    ".sub{font-size:.76rem;color:var(--mu)}"
    ".pill{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;font-size:.74rem;font-weight:700;background:var(--sf);border:1px solid var(--bd);color:var(--cy)}"
    ".pill.ok{color:var(--ok);border-color:rgba(16,185,129,.45)}.pill.warn{color:var(--gh);border-color:rgba(245,158,11,.45)}.pill.err{color:var(--er);border-color:rgba(239,68,68,.45)}"
    ".shell{display:grid;grid-template-columns:220px minmax(0,1fr);min-height:calc(100vh - 54px)}"
    "aside,.stack,.fld{display:flex;flex-direction:column}"
    "aside{background:var(--bg2);border-right:1px solid var(--bd);padding:12px;gap:6px}"
    ".navbtn{width:100%;text-align:left;background:transparent;border:1px solid transparent;color:var(--tx);padding:9px 12px;border-radius:9px;font-weight:600;cursor:pointer;font-size:.88rem}"
    ".navbtn:hover{background:rgba(56,189,248,.08)}.navbtn.active{background:rgba(56,189,248,.16);border-color:var(--cy);color:var(--wh)}"
    "main{padding:18px;max-width:1040px;width:100%;margin:0 auto;padding-bottom:84px}"
    ".stack{gap:14px}.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(220px,1fr))}"
    ".grid2{display:grid;gap:12px;grid-template-columns:repeat(2,minmax(0,1fr))}"
    ".card{background:var(--sf);border:1px solid var(--bd);border-radius:var(--r);padding:15px}"
    ".card h2{margin:0 0 10px;font-size:.82rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mu)}"
    ".mval{font-size:1.65rem;font-weight:800;color:var(--wh)}"
    ".kv{gap:10px;padding:6px 0;border-bottom:1px solid rgba(51,65,85,.5)}.kv:last-child{border-bottom:0}"
    ".kv-v{color:var(--wh);font-weight:600;font-family:ui-monospace,Consolas,monospace;text-align:right;word-break:break-all}"
    ".fld{gap:4px;margin-bottom:8px}.fld label{font-size:.8rem;color:var(--mu);font-weight:600}"
    "input[type=text],input[type=password],input[type=number],select,textarea{width:100%;background:var(--bg2);color:var(--wh);border:1px solid var(--bd);border-radius:8px;padding:8px 10px;font-size:.9rem}"
    "textarea{min-height:84px;font-family:ui-monospace,Consolas,monospace;font-size:.78rem}"
    ".chk{padding:7px 0;border-bottom:1px solid rgba(51,65,85,.35)}.chk input{width:18px;height:18px;accent-color:var(--cy)}"
    ".row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.mt{margin-top:8px}"
    ".btn{border:1px solid var(--bd);background:var(--bg2);color:var(--wh);padding:8px 14px;border-radius:9px;font-weight:700;cursor:pointer;font-size:.85rem}"
    ".btn.primary{background:linear-gradient(135deg,var(--cy),#0284C7);color:#06101F;border-color:transparent}"
    ".btn.gold{background:rgba(245,158,11,.18);border-color:var(--go);color:var(--gh)}"
    ".btn.danger{background:rgba(239,68,68,.18);border-color:var(--er);color:#FCA5A5}"
    ".pbar{height:9px;background:var(--bg2);border:1px solid var(--bd);border-radius:999px;overflow:hidden;margin-top:6px}"
    ".pfill{height:100%;background:var(--cy)}"
    "table{width:100%;border-collapse:collapse;font-size:.84rem}"
    "th,td{text-align:left;padding:7px 8px;border-bottom:1px solid rgba(51,65,85,.5)}"
    "th{color:var(--mu);font-size:.75rem;text-transform:uppercase}"
    ".drop{border:2px dashed var(--bd);border-radius:10px;padding:18px;text-align:center;background:var(--bg2);cursor:pointer}"
    ".drop.over{border-color:var(--cy);background:rgba(56,189,248,.08)}"
    ".logbox{background:var(--bg);border:1px solid var(--bd);border-radius:8px;padding:10px;max-height:220px;overflow:auto;font:12px/1.4 ui-monospace,Consolas,monospace;white-space:pre-wrap}"
    ".modalbg{position:fixed;inset:0;background:rgba(6,10,20,.84);display:flex;align-items:center;justify-content:center;padding:16px;z-index:50}"
    ".modal{background:var(--sf);border:1px solid var(--cy);border-radius:14px;padding:20px;max-width:400px;width:100%}"
    ".toast{position:fixed;right:16px;bottom:16px;background:var(--bg2);color:var(--gh);border:1px solid var(--go);padding:10px 16px;border-radius:10px;font-weight:700;z-index:60;box-shadow:0 8px 24px rgba(0,0,0,.5)}"
    ".errbar{position:fixed;top:52px;left:0;right:0;z-index:55;display:flex;align-items:center;justify-content:space-between;gap:12px;padding:10px 18px;background:#450a0a;border-bottom:2px solid var(--er);color:#fecaca;font-weight:700;box-shadow:0 6px 20px rgba(0,0,0,.45)}"
    "@media(max-width:780px){.shell,.grid2{grid-template-columns:1fr}aside{position:fixed;left:0;right:0;bottom:0;flex-direction:row;overflow-x:auto;border-right:0;border-top:1px solid var(--bd);padding:8px;z-index:30}.navbtn{white-space:nowrap;width:auto;padding:7px 11px;font-size:.8rem}}"
)

_ADMIN_BODY = (
    '<header><div class="brand"><img src="/favicon.svg" width="26" height="26" alt="PylotOS">'
    '<div><h1 id="hdrTitle">PylotOS Control Center</h1><div id="hdrSub" class="sub">Loading device state...</div></div></div>'
    '<div class="row"><span id="hdrAuth" class="pill warn">LOCKED</span>'
    '<button id="btnRefresh" class="btn" type="button">Refresh</button>'
    '<button id="btnUnlock" class="btn primary" type="button">Sign In</button></div></header>'
    '<div id="errBar" class="errbar" style="display:none"><span id="errTxt"></span>'
    '<button id="errX" class="btn" type="button" style="padding:2px 8px">×</button></div>'
    '<div class="shell"><aside id="nav"></aside>'
    '<main id="content" class="stack"><div class="card">Loading device snapshot...</div></main></div>'
    '<div id="authModal" class="modalbg" style="display:none"><div class="modal stack">'
    '<h2 style="margin:0;color:var(--wh)">Device Admin Authentication</h2>'
    '<div id="authHint" class="sub">Sign in with your unified Admin Password / PIN (SHA-256 nonce challenge).</div>'
    '<div id="authPwWrap" class="fld"><label>Admin Password / PIN</label><input id="authPass" type="password" autocomplete="current-password"></div>'
    '<div id="authErr" class="sub" style="color:var(--er)"></div>'
    '<div class="row" style="justify-content:flex-end">'
    '<button id="authCancel" class="btn" type="button">Cancel</button>'
    '<button id="authSubmit" class="btn primary" type="button">Authenticate</button>'
    '</div></div></div><div id="toast" class="toast" style="display:none"></div>'
)

_ADMIN_JS = "".join(
    line.strip()
    for line in r"""(function(){
"use strict";
const $=id=>document.getElementById(id),ON=(id,fn)=>{$(id).onclick=fn;};
const TABS=[["dash","1. Dashboard"],["net","2. Network & IP"],["svc","3. Ports, SSL, SSH"],["sec","4. Security"],["fw","5. Firmware & OTA"],["hw","6. Hardware & Apps"],["diag","7. System & Backup"]];
let tab="dash",snap=null,token=sessionStorage.getItem("pylot_adm_tok")||"",scanRes=[],i2cRes=[];
const E=s=>String(s==null?"":s).replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"})[c]);
const toast=(m,er,busy)=>{const eb=$("errBar"),et=$("errTxt");clearTimeout(eb._t);if(busy){eb.style.background="#0c2d48";eb.style.borderBottomColor="var(--cy)";eb.style.color="#bae6fd";et.textContent="... "+m;eb.style.display="flex";return;}if(er){eb.style.background="#450a0a";eb.style.borderBottomColor="var(--er)";eb.style.color="#fecaca";et.textContent="Error: "+m;eb.style.display="flex";return;}eb.style.background="#052e16";eb.style.borderBottomColor="#22c55e";eb.style.color="#bbf7d0";et.textContent="OK: "+m;eb.style.display="flex";eb._t=setTimeout(()=>eb.style.display="none",6000);};
const K=[],H0=[],ro=(x,n)=>(x>>>n)|(x<<(32-n));
for(let p=2;K.length<64;p++){let q=1;for(let d=2;d*d<=p;d++)if(p%d===0){q=0;break;}if(q){if(H0.length<8)H0.push(((Math.sqrt(p)%1)*4294967296)>>>0);K.push(((Math.pow(p,1/3)%1)*4294967296)>>>0);}}
function sha256Hex(b){
if(typeof b==="string")b=new TextEncoder().encode(b);
const H=H0.slice(),l=b.length,bl=(l+9+63)&~63,buf=new Uint8Array(bl),dv=new DataView(buf.buffer),W=new Uint32Array(64);
buf.set(b);buf[l]=0x80;dv.setUint32(bl-4,(l*8)>>>0,false);dv.setUint32(bl-8,Math.floor(l*8/4294967296),false);
for(let o=0;o<bl;o+=64){
for(let i=0;i<16;i++)W[i]=dv.getUint32(o+i*4,false);
for(let i=16;i<64;i++)W[i]=(W[i-16]+(ro(W[i-15],7)^ro(W[i-15],18)^(W[i-15]>>>3))+W[i-7]+(ro(W[i-2],17)^ro(W[i-2],19)^(W[i-2]>>>10)))>>>0;
let [a,bb,c,d,e,f,g,h]=H;
for(let i=0;i<64;i++){const t1=(h+(ro(e,6)^ro(e,11)^ro(e,25))+((e&f)^((~e)&g))+K[i]+W[i])>>>0,t2=((ro(a,2)^ro(a,13)^ro(a,22))+((a&bb)^(a&c)^(bb&c)))>>>0;h=g;g=f;f=e;e=(d+t1)>>>0;d=c;c=bb;bb=a;a=(t1+t2)>>>0;}
[a,bb,c,d,e,f,g,h].forEach((v,i)=>H[i]=(H[i]+v)>>>0);
}
return H.map(x=>x.toString(16).padStart(8,"0")).join("");
}
async function api(path,opts={}){
const hdrs=Object.assign({"Content-Type":"application/json"},opts.headers||{});
if(token)hdrs["X-Pylot-Token"]=token;
const r=await fetch(path,{method:opts.method||"GET",headers:hdrs,body:opts.body?JSON.stringify(opts.body):undefined,cache:"no-store"});
const j=await r.json().catch(()=>({error:"HTTP "+r.status}));
if(r.status===401){token="";sessionStorage.removeItem("pylot_adm_tok");updAuth();openAuth();throw new Error(j.error||"Sign in required");}
if(!r.ok)throw new Error(j.error||("HTTP "+r.status));
return j;
}
function updAuth(){const p=$("hdrAuth");p.className="pill "+(token?"ok":"warn");p.textContent=token?"UNLOCKED":"LOCKED";$("btnUnlock").textContent=token?"Sign Out":"Sign In";}
function openAuth(){const hp=snap&&snap.secrets&&snap.secrets.has_admin_pass;$("authPwWrap").style.display=hp?"flex":"none";$("authHint").textContent=hp?"Enter unified Admin Password / PIN.":"Virgin / Setup mode (no Admin Password set yet). Click Authenticate to unlock.";$("authErr").textContent="";$("authPass").value="";$("authModal").style.display="flex";}
async function doAuth(){
try{
if(!snap)await loadState();
const hp=snap&&snap.secrets&&snap.secrets.has_admin_pass;
let body={virgin_setup:!hp};
if(hp){const pw=$("authPass").value;if(!pw){$("authErr").textContent="Password required";return;}const st=await api("/api/admin/state");snap=st;body={nonce:st.nonce||"",auth_digest:sha256Hex((st.nonce||"")+":"+pw+":admin-session")};}
const res=await api("/api/admin/auth",{method:"POST",body});
token=res.token||"";sessionStorage.setItem("pylot_adm_tok",token);$("authModal").style.display="none";updAuth();toast("Authenticated");render();
}catch(e){$("authErr").textContent=e.message;}
}
async function savePatch(p){toast("Saving & applying...",false,true);try{const r=await api("/api/admin/config",{method:"POST",body:p});if(r.snapshot)snap=r.snapshot;toast("Saved & applied ("+(r.updated||[]).length+" keys)");render();}catch(e){toast(e.message,true);}}
async function runAct(a,ar){toast("Running "+a+"...",false,true);try{const r=await api("/api/admin/action",{method:"POST",body:{action:a,args:ar||{}}});toast(r.message||("Action "+a+" completed"));await loadState();return r;}catch(e){toast(e.message,true);return null;}}
async function loadState(){
try{
snap=await api("/api/admin/state?logs=1");
const b=snap.board||{},c=snap.config||{},w=snap.wifi||{};
$("hdrTitle").textContent=(c.hostname||b.board_name||"PylotOS")+" — Control Center";
$("hdrSub").textContent=[b.board_name,snap.version,w.ip||"Offline",w.ap_active?"RESCUE AP":""].filter(Boolean).join(" · ");
updAuth();render();
}catch(e){toast(e.message,true);}
}
function renderNav(){
$("nav").innerHTML=TABS.map(([id,l])=>'<button type="button" class="navbtn'+(tab===id?" active":"")+'" data-tab="'+id+'">'+l+"</button>").join("");
$("nav").querySelectorAll("[data-tab]").forEach(el=>el.onclick=()=>{tab=el.dataset.tab;renderNav();render();});
}
const B=(id,l,cls="")=>'<button id="'+id+'" class="btn'+(cls?" "+cls:"")+'" type="button">'+l+"</button>";
const KV=(k,v)=>'<div class="kv"><span>'+k+'</span><span class="kv-v">'+v+"</span></div>";
const CD=(t,b)=>'<div class="card"><h2>'+t+"</h2>"+b+"</div>";
const RW=(b,m=1)=>'<div class="row'+(m?" mt":"")+'">'+b+"</div>";
const TB=(h,rs)=>'<table class="mt"><thead><tr>'+h.map(x=>"<th>"+x+"</th>").join("")+"</tr></thead><tbody>"+rs+"</tbody></table>";
const inp=(id,l,v,tp="text",ph="")=>'<div class="fld"><label for="'+id+'">'+l+'</label><input id="'+id+'" type="'+tp+'" value="'+E(v||"")+'" placeholder="'+E(ph)+'"></div>';
const chk=(id,l,v)=>'<label class="chk"><span>'+l+'</span><input id="'+id+'" type="checkbox"'+(v?" checked":"")+'></label>';
const sel=(id,l,v,os)=>'<div class="fld"><label for="'+id+'">'+l+'</label><select id="'+id+'">'+os.map(o=>'<option value="'+E(o)+'"'+(String(o)===String(v)?" selected":"")+">"+E(o)+"</option>").join("")+"</select></div>";
const RF=(sp,c)=>{const sec=(snap&&snap.secrets)||{},g=[],ck=[];sp.forEach(([id,k,l,t,x,y])=>{if(t===2)ck.push(chk(id,l,c[k]));else if(t===3)g.push(sel(id,l,c[k],x));else if(t===4)g.push(inp(id,l,"","password",sec[x]?y:""));else g.push(inp(id,l,c[k],t===1?"number":"text",x||""));});return '<div class="grid2">'+g.join("")+"</div>"+ck.join("");};
const CF=sp=>{const p={};sp.forEach(([id,k,,t])=>{const e=$(id);if(t===2)p[k]=e.checked;else if(t===1)p[k]=+e.value;else if(t===4){if(e.value)p[k]=e.value;}else p[k]=t===3?e.value:e.value.trim();});return p;};
const NET_F=[["n_s1","wifi_ssid","Primary SSID",0],["n_p1","wifi_pass","Primary Password",4,"has_wifi_pass","(unchanged)"],["n_s2","wifi2_ssid","Backup SSID",0],["n_p2","wifi2_pass","Backup Password",4,"has_wifi2_pass","(unchanged)"],["n_mode","ip_mode","IPv4 Mode",3,["dhcp","static"]],["n_hn","hostname","Hostname (.local)",0],["n_ip","ip_addr","Static IPv4 Address",0,"192.168.1.50"],["n_mask","ip_mask","Subnet Mask",0,"255.255.255.0"],["n_gw","ip_gw","Default Gateway",0,"192.168.1.1"],["n_d1","ip_dns1","Primary DNS",0,"1.1.1.1"],["n_d2","ip_dns2","Secondary DNS",0,"8.8.8.8"],["n_ntp","ntp_server","NTP Server",0,"pool.ntp.org"],["n_tz","tz","POSIX Timezone",0,"UTC0"],["n_auto","wifi_auto","Auto-connect Wi-Fi on boot",2],["n_ap","ap_setup_enabled","First-Boot Rescue AP (only when no SSID saved)",2]];
const SVC_F=[["s_ahp","admin_http_port","Admin HTTP Port",1],["s_asp","admin_https_port","Admin HTTPS Port",1],["s_whp","web_http_port","App UI HTTP Port",1],["s_wsp","web_https_port","App UI HTTPS Port",1],["s_sp","ssh_port","Native C SSHv2 Port",1],["s_su","ssh_user","SSH Username",0],["s_tp","telnet_port","Telnet Port (Unencrypted)",1],["s_ae","admin_enabled","Enable Device Web Admin (:8080)",2],["s_ahs","admin_https","Enable Admin HTTPS (:8443)",2],["s_ard","admin_redirect_https","Redirect Admin HTTP -> HTTPS",2],["s_we","web_ui","Enable App UI WebServer (:80)",2],["s_whs","web_https","Enable App UI HTTPS (:443)",2],["s_lo","lan_ota","Enable Fleet REST API (:8266)",2],["s_se","ssh_enabled","Enable Native C SSHv2 (:22)",2],["s_te","telnet_enabled","Enable Telnet (:23 — Unencrypted LAN)",2]];
const ACME_F=[["a_dom","acme_domain","Domain (FQDN)",0],["a_em","acme_email","ACME Email",0],["a_ch","acme_challenge","Challenge",3,["dns-01","http-01"]],["a_pr","acme_dns_provider","DNS Provider",3,["duckdns","cloudflare","webhook"]],["a_tok","acme_dns_token","DNS API Token",4,"has_dns_token","(saved)"],["a_zn","acme_dns_zone_id","Cloudflare Zone ID",0],["a_wh","acme_dns_webhook","Custom DNS Webhook URL",0],["a_en","acme_enabled","Enable Let's Encrypt Auto-Renewal",2],["a_st","acme_staging","Use Staging CA (Testing)",2]];
const FW_F=[["f_ch","ota_channel","OTA Channel",3,["stable","beta","devel","custom"]],["f_br","ota_branch","OTA Branch",0,"feat/..."],["f_rp","ota_repo","OTA GitHub Repo",0],["f_bm","boot_mode","Boot Mode",3,["launcher","app","repl"]],["f_ba","boot_app","Boot App",0],["f_pm","post_mode","Boot Self-Test (POST)",3,["quick","full"]]];
const HW_F=[["h_br","brightness","Backlight Brightness (5-100%)",1],["h_sl","sleep_sec","Sleep Timeout (sec)",1],["h_cm","charge_ma","PMIC Charge Limit (mA, 0=default)",1],["h_snd","sound","System Sound / Audio",2]];
const GIT_F=[["g_rp","git_sync_repo","Git Repo (owner/repo)",0],["g_rf","git_sync_ref","Branch / Ref",0],["g_sp","git_sync_subpath","Subpath",0],["g_ap","git_sync_app","Target App Name",0],["g_iv","git_sync_interval_s","Interval (sec)",1],["g_tk","gh_token","GitHub PAT",4,"has_gh_token","(saved)"],["g_en","git_sync_enabled","Enable Git Auto-Pull",2],["g_ob","git_sync_on_boot","Sync On Boot",2],["g_ar","git_sync_auto_run","Auto-Run Synced App",2]];
function render(){
if(!snap)return;
const c=snap.config||{},m=snap.memory||{},p=snap.power||{},w=snap.wifi||{},ws=(snap.web&&snap.web.web)||{},ac=(snap.web&&snap.web.acme)||{},ad=(snap.web&&snap.web.admin)||{},sh=(snap.web&&snap.web.ssh)||{},ot=snap.ota||{},root=$("content");
const SB=(en,run)=>run?'<span style="color:#22c55e;font-weight:700">RUNNING</span>':(en?'<span style="color:#f59e0b;font-weight:700">PAUSED (Reboot/DMA)</span>':'<span style="opacity:.5">OFF</span>');
const httpsSkip=(c.admin_https&&!ad.https_running)||(c.web_https&&!ws.https_running);
const sshSkip=Boolean(c.ssh_enabled&&!sh.running);
const lowDma=(m.psram_kb||0)===0&&m.dma_free_kb!==undefined&&m.dma_free_kb<12;
const svcRows=
KV("Admin HTTP / HTTPS",":"+E(ad.http_port||8080)+" "+SB(c.admin_enabled!==false,ad.http_running)+" · :"+E(ad.https_port||8443)+" "+SB(c.admin_https,ad.https_running))+
KV("App Web UI HTTP / HTTPS",":"+E(ws.http_port||80)+" "+SB(c.web_ui,ws.http_running)+" · :"+E(ws.https_port||443)+" "+SB(c.web_https,ws.https_running))+
KV("Native C SSHv2 ("+E(c.ssh_user||"admin")+")",":"+E(sh.port||c.ssh_port||22)+" "+SB(c.ssh_enabled,sh.running))+
KV("Telnet CLI (Unencrypted)",":"+E(c.telnet_port||23)+" "+SB(c.telnet_enabled,c.telnet_enabled))+
KV("Fleet REST / OTA API",":8266 "+SB(c.lan_ota,c.lan_ota));
if(tab==="dash"){
const warn=(httpsSkip?'<div class="card" style="border-color:var(--warn,#f59e0b);color:var(--warn,#f59e0b)"><strong>HTTPS paused (low DMA RAM):</strong> 0-PSRAM board needs ~35 KB DMA per TLS server. Using HTTP :'+E(ad.http_port||8080)+' to keep Wi-Fi &amp; OTA stable.</div>':'')+
(sshSkip?'<div class="card" style="border-color:var(--warn,#f59e0b);color:var(--warn,#f59e0b)"><strong>SSHv2 (:22) enabled but paused (low DMA RAM):</strong> Reboot device to start SSHv2 with fresh DMA headroom, or use Telnet (:23).</div>':'')+
(lowDma?'<div class="card" style="border-color:var(--danger,#ef4444);color:var(--danger,#ef4444)"><strong>Low DMA RAM ('+E(m.dma_free_kb)+' KB free, 0 PSRAM):</strong> Disable HTTPS (:8443/:443) or Web UI (:80) in <em>3. Ports, SSL, SSH</em> to avoid Wi-Fi/TCP stalls.</div>':'');
root.innerHTML=warn+'<div class="grid">'+
CD("Free Heap / DMA / PSRAM",'<div class="mval">'+E(m.heap_free_kb||0)+' KB</div><div class="sub">DMA '+E(m.dma_free_kb??"?")+" KB · Min "+E(m.heap_min_kb||0)+" KB · PSRAM "+E(m.psram_kb||0)+" KB"+((m.oom_count||0)?" · OOM "+E(m.oom_count):"")+"</div>")+
CD("Network",'<div class="mval">'+E(w.ip||"Offline")+'</div><div class="sub">'+E(w.ap_active?("Rescue AP: "+w.ap_ssid):(w.ssid||"No SSID"))+" · "+E(c.ip_mode||"dhcp").toUpperCase()+"</div>")+
CD("Power",'<div class="mval">'+(p.present?E(p.battery_pct+"%"):"USB")+'</div><div class="sub">'+(p.present?E(p.battery_mv+" mV · "+(p.pmic||"")):"External Power")+"</div>")+
CD("Firmware & Dual-OTA",'<div class="mval">'+E(ot.running_slot||"ota_0")+'</div><div class="sub">v'+E(snap.version||"")+" · "+E(c.ota_channel||"stable")+"</div>")+
"</div>"+CD("Active Ports & Core 0 Services",
svcRows+
KV("TLS Certificate / ACME",(ws.has_cert?(ws.cert_self_signed?"Self-Signed":"CA Valid"):"None")+" · ACME "+E(ac.state||"idle"))+
RW(B("actLoc","Locate Device","gold")+B("actNtp","Sync NTP")+B("actReb","Reboot","danger")));
ON("actLoc",()=>runAct("locate"));ON("actNtp",()=>runAct("ntp_sync"));ON("actReb",()=>{if(confirm("Reboot device now?"))runAct("reboot");});
}else if(tab==="net"){
const rows=scanRes.map(n=>"<tr><td>"+E(n.ssid)+"</td><td>"+E(n.rssi)+" dBm</td><td>Ch "+E(n.channel)+"</td><td>"+(n.open?"Open":"WPA2")+'</td><td><button class="btn" data-join="'+E(n.ssid)+'">Use</button></td></tr>').join("");
root.innerHTML=CD("2.4 GHz Wi-Fi Scanner",RW(B("btnScan","Scan Nearby Networks","primary")+B("btnReconn","Reconnect Wi-Fi"),0)+(scanRes.length?TB(["SSID","RSSI","Ch","Sec",""],rows):""))+
CD("Wi-Fi, Static IPv4 & NTP",RF(NET_F,c)+RW(B("saveNet","Save & Apply Network","primary")));
ON("btnScan",async()=>{const r=await runAct("wifi_scan");if(r&&r.networks){scanRes=r.networks;render();}});
ON("btnReconn",()=>runAct("wifi_reconnect"));
root.querySelectorAll("[data-join]").forEach(el=>el.onclick=()=>{$("n_s1").value=el.dataset.join;$("n_p1").focus();});
ON("saveNet",()=>savePatch(CF(NET_F)));
}else if(tab==="svc"){
const noPsram=(m.psram_kb||0)===0;
const svcNote=noPsram?'<p class="sub"><strong>0-PSRAM board (DMA '+E(m.dma_free_kb??"?")+' KB free):</strong> HTTPS/TLS (:8443/:443) uses the most DMA RAM (~35 KB each) and is auto-paused if DMA &lt; 64 KB. Plain HTTP (:8080, :8266) and Telnet (:23) have the smallest footprint.</p>':'';
const needReb=(httpsSkip||sshSkip)?RW(B("svcReb","Reboot to Apply Paused Services","gold")):"";
root.innerHTML=CD("Live Service Status (Running vs Configured)",svcRows+needReb)+
CD("Service Ports (Core 0 Native C)",svcNote+RF(SVC_F,c))+
CD("Let's Encrypt ACME v2 & TLS Certificates",
KV("Active Cert",ws.has_cert?(E(ws.cert_subject||"Installed")+" ("+E(ws.cert_days_left)+"d)"):"None")+
KV("ACME Status",E(ac.state||"idle")+(ac.last_error?" · "+E(ac.last_error):""))+
'<div class="mt">'+RF(ACME_F,c)+"</div>"+RW(B("saveSvc","Save Ports & ACME","primary")+B("actRenew","Renew SSL Now","gold")+B("actSS","Gen Self-Signed")))+
CD("Upload Custom PEM Certificate & Key",'<div class="grid2"><div class="fld"><label>Certificate Chain PEM</label><textarea id="pemCert" placeholder="-----BEGIN CERTIFICATE-----"></textarea></div><div class="fld"><label>Private Key PEM</label><textarea id="pemKey" placeholder="-----BEGIN PRIVATE KEY-----"></textarea></div></div>'+B("btnPem","Install PEM Certificate"));
ON("svcReb",()=>{if(confirm("Reboot device now to apply paused services?"))runAct("reboot");});
ON("saveSvc",()=>savePatch(CF(SVC_F.concat(ACME_F))));ON("actRenew",()=>runAct("acme_renew"));
ON("actSS",()=>runAct("self_signed",{domain:$("a_dom").value.trim()}));
ON("btnPem",()=>runAct("install_cert",{cert_pem:$("pemCert").value,key_pem:$("pemKey").value}));
}else if(tab==="sec"){
root.innerHTML=CD("Unified Security & Authentication",
'<p class="sub">One unified password/PIN protects Web Admin (:8080/:8443), Fleet REST API (:8266), Native C SSHv2 (:22), and optional Display PIN Lock.</p><div class="grid2">'+
inp("sec_pw","New Admin Password / PIN","","password",snap.secrets&&snap.secrets.has_admin_pass?"(set — leave blank to keep)":"(unset)")+
inp("sec_pw2","Confirm Password / PIN","","password")+"</div>"+
chk("sec_pin","Require PIN/Password to open Control Center on Display",c.ui_pin_lock)+
'<div class="fld"><label>SSH Authorized Public Key (ecdsa-sha2-nistp256 ...)</label><textarea id="sec_pk">'+E(c.ssh_pubkey||"")+"</textarea></div>"+RW(B("saveSec","Save Security","primary")+B("btnRev","Revoke All Sessions","danger"),0));
ON("saveSec",()=>{const p1=$("sec_pw").value,p2=$("sec_pw2").value;if(p1&&p1!==p2){toast("Passwords do not match",true);return;}const pt={ui_pin_lock:$("sec_pin").checked,ssh_pubkey:$("sec_pk").value.trim()};if(p1)pt.admin_pass=p1;savePatch(pt);});
ON("btnRev",()=>runAct("revoke_sessions"));
}else if(tab==="fw"){
root.innerHTML=CD("Dual-OTA Status & Boot Settings",
KV("Running Slot / Next",E(ot.running_slot||"ota_0")+" -> "+E(ot.next_slot||"ota_1"))+
KV("Rollback Pending",ot.rollback_pending?"YES":"No")+
'<div class="mt">'+RF(FW_F,c)+"</div>"+RW(B("saveFw","Save Boot Config","primary")+B("actChk","Check GitHub OTA")+B("actUpd","Update from GitHub","gold")+B("actRb","Rollback OTA Slot","danger")))+
CD("Direct Firmware Upload (*-ota.bin)",'<div id="otaDrop" class="drop">Drop <strong>*-ota.bin</strong> here or click to select<input id="otaFile" type="file" accept=".bin" style="display:none"></div><div id="otaStat" class="sub mt">Ready (SHA-256 verified on device Core 0)</div><div class="pbar"><div id="otaBar" class="pfill" style="width:0%"></div></div>');
ON("saveFw",()=>savePatch(CF(FW_F)));
ON("actChk",async()=>{const r=await runAct("ota_check");if(r&&r.release)toast("Latest: "+r.release.release_version);});
ON("actUpd",()=>{if(confirm("Download and install latest GitHub firmware?"))runAct("ota_update");});
ON("actRb",()=>{if(confirm("Rollback to previous OTA partition and reboot?"))runAct("ota_rollback");});
const drop=$("otaDrop"),fi=$("otaFile");
drop.onclick=()=>fi.click();
drop.ondragover=e=>{e.preventDefault();drop.classList.add("over");};
drop.ondragleave=()=>drop.classList.remove("over");
drop.ondrop=e=>{e.preventDefault();drop.classList.remove("over");if(e.dataTransfer.files[0])uploadOta(e.dataTransfer.files[0]);};
fi.onchange=()=>{if(fi.files[0])uploadOta(fi.files[0]);};
}else if(tab==="hw"){
const st=(snap.apps&&snap.apps.storage)||{},al=(snap.apps&&snap.apps.apps)||[];
root.innerHTML=CD("Display, Audio & PMIC Power",RF(HW_F,c)+RW(B("saveHw","Save Hardware","primary")+B("actBp","Test Beep")+B("actVb","Test Vibrate")))+
CD("Installed /apps ("+E(st.free_kb||0)+" KB free / "+E(st.total_kb||0)+" KB)",'<div class="pbar"><div class="pfill" style="width:'+(st.total_kb?Math.round(100*(st.total_kb-st.free_kb)/st.total_kb):0)+'%"></div></div>'+(al.length?TB(["App","Size","Flags"],al.map(a=>"<tr><td>"+E(a.entry)+"</td><td>"+E(a.size)+" B</td><td>"+(a.running?"RUN ":"")+(a.autostart?"BOOT":"")+"</td></tr>").join("")):'<div class="sub mt">No user apps installed.</div>'))+
CD("Git Auto-Pull",RF(GIT_F,c)+RW(B("saveGit","Save Git Config","primary")+B("actGit","Sync Now","gold")));
ON("saveHw",()=>savePatch(CF(HW_F)));ON("actBp",()=>runAct("beep"));ON("actVb",()=>runAct("vibrate"));
ON("saveGit",()=>savePatch(CF(GIT_F)));ON("actGit",()=>runAct("git_sync",{force:true}));
}else if(tab==="diag"){
const logs=(snap.logs||[]).map(l=>"["+l.level+"] "+l.text).join("\n")||"(no recent app log lines)";
root.innerHTML=CD("I2C Bus Diagnostics",RW(B("dI2c","Scan I2C Bus 0","primary")+B("dRec","Recover I2C Bus 0"),0)+(i2cRes.length?TB(["Addr","Detected Chip"],i2cRes.map(d=>"<tr><td>"+E(d.addr)+"</td><td>"+E(d.name)+"</td></tr>").join("")):""))+
CD("Config JSON Backup & Restore",RW(B("btnExp","Download Backup JSON")+B("btnImp","Import JSON Below","gold"),0)+'<textarea id="cfgJson" class="mt" placeholder=\'{"hostname":"pylot-node-01","ip_mode":"static",...}\'></textarea>')+
CD("System Logs & Power",'<div class="logbox">'+E(logs)+"</div>"+RW(B("dReb","Reboot")+B("dPwr","Power Off")+B("dRst","Factory Reset NVS","danger")));
ON("dI2c",async()=>{const r=await runAct("i2c_scan",{port:0});if(r&&r.devices){i2cRes=r.devices;render();}});
ON("dRec",()=>runAct("i2c_recover",{port:0}));
ON("btnExp",()=>{const bl=new Blob([JSON.stringify(c,null,2)],{type:"application/json"}),a=document.createElement("a");a.href=URL.createObjectURL(bl);a.download=(c.hostname||"pylotos")+"-config.json";a.click();});
ON("btnImp",()=>{try{savePatch(JSON.parse($("cfgJson").value));}catch(e){toast("Invalid JSON: "+e.message,true);}});
ON("dReb",()=>{if(confirm("Reboot device?"))runAct("reboot");});
ON("dPwr",()=>{if(confirm("Power off device?"))runAct("power_off");});
ON("dRst",()=>{if(confirm("Erase ALL NVS settings?")&&confirm("Confirm Factory Reset?"))runAct("factory_reset");});
}
}
async function uploadOta(file){
if(!token){openAuth();return;}
const st=$("otaStat"),bar=$("otaBar");
st.textContent="Validating & hashing "+file.name+" ("+file.size+" B)...";bar.style.width="10%";
const ab=await file.arrayBuffer(),u8=new Uint8Array(ab);
if(u8.length<36||u8[0]!==0xe9||(new DataView(ab)).getUint32(32,true)!==0xabcd5432){bar.style.width="0%";st.textContent="Error: Expected *-ota.bin ESP-IDF app image";toast("Invalid *-ota.bin header",true);return;}
const digest=sha256Hex(u8);
st.textContent="Staging Asymmetric Recovery (sha256="+digest.slice(0,12)+"...)";bar.style.width="20%";
try{
const sr=await api("/api/admin/ota/stage",{method:"POST",body:{sha256:digest,size:u8.length}});
const recPort=sr.port||8266,recTok=sr.token||"",recBase="http://"+location.hostname+":"+recPort;
st.textContent="Rebooting into Recovery (ota_1) on :"+recPort+"...";bar.style.width="30%";
const deadline=Date.now()+25000;let ready=false;
await new Promise(r=>setTimeout(r,2000));
while(Date.now()<deadline){try{const p=await fetch(recBase+"/api/ota/status",{mode:"cors",cache:"no-store"});if(p.ok){const j=await p.json().catch(()=>({}));if(j.stage==="recovery_ready"){ready=true;break;}}}catch(_){}await new Promise(r=>setTimeout(r,700));}
if(!ready)throw new Error("Recovery did not become ready on :"+recPort);
st.textContent="Streaming to Recovery ota_0 ("+file.name+")...";bar.style.width="35%";
const xhr=new XMLHttpRequest();
xhr.open("POST",recBase+"/api/ota/push");
xhr.setRequestHeader("X-Pylot-Token",recTok);xhr.setRequestHeader("X-Pylot-SHA256",digest);xhr.setRequestHeader("Content-Type","application/octet-stream");
xhr.upload.onprogress=e=>{if(e.lengthComputable)bar.style.width=Math.round(35+60*(e.loaded/e.total))+"%";};
const res=await new Promise((ok,fail)=>{xhr.onload=()=>{try{const j=JSON.parse(xhr.responseText);if(xhr.status>=200&&xhr.status<300)ok(j);else fail(new Error(j.error||"HTTP "+xhr.status));}catch(_){fail(new Error("HTTP "+xhr.status));}};xhr.onerror=()=>fail(new Error("Upload network error"));xhr.send(ab);});
bar.style.width="100%";st.textContent="Firmware flashed! Rebooting ("+(res.slot||"ota_0")+")...";toast("OTA complete — rebooting!");
}catch(e){bar.style.width="0%";st.textContent="Error: "+e.message;toast(e.message,true);}
}
ON("btnRefresh",loadState);
ON("errX",()=>{$("errBar").style.display="none";});
ON("btnUnlock",()=>{if(token){token="";sessionStorage.removeItem("pylot_adm_tok");updAuth();toast("Signed out");}else openAuth();});
ON("authCancel",()=>$("authModal").style.display="none");
ON("authSubmit",doAuth);
$("authPass").onkeydown=e=>{if(e.key==="Enter")doAuth();};
renderNav();loadState();
})();""".splitlines()
)

ADMIN_HTML = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">'
    '<meta name="theme-color" content="#0B1120"><title>PylotOS Control Center</title>'
    '<link rel="icon" type="image/svg+xml" href="/favicon.svg">'
    f"<style>{_ADMIN_CSS}</style></head><body>{_ADMIN_BODY}<script>\n{_ADMIN_JS}\n</script></body></html>"
)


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
