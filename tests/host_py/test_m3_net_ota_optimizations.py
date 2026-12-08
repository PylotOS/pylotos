"""Milestone M3 regression tests: Core 0 C Net/Web/ACME/SSH, sys_ota, Recovery & SPA assets."""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import gen_admin_asset  # noqa: E402
import gen_webui_asset  # noqa: E402


def _parse_c_byte_array(header_text: str, symbol: str) -> bytes:
    m = re.search(
        rf"static\s+const\s+uint8_t\s+{re.escape(symbol)}\[\d+\]\s*=\s*\{{(.*?)\}};",
        header_text,
        re.S,
    )
    assert m is not None, f"Missing C array {symbol}"
    return bytes(int(tok, 16) for tok in re.findall(r"0x[0-9a-fA-F]{2}", m.group(1)))


def test_libs_pylotos_sdk_synced_with_sibling_repo() -> None:
    """Verify libs/pylotos-sdk stays synced with sibling pylotos-sdk and exposes verify_ecdsa."""
    sub_sdk = REPO_ROOT / "libs" / "pylotos-sdk"
    sub_pyi = (sub_sdk / "src" / "sys_ota.pyi").read_text(encoding="utf-8")
    assert "def verify_ecdsa(" in sub_pyi

    mod_ota_c = (REPO_ROOT / "cmodules" / "sys_ota" / "mod_sys_ota.c").read_text(encoding="utf-8")
    assert "MP_ROM_QSTR(MP_QSTR_verify_ecdsa)" in mod_ota_c

    sibling = REPO_ROOT.parent / "pylotos-sdk"
    if sibling.is_dir():
        for rel in (
            "src/sys_ota.pyi",
            "web/ui_renderer.js",
            "src/pylotos/ui/__init__.py",
            "src/pylotos/ui/components.py",
            "src/pylotos/ui/icons.py",
            "src/pylotos/wireless.py",
            "src/pylotos/wired.py",
        ):
            assert (sub_sdk / rel).read_bytes() == (sibling / rel).read_bytes(), (
                f"Drift detected between pylotos-sdk and libs/pylotos-sdk for {rel}"
            )


def test_pylot_ota_nvs_host_c11_standalone_and_with_web_headers(tmp_path: Path) -> None:
    """Strict C11 -pedantic + ASan/UBSan probe of pylot_ota_nvs.h, acme_helpers.h, ssh_helpers.h."""
    gcc = shutil.which("gcc")
    if gcc is None:
        pytest.skip("gcc not installed")

    # 1. Standalone pylot_ota_nvs.h compile (verifies zero ESP_PLATFORM leakage & zero unused-const warnings)
    standalone_c = tmp_path / "probe_standalone.c"
    standalone_c.write_text(
        '#include "pylot_ota_nvs.h"\nint main(void){return pylot_ota_const_time_eq("", "") ? 1 : 0;}\n',
        encoding="utf-8",
    )
    standalone_bin = tmp_path / "probe_standalone"
    subprocess.run(
        [
            gcc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-I",
            str(REPO_ROOT / "cmodules" / "sys_ota" / "include"),
            str(standalone_c),
            "-o",
            str(standalone_bin),
        ],
        check=True,
    )
    subprocess.run([str(standalone_bin)], check=True)

    # 2. Combined TU with pylot_ota_nvs.h + acme_helpers.h + ssh_helpers.h + ASan/UBSan runtime assertions
    combined_c = tmp_path / "probe_combined.c"
    combined_c.write_text(
        r"""
#include <assert.h>
#include <string.h>
#include "pylot_ota_nvs.h"
#include "acme_helpers.h"
#include "ssh_helpers.h"

int main(void) {
    /* Opposite empty-string semantics preserved across both headers */
    assert(!pylot_ota_const_time_eq("", ""));
    assert(!pylot_ota_const_time_eq(NULL, "abc"));
    assert(ssh_ct_eq("", 0u, "", 0u));
    assert(!ssh_ct_eq("a", 1u, "b", 1u));

    /* pylot_ota_wifi_cfg_from_json: all 10 fields, escaped quotes, spoofed nested value, truncation */
    pylot_ota_wifi_cfg_t cfg;
    memset(&cfg, 0, sizeof(cfg));
    const char *blob =
        "{\"note\":\"fake \\\"wifi_ssid\\\":\\\"SPOOFED\\\"\","
        "\"wifi_ssid\":\"Lab\\\"Net\","
        "\"wifi_pass\":\"s3cr3t\\\\pass\","
        "\"wifi2_ssid\":\"BackupAP\","
        "\"wifi2_pass\":\"backup2\","
        "\"hostname\":\"node-01\","
        "\"ip_mode\":\"static\","
        "\"ip_addr\":\"10.0.0.42\","
        "\"ip_mask\":\"255.255.255.0\","
        "\"ip_gw\":\"10.0.0.1\","
        "\"ip_dns1\":\"1.1.1.1\"}";
    pylot_ota_wifi_cfg_from_json(blob, &cfg);
    assert(strcmp(cfg.wifi_ssid, "Lab\"Net") == 0);
    assert(strcmp(cfg.wifi_pass, "s3cr3t\\pass") == 0);
    assert(strcmp(cfg.wifi2_ssid, "BackupAP") == 0);
    assert(strcmp(cfg.wifi2_pass, "backup2") == 0);
    assert(strcmp(cfg.hostname, "node-01") == 0);
    assert(strcmp(cfg.ip_mode, "static") == 0);
    assert(strcmp(cfg.ip_addr, "10.0.0.42") == 0);
    assert(strcmp(cfg.ip_mask, "255.255.255.0") == 0);
    assert(strcmp(cfg.ip_gw, "10.0.0.1") == 0);
    assert(strcmp(cfg.ip_dns1, "1.1.1.1") == 0);

    /* NULL safety + truncation safety */
    pylot_ota_wifi_cfg_from_json(NULL, &cfg);
    pylot_ota_wifi_cfg_from_json(blob, NULL);
    memset(&cfg, 0, sizeof(cfg));
    pylot_ota_wifi_cfg_from_json(
        "{\"wifi_ssid\":\"01234567890123456789012345678901234567890123456789\"}", &cfg);
    assert(strlen(cfg.wifi_ssid) == sizeof(cfg.wifi_ssid) - 1u);

    /* Factored acme_helpers.h JSON helpers resist spoofed keys inside string values */
    char out[64];
    const char *acme_json =
        "{\"ignored\":\"\\\"url\\\":\\\"https://evil.example\\\"\",\"url\":\"https://acme.example/chal\",\"authorizations\":[\"https://acme.example/authz/1\"]}";
    assert(sys_web_json_get_str(acme_json, "url", out, sizeof(out)));
    assert(strcmp(out, "https://acme.example/chal") == 0);
    assert(sys_web_json_get_first_array_str(acme_json, "authorizations", out, sizeof(out)));
    assert(strcmp(out, "https://acme.example/authz/1") == 0);

    return 0;
}
""",
        encoding="utf-8",
    )
    combined_bin = tmp_path / "probe_combined"
    subprocess.run(
        [
            gcc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-fsanitize=address,undefined",
            "-I",
            str(REPO_ROOT / "cmodules" / "sys_ota" / "include"),
            "-I",
            str(REPO_ROOT / "cmodules" / "sys_web"),
            str(combined_c),
            "-o",
            str(combined_bin),
        ],
        check=True,
    )
    subprocess.run([str(combined_bin)], check=True)


def test_sys_ota_verify_ecdsa_export_expected_size_check_and_dynamic_stream() -> None:
    """Verify M3 sys_ota fixes: verify_ecdsa export, dynamic s_rec_stream, expected_size check, dedup."""
    mod_ota = (REPO_ROOT / "cmodules" / "sys_ota" / "mod_sys_ota.c").read_text(encoding="utf-8")
    rec_c = (REPO_ROOT / "recovery" / "main" / "recovery_main.c").read_text(encoding="utf-8")

    # Export & fail-closed verify_ecdsa
    assert "MP_ROM_QSTR(MP_QSTR_verify_ecdsa)" in mod_ota
    assert "MP_DEFINE_CONST_FUN_OBJ_2(sys_ota_verify_ecdsa_obj, sys_ota_verify_ecdsa)" in mod_ota
    assert "pylot_ota_verify_ecdsa_sig(" in mod_ota

    # Dynamic s_rec_stream pointer (zero 372 B static struct in .bss)
    assert re.search(r"static\s+rec_stream_ctx_t\s*\*\s*s_rec_stream\s*=\s*NULL;", mod_ota)
    assert not re.search(r"static\s+rec_stream_ctx_t\s+s_rec_stream\s*=", mod_ota)
    assert "expected_sig[" not in mod_ota

    # expected_size check in 0-arg sys_ota_flash_recovery_finish
    assert "MP_DEFINE_CONST_FUN_OBJ_0(sys_ota_flash_recovery_finish_obj, sys_ota_flash_recovery_finish)" in mod_ota
    assert "s_rec_stream->stream.written != s_rec_stream->expected_size" in mod_ota

    # Shared helpers & stage dedup
    assert "stage_ota_common(" in mod_ota
    assert "pylot_ota_wifi_cfg_load_cfg_json_nvs(" in mod_ota
    assert "pylot_ota_stream_write(" in mod_ota

    # Recovery reuse + critical static test invariants + no 2 KiB stack hbuf
    assert "#ifdef PYLOTOS_OTA_PUBKEY_PEM" in rec_c
    assert "verify_recovery_ecdsa_sig" in rec_c
    assert "pylot_ota_verify_ecdsa_sig(" in rec_c
    assert "pylot_ota_wifi_cfg_load_nvs(" in rec_c
    assert "pylot_ota_stream_write(" in rec_c
    assert "char hbuf[2048]" not in rec_c


def test_mod_sys_web_no_stack_rpc_req_struct_and_table_driven_dicts() -> None:
    """Verify P0-1 stack-overflow fix and table-driven dict helpers in mod_sys_web.c."""
    hdr = (REPO_ROOT / "cmodules" / "sys_web" / "sys_web_internal.h").read_text(encoding="utf-8")
    mod_web = (REPO_ROOT / "cmodules" / "sys_web" / "mod_sys_web.c").read_text(encoding="utf-8")

    # Flexible array member in sys_admin_rpc_req_t + ownership-transfer API
    assert "char body[];" in hdr
    assert "sys_admin_rpc_req_t *sys_admin_take_rpc(void);" in hdr

    # Zero stack-allocated sys_admin_rpc_req_t in sys_web_py_admin_poll_req()
    m = re.search(
        r"static\s+mp_obj_t\s+sys_web_py_admin_poll_req\s*\(void\)\s*\{(.*?)\n\}",
        mod_web,
        re.S,
    )
    assert m is not None
    body = m.group(1)
    assert "sys_admin_take_rpc()" in body
    assert "nlr_push(" in body
    assert "nlr_pop()" in body
    assert "free(req);" in body
    assert not re.search(r"\bsys_admin_rpc_req_t\s+req\b", body)

    # Table-driven dict extract/pack
    assert "dict_extract(" in mod_web
    assert "dict_pack(" in mod_web


