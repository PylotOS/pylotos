"""Host unit tests for `pylotos.sensors` (BMI270 / MPU6886 / QMI8658) and `pylotos.rtc` (BM8563)."""

from __future__ import annotations

import importlib
import json
import struct
import sys
import types


def _install_sensor_mocks(i2c_devs: dict[int, dict[str, object]]):
    """Install stateful `hal`, `sys_ota`, `framebuf`, `machine`, and `ntptime` mocks."""
    nvs_store: dict[tuple[str, str], str] = {
        ("pylotos", "cfg"): json.dumps({"ver": 1, "tz": "CET-1CEST,M3.5.0,M10.5.0/3"}),
    }
    rtc_state: dict[str, tuple[int, ...]] = {"dt": (2000, 1, 1, 5, 0, 0, 0, 0)}

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "imu", "rtc", "wifi"]
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps
    hal_mod.describe = lambda: {
        "kernel_version": "0.1.0-test",
        "api_version": 3,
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
        "color_mode": "rgb565",
        "shape": "rect",
    }
    hal_mod.display_blit = lambda *_a: None
    hal_mod.power_status = lambda: {"pmic": "GPIO_ADC", "present": False}
    hal_mod.buf_hash = lambda buf, off=0, length=None: sum(
        memoryview(buf)[off : off + (length or len(buf) - off)]
    )
    hal_mod.nvs_get_str = lambda ns, k: nvs_store.get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (nvs_store.__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (nvs_store.pop((ns, k), None) is not None)
    hal_mod.bus_info = lambda: {
        "i2c": [{"port": 0, "ready": True, "sda": 8, "scl": 9, "freq_hz": 400000}],
        "spi": [],
        "grove": {"present": False},
        "sdcard": {"present": False},
    }
    hal_mod.i2c_init = lambda *_a: True
    hal_mod.i2c_scan = lambda port=0: sorted(i2c_devs.keys()) if port == 0 else []

    def _writeto_mem(port: int, addr: int, reg: int, buf: bytes, _addrsize: int = 8) -> None:
        assert port == 0
        dev = i2c_devs[addr]
        on_write = dev.get("on_write")
        if callable(on_write):
            on_write(reg, bytes(buf))
        else:
            regs = dev["regs"]
            assert isinstance(regs, dict)
            for i, b in enumerate(bytes(buf)):
                regs[reg + i] = b

    def _readfrom_mem(port: int, addr: int, reg: int, nbytes: int, _addrsize: int = 8) -> bytes:
        assert port == 0
        dev = i2c_devs[addr]
        on_read = dev.get("on_read")
        if callable(on_read):
            return bytes(on_read(reg, nbytes))
        regs = dev["regs"]
        assert isinstance(regs, dict)
        return bytes(regs.get(reg + i, 0) for i in range(nbytes))

    hal_mod.i2c_writeto_mem = _writeto_mem
    hal_mod.i2c_readfrom_mem = _readfrom_mem

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "running_slot": "ota_0",
        "boot_slot": "ota_0",
        "next_slot": "ota_1",
        "state": "valid",
        "rollback_pending": False,
        "slot_size": 0x300000,
    }
    ota_mod.confirm_boot = lambda: True

    fb_mod = types.ModuleType("framebuf")
    fb_mod.RGB565 = 1

    class DummyFB:
        def __init__(self, buf, w, h, _fmt):
            self.buf, self.w, self.h = buf, w, h

        def fill(self, *_a):
            pass

        def fill_rect(self, *_a):
            pass

        def rect(self, *_a):
            pass

        def hline(self, *_a):
            pass

        def vline(self, *_a):
            pass

        def text(self, *_a):
            pass

    fb_mod.FrameBuffer = DummyFB

    mach_mod = types.ModuleType("machine")

    class DummyRTC:
        def datetime(self, val=None):
            if val is not None:
                rtc_state["dt"] = tuple(val)
            return rtc_state["dt"]

    mach_mod.RTC = DummyRTC

    ntp_mod = types.ModuleType("ntptime")
    ntp_mod.host = "pool.ntp.org"
    ntp_mod.settime = lambda: None

    sys.modules["hal"] = hal_mod
    sys.modules["sys_ota"] = ota_mod
    sys.modules["framebuf"] = fb_mod
    sys.modules["machine"] = mach_mod
    sys.modules["ntptime"] = ntp_mod
    for mod_name in [m for m in list(sys.modules) if m == "pylotos" or m.startswith("pylotos.")]:
        sys.modules.pop(mod_name, None)

    return {"rtc": rtc_state, "nvs": nvs_store}


