"""Unit tests for Phase 2 Shared Bus Manager (`pylotos.bus`), PMIC telemetry & board profiles."""

from __future__ import annotations

import importlib
import json
import os
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _install_phase2_hal_mock(
    *,
    board_id: str = "m5stack_cardputer_adv",
    board_name: str = "M5Stack Cardputer ADV",
    pmic: str = "GPIO_ADC",
    i2c0_ready: bool = True,
    i2c0_devs: list[int] | None = None,
    grove_present: bool = True,
    grove_port: int = 1,
    grove_sda: int = 2,
    grove_scl: int = 1,
    grove_devs: list[int] | None = None,
    current_ma: int = 0,
    vbus_mv: int = 0,
    temp_c: float | None = None,
):
    """Install a rich Phase 2 `hal` mock supporting bus transactions & PMIC telemetry."""
    ports = {
        0: {
            "port": 0,
            "ready": i2c0_ready,
            "sda": 8 if i2c0_ready else -1,
            "scl": 9 if i2c0_ready else -1,
            "freq_hz": 400000 if i2c0_ready else 0,
            "tx_count": 12 if i2c0_ready else 0,
            "err_count": 0,
            "recover_count": 0,
            "cached_devs": 3 if i2c0_ready else 0,
        },
        1: {
            "port": 1,
            "ready": False,
            "sda": -1,
            "scl": -1,
            "freq_hz": 0,
            "tx_count": 0,
            "err_count": 0,
            "recover_count": 0,
            "cached_devs": 0,
        },
    }
    devs_by_port = {
        0: list(i2c0_devs if i2c0_devs is not None else [0x18, 0x34, 0x68]),
        1: list(grove_devs if grove_devs is not None else [0x44, 0x76]),
    }
    reg_mem: dict[tuple[int, int, int, int], bytes] = {}
    raw_writes: list[tuple[int, int, bytes]] = []

    hal_mod = types.ModuleType("hal")
    caps = ["display", "battery", "wifi", "ble", "sdcard"]
    if board_id == "m5stack_cardputer_adv":
        caps.append("keyboard")

    hal_mod.board_info = lambda: {
        "board_id": board_id,
        "board_name": board_name,
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps

    def _bus_info():
        return {
            "i2c": [dict(ports[0]), dict(ports[1])],
            "spi": [
                {
                    "host": 1,
                    "ready": True,
                    "sck": 36,
                    "mosi": 35,
                    "miso": 40,
                    "max_transfer_bytes": 32768,
                    "lock_count": 42,
                }
            ],
            "grove": {
                "present": grove_present,
                "port": grove_port if grove_present else -1,
                "sda": grove_sda if grove_present else -1,
                "scl": grove_scl if grove_present else -1,
            },
            "sdcard": {"present": True, "spi_host": 1, "cs": 12},
        }

    hal_mod.bus_info = _bus_info
    hal_mod.mem_info = lambda: {
        "heap_free_bytes": 196608,
        "heap_min_free_bytes": 163840,
        "heap_largest_block_bytes": 131072,
        "dma_free_bytes": 180224,
        "dma_largest_block_bytes": 114688,
        "psram_bytes": 8 * 1024 * 1024 if "core" in board_id else 0,
        "oom_count": 0,
        "oom_last_size": 0,
        "oom_last_caps": 0,
    }
    hal_mod.describe = lambda: {
        "kernel_version": "0.1.0-test",
        "api_version": 3,
        "board_id": board_id,
        "board_name": board_name,
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": hal_mod.mem_info(),
        "buses": _bus_info(),
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }
    hal_mod.display_info = lambda: {
        "present": True,
        "controller": "ST7789V2",
        "width": 240,
        "height": 135,
    }
    hal_mod.display_backlight = lambda _p: None
    hal_mod.display_fill = lambda _c: None
    hal_mod.display_blit = lambda *_a: None
    hal_mod.power_status = lambda: {
        "pmic": pmic,
        "present": True,
        "battery_mv": 4110,
        "battery_pct": 93,
        "charging": current_ma > 0,
        "vbus_present": vbus_mv > 4000,
        "vbus_mv": vbus_mv,
        "current_ma": current_ma,
        "temp_c": temp_c,
    }
    hal_mod.power_off = lambda: None
    hal_mod.power_vibrate = lambda _pct, _ms=0: pmic in ("AXP192", "AXP2101")
    hal_mod.power_set_charge_ma = lambda _ma: pmic in ("AXP192", "AXP2101")

    def _i2c_init(port=0, sda=-1, scl=-1, freq=400000):
        p = ports[port]
        if (sda < 0 or scl < 0) and p["ready"]:
            return True
        if (sda < 0 or scl < 0) and grove_present and port == grove_port:
            sda, scl = grove_sda, grove_scl
        if sda < 0 or scl < 0 or sda == scl:
            raise ValueError("sda/scl pins required")
        p["ready"] = True
        p["sda"] = sda
        p["scl"] = scl
        p["freq_hz"] = freq
        return True

    def _i2c_recover(port=0):
        if not ports[port]["ready"]:
            return False
        ports[port]["recover_count"] += 1
        return True

    def _i2c_scan(port=0):
        if not ports[port]["ready"]:
            return []
        ports[port]["tx_count"] += 1
        return list(devs_by_port.get(port, []))

    def _i2c_writeto(port, addr, buf):
        if not ports[port]["ready"]:
            raise OSError("bus not ready")
        data = bytes(memoryview(buf))
        raw_writes.append((port, addr, data))
        ports[port]["tx_count"] += 1
        return len(data)

    def _i2c_readfrom(port, addr, nbytes):
        if not ports[port]["ready"]:
            raise OSError("bus not ready")
        ports[port]["tx_count"] += 1
        return bytes([(addr + i) & 0xFF for i in range(nbytes)])

    def _i2c_writeto_mem(port, addr, reg, buf, addrsize=8):
        if not ports[port]["ready"]:
            raise OSError("bus not ready")
        reg_mem[(port, addr, reg, addrsize)] = bytes(memoryview(buf))
        ports[port]["tx_count"] += 1

    def _i2c_readfrom_mem(port, addr, reg, nbytes, addrsize=8):
        if not ports[port]["ready"]:
            raise OSError("bus not ready")
        ports[port]["tx_count"] += 1
        stored = reg_mem.get((port, addr, reg, addrsize), b"\xAA" * nbytes)
        return stored[:nbytes].ljust(nbytes, b"\x00")

    hal_mod.i2c_init = _i2c_init
    hal_mod.i2c_recover = _i2c_recover
    hal_mod.i2c_scan = _i2c_scan
    hal_mod.i2c_writeto = _i2c_writeto
    hal_mod.i2c_readfrom = _i2c_readfrom
    hal_mod.i2c_writeto_mem = _i2c_writeto_mem
    hal_mod.i2c_readfrom_mem = _i2c_readfrom_mem
    hal_mod.input_poll = lambda: None
    hal_mod.input_matrix = lambda: 0
    hal_mod.boot_btn_pressed = lambda: False
    hal_mod.beep = lambda *_a: None
    hal_mod.nvs_get_str = lambda _ns, _k: None
    hal_mod.nvs_set_str = lambda _ns, _k, _v: True
    hal_mod.nvs_erase = lambda _ns, _k: True

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "running_slot": "ota_0",
        "next_slot": "ota_1",
        "rollback_pending": False,
    }
    ota_mod.confirm_boot = lambda: None

    fb_mod = types.ModuleType("framebuf")
    fb_mod.RGB565 = 1

    class _DummyFB:
        def __init__(self, buf, w, h, fmt):
            self.buf, self.w, self.h, self.fmt = buf, w, h, fmt

        def fill(self, _c):
            pass

        def rect(self, *_a):
            pass

        def fill_rect(self, *_a):
            pass

        def hline(self, *_a):
            pass

        def vline(self, *_a):
            pass

        def text(self, *_a):
            pass

    fb_mod.FrameBuffer = _DummyFB

    sys.modules["hal"] = hal_mod
    sys.modules["sys_ota"] = ota_mod
    sys.modules["framebuf"] = fb_mod
    if not hasattr(os, "statvfs"):
        os.statvfs = lambda _p: (4096, 4096, 480, 420, 420, 0, 0, 0, 0, 255)  # type: ignore[attr-defined]

    for mod_name in [m for m in list(sys.modules) if m == "pylotos" or m.startswith("pylotos.")]:
        sys.modules.pop(mod_name, None)

    return {"ports": ports, "raw_writes": raw_writes, "reg_mem": reg_mem}


