"""Comprehensive tests for Phase 4: Unified Control Center, Core 0 :8080/:8443 Admin,
Native C SSHv2 (:22), Windowed ANSI TUI (`mc`/`menuconfig`), Rescue AP, and Bulk Fleet Manager.
"""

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
from provision import build_config_payload, generate_nvs_partition, parse_nvs_str_entry
from test_ota_lan import _http_call, _install_ota_mocks
from test_ui_and_config import _install_mock_firmware_modules

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_c_ssh_helpers_and_admin_assets_compile_with_gcc(tmp_path: Path) -> None:
    """Compile and run `ssh_helpers.h` & `admin_assets.h` with strict gcc + check Admin SPA JS."""
    gcc = shutil.which("gcc")
    if not gcc:
        pytest.skip("gcc not installed")

    c_test = tmp_path / "test_ssh_admin.c"
    bin_out = tmp_path / "test_ssh_admin"
    c_test.write_text(
        r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "ssh_helpers.h"
#include "admin_assets.h"

int main(void) {
    /* 1. RFC 4251 binary writer & reader + mpint sign-bit padding */
    uint8_t storage[256];
    ssh_buf_t b;
    ssh_buf_init(&b, storage, sizeof(storage));
    assert(ssh_buf_put_u8(&b, SSH_MSG_USERAUTH_REQUEST));
    assert(ssh_buf_put_cstr(&b, "admin"));
    assert(ssh_buf_put_u32(&b, 8080));
    const uint8_t neg_msb[4] = { 0x00, 0x80, 0x01, 0x02 };
    assert(ssh_buf_put_mpint(&b, neg_msb, sizeof(neg_msb)));
    assert(!b.overflow);

    ssh_rdr_t r;
    ssh_rdr_init(&r, storage, b.len);
    uint8_t msg = 0;
    uint32_t port = 0;
    const uint8_t *sptr = NULL, *mptr = NULL;
    size_t slen = 0, mlen = 0;
    assert(ssh_rdr_get_u8(&r, &msg) && msg == SSH_MSG_USERAUTH_REQUEST);
    assert(ssh_rdr_get_str(&r, &sptr, &slen) && slen == 5 && memcmp(sptr, "admin", 5) == 0);
    assert(ssh_rdr_get_u32(&r, &port) && port == 8080);
    assert(ssh_rdr_get_str(&r, &mptr, &mlen) && mlen == 4 && mptr[0] == 0x00 && mptr[1] == 0x80);

    /* 2. RFC 4253 name-list matching */
    const uint8_t nl[] = "curve25519-sha256,ecdh-sha2-nistp256,diffie-hellman-group14-sha256";
    assert(ssh_namelist_has(nl, sizeof(nl) - 1, "ecdh-sha2-nistp256"));
    assert(!ssh_namelist_has(nl, sizeof(nl) - 1, "ecdh-sha2"));

    /* 3. RFC 4253 packet framing alignment (16-byte AES-CTR block & pad >= 4) */
    uint8_t framed[128];
    const uint8_t pay[5] = { 21, 1, 2, 3, 4 };
    size_t flen = ssh_frame_packet(pay, sizeof(pay), 16, framed, sizeof(framed), 0x5A);
    assert(flen > 0 && (flen % 16) == 0 && framed[4] >= 4);

    /* 4. OpenSSH authorized_keys line parser */
    char ktype[48];
    uint8_t kblob[128];
    size_t klen = 0;
    assert(ssh_parse_authorized_key(
        "ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTY= admin@lab\n",
        ktype, sizeof(ktype), kblob, sizeof(kblob), &klen));
    assert(strcmp(ktype, "ecdsa-sha2-nistp256") == 0);
    assert(klen == 23 && memcmp(kblob + 4, "ecdsa-sha2-nistp256", 19) == 0);

    /* 5. Constant-time compare & AES-CTR counter increment */
    assert(ssh_ct_eq("Secret!", 7, "Secret!", 7));
    assert(!ssh_ct_eq("Secret!", 7, "Secret?", 7));
    uint8_t iv[16] = { 0 };
    iv[15] = 0xFF;
    ssh_ctr_inc(iv);
    assert(iv[15] == 0x00 && iv[14] == 0x01);

    /* 6. Embedded gzipped Admin SPA ROM asset integrity */
    assert(PYLOT_ADMIN_INDEX_GZ_LEN > 3000 && PYLOT_ADMIN_INDEX_GZ_LEN < 24000);
    assert(PYLOT_ADMIN_INDEX_GZ[0] == 0x1F && PYLOT_ADMIN_INDEX_GZ[1] == 0x8B);
    puts("SSH_ADMIN_C_OK");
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
    assert "SSH_ADMIN_C_OK" in res.stdout

    # Decompress Admin SPA & syntax-check JS via Node
    hdr = (REPO_ROOT / "cmodules" / "sys_web" / "admin_assets.h").read_text(encoding="utf-8")
    m = re.search(r"PYLOT_ADMIN_INDEX_GZ\[\d+\]\s*=\s*\{([^}]+)\}", hdr)
    assert m is not None
    raw_gz = bytes(int(x, 16) for x in re.findall(r"0x([0-9a-fA-F]{2})", m.group(1)))
    html = gzip.decompress(raw_gz).decode("utf-8")
    assert "/api/admin/state" in html
    assert "/api/admin/config" in html
    assert "/api/admin/action" in html
    assert "/api/admin/ota/stage" in html
    assert "/api/ota/push" in html

    node = shutil.which("node")
    if node:
        sm = re.search(r"<script>(.*?)</script>", html, re.S)
        assert sm is not None
        js_f = tmp_path / "admin_spa.js"
        js_f.write_text(sm.group(1), encoding="utf-8")
        subprocess.run([node, "--check", str(js_f)], check=True)

    # Verify C dual-core & socket invariants
    sshd_c = (REPO_ROOT / "cmodules" / "sys_web" / "sshd.c").read_text(encoding="utf-8")
    assert "ecdh-sha2-nistp256" in sshd_c
    assert "ecdsa-sha2-nistp256" in sshd_c
    assert "aes128-ctr" in sshd_c
    assert "hmac-sha2-256" in sshd_c
    assert "PYLOT_NET_CORE_ID" in sshd_c

    web_c = (REPO_ROOT / "cmodules" / "sys_web" / "web_server.c").read_text(encoding="utf-8")
    assert "PYLOT_ADMIN_INDEX_GZ" in web_c
    assert "ctrl_port = 32770" in web_c and "ctrl_port = 32771" in web_c
    assert "/api/admin/ota/stage" in web_c
    assert "esp_ota_begin" not in web_c

    sdk = (REPO_ROOT / "boards" / "common" / "sdkconfig.common").read_text(encoding="utf-8")
    assert "CONFIG_LWIP_MAX_SOCKETS=16" in sdk


def test_admin_controller_ipv4_ports_secrets_and_rescue_ap_rule() -> None:
    """Verify IPv4/port validation, unified admin_pass sync, policy hard-deny, and Rescue AP rule."""
    _install_mock_firmware_modules()

    # Install mock `network` module tracking STA and AP interfaces
    net_state: dict[str, object] = {"ap_active": False, "ap_ssid": "", "sta_ifconfig": None}

    class _MockWlan:
        def __init__(self, iface: int) -> None:
            self.iface = iface
            self._active = False
            self._connected = False

        def active(self, val=None):
            if val is not None:
                self._active = bool(val)
                if self.iface == 1:
                    net_state["ap_active"] = self._active
            return self._active

        def isconnected(self):
            return self._connected

        def status(self, *_a):
            return 1010 if self._connected else 201  # No AP / transient outage when disconnected

        def ifconfig(self, cfg_t=None):
            if cfg_t is not None and self.iface == 0:
                net_state["sta_ifconfig"] = cfg_t
            return ("192.168.4.1", "255.255.255.0", "192.168.4.1", "192.168.4.1")

        def config(self, *args, **kwargs):
            if args and args[0] == "mac":
                return b"\x11\x22\x33\x44\xAB\xCD"
            if "essid" in kwargs and self.iface == 1:
                net_state["ap_ssid"] = kwargs["essid"]
            return ""

        def connect(self, *_a):
            self._connected = False

        def disconnect(self):
            self._connected = False

        def scan(self):
            return [(b"LabWiFi", b"", 6, -48, 3, False)]

    net_mod = types.ModuleType("network")
    net_mod.STA_IF = 0  # type: ignore[attr-defined]
    net_mod.AP_IF = 1  # type: ignore[attr-defined]
    net_mod.WLAN = _MockWlan  # type: ignore[attr-defined]
    sys.modules["network"] = net_mod

    try:
        for mod_name in ("pylotos.wifi", "pylotos.admin", "pylotos.policy", "pylotos.config"):
            sys.modules.pop(mod_name, None)
        cfg = importlib.import_module("pylotos.config").cfg
        wifi = importlib.import_module("pylotos.wifi").wifi
        admin_mod = importlib.import_module("pylotos.admin")
        pol_mod = importlib.import_module("pylotos.policy")

        # 1. Hard-deny protection on unified admin_pass
        pol = pol_mod.PolicyEngine()
        pol.session_allow_all = True
        assert pol.evaluate("config.get", "admin_pass", source="lan")[0] == pol_mod.DENY

        # 2. Rescue AP rule: starts ONLY when both wifi_ssid and wifi2_ssid are empty
        cfg.reset()
        assert wifi.has_saved_ssid() is False
        assert wifi.start_rescue_ap_if_unconfigured() is True
        assert wifi.is_ap_active() is True
        assert wifi.has_network() is True
        assert net_state["ap_ssid"] == "PylotOS-Setup-ABCD"

        # 3. Once SSID is saved, Rescue AP MUST shut down and NEVER reopen on router outage!
        ctrl = admin_mod.AdminController(None)
        ctrl.apply_patch(
            {
                "wifi_ssid": "OfficeNet",
                "wifi_pass": "SecretWiFi",
                "ip_mode": "static",
                "ip_addr": "192.168.10.55",
                "ip_mask": "255.255.255.0",
                "ip_gw": "192.168.10.1",
                "ip_dns1": "1.1.1.1",
                "admin_pass": "UnifiedPin42",
            }
        )
        assert wifi.is_ap_active() is False
        assert net_state["ap_active"] is False
        assert net_state["sta_ifconfig"] == ("192.168.10.55", "255.255.255.0", "192.168.10.1", "1.1.1.1")
        # Simulate transient outage (not connected) -> start_rescue_ap_if_unconfigured MUST return False!
        assert wifi.is_connected() is False
        assert wifi.start_rescue_ap_if_unconfigured() is False
        assert wifi.is_ap_active() is False

        # 4. Unified admin_pass <-> ota_key sync & masking & placeholder preservation
        assert cfg.effective_admin_pass() == "UnifiedPin42"
        assert cfg.get("ota_key") == "UnifiedPin42"
        snap = ctrl.get_full_snapshot()
        assert snap["config"]["admin_pass"] == "********"
        assert snap["config"]["ota_key"] == "********"
        assert snap["secrets"]["has_admin_pass"] is True
        assert "UnifiedPin42" not in json.dumps(snap)

        # Echoing "********" must NOT clobber the real password
        ctrl.apply_patch({"admin_pass": "********", "hostname": "pylot-edge-01"})
        assert cfg.effective_admin_pass() == "UnifiedPin42"
        assert cfg.get("hostname") == "pylot-edge-01"

        # 5. Validation errors: bad IPv4 & TCP port collision
        with pytest.raises(ValueError, match="IPv4"):
            ctrl.apply_patch({"ip_mode": "static", "ip_addr": "999.168.1.5"})
        with pytest.raises(ValueError, match="conflict"):
            ctrl.apply_patch({"admin_enabled": True, "admin_http_port": 80, "web_ui": True, "web_http_port": 80})
        with pytest.raises(ValueError, match="8266"):
            ctrl.apply_patch({"ssh_enabled": True, "ssh_port": 8266})
    finally:
        sys.modules.pop("network", None)


def test_display_control_center_all_categories_and_pin_lock() -> None:
    """Verify ControlCenterScreen renders all 7 categories across TFT/Round/OLED + enforces PIN lock."""
    profiles = [
        ("m5stack_core2", 320, 240, "rgb565", "rect"),
        ("m5stack_dial", 240, 240, "rgb565", "round"),
        ("generic_esp32_c3", 128, 64, "mono1", "rect"),
    ]
    for bid, w, h, cmode, shape in profiles:
        _install_mock_firmware_modules(board_id=bid, width=w, height=h)
        hal_mod = sys.modules["hal"]
        orig_dinfo = hal_mod.display_info
        hal_mod.display_info = lambda _o=orig_dinfo, _c=cmode, _s=shape: {
            **_o(),
            "color_mode": _c,
            "shape": _s,
        }
        os_mod = importlib.import_module("pylotos.os")
        shell = os_mod.PylotOSShell()
        cc = shell._screens["settings"]
        shell.cv.render(cc.draw)

        for cat in ("overview", "network", "services", "security", "firmware", "hardware", "system"):
            cc.open_category(cat, cv=shell.cv)
            assert cc._sub_app is not None
            shell.cv.render(cc.draw)

        # Legacy "sysinfo" route jumps straight to Firmware & Boot category
        shell.open_screen("sysinfo")
        assert shell.active_name == "settings"
        assert cc._active_cat == "firmware"

    # Exercise Display PIN Lock on Core2
    _install_mock_firmware_modules(board_id="m5stack_core2", width=320, height=240)
    os_mod = importlib.import_module("pylotos.os")
    cfg = importlib.import_module("pylotos.config").cfg
    theme = importlib.import_module("pylotos.ui.theme")
    cfg.update({"admin_pass": "2468", "ui_pin_lock": True}, save=True)

    shell = os_mod.PylotOSShell()
    shell.open_screen("settings")
    cc = shell._screens["settings"]
    assert cc._pin_modal is not None

    # Wrong PIN keeps modal locked
    for ch in "0000":
        cc.handle_event((theme.EVT_KEY_DOWN, ord(ch), ch, 0, 0, 0), shell.cv)
    cc.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
    assert cc._pin_modal is not None
    assert cc._unlocked is False

    # Correct PIN unlocks Control Center
    for ch in "2468":
        cc.handle_event((theme.EVT_KEY_DOWN, ord(ch), ch, 0, 0, 0), shell.cv)
    cc.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), shell.cv)
    assert cc._pin_modal is None
    assert cc._unlocked is True


