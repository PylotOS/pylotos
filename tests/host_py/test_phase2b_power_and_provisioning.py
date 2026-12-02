"""Host unit & integration tests for Phase 2B: Power Management (`esp_pm`, `sleep_sec`),
ESP32-C6 NimBLE re-enable, Captive Portal UDP DNS + HTTP probe redirects, Improv Wi-Fi
(Serial v1 & BLE GATT), and Offline microSD Recovery (`/sd/pylotos-recovery.bin`).
"""

from __future__ import annotations

import hashlib
import importlib
import json
import socket
import struct
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_valid_ota_image(payload_size: int = 4096) -> bytes:
    buf = bytearray(payload_size)
    buf[0] = 0xE9
    struct.pack_into("<I", buf, 32, 0xABCD5432)
    for i in range(64, payload_size):
        buf[i] = (i * 29 + 7) & 0xFF
    return bytes(buf)


def _install_phase2b_mocks(monkeypatch, on_battery: bool = True):
    """Install stateful mocks for hal (with PM/sleep/display_sleep), sys_ota, and bluetooth."""
    state: dict[str, object] = {
        "nvs": {("pylotos", "cfg"): json.dumps({"ver": 1, "brightness": 80, "sleep_sec": 60})},
        "backlight_log": [],
        "display_sleep_log": [],
        "pm_cfg_log": [],
        "light_sleep_log": [],
        "pm_cfg": {"enabled": True, "max_mhz": 240, "min_mhz": 40, "light_sleep": False},
        "display_sleeping": False,
        "rec_chunks": bytearray(),
        "rec_expected_sha": "",
        "rec_sig": "",
        "rec_finished": False,
        "rec_aborted": 0,
        "ble_writes": [],
        "ble_notifies": [],
        "ble_adv": [],
    }

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "audio", "wifi", "ble", "sdcard"]
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.2.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps
    hal_mod.describe = lambda: {
        "kernel_version": "0.2.0-test",
        "api_version": 2,
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": {"heap_free_bytes": 196608, "psram_bytes": 0},
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }
    hal_mod.display_info = lambda: {
        "present": True,
        "controller": "ST7789V2",
        "width": 240,
        "height": 135,
    }
    hal_mod.display_blit = lambda *_a: None
    hal_mod.display_stream = lambda _e=None: False

    def _set_bl(pct):
        state["backlight_log"].append(int(pct))

    def _disp_sleep(en):
        state["display_sleeping"] = bool(en)
        state["display_sleep_log"].append(bool(en))
        return True

    def _pm_cfg(mx=0, mn=0, ls=False):
        cfg_d = {
            "enabled": True,
            "max_mhz": int(mx) or 240,
            "min_mhz": int(mn) or 40,
            "light_sleep": bool(ls),
        }
        state["pm_cfg"] = cfg_d
        state["pm_cfg_log"].append(cfg_d)
        return dict(cfg_d)

    def _pm_locks(_dump=False):
        out = dict(state["pm_cfg"])
        out["configured"] = True
        out["display_sleeping"] = state["display_sleeping"]
        return out

    def _light_sleep(ms):
        state["light_sleep_log"].append(int(ms))
        return 4  # ESP_SLEEP_WAKEUP_TIMER

    hal_mod.display_backlight = _set_bl
    hal_mod.display_sleep = _disp_sleep
    hal_mod.pm_configure = _pm_cfg
    hal_mod.pm_locks = _pm_locks
    hal_mod.light_sleep = _light_sleep
    hal_mod.deep_sleep = lambda _ms=0: None
    hal_mod.power_status = lambda: {
        "present": on_battery,
        "pmic": "AXP2101" if on_battery else "USB",
        "battery_mv": 3950 if on_battery else 0,
        "battery_pct": 82 if on_battery else 0,
        "charging": False,
    }
    hal_mod.buf_hash = lambda buf, off=0, length=None: 1
    hal_mod.beep = lambda *_a: None
    hal_mod.i2c_scan = lambda _p=0: []
    hal_mod.nvs_get_str = lambda ns, k: state["nvs"].get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (state["nvs"].__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (state["nvs"].pop((ns, k), None) is not None)

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "ota_schema": "asym-v1",
        "running_slot": "ota_0",
        "boot_slot": "ota_0",
        "next_slot": "ota_1",
        "state": "valid",
        "rollback_pending": False,
        "slot_size": 0x300000,
        "ota_0_size": 0x300000,
        "ota_1_size": 0xC0000,
    }
    ota_mod.confirm_boot = lambda: None

    def _rec_begin(sz, sha, sig=""):
        state["rec_chunks"] = bytearray()
        state["rec_expected_sha"] = str(sha).lower()
        state["rec_sig"] = str(sig).lower()
        state["rec_finished"] = False
        return {"slot": "ota_1", "max_size": 0xC0000}

    def _rec_write(chunk):
        state["rec_chunks"].extend(chunk)
        return len(state["rec_chunks"])

    def _rec_finish():
        got = hashlib.sha256(state["rec_chunks"]).hexdigest()
        if got != state["rec_expected_sha"]:
            raise ValueError("Recovery SHA-256 verification failed")
        state["rec_finished"] = True
        return got

    def _rec_abort():
        state["rec_aborted"] += 1

    ota_mod.flash_recovery_begin = _rec_begin
    ota_mod.flash_recovery_write = _rec_write
    ota_mod.flash_recovery_finish = _rec_finish
    ota_mod.flash_recovery_abort = _rec_abort

    # Mock MicroPython `bluetooth` module for Improv BLE GATT tests
    bt_mod = types.ModuleType("bluetooth")
    bt_mod.FLAG_READ = 0x02
    bt_mod.FLAG_WRITE = 0x08
    bt_mod.FLAG_NOTIFY = 0x10
    bt_mod.UUID = lambda s: str(s)

    class _FakeBLE:
        def __init__(self):
            self._irq_cb = None
            self._vals: dict[int, bytes] = {}
            self.active_flag = False
            state["ble_inst"] = self

        def active(self, v=None):
            if v is not None:
                self.active_flag = bool(v)
            return self.active_flag

        def irq(self, cb):
            self._irq_cb = cb

        def gatts_register_services(self, _svcs):
            return ((10, 11, 12, 13, 14),)

        def gatts_write(self, handle, data):
            self._vals[handle] = bytes(data)
            state["ble_writes"].append((handle, bytes(data)))

        def gatts_read(self, handle):
            return self._vals.get(handle, b"")

        def gatts_notify(self, conn, handle, data):
            state["ble_notifies"].append((conn, handle, bytes(data)))

        def gap_advertise(self, interval, adv_data=None):
            state["ble_adv"].append((interval, adv_data))

    bt_mod.BLE = _FakeBLE

    monkeypatch.setitem(sys.modules, "hal", hal_mod)
    monkeypatch.setitem(sys.modules, "sys_ota", ota_mod)
    monkeypatch.setitem(sys.modules, "bluetooth", bt_mod)

    for mname in list(sys.modules):
        if mname == "pylotos" or mname.startswith("pylotos."):
            monkeypatch.delitem(sys.modules, mname, raising=False)

    kernel_path = str(REPO_ROOT / "kernel")
    sdk_path = str(REPO_ROOT / "libs" / "pylotos-sdk" / "src")
    if kernel_path not in sys.path:
        sys.path.insert(0, kernel_path)
    if sdk_path not in sys.path:
        sys.path.insert(0, sdk_path)

    return state