def test_acme_client_heap_work_struct_and_dynamic_idle_state() -> None:
    """Verify P0-2 stack-overflow fix, heap acme_work_t, dynamic idle s_acme, and shared EC helpers."""
    acme_c = (REPO_ROOT / "cmodules" / "sys_web" / "acme_client.c").read_text(encoding="utf-8")

    assert "typedef struct" in acme_c and "acme_work_t;" in acme_c
    assert "calloc(1, sizeof(acme_work_t))" in acme_c
    assert "static acme_state_t *s_acme = NULL;" in acme_c
    assert "static sys_acme_cfg_t s_acme_cfg" not in acme_c
    assert "static sys_acme_status_t s_acme_st" not in acme_c
    assert "#define ACME_TASK_STACK  8192" in acme_c
    assert "sys_web_load_or_create_ec_key(\"acct_key\"" in acme_c
    assert "sys_web_ec_pubkey_uncompressed(" in acme_c
    assert "sys_web_ec_sign_rs(" in acme_c
    for tok in ("xTaskCreatePinnedToCore", "duckdns", "cloudflare", "webhook", "ACME_RENEW_DAYS"):
        assert tok in acme_c


def test_web_server_and_sshd_dynamic_bss_and_slot_unification() -> None:
    """Verify dynamic BSS elimination, web_srv_slot_t unification, shared EC helpers, and invariants."""
    web_c = (REPO_ROOT / "cmodules" / "sys_web" / "web_server.c").read_text(encoding="utf-8")
    sshd_c = (REPO_ROOT / "cmodules" / "sys_web" / "sshd.c").read_text(encoding="utf-8")

    # web_server.c unification & dynamic BSS
    assert "web_srv_slot_t" in web_c
    assert "static sys_admin_rpc_req_t *s_rpc_req = NULL;" in web_c
    assert "static sys_admin_rpc_req_t s_rpc_req;" not in web_c
    assert "static char *s_http01_token = NULL;" in web_c
    assert "static char s_http01_token[128]" not in web_c
    assert "ct_str_eq" not in web_c
    assert "ssh_ct_eq(" in web_c
    assert "esp_ota_begin" not in web_c
    for tok in (
        "PYLOT_NET_CORE_ID",
        "httpd_ssl_start",
        "/.well-known/acme-challenge/*",
        "PYLOT_ADMIN_INDEX_GZ",
        "ctrl_port = 32770",
        "ctrl_port = 32771",
        "/api/admin/ota/stage",
        "has_dma_headroom_for_https",
        "PYLOT_HTTP_STACK_SIZE",
        "/generate_204",
        "/hotspot-detect.html",
        "/connecttest.txt",
        "/ncsi.txt",
        "http://192.168.4.1:8080/",
    ):
        assert tok in web_c, f"Missing required invariant token in web_server.c: {tok}"

    # sshd.c dynamic rings & shared EC helpers
    assert "static ssh_rings_t *s_rings = NULL;" in sshd_c
    assert "static ssh_ring_t s_rx_ring" not in sshd_c
    assert "static ssh_ring_t s_tx_ring" not in sshd_c
    assert 'sys_web_load_or_create_ec_key("ssh_hostkey"' in sshd_c
    assert "sys_web_ec_pubkey_uncompressed(" in sshd_c
    assert "sys_web_ec_sign_rs(host_pk, drbg, h_digest, rs)" in sshd_c
    assert "mbedtls_sha256(H, sizeof(H), h_digest, 0)" in sshd_c
    for tok in (
        "ecdh-sha2-nistp256",
        "ecdsa-sha2-nistp256",
        "aes128-ctr",
        "hmac-sha2-256",
        "PYLOT_NET_CORE_ID",
        "SSH_MIN_DMA_FREE_BYTES",
        "MALLOC_CAP_DMA",
    ):
        assert tok in sshd_c, f"Missing required invariant token in sshd.c: {tok}"


def test_webui_and_admin_assets_minified_sha256_and_all_7_tabs(tmp_path: Path) -> None:
    """Verify SPA assets are smaller than M0 baseline, valid JS, exact NIST SHA-256, and all 7 Admin tabs work."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")

    # 1. webui_assets.h size & parity
    web_hdr = (REPO_ROOT / "cmodules" / "sys_web" / "webui_assets.h").read_text(encoding="utf-8")
    web_gz = _parse_c_byte_array(web_hdr, "PYLOT_WEBUI_INDEX_GZ")
    web_svg = _parse_c_byte_array(web_hdr, "PYLOT_WEBUI_FAVICON_SVG")
    assert 1500 < len(web_gz) < 7680  # 7.5 KiB ceiling including PylotCSS web renderer
    assert 100 < len(web_svg) < 649
    assert gzip.decompress(web_gz).decode("utf-8") == gen_webui_asset.build_index_html()

    # 2. admin_assets.h size & exact regeneration
    adm_hdr = (REPO_ROOT / "cmodules" / "sys_web" / "admin_assets.h").read_text(encoding="utf-8")
    adm_gz = _parse_c_byte_array(adm_hdr, "PYLOT_ADMIN_INDEX_GZ")
    assert 3000 < len(adm_gz) < 11691
    out_copy = tmp_path / "admin_assets.h"
    raw_len, gz_len = gen_admin_asset.generate_header(out_path=out_copy)
    assert 3000 < gz_len < 11691
    assert raw_len == len(gen_admin_asset.ADMIN_HTML.encode("utf-8"))
    assert gzip.decompress(adm_gz).decode("utf-8") == gen_admin_asset.ADMIN_HTML
    assert (
        gzip.decompress(_parse_c_byte_array(out_copy.read_text(encoding="utf-8"), "PYLOT_ADMIN_INDEX_GZ")).decode("utf-8")
        == gen_admin_asset.ADMIN_HTML
    )

    adm_html = gzip.decompress(adm_gz).decode("utf-8")
    m = re.search(r"<script>(.*?)</script>", adm_html, re.S)
    assert m is not None
    adm_js = m.group(1)

    # 3. Verify pure-JS sha256Hex against NIST vectors + exercise all 7 Admin tabs in Node VM (no crypto.subtle)
    esp_img = bytes([0xE9]) + bytes(31) + (0xABCD5432).to_bytes(4, "little") + bytes(range(220))
    expected_vectors = {
        "empty": hashlib.sha256(b"").hexdigest(),
        "abc": hashlib.sha256(b"abc").hexdigest(),
        "esp": hashlib.sha256(esp_img).hexdigest(),
    }

    harness = tmp_path / "admin_spa_probe.js"
    harness.write_text(
        f"""
const vm = require("vm");
const assert = require("assert");
const scriptSrc = {json.dumps(adm_js)};
const expected = {json.dumps(expected_vectors)};
const espBytes = Uint8Array.from({json.dumps(list(esp_img))});

// First verify prime-computed pure-JS sha256Hex matches NIST FIPS 180-4 vectors
const shaSandbox = {{ TextEncoder, Uint8Array, Uint32Array, DataView, Math }};
const shaStart = scriptSrc.indexOf("const K=[],H0=[]");
const shaEnd = scriptSrc.indexOf("async function api(");
assert(shaStart >= 0 && shaEnd > shaStart, "sha256Hex block not found");
vm.runInNewContext(scriptSrc.slice(shaStart, shaEnd) + "; this._sha = sha256Hex;", shaSandbox);
assert.strictEqual(shaSandbox._sha(""), expected.empty);
assert.strictEqual(shaSandbox._sha("abc"), expected.abc);
assert.strictEqual(shaSandbox._sha(espBytes), expected.esp);

// Exercise all 7 tabs, config save, action trigger, and single-JSON /api/admin/ota/stage
const calls = [];
const elements = new Map();
function makeEl(id) {{
  if (elements.has(id)) return elements.get(id);
  let _html = "";
  const el = {{
    id, value: "", checked: false, textContent: "", className: "",
    style: {{}}, dataset: {{}}, files: [],
    classList: {{ add(){{}}, remove(){{}} }},
    focus(){{}}, click(){{}},
    _tabs: [],
    set innerHTML(v) {{
      _html = String(v);
      this._tabs = [];
      for (const m of _html.matchAll(/data-tab=["']([^"']+)["']/g)) {{
        const btn = makeEl("tab_" + m[1]);
        btn.dataset = {{ tab: m[1] }};
        this._tabs.push(btn);
      }}
      for (const m of _html.matchAll(/id=["']([^"']+)["']/g)) {{
        makeEl(m[1]);
      }}
    }},
    get innerHTML() {{ return _html; }},
    querySelectorAll(sel) {{
      if (sel === "[data-tab]") return this._tabs;
      return [];
    }},
  }};
  elements.set(id, el);
  return el;
}}

const snap = {{
  version: "0.1.0-bench",
  board: {{ board_name: "NanoC6" }},
  config: {{
    hostname: "pylot-test", ip_mode: "dhcp", wifi_ssid: "LabWiFi",
    admin_http_port: 8080, admin_https_port: 8443, web_http_port: 80,
    web_https_port: 443, ssh_port: 22, ssh_user: "admin", ota_channel: "stable",
    ota_repo: "PylotOS/pylotos", boot_mode: "launcher", post_mode: "quick",
    brightness: 80, sleep_sec: 300, charge_ma: 0, sound: true,
    git_sync_interval_s: 3600, acme_challenge: "dns-01", acme_dns_provider: "duckdns",
  }},
  secrets: {{ has_admin_pass: true }},
  memory: {{ heap_free_kb: 120, heap_min_kb: 90, psram_kb: 0 }},
  power: {{ present: false }},
  wifi: {{ ip: "192.168.1.50", ssid: "LabWiFi", ap_active: false }},
  web: {{ web: {{}}, acme: {{ state: "idle" }}, admin: {{ http_running: true }}, ssh: {{}} }},
  ota: {{ running_slot: "ota_0", next_slot: "ota_1", rollback_pending: false }},
  apps: {{ storage: {{ free_kb: 400, total_kb: 512 }}, apps: [] }},
  logs: [{{ level: "INFO", text: "boot ok" }}],
}};