def test_windowed_ansi_tui_usb_and_ssh_channels() -> None:
    """Verify `mc`/`menuconfig` AdminTUI over USB TTY (with Ctrl+A escape) & Core 0 SSHv2 channel."""
    _install_mock_firmware_modules()

    ssh_state: dict[str, object] = {
        "connected": False,
        "rx": bytearray(),
        "tx": bytearray(),
        "size": (100, 30),
        "closed": 0,
    }
    sys_web_mod = types.ModuleType("sys_web")
    sys_web_mod.ssh_connected = lambda: bool(ssh_state["connected"])  # type: ignore[attr-defined]
    sys_web_mod.ssh_win_size = lambda: ssh_state["size"]  # type: ignore[attr-defined]

    def _ssh_read(n=64):
        rx: bytearray = ssh_state["rx"]  # type: ignore[assignment]
        chunk = bytes(rx[:n])
        del rx[:n]
        return chunk

    def _ssh_write(data):
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        ssh_state["tx"].extend(raw)  # type: ignore[union-attr]
        return len(raw)

    sys_web_mod.ssh_read = _ssh_read  # type: ignore[attr-defined]
    sys_web_mod.ssh_write = _ssh_write  # type: ignore[attr-defined]
    sys_web_mod.ssh_close_session = lambda: (  # type: ignore[attr-defined]
        ssh_state.__setitem__("closed", int(ssh_state["closed"]) + 1),  # type: ignore[arg-type]
        ssh_state.__setitem__("connected", False),
    )
    sys.modules["sys_web"] = sys_web_mod

    try:
        os_mod = importlib.import_module("pylotos.os")
        tty_mod = importlib.import_module("pylotos.tty")
        cfg = importlib.import_module("pylotos.config").cfg

        shell = os_mod.PylotOSShell()

        # 1. USB TTY `admin` command returns "tui" control action
        out_cmd, act = tty_mod.execute_command("mc", shell)
        assert act == "tui" and out_cmd == ""

        usb_buf: list[str] = []
        tui = shell.tty.open_tui(write_fn=usb_buf.append)
        assert tui.active is True
        rendered = "".join(usb_buf)
        assert "PylotOS Control Center" in rendered
        assert "┌" in rendered  # Unicode box drawing frame

        # Navigate into Network & IP -> Primary SSID (index 2 after Scan & Reconnect), edit, F2 save
        shell.tty.feed_tui_bytes("\t")  # Switch to right pane
        shell.tty.feed_tui_bytes("\x1b[B\x1b[B")  # Move down to Primary SSID
        shell.tty.feed_tui_bytes("\r")  # Open popup text input
        assert tui._popup is not None and tui._popup["kind"] == "input"
        shell.tty.feed_tui_bytes("TuiNet\r")
        assert tui.draft["wifi_ssid"] == "TuiNet"
        shell.tty.feed_tui_bytes("\x1bOQ")  # F2 = Save & Apply
        assert cfg.get("wifi_ssid") == "TuiNet"
        assert tui.draft == {}

        # Ctrl+A (0x01) MUST immediately exit TUI and yield "raw_repl" for mpremote!
        usb_buf.clear()
        res_ctrl_a = shell.tty.feed_tui_bytes("\x01")
        assert res_ctrl_a == "raw_repl"
        assert shell.tty._tui is None
        assert "\x1b[?1049l" in "".join(usb_buf)

        # 2. Core 0 SSHv2 channel -> automatically opens AdminTUI -> F9 CLI -> status -> admin -> F10 quit
        ssh_state["connected"] = True
        shell.poll_ssh_once()
        assert shell._ssh_tui is not None and shell._ssh_tui.cols == 100 and shell._ssh_tui.rows == 30
        assert b"PylotOS Control Center" in bytes(ssh_state["tx"])  # type: ignore[arg-type]

        # F9 drops into interactive SSH pylot> CLI
        ssh_state["tx"].clear()  # type: ignore[union-attr]
        ssh_state["rx"].extend(b"\x1b[20~")  # type: ignore[union-attr]
        shell.poll_ssh_once()
        assert shell._ssh_cli_mode is True
        assert b"pylot> " in bytes(ssh_state["tx"])  # type: ignore[arg-type]

        # Run `status` in SSH CLI, then `admin` back to TUI, then F10 to close session
        ssh_state["tx"].clear()  # type: ignore[union-attr]
        ssh_state["rx"].extend(b"status\r")  # type: ignore[union-attr]
        shell.poll_ssh_once()
        assert b"Cardputer ADV" in bytes(ssh_state["tx"])  # type: ignore[arg-type]

        ssh_state["rx"].extend(b"admin\r")  # type: ignore[union-attr]
        shell.poll_ssh_once()
        assert shell._ssh_tui is not None and shell._ssh_tui.active is True

        ssh_state["rx"].extend(b"\x1b[21~")  # F10 = Exit SSH  # type: ignore[union-attr]
        shell.poll_ssh_once()
        assert ssh_state["closed"] == 1
        assert shell._ssh_tui is None
    finally:
        sys.modules.pop("sys_web", None)