# ---------------------------------------------------------------------------
# 1. Power Management (esp_pm, tickless idle, sleep_sec, TTY pm commands)
# ---------------------------------------------------------------------------


def test_sdkconfig_enables_esp_pm_and_tickless_idle() -> None:
    """Common sdkconfig and CMake must enable esp_pm DFS and tickless light sleep."""
    sdk = (REPO_ROOT / "boards" / "common" / "sdkconfig.common").read_text(encoding="utf-8")
    assert "CONFIG_PM_ENABLE=y" in sdk
    assert "CONFIG_FREERTOS_USE_TICKLESS_IDLE=y" in sdk
    assert "CONFIG_PM_PROFILING=y" in sdk

    common_cmake = (REPO_ROOT / "boards" / "common" / "pylotos_common.cmake").read_text(encoding="utf-8")
    assert "esp_pm" in common_cmake
    hal_cmake = (REPO_ROOT / "cmodules" / "hal" / "micropython.cmake").read_text(encoding="utf-8")
    assert "idf::esp_pm" in hal_cmake


def test_all_5_esp32c6_boards_have_nimble_ble_reenabled() -> None:
    """All 5 ESP32-C6 boards must have NimBLE BLE re-enabled now that ota_0 has +320 KiB."""
    c6_boards = (
        "m5stack_nanoc6",
        "generic_esp32c6",
        "seeed_xiao_esp32c6",
        "waveshare_esp32c6_zero",
        "waveshare_esp32c6_lcd_147",
    )
    for b in c6_boards:
        bd = REPO_ROOT / "boards" / b
        sdk = (bd / "sdkconfig.board").read_text(encoding="utf-8")
        assert "CONFIG_BT_ENABLED=y" in sdk, f"{b} missing CONFIG_BT_ENABLED=y"
        assert "CONFIG_BT_NIMBLE_ENABLED=y" in sdk, f"{b} missing CONFIG_BT_NIMBLE_ENABLED=y"
        assert "CONFIG_BT_ENABLED=n" not in sdk, f"{b} still disables BT"

        cmake = (bd / "mpconfigboard.cmake").read_text(encoding="utf-8")
        assert "REMOVE_ITEM SDKCONFIG_DEFAULTS boards/sdkconfig.ble" not in cmake

        hdr = (bd / "mpconfigboard.h").read_text(encoding="utf-8")
        assert "MICROPY_PY_BLUETOOTH" not in hdr

        init_c = (bd / "board_init.c").read_text(encoding="utf-8")
        assert "HAL_CAP_BLE" in init_c, f"{b}/board_init.c missing HAL_CAP_BLE"