const store = new Map([["pylot_adm_tok", "tok-test-123"]]);
const ctx = {{
  document: {{
    getElementById: (id) => makeEl(id),
    createElement: () => ({{ href: "", download: "", click(){{}} }}),
  }},
  sessionStorage: {{
    getItem: (k) => store.get(k) || null,
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  }},
  location: {{ hostname: "192.168.1.50" }},
  confirm: () => true,
  TextEncoder, Uint8Array, Uint32Array, DataView, Math, Date, JSON, Promise, Error, Object, String, Number, Array,
  Blob: class {{}},
  URL: {{ createObjectURL: () => "blob:test" }},
  setTimeout: (fn) => {{ return 1; }},
  clearTimeout: () => {{}},
  fetch: async (url, opts) => {{
    calls.push({{ url, method: (opts && opts.method) || "GET", body: opts && opts.body }});
    if (url.startsWith("/api/admin/state")) return {{ ok: true, status: 200, json: async () => snap }};
    if (url === "/api/admin/config") return {{ ok: true, status: 200, json: async () => ({{ updated: ["hostname"], snapshot: snap }}) }};
    if (url === "/api/admin/action") return {{ ok: true, status: 200, json: async () => ({{ message: "OK" }}) }};
    if (url === "/api/admin/ota/stage") return {{ ok: true, status: 200, json: async () => ({{ port: 8266, token: "push-tok-123" }}) }};
    return {{ ok: false, status: 404, json: async () => ({{ error: "not found" }}) }};
  }},
}};

vm.runInNewContext(scriptSrc, ctx);
(async () => {{
  await new Promise(r => setImmediate(r));
  // Click through all 7 tabs
  for (const t of ["dash", "net", "svc", "sec", "fw", "hw", "diag"]) {{
    const btn = elements.get("tab_" + t);
    assert(btn && typeof btn.onclick === "function", "Missing tab button: " + t);
    btn.onclick();
    assert(elements.get("content").innerHTML.length > 50, "Empty content on tab: " + t);
  }}
  // Save config on net tab
  elements.get("tab_net").onclick();
  elements.get("n_hn").value = "pylot-woz";
  elements.get("saveNet").onclick();
  await new Promise(r => setImmediate(r));
  const cfgCall = calls.find(c => c.url === "/api/admin/config");
  assert(cfgCall, "Config save did not POST /api/admin/config");
  const cfgParsed = JSON.parse(cfgCall.body);
  assert.strictEqual(cfgParsed.hostname, "pylot-woz");

  // Trigger action on dash tab
  elements.get("tab_dash").onclick();
  elements.get("actLoc").onclick();
  await new Promise(r => setImmediate(r));
  const actCall = calls.find(c => c.url === "/api/admin/action");
  assert(actCall && JSON.parse(actCall.body).action === "locate");

  // Trigger OTA stage on fw tab and confirm single-JSON-encoded body
  elements.get("tab_fw").onclick();
  const fi = elements.get("otaFile");
  fi.files = [{{ name: "test-ota.bin", size: espBytes.length, arrayBuffer: async () => espBytes.buffer.slice(espBytes.byteOffset, espBytes.byteOffset + espBytes.byteLength) }}];
  fi.onchange();
  await new Promise(r => setImmediate(r));
  await new Promise(r => setImmediate(r));
  const stageCall = calls.find(c => c.url === "/api/admin/ota/stage");
  assert(stageCall, "OTA upload did not call /api/admin/ota/stage");
  const stageParsed = JSON.parse(stageCall.body);
  assert.strictEqual(typeof stageParsed, "object");
  assert.strictEqual(stageParsed.sha256, expected.esp);
  assert.strictEqual(stageParsed.size, espBytes.length);
  console.log("ADMIN_SPA_ALL_7_TABS_OK");
}})().catch(err => {{ console.error(err); process.exit(1); }});
""",
        encoding="utf-8",
    )
    res = subprocess.run([node, str(harness)], capture_output=True, text=True, check=True)
    assert "ADMIN_SPA_ALL_7_TABS_OK" in res.stdout


def test_recovery_sdkconfig_slimming_and_invariants() -> None:
    """Verify recovery/sdkconfig.defaults* remove deprecated IDF v5.5.6 keys while keeping all features."""
    rec_dir = REPO_ROOT / "recovery"
    base = (rec_dir / "sdkconfig.defaults").read_text(encoding="utf-8")
    c6 = (rec_dir / "sdkconfig.defaults.esp32c6").read_text(encoding="utf-8")
    s3 = (rec_dir / "sdkconfig.defaults.esp32s3").read_text(encoding="utf-8")
    c3 = (rec_dir / "sdkconfig.defaults.esp32c3").read_text(encoding="utf-8")
    esp32 = (rec_dir / "sdkconfig.defaults.esp32").read_text(encoding="utf-8")

    all_text = "\n".join([base, c6, s3, c3, esp32])
    deprecated_keys = (
        "CONFIG_NEWLIB_NANO_FORMAT=",
        "CONFIG_ESP_WIFI_HE_SUPPORT=",
        "CONFIG_MBEDTLS_KEY_EXCHANGE_DHE_RSA_ENABLED=",
        "CONFIG_HTTP_MAX_HEADER_LEN=",
        "CONFIG_LWIP_IGMP=",
        "CONFIG_MBEDTLS_SSL_MAX_FRAGMENT_LENGTH=",
        "CONFIG_MBEDTLS_CIPHER_MODE_CFB=",
        "CONFIG_MBEDTLS_CIPHER_MODE_OFB=",
        "CONFIG_MBEDTLS_CIPHER_MODE_CTR=",
        "CONFIG_MBEDTLS_AES_ROM_TABLES=",
        "CONFIG_MBEDTLS_ARIA_C=",
    )
    for bad in deprecated_keys:
        assert bad not in all_text, f"Deprecated/nonexistent IDF v5.5.6 key still present: {bad}"

    # Must NOT disable WPA3-SAE
    assert "CONFIG_ESP_WIFI_ENABLE_WPA3_SAE=n" not in all_text

    # C6 ROM format match & secondary console slimming
    assert "CONFIG_LIBC_NEWLIB_NANO_FORMAT=n" in c6
    assert "CONFIG_ESP_CONSOLE_SECONDARY_NONE=y" in c6
    assert "CONFIG_ESP_CONSOLE_SECONDARY_NONE=y" in s3
    assert "CONFIG_ESP_CONSOLE_SECONDARY_NONE=y" in c3

    # Mandatory Recovery safety, TLS 1.2 & OTA invariants
    for req in (
        "CONFIG_LIBC_NEWLIB_NANO_FORMAT=y",
        "CONFIG_ESP_HTTP_CLIENT_ENABLE_HTTPS=y",
        "CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y",
        "CONFIG_APP_REPRODUCIBLE_BUILD=y",
        "CONFIG_ESP_TASK_WDT_EN=y",
        "CONFIG_MBEDTLS_TLS_CLIENT_ONLY=y",
        "CONFIG_MBEDTLS_ECP_DP_SECP256R1_ENABLED=y",
        "CONFIG_MBEDTLS_ECP_DP_SECP384R1_ENABLED=y",
        "CONFIG_MBEDTLS_ECP_DP_CURVE25519_ENABLED=y",
    ):
        assert req in base, f"Missing required Recovery config in sdkconfig.defaults: {req}"


def test_bug_m3_1_ota_stream_rejects_post_failure_chunks_and_http_guards(tmp_path: Path) -> None:
    """BUG-M3-1 regression: direct pylot_ota_stream_write() multi-chunk state-machine test (C11 + ASan/UBSan)."""
    gcc = shutil.which("gcc")
    if gcc is None:
        pytest.skip("gcc not installed")

    stubs = tmp_path / "stubs"
    (stubs / "mbedtls").mkdir(parents=True)

    (stubs / "esp_partition.h").write_text(
        "#pragma once\n"
        "#include <stdint.h>\n"
        "typedef int esp_err_t;\n"
        "#define ESP_OK 0\n"
        "#define ESP_ERR_NO_MEM 0x101\n"
        "#define ESP_ERR_INVALID_ARG 0x102\n"
        "#define ESP_ERR_INVALID_STATE 0x103\n"
        "#define ESP_ERR_INVALID_SIZE 0x104\n"
        "#define ESP_ERR_OTA_VALIDATE_FAILED 0x1503\n"
        "typedef struct { uint32_t size; } esp_partition_t;\n",
        encoding="utf-8",
    )
    (stubs / "esp_ota_ops.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "typedef uint32_t esp_ota_handle_t;\n"
        "#define OTA_WITH_SEQUENTIAL_WRITES 0xFFFFFFFEu\n"
        "esp_err_t esp_ota_begin(const esp_partition_t *part, size_t image_size, esp_ota_handle_t *out_handle);\n"
        "esp_err_t esp_ota_write(esp_ota_handle_t handle, const void *data, size_t size);\n"
        "esp_err_t esp_ota_abort(esp_ota_handle_t handle);\n",
        encoding="utf-8",
    )
    (stubs / "mbedtls" / "sha256.h").write_text(
        "#pragma once\n"
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "typedef struct { int active; } mbedtls_sha256_context;\n"
        "void mbedtls_sha256_init(mbedtls_sha256_context *ctx);\n"
        "int mbedtls_sha256_starts(mbedtls_sha256_context *ctx, int is224);\n"
        "int mbedtls_sha256_update(mbedtls_sha256_context *ctx, const unsigned char *input, size_t ilen);\n"
        "int mbedtls_sha256_finish(mbedtls_sha256_context *ctx, unsigned char output[32]);\n"
        "void mbedtls_sha256_free(mbedtls_sha256_context *ctx);\n",
        encoding="utf-8",
    )
    (stubs / "nvs.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "typedef uint32_t nvs_handle_t;\n"
        "typedef enum { NVS_READONLY = 0, NVS_READWRITE = 1 } nvs_open_mode_t;\n"
        "static inline esp_err_t nvs_open(const char *ns, nvs_open_mode_t mode, nvs_handle_t *h) {\n"
        "    (void)ns; (void)mode; (void)h; return ESP_ERR_INVALID_STATE;\n"
        "}\n"
        "static inline esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *v, size_t *l) {\n"
        "    (void)h; (void)k; (void)v; (void)l; return ESP_ERR_INVALID_STATE;\n"
        "}\n"
        "static inline esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_OK;\n"
        "}\n"
        "static inline void nvs_close(nvs_handle_t h) { (void)h; }\n",
        encoding="utf-8",
    )

    probe_c = tmp_path / "probe_bug_m3_1.c"
    probe_c.write_text(
        r"""
#include <assert.h>
#include <string.h>
#include "pylot_ota_nvs.h"

static int g_ota_begin_calls = 0;
static int g_ota_write_calls = 0;
static int g_invalid_handle_writes = 0;
static int g_ota_abort_calls = 0;
static int g_sha_updates = 0;
static esp_err_t g_ota_begin_rc = ESP_OK;

