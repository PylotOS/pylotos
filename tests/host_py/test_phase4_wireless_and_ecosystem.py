"""Phase 4 comprehensive host C11 + Python verification suite.

Covers every Phase 4 & Wireless C HAL RFC requirement:
1. Live `gcc -std=c11 -Wall -Wextra -Werror` tests for:
   - `hal_wireless_ring.h`: zero-copy `pop_into`, tail-drop `rx_dropped`, overrun latch.
   - `hal_pin_guard.h`: system-reserved collision rejection, expansion-port checks, soft-reset release.
   - `hal_rf_reg.h`: EU868 / US915 / EU433 band & power enforcement, LoRa ToA, 1% sliding duty-cycle.
   - `hal_gnss_parser.h`: NMEA-0183 GGA/RMC + binary UBX-NAV-PVT checksum & fixed-point decoding.
2. All 30 `boards/*/board.json` v2 wireless & expansion port schema validation.
3. Opt-in Phase 4 `sdkconfig.*` profiles & `tools/build.py` target/memory safety guards.
4. Hardware Overlay manager (`overlays.py` + Cardputer ADV Cap LoRa-1262 PI4IOE5V6408 guard).
5. Secondary BLE DFU field OTA (`ble_dfu.py`) with ESP header, SHA-256 & ECDSA-P256 checks.
6. Async MQTT 3.1.1 + Home Assistant Discovery (`mqtt_ha.py`) + policy gate.
7. Industrial Modbus RTU CRC-16 & Modbus TCP MBAP (`modbus.py`).
8. Soft-reset & `stop_app()` deterministic `wireless_reset_app_handles()` + `pylot> wireless/overlay/audio`.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import struct
import subprocess
import sys
import types
from pathlib import Path

import build as build_tool
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVERS_INC = REPO_ROOT / "drivers" / "include"


def test_c11_wireless_ring_pin_guard_ism_reg_and_gnss_parser(tmp_path: Path) -> None:
    """Compile and run all 4 portable C11 wireless core headers under `gcc -Wall -Wextra -Werror`."""
    c_src = tmp_path / "test_wireless_c11.c"
    c_bin = tmp_path / "test_wireless_c11"
    c_src.write_text(
        r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "hal_wireless_ring.h"
#include "hal_pin_guard.h"
#include "hal_rf_reg.h"
#include "hal_gnss_parser.h"

static void test_ring(void) {
    uint8_t backing[1024];
    hal_wring_t r;
    assert(hal_wring_storage_size(3, 64) <= sizeof(backing));
    assert(hal_wring_init(&r, backing, 3, 64));

    hal_wpkt_meta_t m1 = { .rssi = -55, .snr = 28, .flags = 7, .ts_ms = 100 };
    memcpy(m1.src_addr, "\x02\x50\x59\x4c\x4f\x54", 6);
    assert(hal_wring_push(&r, (const uint8_t *)"pkt-1", 5, &m1));
    assert(hal_wring_push(&r, (const uint8_t *)"pkt-22", 6, &m1));
    assert(hal_wring_push(&r, (const uint8_t *)"pkt-333", 7, &m1));
    /* 4th push must tail-drop and latch overrun without corrupting queued frames */
    assert(!hal_wring_push(&r, (const uint8_t *)"drop", 4, &m1));
    assert(r.rx_dropped == 1 && r.overrun == true);
    assert(hal_wring_count(&r) == 3);

    uint8_t out[16];
    hal_wpkt_meta_t got;
    assert(hal_wring_pop_into(&r, out, sizeof(out), &got) == 5);
    assert(memcmp(out, "pkt-1", 5) == 0 && got.rssi == -55 && got.snr == 28);
    assert(hal_wring_pop_into(&r, out, sizeof(out), &got) == 6);
    assert(memcmp(out, "pkt-22", 6) == 0);
    assert(hal_wring_pop_into(&r, out, sizeof(out), &got) == 7);
    assert(hal_wring_pop_into(&r, out, sizeof(out), &got) == -1);
}

static void test_pin_guard(void) {
    hal_pin_guard_t g;
    uint64_t sys_pins = hal_gpio_bit(19) | hal_gpio_bit(20) | hal_gpio_bit(37);
    uint64_t exp_pins = hal_gpio_bit(1) | hal_gpio_bit(2) | hal_gpio_bit(5) | hal_gpio_bit(6);
    hal_pin_guard_init(&g, sys_pins, exp_pins);

    /* System USB/LCD pins must NEVER be claimable */
    assert(!hal_pin_guard_claim(&g, 0, hal_gpio_bit(19), true));
    assert(!hal_pin_guard_claim(&g, 0, hal_gpio_bit(37), false));
    /* Undeclared pin rejected in strict_ports mode */
    assert(!hal_pin_guard_claim(&g, 0, hal_gpio_bit(15), true));
    /* Valid expansion port pins succeed and block conflicting 2nd slot */
    assert(hal_pin_guard_claim(&g, 0, hal_gpio_bit(5) | hal_gpio_bit(6), true));
    assert(!hal_pin_guard_claim(&g, 1, hal_gpio_bit(6), true));
    assert(hal_pin_guard_claim(&g, 1, hal_gpio_bit(1) | hal_gpio_bit(2), true));
    /* Soft-reset cleanup frees all app pins while preserving system_mask */
    hal_pin_guard_release_all_app(&g);
    assert(hal_pin_guard_app_mask(&g) == 0ULL);
    assert(hal_pin_guard_claim(&g, 1, hal_gpio_bit(6), true));
    assert(!hal_pin_guard_claim(&g, 1, hal_gpio_bit(20), false));
}

static void test_ism_regulatory(void) {
    hal_rf_reg_state_t st;
    hal_rf_reg_init(&st, HAL_RF_REGION_EU868);
    assert(hal_rf_reg_freq_allowed(HAL_RF_REGION_EU868, 868100000UL));
    assert(!hal_rf_reg_freq_allowed(HAL_RF_REGION_EU868, 915000000UL));
    assert(hal_rf_reg_max_dbm(HAL_RF_REGION_EU868, 868100000UL) == 14);
    assert(hal_rf_reg_max_dbm(HAL_RF_REGION_EU868, 869525000UL) == 27);

    /* SF7 BW125 20B payload ToA is ~56 ms; SF12 BW125 20B is ~1319 ms */
    uint32_t toa_sf7 = hal_rf_lora_toa_ms(20, 7, 125000UL, 1, 8, true);
    uint32_t toa_sf12 = hal_rf_lora_toa_ms(20, 12, 125000UL, 1, 8, true);
    assert(toa_sf7 >= 40 && toa_sf7 <= 80);
    assert(toa_sf12 >= 1000 && toa_sf12 <= 1800);

    uint32_t cd = 0;
    /* Over-power (+20 dBm on 868.1 MHz) rejected */
    assert(!hal_rf_reg_check_tx(&st, 1000, 868100000UL, 20, 50, &cd));
    /* Burn 35,500 ms of 36,000 ms EU868 1% budget */
    assert(hal_rf_reg_check_tx(&st, 1000, 868100000UL, 14, 35500, &cd));
    hal_rf_reg_record_tx(&st, 1000, 35500);
    /* Next 600 ms TX exceeds 36,000 ms hourly cap -> rejected with positive cooldown */
    assert(!hal_rf_reg_check_tx(&st, 2000, 868100000UL, 14, 600, &cd));
    assert(cd > 3500000UL);
    /* After 1 hour window slides past, TX is allowed again */
    assert(hal_rf_reg_check_tx(&st, 1000 + HAL_RF_DUTY_WINDOW_MS + 10, 868100000UL, 14, 600, &cd));
}

static void test_gnss(void) {
    hal_gnss_parser_t p;
    hal_gnss_parser_init(&p);
    /* Budapest coordinates in valid NMEA GGA with exact XOR checksum */
    const char *body = "GNGGA,123519.00,4729.8747,N,01902.4141,E,1,09,0.9,102.4,M,40.0,M,,";
    uint8_t ck = 0;
    for (const char *c = body; *c; ++c) ck ^= (uint8_t)(*c);
    char sentence[128];
    snprintf(sentence, sizeof(sentence), "$%s*%02X\r\n", body, ck);
    bool updated = false;
    for (size_t i = 0; sentence[i]; ++i) {
        if (hal_gnss_parser_feed(&p, (uint8_t)sentence[i])) updated = true;
    }
    assert(updated);
    assert(p.fix.fix_valid && p.fix.sats == 9);
    assert(p.fix.lat_e7 > 474900000 && p.fix.lat_e7 < 475100000);
    assert(p.fix.lon_e7 > 190300000 && p.fix.lon_e7 < 190500000);
    assert(p.fix.alt_mm == 102400);

    /* Construct valid binary UBX-NAV-PVT (92 bytes payload) */
    uint8_t ubx[100];
    memset(ubx, 0, sizeof(ubx));
    ubx[0] = 0xB5; ubx[1] = 0x62; ubx[2] = 0x01; ubx[3] = 0x07; ubx[4] = 92; ubx[5] = 0;
    uint8_t *pay = ubx + 6;
    pay[4] = 0xEA; pay[5] = 0x07; /* year 2026 */
    pay[6] = 12; pay[7] = 1;
    pay[20] = 3; /* 3D fix */
    pay[21] = 1; /* gnssFixOK */
    pay[23] = 12; /* 12 sats */
    int32_t lon = 190402350, lat = 474979120, alt = 115000;
    memcpy(pay + 24, &lon, 4);
    memcpy(pay + 28, &lat, 4);
    memcpy(pay + 36, &alt, 4);
    uint8_t ca = 0, cb = 0;
    for (int i = 2; i < 98; ++i) { ca += ubx[i]; cb += ca; }
    ubx[98] = ca; ubx[99] = cb;
    updated = false;
    for (int i = 0; i < 100; ++i) {
        if (hal_gnss_parser_feed(&p, ubx[i])) updated = true;
    }
    assert(updated && p.fix.sats == 12 && p.fix.year == 2026 && p.fix.lat_e7 == 474979120);
}

int main(void) {
    test_ring();
    test_pin_guard();
    test_ism_regulatory();
    test_gnss();
    puts("ALL_PHASE4_C11_OK");
    return 0;
}
""",
        encoding="utf-8",
    )
    subprocess.run(
        ["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{DRIVERS_INC}", str(c_src), "-o", str(c_bin)],
        check=True,
    )
    res = subprocess.run([str(c_bin)], check=True, capture_output=True, text=True)
    assert "ALL_PHASE4_C11_OK" in res.stdout