def test_shell_sleep_sec_dim_sleep_and_battery_powersave_cycle(monkeypatch) -> None:
    """Verify 50% dim, 100% display sleep + battery Wi-Fi PS/DFS, and immediate wake on input."""
    state = _install_phase2b_mocks(monkeypatch, on_battery=True)
    os_mod = importlib.import_module("pylotos.os")
    wifi_mod = importlib.import_module("pylotos.wifi")
    tty_mod = importlib.import_module("pylotos.tty")

    ps_calls: list[bool] = []
    monkeypatch.setattr(wifi_mod.wifi, "set_power_save", lambda en: (ps_calls.append(bool(en)) or True))

    shell = os_mod.PylotOSShell()
    shell.note_activity(now_ms=1000)

    # 20s idle (< 30s half of sleep_sec=60) -> still active
    assert shell.update_idle_power(now_ms=21000) == "active"

    # 30s idle (50% of sleep_sec=60) -> dim backlight to 16% (80 // 5)
    assert shell.update_idle_power(now_ms=31000) == "dim"
    assert state["backlight_log"][-1] == 16

    # 60s idle (100% of sleep_sec=60) -> display_sleep(True), Wi-Fi PS, DFS auto light sleep
    assert shell.update_idle_power(now_ms=61000) == "sleep"
    assert state["display_sleep_log"][-1] is True
    assert ps_calls[-1] is True
    assert state["pm_cfg_log"][-1]["light_sleep"] is True

    # User presses a key -> immediately wakes display, restores 80% brightness, disables Wi-Fi PS
    assert shell.note_activity(now_ms=62000) is True
    assert shell._power_stage == "active"
    assert state["display_sleep_log"][-1] is False
    assert state["backlight_log"][-1] == 80
    assert ps_calls[-1] is False
    assert state["pm_cfg_log"][-1]["light_sleep"] is False

    # TTY `pm` commands
    out, _ = tty_mod.execute_command("pm status", shell)
    assert "PM: ON" in out and "sleep_sec=60" in out
    out_dfs, _ = tty_mod.execute_command("pm dfs 160 40 sleep", shell)
    assert "40-160 MHz" in out_dfs
    out_slp, _ = tty_mod.execute_command("pm sleep 250", shell)
    assert "250 ms" in out_slp and state["light_sleep_log"] == [250]