def test_shared_i2c_and_on_demand_grove_bus() -> None:
    """Verify `SharedI2C` 8/16-bit register ops, buffer reads, recovery, and `grove_i2c()`."""
    state = _install_phase2_hal_mock()
    bus_mod = importlib.import_module("pylotos.bus")

    i2c0 = bus_mod.SharedI2C(0)
    assert i2c0.scan() == [0x18, 0x34, 0x68]
    assert "ready=True" in repr(i2c0)

    # Raw write & readfrom / readfrom_into
    assert i2c0.writeto(0x68, b"\x7E\xB6") == 2
    assert state["raw_writes"][-1] == (0, 0x68, b"\x7E\xB6")
    rx = bytearray(3)
    i2c0.readfrom_into(0x18, rx)
    assert bytes(rx) == bytes([0x18, 0x19, 0x1A])

    # 8-bit and 16-bit register memory operations
    i2c0.writeto_mem(0x34, 0x01, b"\x99", addrsize=8)
    assert i2c0.readfrom_mem(0x34, 0x01, 1, addrsize=8) == b"\x99"

    i2c0.writeto_mem(0x50, 0x1234, b"ABCD", addrsize=16)
    buf16 = bytearray(4)
    i2c0.readfrom_mem_into(0x50, 0x1234, buf16, addrsize=16)
    assert bytes(buf16) == b"ABCD"

    assert i2c0.recover() is True
    assert i2c0.info()["recover_count"] == 1

    # Grove Port.A (`I2C1` on Cardputer ADV) remains idle at boot until `grove_i2c()` is called!
    assert state["ports"][1]["ready"] is False
    grove = bus_mod.grove_i2c()
    assert grove.port == 1
    assert state["ports"][1]["ready"] is True
    assert state["ports"][1]["sda"] == 2 and state["ports"][1]["scl"] == 1
    assert grove.scan() == [0x44, 0x76]

    # Boards without a dedicated I2C Grove port raise OSError cleanly
    _install_phase2_hal_mock(board_id="m5stack_fire", grove_present=False)
    bus_fire = importlib.import_module("pylotos.bus")
    with pytest.raises(OSError):
        bus_fire.grove_i2c()