def test_lan_8266_admin_api_and_core0_rpc_bridge() -> None:
    """Verify `:8266 /api/admin/*` endpoints & Core 0 `:8080` RPC mailbox via WebService."""
    _install_ota_mocks(ota_key="AdminKey#2026")

    rpc_inbox: list[tuple[int, str, str, str, str]] = []
    rpc_replies: list[tuple[int, int, dict]] = []
    sys_web_mod = types.ModuleType("sys_web")
    sys_web_mod.admin_start = lambda _c=None: True  # type: ignore[attr-defined]
    sys_web_mod.admin_stop = lambda: None  # type: ignore[attr-defined]
    sys_web_mod.admin_poll_req = lambda: rpc_inbox.pop(0) if rpc_inbox else None  # type: ignore[attr-defined]
    sys_web_mod.admin_reply = lambda rid, st, raw: (  # type: ignore[attr-defined]
        rpc_replies.append((rid, st, json.loads(bytes(raw).decode("utf-8")))) is None
    )
    sys.modules["sys_web"] = sys_web_mod

    try:
        os_mod = importlib.import_module("pylotos.os")
        ota_mod = importlib.import_module("pylotos.ota")
        cfg = importlib.import_module("pylotos.config").cfg

        shell = os_mod.PylotOSShell()

        async def _scenario():
            await shell.lan_ota.start(host="127.0.0.1", port=0)
            port = shell.lan_ota.bound_port
            try:
                # 1. GET /api/admin/state returns masked config + nonce
                c1, _, b1 = await _http_call(port, "GET", "/api/admin/state")
                assert c1 == 200
                snap = json.loads(b1.decode("utf-8"))
                assert snap["auth_mode"] == "key"
                assert snap["config"]["admin_pass"] == "********"
                assert "AdminKey#2026" not in b1.decode("utf-8")
                nonce = snap["nonce"]

                # 2. Unauthenticated config push returns 401
                cu, _, _ = await _http_call(
                    port,
                    "POST",
                    "/api/admin/config",
                    body=json.dumps({"hostname": "unauth"}).encode("utf-8"),
                )
                assert cu == 401

                # 3. Authenticate via /api/admin/auth challenge-response
                sig = ota_mod.sha256_hex(f"{nonce}:AdminKey#2026:admin-session")
                ca, _, ba = await _http_call(
                    port,
                    "POST",
                    "/api/admin/auth",
                    body=json.dumps({"nonce": nonce, "auth_digest": sig}).encode("utf-8"),
                )
                assert ca == 200
                tok = json.loads(ba.decode("utf-8"))["token"]

                # 4. Push valid Static IPv4 + SSH config
                cp, _, bp = await _http_call(
                    port,
                    "POST",
                    "/api/admin/config",
                    headers={"X-Pylot-Token": tok},
                    body=json.dumps(
                        {
                            "hostname": "pylot-rack-01",
                            "ip_mode": "static",
                            "ip_addr": "10.0.5.101",
                            "ip_mask": "255.255.255.0",
                            "ip_gw": "10.0.5.1",
                            "ssh_port": 2222,
                        }
                    ).encode("utf-8"),
                )
                assert cp == 200
                res_p = json.loads(bp.decode("utf-8"))
                assert res_p["ok"] is True
                assert cfg.get("ip_addr") == "10.0.5.101"
                assert cfg.get("ssh_port") == 2222

                # 5. Invalid IPv4 returns 400
                cb, _, _ = await _http_call(
                    port,
                    "POST",
                    "/api/admin/config",
                    headers={"X-Pylot-Token": tok},
                    body=json.dumps({"ip_mode": "static", "ip_addr": "not-an-ip"}).encode("utf-8"),
                )
                assert cb == 400

                # 6. Action execution (/api/admin/action)
                cact, _, bact = await _http_call(
                    port,
                    "POST",
                    "/api/admin/action",
                    headers={"X-Pylot-Token": tok},
                    body=json.dumps({"action": "i2c_scan", "args": {"port": 0}}).encode("utf-8"),
                )
                assert cact == 200
                assert json.loads(bact.decode("utf-8"))["ok"] is True

                # 7. Core 0 :8080/:8443 RPC mailbox bridge via pump_admin_requests()
                rpc_inbox.append((7, "GET", "/api/admin/state", "", ""))
                rpc_inbox.append((8, "POST", "/api/admin/ota/verify", tok, "{}"))
                rpc_inbox.append((9, "POST", "/api/admin/ota/verify", "bad-tok", "{}"))
                assert shell.web_svc.pump_admin_requests(shell.admin, shell.lan_ota) == 3
                assert rpc_replies[0][0] == 7 and rpc_replies[0][1] == 200
                assert rpc_replies[1] == (8, 200, {"ok": True})
                assert rpc_replies[2][0] == 9 and rpc_replies[2][1] == 401
            finally:
                await shell.lan_ota.stop()

        asyncio.run(_scenario())
    finally:
        sys.modules.pop("sys_web", None)