def test_shell_idle_keeps_wifi_awake_when_lan_servers_active(monkeypatch) -> None:
    """Display still sleeps after `sleep_sec`, but Wi-Fi & light-sleep stay awake for LAN servers."""
    state = _install_phase2b_mocks(monkeypatch, on_battery=True)
    os_mod = importlib.import_module("pylotos.os")
    wifi_mod = importlib.import_module("pylotos.wifi")
    cfg_mod = importlib.import_module("pylotos.config")

    ps_calls: list[bool] = []
    monkeypatch.setattr(wifi_mod.wifi, "set_power_save", lambda en: (ps_calls.append(bool(en)) or True))

    shell = os_mod.PylotOSShell()
    shell.lan_ota._server = object()  # Simulate active :8266 LAN OTA listener
    shell.note_activity(now_ms=1000)

    # Default `wifi_power_save=False`: display sleeps, safe DFS (80 MHz, no light sleep), NO Wi-Fi PS
    assert shell.update_idle_power(now_ms=61000) == "sleep"
    assert state["display_sleep_log"][-1] is True
    assert ps_calls == []
    assert state["pm_cfg_log"][-1]["min_mhz"] == 80
    assert state["pm_cfg_log"][-1]["light_sleep"] is False

    # Opt-in `wifi_power_save=True` allows radio sleep, and `wake_radio()` wakes it on LAN traffic
    cfg_mod.cfg.set("wifi_power_save", True, save=False)
    shell.note_activity(now_ms=62000)
    assert shell.update_idle_power(now_ms=122000) == "sleep"
    assert ps_calls[-1] is True
    assert state["pm_cfg_log"][-1]["light_sleep"] is True

    assert shell.wake_radio(now_ms=123000) is True
    assert ps_calls[-1] is False
    assert state["pm_cfg_log"][-1]["light_sleep"] is False
    assert shell._power_stage == "sleep"  # Display stays asleep until physical input


