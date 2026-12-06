"""Power-On Self-Test (`pylotos.post`) — visual LCD + USB TTY boot health verification."""

import gc
import os

import hal

from pylotos._compat import mem_free, sleep_ms
from pylotos.bus import i2c_port_ready
from pylotos.config import cfg
from pylotos.wifi import wifi

try:
    from pylotos.ui import theme
except ImportError:
    theme = None
# Known ESP32 I2C peripheral signatures for human-readable POST & Diagnostics output
I2C_CHIP_NAMES = {}
for _ent in (
    "10:BMM150-Mag 15:CST816-Touch 18:ES8311-DAC 28:WS1850S-RFID 30:LP5562-BL"
    " 34:PMIC/TCA8418 36:AW88298-Amp 38:FT6336-Touch 3C:SSD1306-OLED"
    " 40:INA3221/ES7210 51:BM8563-RTC 55:T-Deck-Kbd 58:AW9523-IOExp"
    " 5D:GT911-Touch 68:BMI270/MPU6886 69:BMI270-IMU 6A:QMI8658-IMU"
    " 6B:QMI8658-IMU 75:IP5306-Power"
).split():
    _a, _n = _ent.split(":")
    I2C_CHIP_NAMES[int(_a, 16)] = _n


def resolve_i2c_chip_name(addr, board_id="", pmic_name="", default="I2C-Device"):
    """Disambiguate shared M5Stack 7-bit I2C addresses (`0x34`, `0x40`) by board & PMIC."""
    if addr == 0x34:
        if pmic_name in ("AXP2101", "AXP192"):
            return pmic_name + "-PMIC"
        if board_id == "m5stack_cardputer_adv" or (
            not str(pmic_name).startswith("AXP") and hasattr(hal, "has_cap") and hal.has_cap("keyboard")
        ):
            return "TCA8418-Kbd"
        return "PMIC/TCA8418"
    if addr == 0x40:
        return "INA3221-Mon" if board_id == "m5stack_core2" else ("ES7210-ADC" if board_id == "m5stack_cores3" else "INA3221/ES7210")
    return I2C_CHIP_NAMES.get(addr, default)


# Expected internal I2C addresses per board (`0x34` on Cardputer ADV is TCA8418!)
EXPECTED_I2C = {}
for _be in (
    "m5stack_cardputer_adv:34,18,68 m5stack_core2:34,38,51,68 m5stack_cores3:34,58,38,51 "
    "m5stack_stickc_plus2:51,68 m5stack_atoms3:68 m5stack_atoms3r:68,30 m5stack_dial:38,51 "
    "m5stack_fire:68 heltec_wifi_lora_32_v3:3C generic_esp32c3_oled_042:3C"
).split():
    _bk, _bv = _be.split(":")
    _ba = []
    for _hx in _bv.split(","):
        _ba.append(int(_hx, 16))
    EXPECTED_I2C[_bk] = tuple(_ba)


def _add_chk(checks, name, ok, detail):
    checks.append({"name": name, "ok": ok, "detail": detail})
    return 0 if ok else 1