def test_bulk_fleet_js_csv_ip_increment_drift_and_nvs_parity(tmp_path: Path) -> None:
    """Verify `fleet_bulk.js`, extended NVS v2 JS<->Python parity, and `build_site()` flash output."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    # 1. Extended NVS v2 parity with Static IPv4, unified admin_pass, SSH pubkey & ACME
    ext_fields = {
        "hostname": "pylot-edge-01",
        "wifi_ssid": "Lab24G",
        "wifi_pass": "Pass2026!",
        "ip_mode": "static",
        "ip_addr": "192.168.1.101",
        "ip_mask": "255.255.255.0",
        "ip_gw": "192.168.1.1",
        "ip_dns1": "1.1.1.1",
        "ntp_server": "time.cloudflare.com",
        "admin_enabled": True,
        "admin_http_port": 8080,
        "admin_https": True,
        "admin_https_port": 8443,
        "admin_pass": "FleetMaster99",
        "ota_key": "FleetMaster99",
        "ui_pin_lock": True,
        "ssh_enabled": True,
        "ssh_port": 22,
        "ssh_user": "admin",
        "acme_enabled": True,
        "acme_domain": "edge01.duckdns.org",
    }
    py_json = build_config_payload(ext_fields)
    py_nvs = generate_nvs_partition(py_json)
    assert json.loads(parse_nvs_str_entry(py_nvs))["ip_addr"] == "192.168.1.101"

    nvs_js = (REPO_ROOT / "website" / "nvs_gen.js").as_posix()
    proc_nvs = subprocess.run(
        [
            node,
            "-e",
            f"require('{nvs_js}');"
            f"const j = globalThis.PylotNVS.buildConfigJson({json.dumps(ext_fields)});"
            "const b = globalThis.PylotNVS.generateNvsPartition(j);"
            "process.stdout.write(Buffer.from(b).toString('hex'));",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    assert bytes.fromhex(proc_nvs.stdout.strip()) == py_nvs

    # 2. Test website/fleet_bulk.js logic in Node
    bulk_js = (REPO_ROOT / "website" / "fleet_bulk.js").as_posix()
    bulk_test_script = f"""