def test_i2c_chip_disambiguation_and_grove_only_post() -> None:
    """Verify `0x34` & `0x40` resolve accurately across Cardputer ADV, Core2 v1.0/v1.1 & CoreS3."""
    _install_phase2_hal_mock(board_id="m5stack_cardputer_adv", pmic="GPIO_ADC")
    post = importlib.import_module("pylotos.post")
    assert post.resolve_i2c_chip_name(0x34, "m5stack_cardputer_adv", "GPIO_ADC") == "TCA8418-Kbd"
    assert post.resolve_i2c_chip_name(0x34, "m5stack_core2", "AXP192") == "AXP192-PMIC"
    assert post.resolve_i2c_chip_name(0x34, "m5stack_core2", "AXP2101") == "AXP2101-PMIC"
    assert post.resolve_i2c_chip_name(0x40, "m5stack_core2", "AXP2101") == "INA3221-Mon"
    assert post.resolve_i2c_chip_name(0x40, "m5stack_cores3", "AXP2101") == "ES7210-ADC"

    rep_adv = post.run_checks(trigger_wifi=False)
    by_addr = {d["addr"]: d["name"] for d in rep_adv["i2c_devices"]}
    assert by_addr["0x34"] == "TCA8418-Kbd"

    # Grove-only board (Cardputer v1.0): I2C0 uninitialized at boot -> passes with "Grove on-demand"
    _install_phase2_hal_mock(
        board_id="m5stack_cardputer",
        board_name="M5Stack Cardputer",
        i2c0_ready=False,
        i2c0_devs=[],
        grove_present=True,
        grove_port=0,
        grove_sda=2,
        grove_scl=1,
    )
    post_cp = importlib.import_module("pylotos.post")
    rep_cp = post_cp.run_checks(trigger_wifi=False)
    assert rep_cp["passed"] is True
    i2c_chk = [c for c in rep_cp["checks"] if c["name"] == "I2C0 Bus"][0]
    assert i2c_chk["detail"] == "Grove on-demand"