static void reset_counters(void) {
    g_ota_begin_calls = 0;
    g_ota_write_calls = 0;
    g_invalid_handle_writes = 0;
    g_ota_abort_calls = 0;
    g_sha_updates = 0;
    g_ota_begin_rc = ESP_OK;
}

esp_err_t esp_ota_begin(const esp_partition_t *part, size_t image_size, esp_ota_handle_t *out_handle) {
    (void)part;
    (void)image_size;
    ++g_ota_begin_calls;
    if (g_ota_begin_rc != ESP_OK) {
        return g_ota_begin_rc;
    }
    *out_handle = 0x42u;
    return ESP_OK;
}

esp_err_t esp_ota_write(esp_ota_handle_t handle, const void *data, size_t size) {
    (void)data;
    (void)size;
    ++g_ota_write_calls;
    if (handle != 0x42u) {
        ++g_invalid_handle_writes;
        return ESP_ERR_INVALID_ARG;
    }
    return ESP_OK;
}

esp_err_t esp_ota_abort(esp_ota_handle_t handle) {
    assert(handle == 0x42u);
    ++g_ota_abort_calls;
    return ESP_OK;
}

void mbedtls_sha256_init(mbedtls_sha256_context *ctx) { ctx->active = 0; }
int mbedtls_sha256_starts(mbedtls_sha256_context *ctx, int is224) {
    (void)is224;
    ctx->active = 1;
    return 0;
}
int mbedtls_sha256_update(mbedtls_sha256_context *ctx, const unsigned char *input, size_t ilen) {
    (void)ctx;
    (void)input;
    (void)ilen;
    ++g_sha_updates;
    return 0;
}
int mbedtls_sha256_finish(mbedtls_sha256_context *ctx, unsigned char output[32]) {
    (void)ctx;
    memset(output, 0xAA, 32);
    return 0;
}
void mbedtls_sha256_free(mbedtls_sha256_context *ctx) { ctx->active = 0; }

static void make_valid_header(uint8_t *buf, size_t len) {
    memset(buf, 0, len);
    buf[0] = 0xE9u;
    buf[32] = 0x32u;
    buf[33] = 0x54u;
    buf[34] = 0xCDu;
    buf[35] = 0xABu;
}

