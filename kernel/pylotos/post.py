"""Power-On Self-Test (`pylotos.post`) — visual LCD + USB TTY boot health verification."""

import gc
import os
import time

import hal

from pylotos.config import cfg
from pylotos.ui import theme
from pylotos.wifi import wifi

_sleep_ms = getattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000.0))

# Known ESP32 I2C peripheral signatures for human-readable POST & Diagnostics output
I2C_CHIP_NAMES = {
    0x10: "BMM150-Mag",
    0x15: "CST816-Touch",
    0x18: "ES8311-DAC",
    0x28: "WS1850S-RFID",
    0x30: "LP5562-BL",
    0x34: "PMIC/TCA8418",
    0x36: "AW88298-Amp",
    0x38: "FT6336-Touch",
    0x3C: "SSD1306-OLED",
    0x40: "INA3221/ES7210",
    0x51: "BM8563-RTC",
    0x55: "T-Deck-Kbd",
    0x58: "AW9523-IOExp",
    0x5D: "GT911-Touch",
    0x68: "BMI270/MPU6886",
    0x69: "BMI270-IMU",
    0x6A: "QMI8658-IMU",
    0x6B: "QMI8658-IMU",
    0x75: "IP5306-Power",
}


def resolve_i2c_chip_name(addr, board_id="", pmic_name="", default="I2C-Device"):
    """Disambiguate shared M5Stack 7-bit I2C addresses (`0x34`, `0x40`) by board & PMIC."""
    if addr == 0x34:
        if pmic_name == "AXP2101":
            return "AXP2101-PMIC"
        if pmic_name == "AXP192":
            return "AXP192-PMIC"
        if board_id == "m5stack_cardputer_adv" or (
            not str(pmic_name).startswith("AXP")
            and hasattr(hal, "has_cap")
            and hal.has_cap("keyboard")
        ):
            return "TCA8418-Kbd"
        return "PMIC/TCA8418"
    if addr == 0x40:
        if board_id == "m5stack_core2":
            return "INA3221-Mon"
        if board_id == "m5stack_cores3":
            return "ES7210-ADC"
        return "INA3221/ES7210"
    return I2C_CHIP_NAMES.get(addr, default)