def run_checks(trigger_wifi=True):
    """Execute the 7-stage PylotOS hardware & storage self-test suite.

    Args:
        trigger_wifi: When True, initiates non-blocking Wi-Fi auto-connect if configured.

    Returns:
        dict: Summary containing `passed`, `warnings`, `checks` list, and `i2c_devices`.
    """
    checks = []
    warnings = 0

    # 1. Board & Asymmetric Recovery-OTA Partition Slot (confirm is health-gated after POST!)
    desc = hal.describe()
    board_id = desc.get("board_id", "unknown")
    ota_desc = desc.get("ota", {})
    _add_chk(
        checks,
        "Kernel & OTA",
        True,
        "{} ({}{})".format(
            desc.get("chip", "esp32").upper(),
            ota_desc.get("running_slot", "ota_0"),
            "+VERIFY" if ota_desc.get("rollback_pending") else "",
        ),
    )

    # 2. Heap & PSRAM
    gc.collect()
    mem = desc.get("memory", {})
    heap_kb = int(mem.get("heap_free_bytes", mem_free())) // 1024
    psram_mb = int(mem.get("psram_bytes", 0)) // (1024 * 1024)
    mem_ok = heap_kb >= 32
    warnings += _add_chk(
        checks,
        "Memory",
        mem_ok,
        "{}KB RAM".format(heap_kb) + (" + {}MB PSRAM".format(psram_mb) if psram_mb else ""),
    )

    # 3. Display Engine
    dinfo = hal.display_info() if hasattr(hal, "display_info") else {}
    _add_chk(
        checks,
        "Display",
        True,
        "{} {}x{}".format(dinfo["controller"], dinfo["width"], dinfo["height"])
        if dinfo.get("present")
        else "Headless (USB TTY)",
    )

    # 4. Power & Battery
    pwr = hal.power_status() if hasattr(hal, "power_status") else {}
    pmic_name = pwr.get("pmic", "USB")
    if pwr.get("present") and pwr.get("battery_mv", 0) > 2500:
        bdetail = "{}mV ({}%{})".format(
            pwr["battery_mv"], pwr["battery_pct"], " +CHG" if pwr.get("charging") else ""
        )
    else:
        bdetail = "{} (USB)".format(pmic_name)
    _add_chk(checks, "Power", True, bdetail)

    # 5. Shared I2C Bus Scan vs Expected Chips
    addrs = hal.i2c_scan(0) if hasattr(hal, "i2c_scan") else []
    if trigger_wifi and 0x51 in addrs:
        try:
            from pylotos import rtc

            rtc.sync_from_hw_rtc()
        except Exception:
            pass
    expected = EXPECTED_I2C.get(board_id, ())
    i2c_ok = True
    for a in expected:
        if a not in addrs and not (a == 0x68 and 0x69 in addrs):
            i2c_ok = False
            break
    if not expected and not addrs:
        binfo = hal.bus_info() if hasattr(hal, "bus_info") else {}
        if not i2c_port_ready(0, binfo) and binfo.get("grove", {}).get("present"):
            i2c_detail = "Grove on-demand"
        else:
            i2c_detail = "0 dev (none)"
    else:
        hex_a = []
        for a in addrs[:4]:
            hex_a.append("0x{:02X}".format(a))
        i2c_detail = "{} dev ({})".format(len(addrs), ",".join(hex_a) if hex_a else "none")
    warnings += _add_chk(checks, "I2C0 Bus", i2c_ok, i2c_detail)

    # 6. LittleFS `/vfs` Storage
    vfs_ok = True
    try:
        st = os.statvfs("/")
        vfs_detail = "{} KB free".format((st[0] * st[3]) // 1024)
    except Exception:
        vfs_ok = False
        vfs_detail = "unmounted"
    warnings += _add_chk(checks, "Storage", vfs_ok, vfs_detail)

    # 7. Wi-Fi Provisioning & Auto-Connect
    ssid = cfg.get("wifi_ssid", "")
    if ssid:
        if trigger_wifi:
            wifi.start_auto_connect()
        wf_detail = "SSID: {}".format(ssid[:14])
    else:
        wf_detail = "Unconfigured"
    _add_chk(checks, "Wi-Fi", True, wf_detail)

    named_i2c = []
    for a in addrs:
        named_i2c.append({"addr": "0x{:02X}".format(a), "name": resolve_i2c_chip_name(a, board_id, pmic_name)})

    return {
        "board_id": board_id,
        "board_name": desc.get("board_name", board_id),
        "version": desc.get("kernel_version", "0.1.0"),
        "passed": warnings == 0,
        "health_ok": bool(mem_ok and vfs_ok),
        "warnings": warnings,
        "checks": checks,
        "i2c_devices": named_i2c,
    }


def format_tty_report(report):
    """Format the POST result as a clean ASCII table for USB Serial TTY."""
    bar = "=" * 60
    lines = [
        "",
        bar,
        "  PylotOS {}  |  {} ({})".format(report["version"], report["board_name"], report["board_id"]),
        bar,
    ]
    for c in report["checks"]:
        lines.append("  {} {:<14} {}".format("[ OK ]" if c["ok"] else "[WARN]", c["name"], c["detail"]))
    status = "ALL CHECKS PASSED" if report["passed"] else "{} WARNING(S)".format(report["warnings"])
    lines.append("-" * 60)
    lines.append("  POST: {}  |  Type 'help' at pylot> prompt".format(status))
    lines.append(bar)
    return "\n".join(lines)


def format_crash_qr_payload(cd=None, board_id="", version=""):
    """Build a compact single-line crash code suitable for LCD display or QR sharing.

    Format: `PYLOT-CRASH|b=<board>|v=<ver>|t=<task>|pc=<pc>|bt=<top3>|sha=<sha8>`.
    Returns an empty string when no core dump is present.
    """
    info = cd
    if info is None and hasattr(hal, "coredump_info"):
        try:
            info = hal.coredump_info()
        except Exception:
            info = None
    if not isinstance(info, dict) or not info.get("present"):
        return ""
    if not board_id or not version:
        try:
            binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        except Exception:
            binfo = {}
        board_id = board_id or str(binfo.get("board_id", "") or "unknown")
        version = version or str(binfo.get("kernel_version", "") or "0.0.0")
    task = str(info.get("task", "") or "-").replace("|", "_")[:16]
    pc = str(info.get("pc", "") or "0x0")
    bt_raw = info.get("backtrace") or ()
    bt_items = []
    for a in bt_raw[:3]:
        bt_items.append(str(a))
    sha8 = str(info.get("sha256", "") or "")[:8] or "-"
    return "PYLOT-CRASH|b={}|v={}|t={}|pc={}|bt={}|sha={}".format(
        board_id, version, task, pc, ",".join(bt_items) if bt_items else "-", sha8
    )


def run_boot_post(cv=None, redraw_logo=False):
    """Run POST at boot, keeping the big 2B-2 Aviator logo continuously on screen.

    Updates only the live Self-Test progress strip next to/below the big logo
    via `hal.boot_splash_progress()`. Pauses on a detailed summary ONLY if a
    hardware warning occurred, `G0`/`BtnA` was held, or `post_mode == "full"`.
    """
    if hasattr(hal, "display_backlight"):
        try:
            hal.display_backlight(cfg.get("brightness", 80))
        except Exception:
            pass

    if redraw_logo and hasattr(hal, "boot_splash"):
        try:
            hal.boot_splash()
        except Exception:
            pass

    btn_held = bool(hal.boot_btn_pressed()) if hasattr(hal, "boot_btn_pressed") else False
    report = run_checks(trigger_wifi=True)
    print(format_tty_report(report))

    if cv is not None and cv.present:
        checks = report["checks"]
        total = len(checks)
        use_native_logo = hasattr(hal, "boot_splash_progress")
        for idx, chk in enumerate(checks):
            pct = ((idx + 1) * 100) // total
            if use_native_logo:
                hal.boot_splash_progress(chk["name"], chk["detail"], pct, chk["ok"])
            else:
                def _draw_step(c, _chk=chk, _pct=pct):
                    c.fill(theme.BG_MIDNIGHT)
                    c.text(_chk["name"], 8, 24, theme.WHITE)
                    c.text(_chk["detail"], 8, 38, theme.CYAN)
                    c.progress_bar(8, 56, c.width - 16, 10, _pct, theme.CYAN)
                cv.render(_draw_step)
            sleep_ms(145)

        if use_native_logo:
            passed = report["passed"]
            hal.boot_splash_progress(
                "POST OK" if passed else "POST WARN",
                "READY" if passed else "{} WARN".format(report["warnings"]),
                100,
                passed,
            )
            sleep_ms(220)

        if cfg.get("sound", True) and hasattr(hal, "beep"):
            try:
                hal.beep(1046 if report["passed"] else 440, 45, 35)
            except Exception:
                pass

        if btn_held or not report["passed"] or cfg.get("post_mode") == "full":
            def _draw_summary(c):
                c.fill(theme.BG_MIDNIGHT)
                c.fill_rect(0, 0, c.width, 16, theme.BG_DARK)
                passed = report["passed"]
                c.text("POST SUMMARY" if passed else "POST WARNING", 6, 4, theme.GREEN if passed else theme.GOLD_HI)
                y = 20
                for item in checks[: max(4, (c.height - 34) // 12)]:
                    ok = item["ok"]
                    c.text("+" if ok else "!", 4, y, theme.GREEN if ok else theme.GOLD_HI)
                    c.text("{}: {}".format(item["name"][:7], item["detail"]), 14, y, theme.TEXT, max_chars=(c.width - 18) // 8)
                    y += 12
                if c.height >= 120:
                    c.text("Press any key...", 6, c.height - 11, theme.CYAN)

            cv.render(_draw_summary)
            for _ in range(160):
                evt = hal.input_poll() if hasattr(hal, "input_poll") else None
                if evt and evt[0] in (theme.EVT_KEY_DOWN, theme.EVT_TOUCH):
                    break
                sleep_ms(50)

    return report