int main(void) {
    esp_partition_t part = { 4096u };
    pylot_ota_stream_t s;
    uint8_t chunk1[64];
    uint8_t chunk2[32];
    memset(chunk2, 0x5Au, sizeof(chunk2));

    /* Case 1a: Bad image magic byte 0 (0x00) followed by Chunk 2 & Chunk 3 */
    reset_counters();
    memset(chunk1, 0, sizeof(chunk1));
    pylot_ota_stream_init(&s, &part, part.size);
    assert(pylot_ota_stream_write(&s, chunk1, sizeof(chunk1)) == ESP_ERR_OTA_VALIDATE_FAILED);
    assert(s.hdr_len == PYLOT_HDR_CHECK_LEN);
    assert(!s.began);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    assert(pylot_ota_stream_write(&s, chunk2, sizeof(chunk2)) == ESP_ERR_INVALID_STATE);
    assert(pylot_ota_stream_write(&s, chunk1, sizeof(chunk1)) == ESP_ERR_INVALID_STATE);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&s);
    assert(g_ota_abort_calls == 0);

    /* Case 1b: Bad app_desc magic (0xE9 ok, wrong 0xABCD5432 word) followed by Chunk 2 */
    reset_counters();
    make_valid_header(chunk1, sizeof(chunk1));
    chunk1[35] = 0x00u;
    pylot_ota_stream_init(&s, &part, part.size);
    assert(pylot_ota_stream_write(&s, chunk1, sizeof(chunk1)) == ESP_ERR_OTA_VALIDATE_FAILED);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    assert(pylot_ota_stream_write(&s, chunk2, sizeof(chunk2)) == ESP_ERR_INVALID_STATE);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&s);

    /* Case 2: Valid 36-byte header exceeding max_size (36 B > 32 B) followed by Chunk 2 */
    reset_counters();
    make_valid_header(chunk1, sizeof(chunk1));
    pylot_ota_stream_init(&s, &part, 32u);
    assert(pylot_ota_stream_write(&s, chunk1, PYLOT_HDR_CHECK_LEN) == ESP_ERR_INVALID_SIZE);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    assert(pylot_ota_stream_write(&s, chunk2, sizeof(chunk2)) == ESP_ERR_INVALID_STATE);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&s);

    /* Case 3: esp_ota_begin() failure followed by Chunk 2 */
    reset_counters();
    g_ota_begin_rc = ESP_ERR_NO_MEM;
    make_valid_header(chunk1, sizeof(chunk1));
    pylot_ota_stream_init(&s, &part, part.size);
    assert(pylot_ota_stream_write(&s, chunk1, sizeof(chunk1)) == ESP_ERR_NO_MEM);
    assert(g_ota_begin_calls == 1);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    assert(pylot_ota_stream_write(&s, chunk2, sizeof(chunk2)) == ESP_ERR_INVALID_STATE);
    assert(g_ota_begin_calls == 1);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&s);

    /* Case 4: Happy path multi-chunk stream + post-abort rejection */
    reset_counters();
    make_valid_header(chunk1, sizeof(chunk1));
    pylot_ota_stream_init(&s, &part, part.size);
    assert(pylot_ota_stream_write(&s, chunk1, sizeof(chunk1)) == ESP_OK);
    assert(pylot_ota_stream_write(&s, chunk2, sizeof(chunk2)) == ESP_OK);
    assert(g_ota_begin_calls == 1);
    assert(g_ota_write_calls == 3);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 3);
    assert(s.written == sizeof(chunk1) + sizeof(chunk2));
    pylot_ota_stream_abort(&s);
    assert(g_ota_abort_calls == 1);
    assert(pylot_ota_stream_write(&s, chunk2, sizeof(chunk2)) == ESP_ERR_INVALID_STATE);
    assert(g_ota_write_calls == 3);
    assert(g_invalid_handle_writes == 0);

    return 0;
}
""",
        encoding="utf-8",
    )

    probe_bin = tmp_path / "probe_bug_m3_1"
    subprocess.run(
        [
            gcc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-DESP_PLATFORM=1",
            "-fsanitize=address,undefined",
            "-I",
            str(stubs),
            "-I",
            str(REPO_ROOT / "cmodules" / "sys_ota" / "include"),
            str(probe_c),
            "-o",
            str(probe_bin),
        ],
        check=True,
    )
    subprocess.run([str(probe_bin)], check=True)


def test_bug_m3_1_real_http_event_handlers_mod_sys_ota_and_recovery(tmp_path: Path) -> None:
    """BUG-M3-1 regression: compile real mod_sys_ota.c and recovery_main.c under ASan/UBSan."""
    gcc = shutil.which("gcc")
    if gcc is None:
        pytest.skip("gcc not installed")

    # -------------------------------------------------------------------------
    # 1. Real cmodules/sys_ota/mod_sys_ota.c (`rec_http_event_handler`)
    # -------------------------------------------------------------------------
    ota_stubs = tmp_path / "stubs_mod_sys_ota"
    (ota_stubs / "mbedtls").mkdir(parents=True)
    (ota_stubs / "py").mkdir(parents=True)

    (ota_stubs / "esp_partition.h").write_text(
        "#pragma once\n"
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "typedef int esp_err_t;\n"
        "#define ESP_OK 0\n"
        "#define ESP_FAIL -1\n"
        "#define ESP_ERR_NO_MEM 0x101\n"
        "#define ESP_ERR_INVALID_ARG 0x102\n"
        "#define ESP_ERR_INVALID_STATE 0x103\n"
        "#define ESP_ERR_INVALID_SIZE 0x104\n"
        "#define ESP_ERR_NOT_FOUND 0x105\n"
        "#define ESP_ERR_TIMEOUT 0x107\n"
        "#define ESP_ERR_OTA_VALIDATE_FAILED 0x1503\n"
        "typedef enum { ESP_PARTITION_TYPE_APP = 0 } esp_partition_type_t;\n"
        "typedef enum {\n"
        "    ESP_PARTITION_SUBTYPE_APP_OTA_0 = 0x10,\n"
        "    ESP_PARTITION_SUBTYPE_APP_OTA_1 = 0x11,\n"
        "} esp_partition_subtype_t;\n"
        "typedef struct {\n"
        "    esp_partition_subtype_t subtype;\n"
        "    uint32_t size;\n"
        "    char label[17];\n"
        "} esp_partition_t;\n"
        "const esp_partition_t *esp_partition_find_first(esp_partition_type_t t,\n"
        "                                                esp_partition_subtype_t st,\n"
        "                                                const char *label);\n"
        "esp_err_t esp_partition_read(const esp_partition_t *p, size_t off, void *dst, size_t sz);\n",
        encoding="utf-8",
    )
    (ota_stubs / "esp_ota_ops.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "typedef uint32_t esp_ota_handle_t;\n"
        "#define OTA_WITH_SEQUENTIAL_WRITES 0xFFFFFFFEu\n"
        "typedef enum {\n"
        "    ESP_OTA_IMG_NEW = 0,\n"
        "    ESP_OTA_IMG_PENDING_VERIFY = 1,\n"
        "    ESP_OTA_IMG_VALID = 2,\n"
        "    ESP_OTA_IMG_INVALID = 3,\n"
        "    ESP_OTA_IMG_ABORTED = 4,\n"
        "    ESP_OTA_IMG_UNDEFINED = 5,\n"
        "} esp_ota_img_states_t;\n"
        "esp_err_t esp_ota_begin(const esp_partition_t *part, size_t image_size, esp_ota_handle_t *h);\n"
        "esp_err_t esp_ota_write(esp_ota_handle_t h, const void *data, size_t size);\n"
        "esp_err_t esp_ota_end(esp_ota_handle_t h);\n"
        "esp_err_t esp_ota_abort(esp_ota_handle_t h);\n"
        "const esp_partition_t *esp_ota_get_running_partition(void);\n"
        "const esp_partition_t *esp_ota_get_boot_partition(void);\n"
        "esp_err_t esp_ota_get_state_partition(const esp_partition_t *p, esp_ota_img_states_t *st);\n"
        "esp_err_t esp_ota_mark_app_valid_cancel_rollback(void);\n"
        "esp_err_t esp_ota_mark_app_invalid_rollback_and_reboot(void);\n"
        "esp_err_t esp_ota_set_boot_partition(const esp_partition_t *p);\n",
        encoding="utf-8",
    )
    (ota_stubs / "esp_crt_bundle.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "esp_err_t esp_crt_bundle_attach(void *conf);\n",
        encoding="utf-8",
    )
    (ota_stubs / "esp_system.h").write_text(
        "#pragma once\nvoid esp_restart(void);\n",
        encoding="utf-8",
    )
    (ota_stubs / "esp_http_client.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "typedef struct esp_http_client *esp_http_client_handle_t;\n"
        "typedef enum {\n"
        "    HTTP_EVENT_ERROR = 0,\n"
        "    HTTP_EVENT_ON_CONNECTED,\n"
        "    HTTP_EVENT_HEADERS_SENT,\n"
        "    HTTP_EVENT_ON_HEADER,\n"
        "    HTTP_EVENT_ON_DATA,\n"
        "    HTTP_EVENT_ON_FINISH,\n"
        "    HTTP_EVENT_DISCONNECTED,\n"
        "    HTTP_EVENT_REDIRECT,\n"
        "} esp_http_client_event_id_t;\n"
        "typedef struct {\n"
        "    esp_http_client_event_id_t event_id;\n"
        "    esp_http_client_handle_t client;\n"
        "    void *data;\n"
        "    int data_len;\n"
        "    void *user_data;\n"
        "    char *header_key;\n"
        "    char *header_value;\n"
        "} esp_http_client_event_t;\n"
        "typedef esp_err_t (*http_event_handle_cb)(esp_http_client_event_t *evt);\n"
        "typedef struct {\n"
        "    const char *url;\n"
        "    const char *cert_pem;\n"
        "    esp_err_t (*crt_bundle_attach)(void *conf);\n"
        "    int timeout_ms;\n"
        "    int buffer_size;\n"
        "    int buffer_size_tx;\n"
        "    int max_redirection_count;\n"
        "    const char *user_agent;\n"
        "    http_event_handle_cb event_handler;\n"
        "    void *user_data;\n"
        "} esp_http_client_config_t;\n"
        "esp_http_client_handle_t esp_http_client_init(const esp_http_client_config_t *cfg);\n"
        "esp_err_t esp_http_client_set_header(esp_http_client_handle_t c, const char *k, const char *v);\n"
        "esp_err_t esp_http_client_perform(esp_http_client_handle_t c);\n"
        "int esp_http_client_get_status_code(esp_http_client_handle_t c);\n"
        "int64_t esp_http_client_get_content_length(esp_http_client_handle_t c);\n"
        "esp_err_t esp_http_client_cleanup(esp_http_client_handle_t c);\n",
        encoding="utf-8",
    )
    (ota_stubs / "nvs.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "typedef uint32_t nvs_handle_t;\n"
        "typedef enum { NVS_READONLY = 0, NVS_READWRITE = 1 } nvs_open_mode_t;\n"
        "static inline esp_err_t nvs_open(const char *ns, nvs_open_mode_t m, nvs_handle_t *h) {\n"
        "    (void)ns; (void)m; (void)h; return ESP_ERR_NOT_FOUND;\n"
        "}\n"
        "static inline esp_err_t nvs_get_str(nvs_handle_t h, const char *k, char *v, size_t *l) {\n"
        "    (void)h; (void)k; (void)v; (void)l; return ESP_ERR_NOT_FOUND;\n"
        "}\n"
        "static inline esp_err_t nvs_set_str(nvs_handle_t h, const char *k, const char *v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_OK;\n"
        "}\n"
        "static inline esp_err_t nvs_get_u8(nvs_handle_t h, const char *k, uint8_t *v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_ERR_NOT_FOUND;\n"
        "}\n"
        "static inline esp_err_t nvs_set_u8(nvs_handle_t h, const char *k, uint8_t v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_OK;\n"
        "}\n"
        "static inline esp_err_t nvs_get_u16(nvs_handle_t h, const char *k, uint16_t *v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_ERR_NOT_FOUND;\n"
        "}\n"
        "static inline esp_err_t nvs_set_u16(nvs_handle_t h, const char *k, uint16_t v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_OK;\n"
        "}\n"
        "static inline esp_err_t nvs_get_u32(nvs_handle_t h, const char *k, uint32_t *v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_ERR_NOT_FOUND;\n"
        "}\n"
        "static inline esp_err_t nvs_set_u32(nvs_handle_t h, const char *k, uint32_t v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_OK;\n"
        "}\n"
        "static inline esp_err_t nvs_get_i32(nvs_handle_t h, const char *k, int32_t *v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_ERR_NOT_FOUND;\n"
        "}\n"
        "static inline esp_err_t nvs_set_i32(nvs_handle_t h, const char *k, int32_t v) {\n"
        "    (void)h; (void)k; (void)v; return ESP_OK;\n"
        "}\n"
        "static inline esp_err_t nvs_erase_key(nvs_handle_t h, const char *k) {\n"
        "    (void)h; (void)k; return ESP_OK;\n"
        "}\n"
        "static inline esp_err_t nvs_commit(nvs_handle_t h) { (void)h; return ESP_OK; }\n"
        "static inline void nvs_close(nvs_handle_t h) { (void)h; }\n",
        encoding="utf-8",
    )
    (ota_stubs / "mbedtls" / "sha256.h").write_text(
        "#pragma once\n"
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "typedef struct { int active; } mbedtls_sha256_context;\n"
        "void mbedtls_sha256_init(mbedtls_sha256_context *ctx);\n"
        "int mbedtls_sha256_starts(mbedtls_sha256_context *ctx, int is224);\n"
        "int mbedtls_sha256_update(mbedtls_sha256_context *ctx, const unsigned char *in, size_t len);\n"
        "int mbedtls_sha256_finish(mbedtls_sha256_context *ctx, unsigned char out[32]);\n"
        "void mbedtls_sha256_free(mbedtls_sha256_context *ctx);\n"
        "static inline int mbedtls_sha256(const unsigned char *in, size_t len, unsigned char out[32], int is224) {\n"
        "    (void)in; (void)len; (void)is224; for (int i = 0; i < 32; ++i) out[i] = 0; return 0;\n"
        "}\n",
        encoding="utf-8",
    )
    (ota_stubs / "py" / "mpthread.h").write_text("#pragma once\n#define MICROPY_PY_THREAD 0\n", encoding="utf-8")
    (ota_stubs / "py" / "nlr.h").write_text("#pragma once\n", encoding="utf-8")
    (ota_stubs / "py" / "obj.h").write_text(
        "#pragma once\n"
        "#include <stdbool.h>\n"
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "typedef void *mp_obj_t;\n"
        "typedef intptr_t mp_int_t;\n"
        "typedef uintptr_t mp_uint_t;\n"
        "typedef const void *mp_rom_obj_t;\n"
        "typedef struct { int unused; } mp_obj_type_t;\n"
        "typedef struct { const mp_obj_type_t *type; } mp_obj_base_t;\n"
        "typedef struct { void *buf; size_t len; } mp_buffer_info_t;\n"
        "typedef struct { mp_obj_t key; mp_obj_t value; } mp_map_elem_t;\n"
        "typedef struct { size_t alloc; mp_map_elem_t *table; } mp_map_t;\n"
        "typedef struct { mp_rom_obj_t key; mp_rom_obj_t value; } mp_rom_map_elem_t;\n"
        "typedef struct { const mp_rom_map_elem_t *table; size_t len; } mp_obj_dict_t;\n"
        "typedef struct { mp_obj_base_t base; mp_obj_dict_t *globals; } mp_obj_module_t;\n"
        "typedef struct { const void *fn; } mp_obj_fun_builtin_t;\n"
        "#define MP_BUFFER_READ 1\n"
        "#define MP_ERROR_TEXT(s) (s)\n"
        "#define mp_const_none ((mp_obj_t)0)\n"
        "#define mp_const_false ((mp_obj_t)1)\n"
        "#define mp_const_true ((mp_obj_t)2)\n"
        "#define mp_const_empty_bytes ((mp_obj_t)3)\n"
        "#define MP_OBJ_NEW_QSTR(q) ((mp_obj_t)(uintptr_t)(q))\n"
        "#define MP_OBJ_NEW_SMALL_INT(v) ((mp_obj_t)(uintptr_t)(v))\n"
        "#define MP_ROM_QSTR(q) ((mp_rom_obj_t)(uintptr_t)(q))\n"
        "#define MP_ROM_PTR(p) ((mp_rom_obj_t)(p))\n"
        "#define MP_DEFINE_CONST_FUN_OBJ_0(name, fn) const mp_obj_fun_builtin_t name = { (const void *)(uintptr_t)(fn) }\n"
        "#define MP_DEFINE_CONST_FUN_OBJ_1(name, fn) const mp_obj_fun_builtin_t name = { (const void *)(uintptr_t)(fn) }\n"
        "#define MP_DEFINE_CONST_FUN_OBJ_2(name, fn) const mp_obj_fun_builtin_t name = { (const void *)(uintptr_t)(fn) }\n"
        "#define MP_DEFINE_CONST_FUN_OBJ_VAR_BETWEEN(name, lo, hi, fn) const mp_obj_fun_builtin_t name = { (const void *)(uintptr_t)(fn) }\n"
        "#define MP_DEFINE_CONST_DICT(name, tbl) const mp_obj_dict_t name = { (tbl), sizeof(tbl) / sizeof((tbl)[0]) }\n"
        "#define MP_REGISTER_MODULE(q, mod) typedef int mp_reg_##q##_t\n"
        "enum {\n"
        "    MP_QSTR___name__ = 1, MP_QSTR_sys_ota, MP_QSTR_status, MP_QSTR_confirm_boot,\n"
        "    MP_QSTR_rollback, MP_QSTR_boot_fail_inc, MP_QSTR_boot_fail_clear,\n"
        "    MP_QSTR_stage_pull, MP_QSTR_stage_push, MP_QSTR_update_recovery,\n"
        "    MP_QSTR_flash_recovery_begin, MP_QSTR_flash_recovery_write,\n"
        "    MP_QSTR_flash_recovery_finish, MP_QSTR_flash_recovery_abort,\n"
        "    MP_QSTR_http_get, MP_QSTR_verify_ecdsa, MP_QSTR_running_slot,\n"
        "    MP_QSTR_boot_slot, MP_QSTR_next_slot, MP_QSTR_state,\n"
        "    MP_QSTR_rollback_pending, MP_QSTR_slot_size,\n"
        "    MP_QSTR_get_channel, MP_QSTR_set_channel, MP_QSTR_get_branch, MP_QSTR_set_branch,\n"
        "    MP_QSTR_compare_versions,\n"
        "};\n"
        "extern const mp_obj_type_t mp_type_module;\n"
        "extern const mp_obj_type_t mp_type_dict;\n"
        "extern const mp_obj_type_t mp_type_ValueError;\n"
        "static inline mp_obj_t mp_obj_new_dict(size_t n) { (void)n; return mp_const_none; }\n"
        "static inline void mp_obj_dict_store(mp_obj_t d, mp_obj_t k, mp_obj_t v) { (void)d; (void)k; (void)v; }\n"
        "static inline mp_obj_t mp_obj_new_str(const char *s, size_t l) { (void)s; (void)l; return mp_const_none; }\n"
        "static inline mp_obj_t mp_obj_new_bytes(const uint8_t *b, size_t l) { (void)b; (void)l; return mp_const_none; }\n"
        "static inline mp_obj_t mp_obj_new_int(mp_int_t v) { (void)v; return mp_const_none; }\n"
        "static inline mp_obj_t mp_obj_new_int_from_uint(mp_uint_t v) { (void)v; return mp_const_none; }\n"
        "static inline mp_obj_t mp_obj_new_bool(bool v) { return v ? mp_const_true : mp_const_false; }\n"
        "static inline mp_obj_t mp_obj_new_tuple(size_t n, const mp_obj_t *it) { (void)n; (void)it; return mp_const_none; }\n"
        "static inline const char *mp_obj_str_get_str(mp_obj_t o) { (void)o; return \"\"; }\n"
        "static inline mp_int_t mp_obj_get_int(mp_obj_t o) { (void)o; return 0; }\n"
        "static inline bool mp_obj_is_true(mp_obj_t o) { return o == mp_const_true; }\n"
        "static inline bool mp_obj_is_type(mp_obj_t o, const mp_obj_type_t *t) { (void)o; (void)t; return false; }\n"
        "static inline mp_map_t *mp_obj_dict_get_map(mp_obj_t o) { (void)o; return NULL; }\n"
        "static inline bool mp_map_slot_is_filled(const mp_map_t *m, size_t i) { (void)m; (void)i; return false; }\n"
        "static inline void mp_get_buffer_raise(mp_obj_t o, mp_buffer_info_t *bi, unsigned f) {\n"
        "    (void)o; (void)f; bi->buf = NULL; bi->len = 0;\n"
        "}\n",
        encoding="utf-8",
    )
    (ota_stubs / "py" / "runtime.h").write_text(
        "#pragma once\n"
        '#include "py/obj.h"\n'
        "static inline void mp_raise_ValueError(const char *m) { (void)m; }\n"
        "static inline void mp_raise_TypeError(const char *m) { (void)m; }\n"
        "static inline void mp_raise_OSError(int e) { (void)e; }\n"
        "static inline void mp_raise_msg_varg(const mp_obj_type_t *t, const char *fmt, ...) {\n"
        "    (void)t; (void)fmt;\n"
        "}\n",
        encoding="utf-8",
    )

    ota_probe_c = tmp_path / "probe_real_mod_sys_ota.c"
    ota_probe_c.write_text(
        r"""