const assert = require('assert');
const B = require('{bulk_js}');

// Templates & auto-incrementing IPv4
assert.strictEqual(B.expandTemplate('pylot-lab-{{{{index02}}}}-{{{{mac4}}}}', {{index: 0, mac: 'AA:BB:CC:DD:12:34'}}), 'pylot-lab-01-1234');
assert.strictEqual(B.incrementIpv4('192.168.1.101', 0), '192.168.1.101');
assert.strictEqual(B.incrementIpv4('192.168.1.101', 19), '192.168.1.120');
assert.throws(() => B.incrementIpv4('192.168.1.254', 1)); // hits .255 broadcast

// CSV import, MAC-first matching, and sequential fallback
const csv = [
  'mac,hostname,ip_mode,ip_addr,ip_gw,ota_channel',
  'AA:BB:CC:DD:00:02,rack-b,static,10.0.0.22,10.0.0.1,beta',
  ',rack-seq-{{{{index02}}}},static,10.0.0.30,10.0.0.1,stable',
].join('\\n');
const inv = B.parseFleetCsv(csv);
assert.strictEqual(inv.length, 2);

const pMac = B.resolveBulkProfile({{wifi_ssid: 'Corp', ip_mode: 'static', ip_start: '10.0.0.100'}}, 0, {{mac: 'aa:bb:cc:dd:00:02'}}, inv);
assert.strictEqual(pMac.hostname, 'rack-b');
assert.strictEqual(pMac.ip_addr, '10.0.0.22');
assert.strictEqual(pMac.ota_channel, 'beta');