# Expected internal I2C addresses per board (`0x34` on Cardputer ADV is TCA8418!)
EXPECTED_I2C = {
    "m5stack_cardputer_adv": (0x34, 0x18, 0x68),
    "m5stack_core2": (0x34, 0x38, 0x51, 0x68),
    "m5stack_cores3": (0x34, 0x58, 0x38, 0x51),
    "m5stack_stickc_plus2": (0x51, 0x68),
    "m5stack_atoms3": (0x68,),
    "m5stack_atoms3r": (0x68, 0x30),
    "m5stack_dial": (0x38, 0x51),
    "m5stack_fire": (0x68,),
    "heltec_wifi_lora_32_v3": (0x3C,),
    "generic_esp32c3_oled_042": (0x3C,),
}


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
    slot = ota_desc.get("running_slot", "ota_0")
    pending = bool(ota_desc.get("rollback_pending", False))
    checks.append({
        "name": "Kernel & OTA",
        "ok": True,
        "detail": "{} ({}{})".format(
            desc.get("chip", "esp32").upper(), slot, "+VERIFY" if pending else ""
        ),
    })

    # 2. Heap & PSRAM
    gc.collect()
    mem = desc.get("memory", {})
    free_fn = getattr(gc, "mem_free", lambda: 0)
    heap_kb = int(mem.get("heap_free_bytes", free_fn())) // 1024
    psram_mb = int(mem.get("psram_bytes", 0)) // (1024 * 1024)
    mem_str = "{}KB RAM".format(heap_kb) + (" + {}MB PSRAM".format(psram_mb) if psram_mb else "")
    mem_ok = heap_kb >= 32
    checks.append({"name": "Memory", "ok": mem_ok, "detail": mem_str})
    if not mem_ok:
        warnings += 1

    # 3. Display Engine
    dinfo = hal.display_info() if hasattr(hal, "display_info") else {"present": False}
    if dinfo.get("present"):
        checks.append({
            "name": "Display",
            "ok": True,
            "detail": "{} {}x{}".format(dinfo["controller"], dinfo["width"], dinfo["height"]),
        })
    else:
        checks.append({"name": "Display", "ok": True, "detail": "Headless (USB TTY)"})

    # 4. Power & Battery
    pwr = hal.power_status() if hasattr(hal, "power_status") else {"present": False, "pmic": "USB"}
    pmic_name = pwr.get("pmic", "USB")
    if pwr.get("present") and pwr.get("battery_mv", 0) > 2500:
        bdetail = "{}mV ({}%{})".format(
            pwr["battery_mv"],
            pwr["battery_pct"],
            " +CHG" if pwr.get("charging") else "",
        )
    else:
        bdetail = "{} (USB)".format(pmic_name)
    checks.append({"name": "Power", "ok": True, "detail": bdetail})

    # 5. Shared I2C Bus Scan vs Expected Chips
    addrs = hal.i2c_scan(0) if hasattr(hal, "i2c_scan") else []
    if trigger_wifi and 0x51 in addrs:
        try:
            from pylotos import rtc

            rtc.sync_from_hw_rtc()
        except Exception:
            pass
    expected = EXPECTED_I2C.get(board_id, ())
    missing = [a for a in expected if a not in addrs]
    # Note: BMI270 may appear at 0x69 instead of 0x68 on some batches
    if 0x68 in missing and 0x69 in addrs:
        missing.remove(0x68)
    i2c_ok = len(missing) == 0
    if not i2c_ok:
        warnings += 1
    if not expected and not addrs:
        binfo = hal.bus_info() if hasattr(hal, "bus_info") else {}
        i2c_ports = binfo.get("i2c", ())
        port0_ready = any(p.get("port") == 0 and p.get("ready") for p in i2c_ports)
        if not port0_ready and binfo.get("grove", {}).get("present"):
            i2c_detail = "Grove on-demand"
        else:
            i2c_detail = "0 dev (none)"
    else:
        i2c_detail = "{} dev ({})".format(
            len(addrs),
            ",".join("0x{:02X}".format(a) for a in addrs[:4]) if addrs else "none",
        )
    checks.append({"name": "I2C0 Bus", "ok": i2c_ok, "detail": i2c_detail})

    # 6. LittleFS `/vfs` Storage
    vfs_ok = True
    try:
        st = os.statvfs("/")
        free_kb = (st[0] * st[3]) // 1024
        vfs_detail = "{} KB free".format(free_kb)
    except Exception:
        vfs_ok = False
        warnings += 1
        vfs_detail = "unmounted"
    checks.append({"name": "Storage", "ok": vfs_ok, "detail": vfs_detail})

    # 7. Wi-Fi Provisioning & Auto-Connect
    ssid = cfg.get("wifi_ssid", "")
    if ssid:
        if trigger_wifi:
            wifi.start_auto_connect()
        wf_detail = "SSID: {}".format(ssid[:14])
    else:
        wf_detail = "Unconfigured"
    checks.append({"name": "Wi-Fi", "ok": True, "detail": wf_detail})

    named_i2c = [
        {
            "addr": "0x{:02X}".format(a),
            "name": resolve_i2c_chip_name(a, board_id, pmic_name),
        }
        for a in addrs
    ]
    health_ok = bool(mem_ok and vfs_ok)
    return {
        "board_id": board_id,
        "board_name": desc.get("board_name", board_id),
        "version": desc.get("kernel_version", "0.1.0"),
        "passed": warnings == 0,
        "health_ok": health_ok,
        "warnings": warnings,
        "checks": checks,
        "i2c_devices": named_i2c,
    }


def format_tty_report(report):
    """Format the POST result as a clean ASCII table for USB Serial TTY."""
    lines = [
        "",
        "============================================================",
        "  PylotOS {}  |  {} ({})".format(
            report["version"], report["board_name"], report["board_id"]
        ),
        "============================================================",
    ]
    for c in report["checks"]:
        badge = "[ OK ]" if c["ok"] else "[WARN]"
        lines.append("  {} {:<14} {}".format(badge, c["name"], c["detail"]))
    status = "ALL CHECKS PASSED" if report["passed"] else "{} WARNING(S)".format(report["warnings"])
    lines.append("------------------------------------------------------------")
    lines.append("  POST: {}  |  Type 'help' at pylot> prompt".format(status))
    lines.append("============================================================")
    return "\n".join(lines)