#include <assert.h>
#include <string.h>
#include "mod_sys_ota.c"

const mp_obj_type_t mp_type_module = { 0 };
const mp_obj_type_t mp_type_dict = { 0 };
const mp_obj_type_t mp_type_ValueError = { 0 };

static int g_status_calls = 0;
static int g_ota_begin_calls = 0;
static int g_ota_write_calls = 0;
static int g_invalid_handle_writes = 0;
static int g_ota_abort_calls = 0;
static int g_sha_updates = 0;

static void reset_counters(void) {
    g_status_calls = 0;
    g_ota_begin_calls = 0;
    g_ota_write_calls = 0;
    g_invalid_handle_writes = 0;
    g_ota_abort_calls = 0;
    g_sha_updates = 0;
}

const esp_partition_t *esp_partition_find_first(esp_partition_type_t t, esp_partition_subtype_t st,
                                                const char *label) {
    (void)t; (void)st; (void)label; return NULL;
}
esp_err_t esp_partition_read(const esp_partition_t *p, size_t off, void *dst, size_t sz) {
    (void)p; (void)off; (void)dst; (void)sz; return ESP_FAIL;
}
esp_err_t esp_ota_begin(const esp_partition_t *part, size_t image_size, esp_ota_handle_t *h) {
    (void)part; (void)image_size;
    ++g_ota_begin_calls;
    *h = 0x55u;
    return ESP_OK;
}
esp_err_t esp_ota_write(esp_ota_handle_t h, const void *data, size_t size) {
    (void)data; (void)size;
    ++g_ota_write_calls;
    if (h != 0x55u) {
        ++g_invalid_handle_writes;
        return ESP_ERR_INVALID_ARG;
    }
    return ESP_OK;
}
esp_err_t esp_ota_end(esp_ota_handle_t h) { (void)h; return ESP_OK; }
esp_err_t esp_ota_abort(esp_ota_handle_t h) {
    assert(h == 0x55u);
    ++g_ota_abort_calls;
    return ESP_OK;
}
const esp_partition_t *esp_ota_get_running_partition(void) { return NULL; }
const esp_partition_t *esp_ota_get_boot_partition(void) { return NULL; }
esp_err_t esp_ota_get_state_partition(const esp_partition_t *p, esp_ota_img_states_t *st) {
    (void)p; *st = ESP_OTA_IMG_VALID; return ESP_OK;
}
esp_err_t esp_ota_mark_app_valid_cancel_rollback(void) { return ESP_OK; }
esp_err_t esp_ota_mark_app_invalid_rollback_and_reboot(void) { return ESP_FAIL; }
esp_err_t esp_ota_set_boot_partition(const esp_partition_t *p) { (void)p; return ESP_OK; }
esp_err_t esp_crt_bundle_attach(void *conf) { (void)conf; return ESP_OK; }
void esp_restart(void) {}
esp_http_client_handle_t esp_http_client_init(const esp_http_client_config_t *cfg) {
    (void)cfg; return NULL;
}
esp_err_t esp_http_client_set_header(esp_http_client_handle_t c, const char *k, const char *v) {
    (void)c; (void)k; (void)v; return ESP_OK;
}
esp_err_t esp_http_client_perform(esp_http_client_handle_t c) { (void)c; return ESP_OK; }
int esp_http_client_get_status_code(esp_http_client_handle_t c) {
    (void)c;
    ++g_status_calls;
    return 200;
}
int64_t esp_http_client_get_content_length(esp_http_client_handle_t c) {
    (void)c;
    return -1;
}
esp_err_t esp_http_client_cleanup(esp_http_client_handle_t c) { (void)c; return ESP_OK; }

void mbedtls_sha256_init(mbedtls_sha256_context *ctx) { ctx->active = 0; }
int mbedtls_sha256_starts(mbedtls_sha256_context *ctx, int is224) {
    (void)is224; ctx->active = 1; return 0;
}
int mbedtls_sha256_update(mbedtls_sha256_context *ctx, const unsigned char *in, size_t len) {
    (void)ctx; (void)in; (void)len;
    ++g_sha_updates;
    return 0;
}
int mbedtls_sha256_finish(mbedtls_sha256_context *ctx, unsigned char out[32]) {
    (void)ctx; memset(out, 0xBB, 32); return 0;
}
void mbedtls_sha256_free(mbedtls_sha256_context *ctx) { ctx->active = 0; }

static void make_valid_header(uint8_t *buf, size_t len) {
    memset(buf, 0, len);
    buf[0] = 0xE9u;
    buf[32] = 0x32u;
    buf[33] = 0x54u;
    buf[34] = 0xCDu;
    buf[35] = 0xABu;
}