def test_bmi270_328b_asic_upload_and_telemetry() -> None:
    """Verify BMI270 uploads the exact 328-byte Bosch blob with 4-bit/8-bit INIT_ADDR math."""
    sram = bytearray()
    addr_reg = [0, 0]
    regs: dict[int, int] = {
        0x00: 0x24,  # BMI270 CHIP_ID
        0x21: 0x00,  # INTERNAL_STATUS (uninitialized on cold boot)
    }
    # Simulated 1g on Z (+8192), -0.5g on X (-4096), +100 dps on Y (+1638), 25.0C (+1024)
    motion = struct.pack("<hhhhhh", -4096, 0, 8192, 0, 1638, -819)
    for i, b in enumerate(motion):
        regs[0x0C + i] = b
    temp_bytes = struct.pack("<h", 1024)
    regs[0x22], regs[0x23] = temp_bytes[0], temp_bytes[1]

    def _on_write(reg: int, data: bytes) -> None:
        if reg == 0x5B and len(data) == 2:
            addr_reg[0], addr_reg[1] = data[0], data[1]
            # INIT_ADDR_0 must strictly hold only bits 0..3!
            assert (addr_reg[0] & 0xF0) == 0
        elif reg == 0x5E:
            word_idx = (addr_reg[1] << 4) | (addr_reg[0] & 0x0F)
            byte_off = word_idx * 2
            assert byte_off == len(sram), f"Unexpected SRAM offset {byte_off} vs {len(sram)}"
            sram.extend(data)
        elif reg == 0x59 and data == b"\x01":
            if len(sram) == 328:
                regs[0x21] = 0x01  # ASIC reports init_ok!
        else:
            for i, b in enumerate(data):
                regs[reg + i] = b

    _install_sensor_mocks({0x68: {"regs": regs, "on_write": _on_write}})
    sensors = importlib.import_module("pylotos.sensors")
    tty = importlib.import_module("pylotos.tty")
    lan_ota = importlib.import_module("pylotos.lan_ota")
    admin = importlib.import_module("pylotos.admin")
    diag_mod = importlib.import_module("pylotos.apps.diagnostics")
    canvas_mod = importlib.import_module("pylotos.ui.canvas")

    assert len(sensors._BMI270_MAX_FIFO_CFG) == 328
    dev = sensors.imu(0)
    assert dev is not None and dev.chip == "BMI270"
    assert bytes(sram) == sensors._BMI270_MAX_FIFO_CFG
    assert regs[0x7D] == 0x0E  # temp + acc + gyr enabled

    sample = dev.read()
    assert sample["chip"] == "BMI270"
    assert sample["accel"] == (-0.5, 0.0, 1.0)
    assert abs(sample["gyro"][1] - 100.0) < 0.2
    assert sample["temp_c"] == 25.0

    # Verify CLI, LAN read-only guard, Diagnostics UI, and Admin action
    assert lan_ota._is_readonly_tty_cmd("imu") is True
    assert lan_ota._is_readonly_tty_cmd("imu json") is True
    out_txt, _ = tty.execute_command("imu")
    assert "BMI270 @ 0x68" in out_txt and "Z=+1.000g" in out_txt
    out_json, _ = tty.execute_command("imu json")
    assert json.loads(out_json)["chip"] == "BMI270"

    res_adm = admin.AdminController().run_action("imu_read")
    assert res_adm["ok"] is True and res_adm["imu"]["chip"] == "BMI270"

    cv = canvas_mod.Canvas()
    scr = diag_mod.DiagnosticsScreen(shell=None)
    scr.mode = "imu"
    assert scr.needs_live_refresh is True
    scr.draw(cv)


