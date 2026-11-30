"""Host unit, C helper (gcc), and async LAN tests for native C WebServer & ACME v2."""

from __future__ import annotations

import asyncio
import gzip
import importlib
import json
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
from test_ota_lan import _http_call, _install_ota_mocks

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_c_acme_helpers_compile_and_pass_with_gcc(tmp_path: Path) -> None:
    """Compile and execute `cmodules/sys_web/acme_helpers.h` & `webui_assets.h` via gcc."""
    gcc = shutil.which("gcc")
    if not gcc:
        pytest.skip("gcc not installed")

    c_test = tmp_path / "test_acme_helpers.c"
    bin_out = tmp_path / "test_acme_helpers"
    c_test.write_text(
        r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "acme_helpers.h"
#include "webui_assets.h"

int main(void) {
    /* 1. RFC 4648 Base64URL without padding */
    char b64[64];
    const uint8_t sample[3] = { 0xFB, 0xFF, 0xBF };
    size_t n = sys_web_b64url_encode(sample, 3, b64, sizeof(b64));
    assert(n == 4 && strcmp(b64, "-_-_" ) == 0);
    n = sys_web_b64url_encode((const uint8_t *)"hello", 5, b64, sizeof(b64));
    assert(n == 7 && strcmp(b64, "aGVsbG8") == 0);

    /* 2. ASN.1 DER ECDSA P-256 -> 64-byte IEEE P1363 raw r||s (with leading 0x00 sign pad) */
    uint8_t der[72];
    size_t pos = 0;
    der[pos++] = 0x30; der[pos++] = 69;
    der[pos++] = 0x02; der[pos++] = 33; der[pos++] = 0x00; /* 33-byte r with sign pad */
    for (int i = 0; i < 32; ++i) der[pos++] = (uint8_t)(0x80 + i);
    der[pos++] = 0x02; der[pos++] = 32;
    for (int i = 0; i < 32; ++i) der[pos++] = (uint8_t)(0x10 + i);
    uint8_t rs[64];
    assert(sys_web_ecdsa_der_to_rs(der, pos, rs));
    assert(rs[0] == 0x80 && rs[31] == 0x9F);
    assert(rs[32] == 0x10 && rs[63] == 0x2F);

    /* 3. X.509 SAN DER builder */
    uint8_t san[64];
    size_t slen = sys_web_build_san_der("esp.example.com", san, sizeof(san));
    assert(slen == 19 && san[0] == 0x30 && san[2] == 0x82 && san[3] == 15);
    assert(memcmp(&san[4], "esp.example.com", 15) == 0);

    /* 4. Zero-heap JSON string & array extraction */
    const char *js = "{\"newNonce\":\"https://acme/nonce\",\"authorizations\":[\"https://acme/authz/1\"]}";
    char out[128];
    assert(sys_web_json_get_str(js, "newNonce", out, sizeof(out)));
    assert(strcmp(out, "https://acme/nonce") == 0);
    assert(sys_web_json_get_first_array_str(js, "authorizations", out, sizeof(out)));
    assert(strcmp(out, "https://acme/authz/1") == 0);

    /* 5. UTC civil date -> Unix epoch (2026-01-01T00:00:00Z = 1767225600) */
    assert(sys_web_utc_to_epoch(1970, 1, 1, 0, 0, 0) == 0);
    assert(sys_web_utc_to_epoch(2026, 1, 1, 0, 0, 0) == 1767225600LL);

    /* 6. Embedded gzipped Web SPA header integrity */
    assert(PYLOT_WEBUI_INDEX_GZ_LEN > 1500 && PYLOT_WEBUI_INDEX_GZ_LEN < 12000);
    assert(PYLOT_WEBUI_INDEX_GZ[0] == 0x1F && PYLOT_WEBUI_INDEX_GZ[1] == 0x8B);
    assert(PYLOT_WEBUI_FAVICON_SVG_LEN > 100);
    puts("ACME_C_HELPERS_OK");
    return 0;
}
""",
        encoding="utf-8",
    )

    subprocess.run(
        [
            gcc,
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{REPO_ROOT / 'cmodules' / 'sys_web'}",
            str(c_test),
            "-o",
            str(bin_out),
        ],
        check=True,
    )
    res = subprocess.run([str(bin_out)], capture_output=True, text=True, check=True)
    assert "ACME_C_HELPERS_OK" in res.stdout


def test_webui_rom_asset_gzip_and_js_syntax(tmp_path: Path) -> None:
    """Verify `webui_assets.h` matches `tools/gen_webui_asset.py` and JS passes Node syntax check."""
    hdr = (REPO_ROOT / "cmodules" / "sys_web" / "webui_assets.h").read_text(encoding="utf-8")
    m = re.search(r"PYLOT_WEBUI_INDEX_GZ\[\d+\]\s*=\s*\{([^}]+)\}", hdr)
    assert m is not None
    raw_bytes = bytes(int(h, 16) for h in re.findall(r"0x([0-9a-fA-F]{2})", m.group(1)))
    html = gzip.decompress(raw_bytes).decode("utf-8")
    assert "/api/ui/state" in html
    assert "/api/ui/event" in html
    assert "#0B1120" in html
    assert "@media(max-width:760px)" in html

    node = shutil.which("node")
    if node:
        sm = re.search(r"<script>(.*?)</script>", html, re.S)
        assert sm is not None
        js_file = tmp_path / "spa.js"
        js_file.write_text(sm.group(1), encoding="utf-8")
        subprocess.run([node, "--check", str(js_file)], check=True)


def test_c_dual_core_and_sdkconfig_invariants() -> None:
    """Verify Core 0 pinning, unicore fallback, and ESP-IDF HTTPS/ACME sdkconfig options."""
    internal_h = (REPO_ROOT / "cmodules" / "sys_web" / "sys_web_internal.h").read_text(encoding="utf-8")
    assert "CONFIG_FREERTOS_UNICORE" in internal_h
    assert "PYLOT_NET_CORE_ID" in internal_h

    web_c = (REPO_ROOT / "cmodules" / "sys_web" / "web_server.c").read_text(encoding="utf-8")
    assert "httpd_ssl_start" in web_c
    assert "/.well-known/acme-challenge/*" in web_c
    assert "PYLOT_NET_CORE_ID" in web_c

    acme_c = (REPO_ROOT / "cmodules" / "sys_web" / "acme_client.c").read_text(encoding="utf-8")
    assert "xTaskCreatePinnedToCore" in acme_c
    assert "duckdns" in acme_c and "cloudflare" in acme_c and "webhook" in acme_c
    assert "ACME_RENEW_DAYS" in acme_c

    sdk = (REPO_ROOT / "boards" / "common" / "sdkconfig.common").read_text(encoding="utf-8")
    for flag in (
        "CONFIG_ESP_HTTPS_SERVER_ENABLE=y",
        "CONFIG_MBEDTLS_SSL_SRV_C=y",
        "CONFIG_MBEDTLS_X509_CSR_WRITE_C=y",
        "CONFIG_MBEDTLS_X509_CRT_WRITE_C=y",
    ):
        assert flag in sdk


def test_web_service_acme_policy_and_8266_json_api() -> None:
    """Verify `:8266` pure JSON `/api/ui/*` + `/api/web/*`, mock `sys_web` bridge, and CLI."""
    _install_ota_mocks(ota_key="WebSecret99")

    # Install mock native C `sys_web` module
    c_calls: dict[str, object] = {
        "started": None,
        "acme_cfg": None,
        "renewed": 0,
        "self_signed": None,
        "published": [],
        "events": ['{"id":"sw_heat","type":"change","value":true}'],
    }
    sys_web_mod = types.ModuleType("sys_web")
    sys_web_mod.start = lambda cfg_d=None: (c_calls.__setitem__("started", dict(cfg_d or {})) is None)
    sys_web_mod.stop = lambda: c_calls.__setitem__("started", None)
    sys_web_mod.publish_ui = lambda rev, data: (
        c_calls["published"].append((rev, bytes(data))) is None  # type: ignore[union-attr]
    )
    sys_web_mod.poll_event = lambda: c_calls["events"].pop(0) if c_calls["events"] else None  # type: ignore[union-attr]
    sys_web_mod.acme_configure = lambda cfg_d: (
        c_calls.__setitem__("acme_cfg", dict(cfg_d)) is None
    )
    sys_web_mod.acme_renew_now = lambda: (
        c_calls.__setitem__("renewed", int(c_calls["renewed"]) + 1) is None  # type: ignore[arg-type]
    )
    sys_web_mod.generate_self_signed = lambda cn="pylotos.local": (
        c_calls.__setitem__("self_signed", cn) is None
    )
    sys_web_mod.status = lambda: {
        "dual_core": True,
        "net_core": 0,
        "http_running": c_calls["started"] is not None,
        "https_running": bool((c_calls["started"] or {}).get("https_enabled", False)),  # type: ignore[union-attr]
        "http_port": 80,
        "https_port": 443,
        "has_cert": bool(c_calls["self_signed"]),
        "cert_self_signed": bool(c_calls["self_signed"]),
        "cert_days_left": 89 if c_calls["self_signed"] else -1,
        "cert_subject": "CN=" + str(c_calls["self_signed"] or ""),
        "ui_rev": len(c_calls["published"]),  # type: ignore[arg-type]
        "req_count": 3,
    }
    sys_web_mod.acme_status = lambda: {
        "enabled": bool((c_calls["acme_cfg"] or {}).get("enabled", False)),  # type: ignore[union-attr]
        "running": bool((c_calls["acme_cfg"] or {}).get("enabled", False)),  # type: ignore[union-attr]
        "staging": bool((c_calls["acme_cfg"] or {}).get("staging", False)),  # type: ignore[union-attr]
        "state": "valid" if (c_calls["acme_cfg"] or {}).get("enabled") else "idle",  # type: ignore[union-attr]
        "domain": str((c_calls["acme_cfg"] or {}).get("domain", "")),  # type: ignore[union-attr]
        "challenge": str((c_calls["acme_cfg"] or {}).get("challenge", "dns-01")),  # type: ignore[union-attr]
        "dns_provider": str((c_calls["acme_cfg"] or {}).get("dns_provider", "duckdns")),  # type: ignore[union-attr]
        "last_error": "",
        "days_left": 89,
    }
    sys.modules["sys_web"] = sys_web_mod

    try:
        os_mod = importlib.import_module("pylotos.os")
        ota_mod = importlib.import_module("pylotos.ota")
        pol_mod = importlib.import_module("pylotos.policy")
        cfg = importlib.import_module("pylotos.config").cfg
        tty_mod = importlib.import_module("pylotos.tty")

        # Hard-deny protection for acme_dns_token even under session approval
        pol = pol_mod.PolicyEngine()
        pol.session_allow_all = True
        assert pol.evaluate("config.get", "acme_dns_token", source="lan")[0] == pol_mod.DENY

        shell = os_mod.PylotOSShell()
        assert shell.web_svc.start() is True
        assert c_calls["started"]["http_port"] == 80  # type: ignore[index]
        assert len(c_calls["published"]) >= 1  # type: ignore[arg-type]

        # Poll event from Core 0 C queue
        evt = shell.web_svc.poll_event()
        assert evt == {"id": "sw_heat", "type": "change", "value": True}

        # Exercise `pylot> web ...` CLI
        out_set, _ = tty_mod.execute_command("web acme set home.duckdns.org me@test.dev duckdns", shell)
        assert "home.duckdns.org" in out_set
        out_tok, _ = tty_mod.execute_command("web acme token super-secret-dns-tok", shell)
        assert "Saved" in out_tok
        assert cfg.public_dict()["acme_dns_token"] == "********"
        assert "super-secret-dns-tok" not in json.dumps(shell.web_svc.status())
        assert shell.web_svc.status()["config"]["has_dns_token"] is True

        # Async `:8266` REST/JSON API test
        async def _scenario():
            await shell.lan_ota.start(host="127.0.0.1", port=0)
            port = shell.lan_ota.bound_port
            try:
                # 1. GET /api/ui/state returns pure JSON + X-Pylot-UI-Rev + 204 when unchanged
                c1, h1, b1 = await _http_call(port, "GET", "/api/ui/state")
                assert c1 == 200 and "application/json" in h1["content-type"]
                rev1 = int(h1["x-pylot-ui-rev"])
                assert rev1 >= 1
                ui_doc = json.loads(b1.decode("utf-8"))
                assert ui_doc["screens"][0]["id"] == "sys"

                c2, h2, b2 = await _http_call(port, "GET", f"/api/ui/state?since={rev1}")
                assert c2 == 204 and b2 == b"" and int(h2["x-pylot-ui-rev"]) == rev1

                # 2. POST /api/ui/event queues event cleanly
                ce, _, be = await _http_call(
                    port,
                    "POST",
                    "/api/ui/event",
                    body=json.dumps({"id": "btn1", "type": "click"}).encode("utf-8"),
                )
                assert ce == 200 and json.loads(be.decode("utf-8"))["ok"] is True
                assert shell.web_svc.poll_event() == {"id": "btn1", "type": "click"}

                # 3. GET /api/web/status is public & never leaks secrets
                cw, _, bw = await _http_call(port, "GET", "/api/web/status")
                assert cw == 200
                wst = json.loads(bw.decode("utf-8"))
                assert wst["web"]["dual_core"] is True
                assert wst["web"]["net_core"] == 0
                assert "super-secret-dns-tok" not in bw.decode("utf-8")

                # 4. POST /api/web/config requires dev session token
                cu, _, _ = await _http_call(
                    port,
                    "POST",
                    "/api/web/config",
                    body=json.dumps({"acme_enabled": True}).encode("utf-8"),
                )
                assert cu == 401

                # Authenticate dev session via challenge-response
                _, _, list_b = await _http_call(port, "GET", "/api/apps/list")
                nonce = json.loads(list_b.decode("utf-8"))["nonce"]
                sig = ota_mod.sha256_hex(f"{nonce}:WebSecret99:apps-session")
                ca, _, ba = await _http_call(
                    port,
                    "POST",
                    "/api/apps/auth",
                    body=json.dumps({"nonce": nonce, "auth_digest": sig}).encode("utf-8"),
                )
                assert ca == 200
                tok = json.loads(ba.decode("utf-8"))["token"]

                # Configure ACME & trigger renew + self-signed cert
                cc, _, bc = await _http_call(
                    port,
                    "POST",
                    "/api/web/config",
                    headers={"X-Pylot-Token": tok},
                    body=json.dumps(
                        {
                            "web_https": True,
                            "acme_enabled": True,
                            "acme_staging": True,
                            "acme_domain": "node1.duckdns.org",
                            "acme_challenge": "dns-01",
                            "acme_dns_provider": "duckdns",
                        }
                    ).encode("utf-8"),
                )
                assert cc == 200 and json.loads(bc.decode("utf-8"))["status"]["acme"]["domain"] == "node1.duckdns.org"

                cr, _, _ = await _http_call(
                    port,
                    "POST",
                    "/api/web/acme/renew",
                    headers={"X-Pylot-Token": tok},
                    body=b"{}",
                )
                assert cr == 200 and c_calls["renewed"] == 1

                cs, _, _ = await _http_call(
                    port,
                    "POST",
                    "/api/web/self_signed",
                    headers={"X-Pylot-Token": tok},
                    body=json.dumps({"domain": "pylotos-lab.local"}).encode("utf-8"),
                )
                assert cs == 200 and c_calls["self_signed"] == "pylotos-lab.local"
            finally:
                await shell.lan_ota.stop()

        asyncio.run(_scenario())
    finally:
        sys.modules.pop("sys_web", None)