int main(void) {
    assert(mp_module_sys_ota.globals != NULL);
    const esp_partition_t ota1 = { ESP_PARTITION_SUBTYPE_APP_OTA_1, 786432u, "ota_1" };
    uint8_t bad_hdr[64];
    uint8_t good_hdr[64];
    uint8_t tail[32];
    memset(bad_hdr, 0x11, sizeof(bad_hdr));
    make_valid_header(good_hdr, sizeof(good_hdr));
    memset(tail, 0x22, sizeof(tail));

    /* Scenario 1: Multi-chunk HTTP 200 with invalid 64 B header (ESP-IDF ignores ON_DATA rc) */
    reset_counters();
    rec_upd_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, &ota1, ota1.size);
    ctx.err = ESP_OK;

    esp_http_client_event_t ev;
    memset(&ev, 0, sizeof(ev));
    ev.event_id = HTTP_EVENT_ON_DATA;
    ev.user_data = &ctx;
    ev.data = bad_hdr;
    ev.data_len = (int)sizeof(bad_hdr);

    assert(rec_http_event_handler(&ev) == ESP_ERR_INVALID_ARG);
    assert(ctx.err == ESP_ERR_INVALID_ARG);
    assert(ctx.err_msg != NULL);
    assert(strcmp(ctx.err_msg, "invalid recovery image header (expected recovery-<mcu>.bin)") == 0);
    assert(g_status_calls == 1);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);

    /* Chunk 2 & Chunk 3 arrive despite Chunk 1 error: must early-return & preserve ctx.err/err_msg */
    ev.data = tail;
    ev.data_len = (int)sizeof(tail);
    assert(rec_http_event_handler(&ev) == ESP_ERR_INVALID_ARG);
    assert(rec_http_event_handler(&ev) == ESP_ERR_INVALID_ARG);
    assert(ctx.err == ESP_ERR_INVALID_ARG);
    assert(strcmp(ctx.err_msg, "invalid recovery image header (expected recovery-<mcu>.bin)") == 0);
    assert(g_status_calls == 1);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&ctx.stream);
    assert(g_ota_abort_calls == 0);

    /* Scenario 2: Pre-existing ctx.err != ESP_OK before a valid HTTP_EVENT_ON_DATA chunk */
    reset_counters();
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, &ota1, ota1.size);
    ctx.err = ESP_ERR_TIMEOUT;
    ctx.err_msg = "pre-existing failure";
    ev.data = good_hdr;
    ev.data_len = (int)sizeof(good_hdr);
    assert(rec_http_event_handler(&ev) == ESP_ERR_TIMEOUT);
    assert(ctx.err == ESP_ERR_TIMEOUT);
    assert(strcmp(ctx.err_msg, "pre-existing failure") == 0);
    assert(ctx.stream.hdr_len == 0);
    assert(!ctx.stream.began);
    assert(g_status_calls == 0);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&ctx.stream);

    /* Scenario 3: Happy path multi-chunk valid recovery image */
    reset_counters();
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, &ota1, ota1.size);
    ctx.err = ESP_OK;
    ev.data = good_hdr;
    ev.data_len = (int)sizeof(good_hdr);
    assert(rec_http_event_handler(&ev) == ESP_OK);
    ev.data = tail;
    ev.data_len = (int)sizeof(tail);
    assert(rec_http_event_handler(&ev) == ESP_OK);
    assert(ctx.err == ESP_OK);
    assert(ctx.stream.began);
    assert(ctx.stream.written == sizeof(good_hdr) + sizeof(tail));
    assert(g_status_calls == 2);
    assert(g_ota_begin_calls == 1);
    assert(g_ota_write_calls == 3);
    assert(g_invalid_handle_writes == 0);
    pylot_ota_stream_abort(&ctx.stream);
    assert(g_ota_abort_calls == 1);

    /* NULL ctx safety */
    ev.user_data = NULL;
    assert(rec_http_event_handler(&ev) == ESP_OK);

    return 0;
}
""",
        encoding="utf-8",
    )

    ota_probe_bin = tmp_path / "probe_real_mod_sys_ota"
    subprocess.run(
        [
            gcc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-pedantic",
            "-DESP_PLATFORM=1",
            "-fsanitize=address,undefined",
            "-I",
            str(ota_stubs),
            "-I",
            str(REPO_ROOT / "cmodules" / "sys_ota" / "include"),
            "-I",
            str(REPO_ROOT / "cmodules" / "sys_ota"),
            str(ota_probe_c),
            "-o",
            str(ota_probe_bin),
        ],
        check=True,
    )
    subprocess.run([str(ota_probe_bin)], check=True)

    # -------------------------------------------------------------------------
    # 2. Real recovery/main/recovery_main.c (`pull_http_event`)
    # -------------------------------------------------------------------------
    rec_stubs = tmp_path / "stubs_recovery_main"
    (rec_stubs / "mbedtls").mkdir(parents=True)
    (rec_stubs / "freertos").mkdir(parents=True)
    (rec_stubs / "lwip").mkdir(parents=True)

    for hdr_name in ("esp_partition.h", "esp_ota_ops.h", "esp_http_client.h", "esp_system.h", "nvs.h"):
        shutil.copy2(ota_stubs / hdr_name, rec_stubs / hdr_name)
    shutil.copy2(ota_stubs / "mbedtls" / "sha256.h", rec_stubs / "mbedtls" / "sha256.h")

    (rec_stubs / "esp_ota_ops.h").write_text(
        (rec_stubs / "esp_ota_ops.h").read_text(encoding="utf-8")
        + "#define ESP_ERR_OTA_ROLLBACK_FAILED 0x1504\n"
        + "#define ESP_ERR_NOT_ALLOWED 0x109\n",
        encoding="utf-8",
    )
    (rec_stubs / "esp_log.h").write_text(
        "#pragma once\n"
        "#define ESP_LOGE(tag, fmt, ...) do { (void)(tag); } while (0)\n"
        "#define ESP_LOGW(tag, fmt, ...) do { (void)(tag); } while (0)\n"
        "#define ESP_ERROR_CHECK(x) do { (void)(x); } while (0)\n",
        encoding="utf-8",
    )
    (rec_stubs / "esp_event.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "typedef const char *esp_event_base_t;\n"
        "typedef void (*esp_event_handler_t)(void *arg, esp_event_base_t base, int32_t id, void *data);\n"
        "#define ESP_EVENT_ANY_ID (-1)\n"
        "extern const char *WIFI_EVENT;\n"
        "extern const char *IP_EVENT;\n"
        "enum { WIFI_EVENT_STA_START = 1, WIFI_EVENT_STA_DISCONNECTED = 2, IP_EVENT_STA_GOT_IP = 3 };\n"
        "esp_err_t esp_event_loop_create_default(void);\n"
        "esp_err_t esp_event_handler_register(esp_event_base_t b, int32_t id, esp_event_handler_t h, void *arg);\n",
        encoding="utf-8",
    )
    (rec_stubs / "esp_netif.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "typedef struct esp_netif_obj esp_netif_t;\n"
        "typedef struct { uint32_t addr; } esp_ip4_addr_t;\n"
        "typedef struct { esp_ip4_addr_t ip; esp_ip4_addr_t netmask; esp_ip4_addr_t gw; } esp_netif_ip_info_t;\n"
        "typedef struct { union { esp_ip4_addr_t ip4; } u_addr; uint8_t type; } esp_ip_addr_t;\n"
        "typedef struct { esp_ip_addr_t ip; } esp_netif_dns_info_t;\n"
        "#define ESP_IPADDR_TYPE_V4 0u\n"
        "#define ESP_NETIF_DNS_MAIN 0\n"
        "#define IP4_ADDR(ipaddr, a, b, c, d) do { (ipaddr)->addr = "
        "(((uint32_t)(a)) | ((uint32_t)(b) << 8) | ((uint32_t)(c) << 16) | ((uint32_t)(d) << 24)); } while (0)\n"
        "esp_err_t esp_netif_init(void);\n"
        "esp_netif_t *esp_netif_create_default_wifi_sta(void);\n"
        "esp_err_t esp_netif_set_hostname(esp_netif_t *n, const char *h);\n"
        "esp_err_t esp_netif_dhcpc_stop(esp_netif_t *n);\n"
        "esp_err_t esp_netif_set_ip_info(esp_netif_t *n, const esp_netif_ip_info_t *info);\n"
        "esp_err_t esp_netif_set_dns_info(esp_netif_t *n, int type, const esp_netif_dns_info_t *dns);\n",
        encoding="utf-8",
    )
    (rec_stubs / "esp_wifi.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "#define ESP_ERR_WIFI_NOT_CONNECT 0x3007\n"
        "typedef enum { WIFI_AUTH_OPEN = 0, WIFI_AUTH_WPA_PSK = 2 } wifi_auth_mode_t;\n"
        "typedef enum { WIFI_IF_STA = 0 } wifi_interface_t;\n"
        "typedef enum { WIFI_MODE_STA = 1 } wifi_mode_t;\n"
        "typedef struct { int unused; } wifi_init_config_t;\n"
        "#define WIFI_INIT_CONFIG_DEFAULT() { 0 }\n"
        "typedef struct {\n"
        "    struct {\n"
        "        uint8_t ssid[32];\n"
        "        uint8_t password[64];\n"
        "        struct { wifi_auth_mode_t authmode; } threshold;\n"
        "    } sta;\n"
        "} wifi_config_t;\n"
        "esp_err_t esp_wifi_init(const wifi_init_config_t *cfg);\n"
        "esp_err_t esp_wifi_set_mode(wifi_mode_t m);\n"
        "esp_err_t esp_wifi_start(void);\n"
        "esp_err_t esp_wifi_set_config(wifi_interface_t iface, wifi_config_t *cfg);\n"
        "esp_err_t esp_wifi_connect(void);\n"
        "esp_err_t esp_wifi_disconnect(void);\n",
        encoding="utf-8",
    )
    (rec_stubs / "esp_random.h").write_text(
        "#pragma once\n"
        "#include <stddef.h>\n"
        "#include <stdint.h>\n"
        "#include <string.h>\n"
        "static inline uint32_t esp_random(void) { return 0x12345678u; }\n"
        "static inline void esp_fill_random(void *buf, size_t len) { memset(buf, 0x5A, len); }\n",
        encoding="utf-8",
    )
    (rec_stubs / "esp_sleep.h").write_text("#pragma once\n#include <stdint.h>\nvoid esp_deep_sleep(uint64_t us);\n", encoding="utf-8")
    (rec_stubs / "esp_task_wdt.h").write_text('#pragma once\n#include "esp_partition.h"\nesp_err_t esp_task_wdt_reset(void);\n', encoding="utf-8")
    (rec_stubs / "esp_timer.h").write_text("#pragma once\n#include <stdint.h>\nint64_t esp_timer_get_time(void);\n", encoding="utf-8")
    (rec_stubs / "nvs_flash.h").write_text(
        "#pragma once\n"
        '#include "esp_partition.h"\n'
        "#define ESP_ERR_NVS_NO_FREE_PAGES 0x110D\n"
        "#define ESP_ERR_NVS_NEW_VERSION_FOUND 0x1110\n"
        "esp_err_t nvs_flash_init(void);\n"
        "esp_err_t nvs_flash_erase(void);\n",
        encoding="utf-8",
    )
    (rec_stubs / "freertos" / "FreeRTOS.h").write_text(
        "#pragma once\n"
        "#include <stdint.h>\n"
        "#define BIT0 (1u << 0)\n"
        "#define BIT1 (1u << 1)\n"
        "#define pdFALSE 0\n"
        "#define pdMS_TO_TICKS(ms) ((uint32_t)(ms))\n",
        encoding="utf-8",
    )
    (rec_stubs / "freertos" / "event_groups.h").write_text(
        "#pragma once\n"
        "#include <stdint.h>\n"
        "typedef void *EventGroupHandle_t;\n"
        "typedef uint32_t EventBits_t;\n"
        "EventGroupHandle_t xEventGroupCreate(void);\n"
        "EventBits_t xEventGroupSetBits(EventGroupHandle_t g, EventBits_t b);\n"
        "EventBits_t xEventGroupClearBits(EventGroupHandle_t g, EventBits_t b);\n"
        "EventBits_t xEventGroupWaitBits(EventGroupHandle_t g, EventBits_t b, int clr, int all, uint32_t to);\n",
        encoding="utf-8",
    )
    (rec_stubs / "freertos" / "task.h").write_text("#pragma once\n#include <stdint.h>\nvoid vTaskDelay(uint32_t t);\n", encoding="utf-8")
    (rec_stubs / "lwip" / "inet.h").write_text("#pragma once\n#include <arpa/inet.h>\n", encoding="utf-8")
    (rec_stubs / "lwip" / "sockets.h").write_text(
        "#pragma once\n"
        "#include <netinet/in.h>\n"
        "#include <sys/select.h>\n"
        "#include <sys/socket.h>\n"
        "#include <sys/time.h>\n"
        "#include <unistd.h>\n",
        encoding="utf-8",
    )

    rec_probe_c = tmp_path / "probe_real_recovery_main.c"
    rec_probe_c.write_text(
        r"""
#include <assert.h>
#include <string.h>
#include "recovery_main.c"

const uint8_t _binary_github_roots_pem_start[] = "stub-ca";
const char *WIFI_EVENT = "wifi";
const char *IP_EVENT = "ip";

static int g_status_calls = 0;
static int g_ota_begin_calls = 0;
static int g_ota_write_calls = 0;
static int g_invalid_handle_writes = 0;
static int g_ota_abort_calls = 0;
static int g_sha_updates = 0;
static int g_wdt_resets = 0;

static void reset_counters(void) {
    g_status_calls = 0;
    g_ota_begin_calls = 0;
    g_ota_write_calls = 0;
    g_invalid_handle_writes = 0;
    g_ota_abort_calls = 0;
    g_sha_updates = 0;
    g_wdt_resets = 0;
}