def test_all_30_board_json_v2_wireless_and_phase4_build_guards() -> None:
    """Verify all 30 boards carry v2 wireless/expansion schemas and build.py guards invalid targets."""
    boards = sorted((REPO_ROOT / "boards").glob("*/board.json"))
    assert len(boards) == 30
    for p in boards:
        d = json.loads(p.read_text(encoding="utf-8"))
        assert "radios" in d and "expansion_ports" in d, f"{p} missing v2 wireless schema"
        assert d["radios"]["ble"]["stack"] == "nimble"
        if d["chip"] == "esp32c6":
            assert d["radios"]["ieee802154"]["supported"] is True

    # Specific reference hardware checks
    adv = json.loads((REPO_ROOT / "boards" / "m5stack_cardputer_adv" / "board.json").read_text(encoding="utf-8"))
    assert adv["expansion_ports"]["ext_cap"]["rf_switch_i2c"]["ic"] == "PI4IOE5V6408"
    dial = json.loads((REPO_ROOT / "boards" / "m5stack_dial" / "board.json").read_text(encoding="utf-8"))
    assert dial["radios"]["nfc"]["driver"] == "ws1850s"

    # Opt-in sdkconfig profiles all exist
    for fname in (
        "sdkconfig.usb_cdc_msc_hid",
        "sdkconfig.usb_host",
        "sdkconfig.c6_802154",
        "sdkconfig.ulp",
        "sdkconfig.modem_ppp",
        "sdkconfig.edge_ai",
        "sdkconfig.w5500",
        "sdkconfig.wireguard",
    ):
        assert (REPO_ROOT / "boards" / "common" / fname).is_file()

    # build.py safety guards reject incompatible chip/flash combinations
    with pytest.raises(ValueError, match="ESP32-S3 USB OTG"):
        build_tool.build_board("m5stack_nanoc6", "0.1.0", jobs=1, usb_mode="cdc_msc_hid")
    with pytest.raises(ValueError, match="ESP32-C6 IEEE 802.15.4"):
        build_tool.build_board("m5stack_cardputer_adv", "0.1.0", jobs=1, wireless_profile="802154")
    with pytest.raises(ValueError, match="ESP32-S3 with >= 8 MiB Flash"):
        build_tool.build_board("m5stack_nanoc6", "0.1.0", jobs=1, enable_edge_ai=True)
    with pytest.raises(ValueError, match="ESP32-S3 .* or ESP32-C6"):
        build_tool.build_board("m5stack_core2", "0.1.0", jobs=1, enable_ulp=True)