def test_pmic_telemetry_in_tty_and_diagnostics() -> None:
    """Verify AXP2101 VBUS/current/temperature & `i2c` subcommands in TTY and Diagnostics."""
    _install_phase2_hal_mock(
        board_id="m5stack_core2",
        board_name="M5Stack Core2",
        pmic="AXP2101",
        i2c0_devs=[0x34, 0x38, 0x40, 0x51, 0x68],
        grove_port=1,
        grove_sda=32,
        grove_scl=33,
        current_ma=340,
        vbus_mv=5060,
        temp_c=36.4,
    )
    tty = importlib.import_module("pylotos.tty")
    os_mod = importlib.import_module("pylotos.os")

    out_status, _ = tty.execute_command("status")
    assert "[AXP2101]" in out_status
    assert "+340mA" in out_status
    assert "VBUS=5060mV" in out_status
    assert "36.4C" in out_status

    out_i2c, _ = tty.execute_command("i2c")
    assert "0x34  AXP2101-PMIC" in out_i2c
    assert "0x40  INA3221-Mon" in out_i2c

    out_info, _ = tty.execute_command("i2c info")
    assert "I2C0: READY" in out_info
    assert "SPI1: READY" in out_info
    assert "Grove Port.A: I2C1 (SDA=32, SCL=33)" in out_info
    assert "microSD: SPI1 CS=GPIO12" in out_info

    out_json, _ = tty.execute_command("i2c json")
    parsed = json.loads(out_json)
    assert parsed["sdcard"]["cs"] == 12

    out_grove, _ = tty.execute_command("i2c grove")
    assert "0x44" in out_grove and "0x76" in out_grove

    out_rec, _ = tty.execute_command("i2c recover 0")
    assert "I2C0 recovery: OK" in out_rec

    shell = os_mod.PylotOSShell()
    diag = shell._screens["diagnostics"]
    diag.mode = "power"
    shell.cv.render(diag.draw)
    rows = dict(diag._pwr_rows)
    assert "AXP2101" in rows["PMIC:"]
    assert "+340mA" in rows["PMIC:"]


def test_board_c_profiles_enforce_sd_cs_and_axp_variants() -> None:
    """Statically verify all 12 C board profiles guard shared SPI microSD CS & AXP variants."""
    cmake_text = (REPO_ROOT / "boards" / "common" / "pylotos_common.cmake").read_text("utf-8")
    assert "drivers/pmic/axp192.c" in cmake_text
    assert "drivers/pmic/axp2101.c" in cmake_text

    board_inits = sorted((REPO_ROOT / "boards").glob("*/board_init.c"))
    assert len(board_inits) >= 30

    for init_file in board_inits:
        src = init_file.read_text("utf-8")
        if "HAL_CAP_SDCARD" in src:
            assert "hal_spi_preinit_cs(" in src, f"{init_file} missing hal_spi_preinit_cs"
            assert ".sd_cs_gpio" in src, f"{init_file} missing .sd_cs_gpio metadata"
            assert ".sd_spi_host" in src, f"{init_file} missing .sd_spi_host metadata"

    core2_src = (REPO_ROOT / "boards" / "m5stack_core2" / "board_init.c").read_text("utf-8")
    cores3_src = (REPO_ROOT / "boards" / "m5stack_cores3" / "board_init.c").read_text("utf-8")
    assert "HAL_AXP_VAR_CORE2" in core2_src
    assert "HAL_AXP_VAR_CORES3" in cores3_src