const esp_partition_t *esp_partition_find_first(esp_partition_type_t t, esp_partition_subtype_t st,
                                                const char *label) {
    (void)t; (void)st; (void)label; return NULL;
}
esp_err_t esp_partition_read(const esp_partition_t *p, size_t off, void *dst, size_t sz) {
    (void)p; (void)off; (void)dst; (void)sz; return ESP_FAIL;
}
esp_err_t esp_ota_begin(const esp_partition_t *part, size_t image_size, esp_ota_handle_t *h) {
    (void)part; (void)image_size;
    ++g_ota_begin_calls;
    *h = 0x77u;
    return ESP_OK;
}
esp_err_t esp_ota_write(esp_ota_handle_t h, const void *data, size_t size) {
    (void)data; (void)size;
    ++g_ota_write_calls;
    if (h != 0x77u) {
        ++g_invalid_handle_writes;
        return ESP_ERR_INVALID_ARG;
    }
    return ESP_OK;
}
esp_err_t esp_ota_end(esp_ota_handle_t h) { (void)h; return ESP_OK; }
esp_err_t esp_ota_abort(esp_ota_handle_t h) {
    assert(h == 0x77u);
    ++g_ota_abort_calls;
    return ESP_OK;
}
const esp_partition_t *esp_ota_get_running_partition(void) { return NULL; }
const esp_partition_t *esp_ota_get_boot_partition(void) { return NULL; }
esp_err_t esp_ota_get_state_partition(const esp_partition_t *p, esp_ota_img_states_t *st) {
    (void)p; *st = ESP_OTA_IMG_VALID; return ESP_OK;
}
esp_err_t esp_ota_mark_app_valid_cancel_rollback(void) { return ESP_OK; }
esp_err_t esp_ota_mark_app_invalid_rollback_and_reboot(void) { return ESP_FAIL; }
esp_err_t esp_ota_set_boot_partition(const esp_partition_t *p) { (void)p; return ESP_OK; }
esp_http_client_handle_t esp_http_client_init(const esp_http_client_config_t *cfg) {
    (void)cfg; return NULL;
}
esp_err_t esp_http_client_set_header(esp_http_client_handle_t c, const char *k, const char *v) {
    (void)c; (void)k; (void)v; return ESP_OK;
}
esp_err_t esp_http_client_perform(esp_http_client_handle_t c) { (void)c; return ESP_OK; }
int esp_http_client_get_status_code(esp_http_client_handle_t c) {
    (void)c;
    ++g_status_calls;
    return 200;
}
int64_t esp_http_client_get_content_length(esp_http_client_handle_t c) {
    (void)c;
    return -1;
}
esp_err_t esp_http_client_cleanup(esp_http_client_handle_t c) { (void)c; return ESP_OK; }
esp_err_t esp_event_loop_create_default(void) { return ESP_OK; }
esp_err_t esp_event_handler_register(esp_event_base_t b, int32_t id, esp_event_handler_t h, void *arg) {
    (void)b; (void)id; (void)h; (void)arg; return ESP_OK;
}
esp_err_t esp_netif_init(void) { return ESP_OK; }
esp_netif_t *esp_netif_create_default_wifi_sta(void) { return NULL; }
esp_err_t esp_netif_set_hostname(esp_netif_t *n, const char *h) { (void)n; (void)h; return ESP_OK; }
esp_err_t esp_netif_dhcpc_stop(esp_netif_t *n) { (void)n; return ESP_OK; }
esp_err_t esp_netif_set_ip_info(esp_netif_t *n, const esp_netif_ip_info_t *i) { (void)n; (void)i; return ESP_OK; }
esp_err_t esp_netif_set_dns_info(esp_netif_t *n, int t, const esp_netif_dns_info_t *d) {
    (void)n; (void)t; (void)d; return ESP_OK;
}
esp_err_t esp_wifi_init(const wifi_init_config_t *c) { (void)c; return ESP_OK; }
esp_err_t esp_wifi_set_mode(wifi_mode_t m) { (void)m; return ESP_OK; }
esp_err_t esp_wifi_start(void) { return ESP_OK; }
esp_err_t esp_wifi_set_config(wifi_interface_t i, wifi_config_t *c) { (void)i; (void)c; return ESP_OK; }
esp_err_t esp_wifi_connect(void) { return ESP_OK; }
esp_err_t esp_wifi_disconnect(void) { return ESP_OK; }
void esp_deep_sleep(uint64_t us) { (void)us; }
void esp_restart(void) {}
esp_err_t esp_task_wdt_reset(void) { ++g_wdt_resets; return ESP_OK; }
int64_t esp_timer_get_time(void) { return 0; }
esp_err_t nvs_flash_init(void) { return ESP_OK; }
esp_err_t nvs_flash_erase(void) { return ESP_OK; }
EventGroupHandle_t xEventGroupCreate(void) { return NULL; }
EventBits_t xEventGroupSetBits(EventGroupHandle_t g, EventBits_t b) { (void)g; return b; }
EventBits_t xEventGroupClearBits(EventGroupHandle_t g, EventBits_t b) { (void)g; return b; }
EventBits_t xEventGroupWaitBits(EventGroupHandle_t g, EventBits_t b, int c, int a, uint32_t to) {
    (void)g; (void)b; (void)c; (void)a; (void)to; return 0;
}
void vTaskDelay(uint32_t t) { (void)t; }

void mbedtls_sha256_init(mbedtls_sha256_context *ctx) { ctx->active = 0; }
int mbedtls_sha256_starts(mbedtls_sha256_context *ctx, int is224) {
    (void)is224; ctx->active = 1; return 0;
}
int mbedtls_sha256_update(mbedtls_sha256_context *ctx, const unsigned char *in, size_t len) {
    (void)ctx; (void)in; (void)len;
    ++g_sha_updates;
    return 0;
}
int mbedtls_sha256_finish(mbedtls_sha256_context *ctx, unsigned char out[32]) {
    (void)ctx; memset(out, 0xCC, 32); return 0;
}
void mbedtls_sha256_free(mbedtls_sha256_context *ctx) { ctx->active = 0; }

static void make_valid_header(uint8_t *buf, size_t len) {
    memset(buf, 0, len);
    buf[0] = 0xE9u;
    buf[32] = 0x32u;
    buf[33] = 0x54u;
    buf[34] = 0xCDu;
    buf[35] = 0xABu;
}

int main(void) {
    (void)app_main;
    const esp_partition_t ota0 = { ESP_PARTITION_SUBTYPE_APP_OTA_0, 2228224u, "ota_0" };
    uint8_t bad_hdr[64];
    uint8_t good_hdr[64];
    uint8_t tail[32];
    memset(bad_hdr, 0x33, sizeof(bad_hdr));
    make_valid_header(good_hdr, sizeof(good_hdr));
    memset(tail, 0x44, sizeof(tail));

    /* Scenario 1: Multi-chunk HTTP 200 with invalid 64 B header (ESP-IDF ignores ON_DATA rc) */
    reset_counters();
    pull_ctx_t ctx;
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, &ota0, ota0.size);
    ctx.err = ESP_OK;

    esp_http_client_event_t ev;
    memset(&ev, 0, sizeof(ev));
    ev.event_id = HTTP_EVENT_ON_DATA;
    ev.user_data = &ctx;
    ev.data = bad_hdr;
    ev.data_len = (int)sizeof(bad_hdr);

    assert(pull_http_event(&ev) == ESP_ERR_OTA_VALIDATE_FAILED);
    assert(ctx.err == ESP_ERR_OTA_VALIDATE_FAILED);
    assert(g_status_calls == 1);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);

    /* Chunk 2 & Chunk 3 arrive despite Chunk 1 error: must early-return & preserve ctx.err */
    ev.data = tail;
    ev.data_len = (int)sizeof(tail);
    assert(pull_http_event(&ev) == ESP_ERR_OTA_VALIDATE_FAILED);
    assert(pull_http_event(&ev) == ESP_ERR_OTA_VALIDATE_FAILED);
    assert(ctx.err == ESP_ERR_OTA_VALIDATE_FAILED);
    assert(g_status_calls == 1);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_invalid_handle_writes == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&ctx.stream);
    assert(g_ota_abort_calls == 0);

    /* Scenario 2: Pre-existing ctx.err != ESP_OK before a valid HTTP_EVENT_ON_DATA chunk */
    reset_counters();
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, &ota0, ota0.size);
    ctx.err = ESP_ERR_TIMEOUT;
    ev.data = good_hdr;
    ev.data_len = (int)sizeof(good_hdr);
    assert(pull_http_event(&ev) == ESP_ERR_TIMEOUT);
    assert(ctx.err == ESP_ERR_TIMEOUT);
    assert(ctx.stream.hdr_len == 0);
    assert(!ctx.stream.began);
    assert(g_status_calls == 0);
    assert(g_ota_begin_calls == 0);
    assert(g_ota_write_calls == 0);
    assert(g_sha_updates == 0);
    pylot_ota_stream_abort(&ctx.stream);

    /* Scenario 3: Happy path multi-chunk valid ota_0 image */
    reset_counters();
    memset(&ctx, 0, sizeof(ctx));
    pylot_ota_stream_init(&ctx.stream, &ota0, ota0.size);
    ctx.err = ESP_OK;
    ev.data = good_hdr;
    ev.data_len = (int)sizeof(good_hdr);
    assert(pull_http_event(&ev) == ESP_OK);
    ev.data = tail;
    ev.data_len = (int)sizeof(tail);
    assert(pull_http_event(&ev) == ESP_OK);
    assert(ctx.err == ESP_OK);
    assert(ctx.stream.began);
    assert(ctx.stream.written == sizeof(good_hdr) + sizeof(tail));
    assert(g_status_calls == 2);
    assert(g_ota_begin_calls == 1);
    assert(g_ota_write_calls == 3);
    assert(g_invalid_handle_writes == 0);
    pylot_ota_stream_abort(&ctx.stream);
    assert(g_ota_abort_calls == 1);

    /* NULL ctx safety */
    ev.user_data = NULL;
    assert(pull_http_event(&ev) == ESP_OK);

    return 0;
}
""",
        encoding="utf-8",
    )

    rec_probe_bin = tmp_path / "probe_real_recovery_main"
    subprocess.run(
        [
            gcc,
            "-std=gnu11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DESP_PLATFORM=1",
            "-fsanitize=address,undefined",
            "-I",
            str(rec_stubs),
            "-I",
            str(REPO_ROOT / "cmodules" / "sys_ota" / "include"),
            "-I",
            str(REPO_ROOT / "recovery" / "main"),
            str(rec_probe_c),
            "-o",
            str(rec_probe_bin),
        ],
        check=True,
    )
    subprocess.run([str(rec_probe_bin)], check=True)