const pAuto = B.resolveBulkProfile({{hostname: 'node-{{{{index02}}}}', ip_mode: 'static', ip_start: '10.0.0.101'}}, 2, {{mac: 'FF:EE:DD:CC:BB:AA'}}, []);
assert.strictEqual(pAuto.hostname, 'node-03');
assert.strictEqual(pAuto.ip_addr, '10.0.0.103');

// Collision check
assert.strictEqual(B.detectIpCollisions([{{ip_mode:'static', ip_addr:'10.0.0.5'}}, {{ip_mode:'static', ip_addr:'10.0.0.5'}}]).length, 1);

// Drift calculation
const dSync = B.computeConfigDrift(
  {{config: {{wifi_ssid: 'Corp', ip_mode: 'static', ip_addr: '10.0.0.5', acme_enabled: true}}, secrets: {{has_admin_pass: true}}}},
  {{wifi_ssid: 'Corp', ip_mode: 'static', ip_addr: '10.0.0.5', acme_enabled: true, admin_pass: 'x'}}
);
assert.strictEqual(dSync.inSync, true);

const dDrift = B.computeConfigDrift(
  {{config: {{wifi_ssid: 'OldNet', ip_mode: 'dhcp', acme_enabled: false}}, secrets: {{has_admin_pass: false}}}},
  {{wifi_ssid: 'Corp', ip_mode: 'static', acme_enabled: true, admin_pass: 'x'}}
);
assert.strictEqual(dDrift.inSync, false);
assert.ok(dDrift.groups.includes('Wi-Fi') && dDrift.groups.includes('IP') && dDrift.groups.includes('TLS') && dDrift.groups.includes('Auth'));