def test_wifi_pm_performance_and_post_boot_auto_reconnect(monkeypatch) -> None:
    """Verify `set_power_save` uses PM_PERFORMANCE, re-enforces PM_NONE on connect, and auto-recovers."""
    _install_phase2b_mocks(monkeypatch, on_battery=True)
    wifi_mod = importlib.import_module("pylotos.wifi")
    cfg_mod = importlib.import_module("pylotos.config")
    cfg_mod.cfg.update({"wifi_ssid": "TestNet", "wifi_pass": "secret", "wifi_auto": True}, save=False)

    class _FakeWlan:
        PM_NONE = 0
        PM_PERFORMANCE = 1
        PM_POWERSAVE = 2

        def __init__(self) -> None:
            self._active = False
            self._connected = False
            self.pm_log: list[int] = []
            self.connect_calls: list[tuple[str, str]] = []

        def active(self, val=None):
            if val is not None:
                self._active = bool(val)
            return self._active

        def isconnected(self):
            return self._connected

        def status(self, *_args):
            return 1010 if self._connected else 200

        def ifconfig(self, *_args):
            return ("10.0.0.42", "255.255.255.0", "10.0.0.1", "10.0.0.1")

        def config(self, *args, **kwargs):
            if "pm" in kwargs:
                self.pm_log.append(int(kwargs["pm"]))
            if args and args[0] == "ssid":
                return "TestNet"
            return None

        def connect(self, ssid, pw=""):
            self.connect_calls.append((ssid, pw))

        def disconnect(self):
            self._connected = False

    fake_wlan = _FakeWlan()
    monkeypatch.setattr(wifi_mod, "network", object())
    mgr = wifi_mod.WifiManager()
    mgr._wlan = fake_wlan
    fake_wlan.active(True)
    monkeypatch.setattr(wifi_mod, "_ticks_ms", lambda: 1000)

    assert mgr.start_auto_connect() is True
    assert len(fake_wlan.connect_calls) == 1

    # Association completes -> poll() re-enforces PM_NONE
    fake_wlan._connected = True
    mgr.poll()
    assert fake_wlan.pm_log[-1] == _FakeWlan.PM_NONE

    # Power save uses PM_PERFORMANCE (WIFI_PS_MIN_MODEM), NOT PM_POWERSAVE (MAX_MODEM)
    assert mgr.set_power_save(True) is True
    assert fake_wlan.pm_log[-1] == _FakeWlan.PM_PERFORMANCE
    assert mgr.set_power_save(False) is True
    assert fake_wlan.pm_log[-1] == _FakeWlan.PM_NONE

    # Link drops after boot -> poll() automatically triggers reconnect after cooldown
    fake_wlan._connected = False
    monkeypatch.setattr(wifi_mod, "_ticks_ms", lambda: 20000)
    mgr.poll()
    assert len(fake_wlan.connect_calls) == 2

    # Explicit user disconnect suppresses automatic reconnect
    mgr.disconnect()
    monkeypatch.setattr(wifi_mod, "_ticks_ms", lambda: 40000)
    mgr.poll()
    assert len(fake_wlan.connect_calls) == 2


def test_lan_ota_read_headers_times_out_cleanly(monkeypatch) -> None:
    """Half-open stalled clients must time out in `_read_headers` instead of leaking LWIP sockets."""
    import asyncio

    _install_phase2b_mocks(monkeypatch)
    lan_ota_mod = importlib.import_module("pylotos.lan_ota")
    monkeypatch.setattr(lan_ota_mod, "_HEADER_READ_TIMEOUT_S", 0.05)

    class _StalledReader:
        async def readline(self):
            await asyncio.sleep(5.0)
            return b""

    srv = lan_ota_mod.LanOtaServer()
    res = asyncio.run(srv._read_headers(_StalledReader()))
    assert res == (None, None, "", {})