def _install_phase4_mocks(monkeypatch):
    state = {
        "nvs": {},
        "rf_attached": [],
        "rf_region": "EU868",
        "reset_calls": 0,
        "audio_closed": 0,
        "ota_written": bytearray(),
        "ota_finished": False,
        "ota_aborted": False,
        "ecdsa_ok": True,
    }
    hal_mod = types.ModuleType("hal")
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0-test",
        "caps": ["display", "keyboard", "battery", "wifi", "ble", "ir", "usb_otg"],
    }
    hal_mod.has_cap = lambda c: c in hal_mod.board_info()["caps"]
    hal_mod.describe = lambda: {
        **hal_mod.board_info(),
        "wireless": {"rf_region": state["rf_region"], "ble_stack": "nimble", "onboard_ir_tx": 44},
        "expansion_ports": [{"name": "ext_cap", "modes": "spi,uart,i2c", "pins": [5, 3, 6, 4]}],
        "usb": {"otg_capable": True, "mode": "serial_jtag"},
    }
    hal_mod.nvs_get_str = lambda ns, k: state["nvs"].get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (state["nvs"].__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (state["nvs"].pop((ns, k), None) is not None)
    hal_mod.audio_info = lambda: {"open": False, "full_duplex": False, "sample_rate": 16000}
    hal_mod.audio_close = lambda: (state.__setitem__("audio_closed", state["audio_closed"] + 1) or True)
    hal_mod.wireless_reset_app_handles = lambda: (state.__setitem__("reset_calls", state["reset_calls"] + 1) or 1)

    rf_sub = types.ModuleType("hal.rf")
    rf_sub.set_region = lambda r: (state.__setitem__("rf_region", r) or True)
    rf_sub.duty_info = lambda: {"region": state["rf_region"], "used_ms": 0, "budget_ms": 36000}
    rf_sub.attach = lambda drv, **kw: (state["rf_attached"].append((drv, kw)) or True)
    hal_mod.rf = rf_sub

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {"ota_schema": "asym-v1", "running_slot": "ota_0", "rollback_pending": False}
    ota_mod.flash_recovery_begin = lambda sz, sha: state["ota_written"].clear()
    ota_mod.flash_recovery_write = lambda chunk: state["ota_written"].extend(chunk)
    ota_mod.flash_recovery_finish = lambda sha, sig="": state.__setitem__("ota_finished", True)
    ota_mod.flash_recovery_abort = lambda: state.__setitem__("ota_aborted", True)
    ota_mod.verify_ecdsa = lambda digest, sig: state["ecdsa_ok"]

    monkeypatch.setitem(sys.modules, "hal", hal_mod)
    monkeypatch.setitem(sys.modules, "sys_ota", ota_mod)
    for m in list(sys.modules):
        if m == "pylotos" or m.startswith("pylotos."):
            monkeypatch.delitem(sys.modules, m, raising=False)
    for p in (str(REPO_ROOT / "kernel"), str(REPO_ROOT / "libs" / "pylotos-sdk" / "src")):
        if p not in sys.path:
            sys.path.insert(0, p)
    return state


def test_overlays_ble_dfu_mqtt_ha_modbus_and_tty_commands(monkeypatch, tmp_path: Path) -> None:
    """End-to-end test for overlays, BLE DFU OTA, MQTT+HA Discovery, Modbus RTU/TCP, and TTY."""
    state = _install_phase4_mocks(monkeypatch)
    overlays = importlib.import_module("pylotos.overlays")
    ble_dfu = importlib.import_module("pylotos.ble_dfu")
    mqtt_ha = importlib.import_module("pylotos.mqtt_ha")
    modbus = importlib.import_module("pylotos.modbus")
    tty = importlib.import_module("pylotos.tty")

    # Boot import of pylotos must invoke soft-reset app-handle cleanup
    assert state["reset_calls"] >= 1

    # 1. Cardputer ADV Cap LoRa-1262 overlay wires PI4IOE5V6408 @ 0x43 P0 guard
    res = overlays.apply_overlay("cardputer_adv_cap_lora1262", persist=True)
    assert res["ok"] is True and res["driver"] == "sx1262"
    drv, kw = state["rf_attached"][-1]
    assert drv == "sx1262" and kw["port"] == "ext_cap" and kw["rf_sw_addr"] == 0x43 and kw["rf_sw_pin"] == 0

    # 2. BLE DFU valid ESP image + SHA-256 + ECDSA-P256 flow
    fake_img = bytearray(128)
    fake_img[0] = 0xE9
    fake_img[32:36] = b"\x32\x54\xcd\xab"
    sha_bytes = hashlib.sha256(fake_img).digest()
    sig_bytes = b"\x11" * 64
    sess = ble_dfu.BleDfuSession()
    st, _ = sess.handle_packet(bytes([ble_dfu.OP_BEGIN]) + struct.pack("<I", len(fake_img)) + sha_bytes + sig_bytes)
    assert st == ble_dfu.STATUS_OK
    st, _ = sess.handle_packet(bytes([ble_dfu.OP_DATA]) + bytes(fake_img[:64]))
    assert st == ble_dfu.STATUS_OK
    st, _ = sess.handle_packet(bytes([ble_dfu.OP_DATA]) + bytes(fake_img[64:]))
    assert st == ble_dfu.STATUS_OK
    st, _ = sess.handle_packet(bytes([ble_dfu.OP_COMMIT]))
    assert st == ble_dfu.STATUS_OK and state["ota_finished"] is True

    # Invalid magic header rejected immediately
    bad_sess = ble_dfu.BleDfuSession()
    bad_sess.handle_packet(bytes([ble_dfu.OP_BEGIN]) + struct.pack("<I", 64) + b"\x00" * 32)
    st_bad, _ = bad_sess.handle_packet(bytes([ble_dfu.OP_DATA]) + b"\x00" * 64)
    assert st_bad == ble_dfu.STATUS_BAD_HEADER and state["ota_aborted"] is True

    # 3. MQTT 3.1.1 packets + Home Assistant Auto-Discovery + live loopback server
    disc = mqtt_ha.build_ha_discovery_messages(node_id="cardputer-1")
    topics = [t for t, _ in disc]
    assert any("homeassistant/sensor/pylotos_cardputer-1/battery_pct/config" == t for t in topics)
    assert mqtt_ha.build_connect_packet("cid", "u", "p").startswith(b"\x10")
    assert mqtt_ha.build_subscribe_packet(1, "pylotos/cmd").startswith(b"\x82")

    async def _test_mqtt_and_modbus_tcp():
        received_mqtt = bytearray()

        async def _mqtt_srv(r, w):
            data = await r.read(1024)
            received_mqtt.extend(data)
            w.write(b"\x20\x02\x00\x00")  # CONNACK OK
            await w.drain()
            more = await r.read(4096)
            received_mqtt.extend(more)
            w.close()

        ms = await asyncio.start_server(_mqtt_srv, "127.0.0.1", 0)
        mport = ms.sockets[0].getsockname()[1]
        cli = mqtt_ha.MqttHaService(host="127.0.0.1", port=mport, node_id="cardputer-1")
        await cli.connect()
        cnt = await cli.publish_ha_discovery()
        await cli.publish_state({"heap_free": 180000, "battery_pct": 91})
        await cli.close()
        ms.close()
        await ms.wait_closed()
        assert cnt >= 3 and b"homeassistant/sensor/pylotos_cardputer-1" in received_mqtt

        async def _mb_srv(r, w):
            req = await r.readexactly(12)
            tid, uid, fc, _pay = modbus.parse_tcp_frame(req)
            assert fc == 0x03
            resp = modbus.build_tcp_frame(tid, uid, 0x03, bytes([4]) + struct.pack(">HH", 0x1234, 0x5678))
            w.write(resp)
            await w.drain()
            w.close()

        bs = await asyncio.start_server(_mb_srv, "127.0.0.1", 0)
        bport = bs.sockets[0].getsockname()[1]
        mb = modbus.ModbusTcpClient("127.0.0.1", bport, unit_id=1)
        await mb.connect()
        regs = await mb.read_holding_registers(0x0010, 2)
        await mb.close()
        bs.close()
        await bs.wait_closed()
        assert regs == [0x1234, 0x5678]

    asyncio.run(_test_mqtt_and_modbus_tcp())

    # 4. Modbus RTU CRC-16 known vector & tamper rejection
    rtu = modbus.build_rtu_frame(1, 0x03, modbus.build_read_holding_pdu(0x0000, 2))
    assert modbus.parse_rtu_frame(rtu) == (1, 0x03, b"\x00\x00\x00\x02")
    with pytest.raises(ValueError, match="CRC mismatch"):
        modbus.parse_rtu_frame(rtu[:-1] + bytes([rtu[-1] ^ 0xFF]))

    # 5. TTY wireless, overlay, and audio commands
    out_w, _ = tty.execute_command("wireless")
    assert "EU868" in out_w and "ext_cap" in out_w
    out_ov, _ = tty.execute_command("overlay list")
    assert "cardputer_adv_cap_lora1262" in out_ov
    out_au, _ = tty.execute_command("audio")
    assert "sample_rate" in out_au


def test_os_examples_overlays_services_and_host_tools(tmp_path: Path) -> None:
    """Verify all OS examples (`overlays/`, `services/`, `apps/`, `host/`) parse and execute cleanly."""
    import ast
    import sys

    examples_dir = REPO_ROOT / "examples"
    assert examples_dir.is_dir()

    # 1. Validate JSON hardware overlay examples against kernel schema
    from pylotos import overlays

    for ov_file in sorted((examples_dir / "overlays").glob("*.json")):
        doc = json.loads(ov_file.read_text(encoding="utf-8"))
        board_hint = doc["boards"][0] if doc.get("boards") else "m5stack_cardputer_adv"
        assert overlays.validate_overlay(doc, board_id=board_hint) is True

    # 2. Verify on-device MicroPython services & apps avoid CPython-only constructs
    for sub in ("services", "apps"):
        files = sorted((examples_dir / sub).glob("*.py"))
        assert len(files) >= 2
        for py in files:
            src = py.read_text(encoding="utf-8")
            assert "from __future__ import" not in src
            tree = ast.parse(src, filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute):
                    assert node.attr not in ("removeprefix", "removesuffix", "isascii")

    # 3. Execute host MCP client demo & signed App Store packager demo end-to-end
    mcp_res = subprocess.run(
        [sys.executable, str(examples_dir / "host" / "mcp_ai_client_demo.py")],
        cwd=str(REPO_ROOT),
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Exposed MCP tools (15):" in mcp_res.stdout

    store_out = tmp_path / "demo_store"
    pack_res = subprocess.run(
        [sys.executable, str(examples_dir / "host" / "pack_and_sign_app_store.py"), "--out", str(store_out)],
        cwd=str(REPO_ROOT),
        check=True,
        capture_output=True,
        text=True,
    )
    assert "Created signed App Store catalog" in pack_res.stdout
    assert (store_out / "apps-index.json").is_file()
    assert (store_out / "store_demo-1.0.0.pylot-app").is_file()