def test_mpu6886_and_qmi8658_detection() -> None:
    """Verify auto-detection and scaling for MPU6886 (0x68 BE) and QMI8658 (0x6B LE)."""
    mpu_regs: dict[int, int] = {0x00: 0x00, 0x75: 0x19}
    be_burst = struct.pack(">hhhhhhh", 8192, -8192, 0, 0, 1640, 0, -1640)
    for i, b in enumerate(be_burst):
        mpu_regs[0x3B + i] = b

    _install_sensor_mocks({0x68: {"regs": mpu_regs}})
    sensors = importlib.import_module("pylotos.sensors")
    dev_mpu = sensors.imu(0, force_reinit=True)
    assert dev_mpu is not None and dev_mpu.chip == "MPU6886"
    s_mpu = dev_mpu.read()
    assert s_mpu["accel"] == (1.0, -1.0, 0.0)
    assert s_mpu["gyro"] == (100.0, 0.0, -100.0)
    assert s_mpu["temp_c"] == 25.0

    qmi_regs: dict[int, int] = {0x00: 0x05}
    le_burst = struct.pack("<hhhhhhh", 26 * 256, 0, 4096, 8192, -320, 320, 0)
    for i, b in enumerate(le_burst):
        qmi_regs[0x33 + i] = b

    _install_sensor_mocks({0x6B: {"regs": qmi_regs}})
    sensors = importlib.import_module("pylotos.sensors")
    dev_qmi = sensors.imu(0, force_reinit=True)
    assert dev_qmi is not None and dev_qmi.chip == "QMI8658"
    s_qmi = dev_qmi.read()
    assert s_qmi["accel"] == (0.0, 0.5, 1.0)
    assert s_qmi["gyro"] == (-20.0, 20.0, 0.0)
    assert s_qmi["temp_c"] == 26.0


def test_bm8563_rtc_bcd_tz_and_ntp_persistence() -> None:
    """Verify BM8563 BCD roundtrip, VL guard, POSIX/ISO TZ offsets, and Wi-Fi NTP sync."""
    rtc_regs: dict[int, int] = {
        # Initially VL=1 (0x80) and year 2000 -> must NOT restore on boot
        0x02: 0x80,
        0x03: 0x00,
        0x04: 0x00,
        0x05: 0x01,
        0x06: 0x06,
        0x07: 0x01,
        0x08: 0x00,
    }
    state = _install_sensor_mocks({0x51: {"regs": rtc_regs}})
    rtc = importlib.import_module("pylotos.rtc")
    wifi_mod = importlib.import_module("pylotos.wifi")
    tty = importlib.import_module("pylotos.tty")
    lan_ota = importlib.import_module("pylotos.lan_ota")

    # 1. Timezone parser: POSIX sign inversion vs explicit ISO +/-
    assert rtc.parse_tz_offset_sec("UTC0") == 0
    assert rtc.parse_tz_offset_sec("CET-1CEST,M3.5.0,M10.5.0/3") == 3600
    assert rtc.parse_tz_offset_sec("EST5EDT") == -5 * 3600
    assert rtc.parse_tz_offset_sec("+02:00") == 2 * 3600
    assert rtc.parse_tz_offset_sec("-05:30") == -(5 * 3600 + 1800)

    # 2. VL=1 invalid BM8563 rejected on cold boot
    res_bad = rtc.sync_from_hw_rtc()
    assert res_bad["present"] is True and res_bad["restored"] is False

    # 3. Write valid UTC timestamp to BM8563 -> clears VL and restores into machine.RTC
    chip = rtc.BM8563()
    chip.write_utc(2026, 11, 30, 21, 15, 42, wday_mon0=0)
    assert (rtc_regs[0x02] & 0x80) == 0  # VL bit cleared
    res_ok = rtc.sync_from_hw_rtc()
    assert res_ok["restored"] is True
    assert res_ok["utc"] == "2026-11-30T21:15:42Z"
    assert state["rtc"]["dt"][:3] == (2026, 11, 30)

    # 4. Wi-Fi NTP sync automatically updates BM8563 hardware RTC
    rtc.sync_to_hw_rtc((2026, 12, 1, 8, 30, 5))
    assert chip.read_utc() == (2026, 12, 1, 8, 30, 5, False)
    assert wifi_mod.wifi.sync_ntp(force=True) is True

    # 5. CLI & LAN read-only policy (`time` / `time json` read-only; `time sync` mutating)
    assert lan_ota._is_readonly_tty_cmd("time") is True
    assert lan_ota._is_readonly_tty_cmd("time json") is True
    assert lan_ota._is_readonly_tty_cmd("time sync") is False
    out_t, _ = tty.execute_command("time")
    assert "BM8563" in out_t and "+01:00" in out_t