def test_web_service_dma_headroom_guard_and_c_guards(monkeypatch) -> None:
    """Low DMA RAM skips HTTPS & SSH while keeping HTTP :80/:8080 alive; C guards exist."""
    _install_phase2b_mocks(monkeypatch)
    cfg_mod = importlib.import_module("pylotos.config")
    ws_mod = importlib.import_module("pylotos.web_service")
    hal_mod = sys.modules["hal"]

    assert cfg_mod.DEFAULTS["ssh_enabled"] is False

    # Simulate 0-PSRAM board with tight DMA RAM (18 KiB free)
    hal_mod.describe = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "memory": {"heap_free_bytes": 24576, "dma_free_bytes": 18432, "psram_bytes": 0},
    }
    calls: dict[str, list[dict]] = {"web": [], "admin": [], "ssh": []}
    sys_web_mod = types.ModuleType("sys_web")
    sys_web_mod.start = lambda c: (calls["web"].append(dict(c)) or True)
    sys_web_mod.admin_start = lambda c: (calls["admin"].append(dict(c)) or True)
    sys_web_mod.ssh_start = lambda c: (calls["ssh"].append(dict(c)) or True)
    sys_web_mod.stop = lambda: None
    sys_web_mod.admin_stop = lambda: None
    sys_web_mod.ssh_stop = lambda: None
    monkeypatch.setitem(sys.modules, "sys_web", sys_web_mod)

    cfg_mod.cfg.update(
        {"web_ui": True, "web_https": True, "admin_enabled": True, "admin_https": True, "ssh_enabled": True},
        save=False,
    )
    ws = ws_mod.WebService()
    assert ws.start() is True
    assert calls["web"][-1]["https_enabled"] is False
    assert ws.sync_admin() is True
    assert calls["admin"][-1]["https_enabled"] is False
    assert ws.sync_ssh() is False
    assert calls["ssh"] == []

    # With ample DMA RAM (64 KiB free), HTTPS & SSH are permitted
    hal_mod.describe = lambda: {
        "board_id": "m5stack_cores3",
        "memory": {"heap_free_bytes": 96000, "dma_free_bytes": 65536, "psram_bytes": 8388608},
    }
    assert ws.sync_admin() is True
    assert calls["admin"][-1]["https_enabled"] is True
    assert ws.sync_ssh() is True
    assert len(calls["ssh"]) == 1

    # Verify C-level DMA headroom guards in web_server.c and sshd.c
    web_c = (REPO_ROOT / "cmodules" / "sys_web" / "web_server.c").read_text(encoding="utf-8")
    ssh_c = (REPO_ROOT / "cmodules" / "sys_web" / "sshd.c").read_text(encoding="utf-8")
    assert "has_dma_headroom_for_https" in web_c and "PYLOT_HTTP_STACK_SIZE" in web_c
    assert "SSH_MIN_DMA_FREE_BYTES" in ssh_c and "MALLOC_CAP_DMA" in ssh_c


# ---------------------------------------------------------------------------
# 2. Captive Portal UDP :53 DNS + Core 0 HTTP Probe Redirects
# ---------------------------------------------------------------------------


def test_captive_portal_dns_packet_and_udp_loopback(monkeypatch) -> None:
    """Verify RFC 1035 wildcard A-record synthesis, live UDP responder, and C HTTP probe routes."""
    _install_phase2b_mocks(monkeypatch)
    cdns = importlib.import_module("pylotos.captive_dns")

    # Standard DNS query for `captive.apple.com` (QTYPE=A, QCLASS=IN)
    txid = b"\xab\xcd"
    qname = b"\x07captive\x05apple\x03com\x00"
    query = txid + b"\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00" + qname + b"\x00\x01\x00\x01"

    resp = cdns.build_dns_response(query, "192.168.4.1")
    assert resp is not None
    assert resp[0:2] == txid
    assert (resp[2] & 0x80) == 0x80  # QR=1 response
    assert resp[6:8] == b"\x00\x01"  # ANCOUNT=1
    assert resp[-4:] == b"\xc0\xa8\x04\x01"  # 192.168.4.1

    assert cdns.build_dns_response(b"short") is None

    # Live non-blocking UDP loopback test
    srv = cdns.CaptiveDnsServer(ip="192.168.4.1", port=0)
    assert srv.start("127.0.0.1", 0) is True
    cli = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    cli.settimeout(1.0)
    try:
        cli.sendto(query, ("127.0.0.1", srv.bound_port))
        assert srv.poll_once(2) == 1
        data, _addr = cli.recvfrom(512)
        assert data == resp
    finally:
        cli.close()
        srv.stop()

    # Verify Core 0 C web_server.c registers Captive Portal HTTP probe redirects
    web_c = (REPO_ROOT / "cmodules" / "sys_web" / "web_server.c").read_text(encoding="utf-8")
    for uri in ("/generate_204", "/hotspot-detect.html", "/connecttest.txt", "/ncsi.txt"):
        assert uri in web_c, f"Missing captive probe {uri} in web_server.c"
    assert "http://192.168.4.1:8080/" in web_c


# ---------------------------------------------------------------------------
# 3. Improv Wi-Fi Provisioning (Serial v1 & BLE GATT)
# ---------------------------------------------------------------------------