// Admin URL generation
assert.strictEqual(B.adminPanelUrl({{ip: '192.168.1.42', admin_http_port: 8080, admin_https: false}}), 'http://192.168.1.42:8080/');
assert.strictEqual(B.adminPanelUrl({{ip: '192.168.1.42', admin_https_port: 8443, admin_https: true}}), 'https://192.168.1.42:8443/');
console.log('FLEET_BULK_JS_OK');
"""
    proc_bulk = subprocess.run([node, "-e", bulk_test_script], check=True, capture_output=True, text=True)
    assert "FLEET_BULK_JS_OK" in proc_bulk.stdout

    # 3. Verify build_site() stages fleet_bulk.js & generates valid flash/index.html JS
    import build_site

    site_out = tmp_path / "site"
    build_site.build_site(site_out)
    assert (site_out / "flash" / "fleet_bulk.js").is_file()
    flash_html = (site_out / "flash" / "index.html").read_text(encoding="utf-8")
    for token in (
        'src="./fleet_bulk.js"',
        'id="prov-batch-enable"',
        'id="prov-ip-mode"',
        'id="bulk-drawer"',
        'id="bulk-inv-file"',
        'id="bulk-pull-btn"',
        'id="bulk-push-btn"',
        'id="bulk-act-reboot"',
        'id="bulk-act-reset"',
    ):
        assert token in flash_html, f"Missing {token} in built flash/index.html"

    # Syntax-check inline <script> inside built flash/index.html
    scripts = re.findall(r"<script>(.*?)</script>", flash_html, re.S)
    assert scripts
    js_check = tmp_path / "flash_inline.js"
    js_check.write_text("\n".join(scripts), encoding="utf-8")
    subprocess.run([node, "--check", str(js_check)], check=True)