def format_crash_qr_payload(cd=None, board_id="", version=""):
    """Build a compact single-line crash code suitable for LCD display or QR sharing.

    Format: `PYLOT-CRASH|b=<board>|v=<ver>|t=<task>|pc=<pc>|bt=<top3>|sha=<sha8>`.
    Returns an empty string when no core dump is present.
    """
    info = cd
    if info is None:
        if hasattr(hal, "coredump_info"):
            try:
                info = hal.coredump_info()
            except Exception:
                info = None
    if not isinstance(info, dict) or not info.get("present"):
        return ""
    if not board_id or not version:
        try:
            binfo = hal.board_info() if hasattr(hal, "board_info") else {}
            if not board_id:
                board_id = str(binfo.get("board_id", "") or "unknown")
            if not version:
                version = str(binfo.get("kernel_version", "") or "0.0.0")
        except Exception:
            board_id = board_id or "unknown"
            version = version or "0.0.0"
    task = str(info.get("task", "") or "-").replace("|", "_")[:16]
    pc = str(info.get("pc", "") or "0x0")
    bt_raw = info.get("backtrace") or ()
    bt_str = ",".join(str(a) for a in bt_raw[:3]) if bt_raw else "-"
    sha8 = str(info.get("sha256", "") or "")[:8] or "-"
    return "PYLOT-CRASH|b={}|v={}|t={}|pc={}|bt={}|sha={}".format(
        board_id, version, task, pc, bt_str, sha8
    )


def run_boot_post(cv=None, redraw_logo=False):
    """Run POST at boot, keeping the big 2B-2 Aviator logo continuously on screen.

    Updates only the live Self-Test progress strip next to/below the big logo
    via `hal.boot_splash_progress()`. Pauses on a detailed summary ONLY if a
    hardware warning occurred, `G0`/`BtnA` was held, or `post_mode == "full"`.
    """
    # Apply user-configured backlight brightness immediately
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
            _sleep_ms(145)

        if use_native_logo:
            final_lbl = "POST OK" if report["passed"] else "POST WARN"
            final_det = "READY" if report["passed"] else "{} WARN".format(report["warnings"])
            hal.boot_splash_progress(final_lbl, final_det, 100, report["passed"])
            _sleep_ms(220)

        if cfg.get("sound", True) and hasattr(hal, "beep"):
            try:
                hal.beep(1046 if report["passed"] else 440, 45, 35)
            except Exception:
                pass

        # Pause on full summary if requested (`G0` held, `post_mode=="full"`, or warning)
        if btn_held or not report["passed"] or cfg.get("post_mode") == "full":
            def _draw_summary(c):
                c.fill(theme.BG_MIDNIGHT)
                c.fill_rect(0, 0, c.width, 16, theme.BG_DARK)
                hdr = "POST SUMMARY" if report["passed"] else "POST WARNING"
                c.text(hdr, 6, 4, theme.GREEN if report["passed"] else theme.GOLD_HI)
                y = 20
                for item in checks[: max(4, (c.height - 34) // 12)]:
                    mark = "+" if item["ok"] else "!"
                    col = theme.GREEN if item["ok"] else theme.GOLD_HI
                    c.text(mark, 4, y, col)
                    c.text(
                        "{}: {}".format(item["name"][:7], item["detail"]),
                        14,
                        y,
                        theme.TEXT,
                        max_chars=(c.width - 18) // 8,
                    )
                    y += 12
                if c.height >= 120:
                    c.text("Press any key...", 6, c.height - 11, theme.CYAN)

            cv.render(_draw_summary)
            # Wait up to 8 seconds for any key/button press before continuing
            for _ in range(160):
                evt = hal.input_poll() if hasattr(hal, "input_poll") else None
                if evt and evt[0] in (theme.EVT_KEY_DOWN, theme.EVT_TOUCH):
                    break
                _sleep_ms(50)

    return report