def test_improv_serial_and_ble_wifi_provisioning(monkeypatch) -> None:
    """End-to-end Improv Serial v1 framing, RPC commands, BLE GATT write, and Wi-Fi save."""
    state = _install_phase2b_mocks(monkeypatch)
    improv = importlib.import_module("pylotos.improv")
    cfg_mod = importlib.import_module("pylotos.config")
    tty_mod = importlib.import_module("pylotos.tty")

    connected_creds: list[tuple[str, str]] = []
    ap_stopped = {"n": 0}

    class _FakeWifi:
        def is_connected(self):
            return bool(connected_creds)

        def status(self):
            return {"ip": "192.168.1.42" if connected_creds else ""}

        def scan(self):
            return [
                {"ssid": "HomeWiFi", "rssi": -48, "open": False},
                {"ssid": "GuestOpen", "rssi": -65, "open": True},
            ]

        def stop_rescue_ap(self):
            ap_stopped["n"] += 1

        def connect(self, ssid, pwd):
            connected_creds.append((ssid, pwd))

    handler = improv.ImprovHandler(wifi_mgr=_FakeWifi(), cfg_store=cfg_mod.cfg)

    # 1. Device info RPC over Improv Serial v1 (split across chunks)
    info_pkt = improv.encode_serial_packet(
        improv.TYPE_RPC_COMMAND,
        improv.encode_rpc_strings(improv.CMD_GET_DEVICE_INFO, []),
    )
    out_buf = bytearray()
    rem = handler.process_serial_bytes(info_pkt[:5], out_buf.extend)
    assert len(out_buf) == 0 and rem == info_pkt[:5]
    rem2 = handler.process_serial_bytes(rem + info_pkt[5:], out_buf.extend)
    assert rem2 == b""
    decoded, _ = improv.decode_serial_packets(bytes(out_buf))
    rpc_results = [p for t, p, ok in decoded if t == improv.TYPE_RPC_RESULT and ok]
    assert len(rpc_results) == 1
    cmd_id, strs = improv.decode_rpc_strings(rpc_results[0])
    assert cmd_id == improv.CMD_GET_DEVICE_INFO
    assert strs[0] == "PylotOS" and strs[2] == "ESP32S3"

    # 2. Bad checksum returns ERR_INVALID_RPC
    bad_pkt = bytearray(info_pkt)
    bad_pkt[-2] ^= 0xFF
    bad_out = bytearray()
    handler.process_serial_bytes(bytes(bad_pkt), bad_out.extend)
    bad_dec, _ = improv.decode_serial_packets(bytes(bad_out))
    assert any(t == improv.TYPE_ERROR_STATE and p == bytes([improv.ERR_INVALID_RPC]) for t, p, ok in bad_dec if ok)

    # 3. Wi-Fi scan RPC returns 2 networks + empty terminator
    scan_pkt = improv.encode_serial_packet(
        improv.TYPE_RPC_COMMAND,
        improv.encode_rpc_strings(improv.CMD_GET_WIFI_NETWORKS, []),
    )
    scan_out = bytearray()
    handler.process_serial_bytes(scan_pkt, scan_out.extend)
    scan_dec, _ = improv.decode_serial_packets(bytes(scan_out))
    scan_res = [improv.decode_rpc_strings(p)[1] for t, p, ok in scan_dec if t == improv.TYPE_RPC_RESULT and ok]
    assert scan_res == [["HomeWiFi", "-48", "YES"], ["GuestOpen", "-65", "NO"], []]

    # 4. Provision Wi-Fi credentials via BLE GATT write
    ble_svc = improv.ImprovBleService(handler=handler)
    assert ble_svc.start("pylot-test") is True
    assert ble_svc.is_running is True
    ble_inst = state["ble_inst"]
    ble_svc._on_irq(1, (1,))  # connect conn_handle=1
    wifi_rpc = improv.encode_rpc_strings(improv.CMD_WIFI_SETTINGS, ["MyLabSSID", "SuperSecret123"])
    ble_inst._vals[12] = wifi_rpc
    ble_svc._on_irq(3, (1, 12))  # GATTS_WRITE on RPC_CMD handle

    assert connected_creds == [("MyLabSSID", "SuperSecret123")]
    assert ap_stopped["n"] == 1
    assert cfg_mod.cfg.get("wifi_ssid") == "MyLabSSID"
    assert cfg_mod.cfg.get("wifi_pass") == "SuperSecret123"
    # Verify BLE notified STATE_PROVISIONED and redirect URL
    assert any(h == 10 and d == bytes([improv.STATE_PROVISIONED]) for _c, h, d in state["ble_notifies"])
    url_notifs = [improv.decode_rpc_strings(d)[1] for _c, h, d in state["ble_notifies"] if h == 13]
    assert url_notifs == [["http://192.168.1.42:8080/"]]
    ble_svc.stop()
    assert ble_svc.is_running is False

    # 5. USBTTYService handles Improv Serial via feed_improv_bytes
    tty = tty_mod.USBTTYService(shell=None)
    tty_out = bytearray()
    assert tty.feed_improv_bytes(info_pkt, write_fn=tty_out.extend) == 0
    assert b"PylotOS" in bytes(tty_out)


# ---------------------------------------------------------------------------
# 4. Offline microSD Recovery (`/sd/pylotos-config.json` & `/sd/pylotos-recovery.bin`)
# ---------------------------------------------------------------------------


def test_offline_sd_recovery_config_and_ota1_flashing(monkeypatch, tmp_path: Path) -> None:
    """Verify offline SD config restore, valid Recovery flash, and tamper/header rejection."""
    state = _install_phase2b_mocks(monkeypatch)
    storage = importlib.import_module("pylotos.storage")
    cfg_mod = importlib.import_module("pylotos.config")

    img = _make_valid_ota_image(8192)
    img_sha = hashlib.sha256(img).hexdigest()
    (tmp_path / "pylotos-recovery.bin").write_bytes(img)
    (tmp_path / "pylotos-recovery.sha256").write_text(f"{img_sha}  pylotos-recovery.bin\n", encoding="utf-8")
    (tmp_path / "pylotos-recovery.sig").write_text("a" * 128 + "\n", encoding="utf-8")
    (tmp_path / "pylotos-config.json").write_text(
        json.dumps({"wifi_ssid": "OfflineNet", "brightness": 55, "unknown_key": 999}),
        encoding="utf-8",
    )

    info = storage.inspect_sd_recovery(root=str(tmp_path))
    assert info["has_recovery_bin"] is True
    assert info["has_sha256"] is True
    assert info["has_sig"] is True
    assert info["has_config"] is True

    res = storage.apply_sd_recovery(root=str(tmp_path))
    assert res["config_restored"] is True
    assert res["config_keys"] == ["brightness", "wifi_ssid"]
    assert cfg_mod.cfg.get("wifi_ssid") == "OfflineNet"
    assert cfg_mod.cfg.get("brightness") == 55
    assert res["recovery_flashed"] is True
    assert res["recovery_sha256"] == img_sha
    assert res["recovery_size"] == len(img)
    assert state["rec_finished"] is True
    assert state["rec_sig"] == "a" * 128

    # SHA-256 mismatch must raise ValueError BEFORE flashing
    (tmp_path / "pylotos-recovery.sha256").write_text("0" * 64, encoding="utf-8")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        storage.apply_sd_recovery(root=str(tmp_path), restore_config=False)

    # Invalid header (not 0xE9 + 0xABCD5432) must raise ValueError
    (tmp_path / "pylotos-recovery.bin").write_bytes(b"NOT_AN_ESP_IMAGE" * 32)
    (tmp_path / "pylotos-recovery.sha256").unlink()
    with pytest.raises(ValueError, match="Invalid pylotos-recovery.bin header"):
        storage.apply_sd_recovery(root=str(tmp_path), restore_config=False)
