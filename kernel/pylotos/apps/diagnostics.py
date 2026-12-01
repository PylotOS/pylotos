"""Interactive Hardware Diagnostics Suite (`pylotos.apps.diagnostics`)."""

import gc
import os
import time

import hal

from pylotos.post import format_crash_qr_payload, resolve_i2c_chip_name
from pylotos.ui import theme
from pylotos.ui.widgets import MenuList, draw_footer, draw_status_bar

_sleep_ms = getattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000.0))


class DiagnosticsScreen:
    """Interactive on-device hardware testers for input, display, I2C, power, audio, and crashes."""

    def __init__(self, shell):
        self.shell = shell
        self.mode = "menu"  # "menu" | "input" | "display" | "i2c" | "power" | "imu" | "coredump"
        self.color_step = 0
        self.last_evt = None
        self.esc_streak = 0
        self.i2c_list = []
        self._pwr_rows = []
        self.cd_info = {}
        self.menu = MenuList(
            "Diagnostics",
            [
                ("<- Back", "", "back"),
                ("Input / Key Matrix", "Live", "input"),
                ("Display Color Bars", "RGB", "display"),
                ("I2C Bus Scanner", "Scan", "i2c"),
                ("6-Axis IMU Sensor", "Live", "imu"),
                ("Battery & Memory", "Live", "power"),
                ("Crash Core Dump", "ELF", "coredump"),
                ("Speaker Tone Test", "Beep", "audio"),
            ],
            footer_hint="Enter:Run  Esc:Back",
        )

    @property
    def needs_live_refresh(self):
        """Return True when active sub-tool displays real-time hardware state."""
        return self.mode in ("input", "power", "imu")

    def _play_chime(self):
        if hasattr(hal, "beep"):
            for freq in (523, 659, 784):
                hal.beep(freq, 55, 45)
                _sleep_ms(20)

    def _scan_i2c_named(self, port=0):
        raw = hal.i2c_scan(port) if hasattr(hal, "i2c_scan") else []
        board_id = hal.board_info().get("board_id", "") if hasattr(hal, "board_info") else ""
        pmic = hal.power_status().get("pmic", "") if hasattr(hal, "power_status") else ""
        return [(a, resolve_i2c_chip_name(a, board_id, pmic, "I2C Periph")) for a in raw]

    def _load_coredump(self):
        if hasattr(hal, "coredump_info"):
            try:
                return hal.coredump_info()
            except Exception:
                pass
        return {"enabled": False, "present": False, "size": 0}

    def handle_event(self, evt, cv):
        if self.mode == "menu":
            res = self.menu.handle_event(evt, cv)
            if not res:
                return
            kind, act = res
            if kind == "back" or (kind == "select" and act == "back"):
                self.shell.open_screen("launcher")
            elif kind == "select":
                if act == "audio":
                    self._play_chime()
                elif act == "i2c":
                    self.i2c_list = self._scan_i2c_named(0)
                    self.mode = "i2c"
                elif act == "coredump":
                    self.cd_info = self._load_coredump()
                    self.mode = "coredump"
                else:
                    self.mode = act
                    self.color_step = 0
                    self.last_evt = None
                    self.esc_streak = 0
            return

        if not evt:
            return
        etype, code, _ch, _mod, _x, _y = evt

        if self.mode == "input":
            self.last_evt = evt
            # Exit input tester on double-ESC or Boot button hold so single ESC can be tested!
            if etype == theme.EVT_KEY_DOWN and code == theme.KEY_ESC:
                self.esc_streak += 1
                if self.esc_streak >= 2 or not hal.has_cap("keyboard"):
                    self.mode = "menu"
            elif etype == theme.EVT_KEY_DOWN:
                self.esc_streak = 0
            return

        if self.mode == "display":
            if etype in (theme.EVT_KEY_DOWN, theme.EVT_TOUCH):
                if code == theme.KEY_ESC:
                    self.mode = "menu"
                else:
                    self.color_step = (self.color_step + 1) % 6
                    if self.color_step == 0:
                        self.mode = "menu"
            return

        if etype in (theme.EVT_KEY_DOWN, theme.EVT_TOUCH):
            if self.mode == "i2c" and code == theme.KEY_ENTER:
                self.i2c_list = self._scan_i2c_named(0)
            elif self.mode == "coredump" and code == theme.KEY_ENTER and self.cd_info.get("present"):
                if hasattr(hal, "coredump_erase"):
                    try:
                        hal.coredump_erase()
                    except Exception:
                        pass
                self.cd_info = self._load_coredump()
            else:
                self.mode = "menu"

    def draw(self, cv):
        if self.mode == "menu":
            self.menu.draw(cv)
            return
        if self.mode == "input":
            self._draw_input_tester(cv)
        elif self.mode == "display":
            self._draw_display_tester(cv)
        elif self.mode == "i2c":
            self._draw_i2c_scanner(cv)
        elif self.mode == "imu":
            self._draw_imu_monitor(cv)
        elif self.mode == "power":
            self._draw_power_monitor(cv)
        elif self.mode == "coredump":
            self._draw_coredump_viewer(cv)

    def _draw_input_tester(self, cv):
        cv.fill(theme.BG_MIDNIGHT)
        has_kbd = bool(hal.has_cap("keyboard")) if hasattr(hal, "has_cap") else False
        draw_status_bar(cv, "Key Matrix Test" if has_kbd else "Input Test")
        draw_footer(cv, "2xEsc:Exit (Fn+`)" if has_kbd else "Hold/Esc:Exit")

        if self.last_evt:
            et, code, ch, mod, x, y = self.last_evt
            info = "code=0x{:02X} ch='{}' m={:X} ({},{})".format(
                code, ch or "-", mod, x, y
            )
            cv.text(info, 4, 20, theme.CYAN, max_chars=(cv.width - 8) // 8)
            if et == theme.EVT_TOUCH:
                cv.hline(max(0, x - 6), y, 13, theme.GOLD_HI)
                cv.vline(x, max(16, y - 6), 13, theme.GOLD_HI)
        else:
            cv.text("Press any key / touch...", 6, 20, theme.MUTED, (cv.width - 8) // 8)

        if has_kbd and hasattr(hal, "input_matrix"):
            bits = hal.input_matrix()
            cell_w = max(8, (cv.width - 12) // 14)
            cell_h = max(12, (cv.height - 52) // 4)
            gx0 = (cv.width - cell_w * 14) // 2
            gy0 = 34
            for r in range(4):
                for c in range(14):
                    held = ((bits >> (r * 14 + c)) & 1) != 0
                    cx = gx0 + c * cell_w
                    cy = gy0 + r * cell_h
                    cv.fill_rect(
                        cx + 1,
                        cy + 1,
                        cell_w - 2,
                        cell_h - 2,
                        theme.GOLD if held else theme.BG_SURFACE,
                    )
                    cv.rect(
                        cx + 1,
                        cy + 1,
                        cell_w - 2,
                        cell_h - 2,
                        theme.CYAN if held else theme.BORDER_SLATE,
                    )

    def _draw_display_tester(self, cv):
        if self.color_step == 0:
            cols = (
                theme.BG_MIDNIGHT,
                theme.BG_SURFACE,
                theme.CYAN,
                theme.GOLD,
                theme.GREEN,
                theme.RED,
                theme.WHITE,
            )
            bw = max(1, cv.width // len(cols))
            for i, col in enumerate(cols):
                x = i * bw
                w = (cv.width - x) if i == len(cols) - 1 else bw
                cv.fill_rect(x, 0, w, cv.height, col)
            cv.fill_rect(6, cv.height - 18, cv.width - 12, 14, theme.BG_DARK)
            cv.text_center("2B-2 Palette (Tap:Next)", cv.height - 15, theme.WHITE)
        elif self.color_step == 1:
            cv.fill(theme.RED)
            cv.text_center("PURE RED", cv.height // 2 - 4, theme.WHITE)
        elif self.color_step == 2:
            cv.fill(theme.GREEN)
            cv.text_center("PURE GREEN", cv.height // 2 - 4, theme.BG_MIDNIGHT)
        elif self.color_step == 3:
            cv.fill(theme.CYAN)
            cv.text_center("AVIATOR CYAN", cv.height // 2 - 4, theme.BG_MIDNIGHT)
        elif self.color_step == 4:
            cv.fill(theme.WHITE)
            cv.text_center("WHITE UNIFORMITY", cv.height // 2 - 4, theme.BG_MIDNIGHT)
        else:
            cv.fill(theme.BG_MIDNIGHT)
            cv.rect(0, 0, cv.width, cv.height, theme.GOLD_HI)
            cv.rect(2, 2, cv.width - 4, cv.height - 4, theme.CYAN)
            cv.text_center(
                "{}x{} PIXEL BORDER".format(cv.width, cv.height),
                cv.height // 2 - 4,
                theme.WHITE,
            )

    def _draw_i2c_scanner(self, cv):
        cv.fill(theme.BG_MIDNIGHT)
        hdr = "I2C0 Bus ({})".format(len(self.i2c_list))
        if hasattr(hal, "bus_info"):
            for entry in hal.bus_info().get("i2c", ()):
                if entry.get("port") == 0:
                    hdr = "I2C0 ({}) tx:{} e:{}".format(
                        len(self.i2c_list),
                        entry.get("tx_count", 0),
                        entry.get("err_count", 0),
                    )
                    break
        draw_status_bar(cv, hdr)
        draw_footer(cv, "Enter:Rescan  Esc:Back")
        if not self.i2c_list:
            cv.text_center("No I2C devices on Port 0", cv.height // 2 - 4, theme.MUTED)
            return
        y = 22
        for addr, name in self.i2c_list[: max(4, (cv.height - 38) // 13)]:
            cv.text("0x{:02X}".format(addr), 6, y, theme.GOLD_HI)
            cv.text(name, 46, y, theme.WHITE, max_chars=(cv.width - 50) // 8)
            y += 13

    def _draw_power_monitor(self, cv):
        cv.fill(theme.BG_MIDNIGHT)
        draw_status_bar(cv, "Power & Memory")
        draw_footer(cv, "Any key:Back")
        if getattr(cv, "is_first_band", True) or not self._pwr_rows:
            pwr = hal.power_status() if hasattr(hal, "power_status") else {}
            mem = (
                hal.mem_info()
                if hasattr(hal, "mem_info")
                else hal.describe().get("memory", {})
            )
            gc.collect()
            free_fn = getattr(gc, "mem_free", lambda: 0)
            heap_kb = int(mem.get("heap_free_bytes", free_fn())) // 1024
            min_kb = int(mem.get("heap_min_free_bytes", heap_kb * 1024)) // 1024
            blk_kb = int(mem.get("heap_largest_block_bytes", 0)) // 1024
            psram_kb = int(mem.get("psram_bytes", 0)) // 1024
            oom_cnt = int(mem.get("oom_count", 0))
            try:
                st = os.statvfs("/")
                vfs_kb = (st[0] * st[3]) // 1024
            except Exception:
                vfs_kb = 0
            cstats = getattr(cv, "stats", {})
            if pwr.get("present"):
                bat_str = "{}mV {}%{}".format(
                    pwr.get("battery_mv", 0),
                    pwr.get("battery_pct", 0),
                    " CHG" if pwr.get("charging") else "",
                )
            else:
                bat_str = "USB Only"
            pmic_str = str(pwr.get("pmic", "NONE"))
            cur_ma = int(pwr.get("current_ma", 0) or 0)
            vbus_mv = int(pwr.get("vbus_mv", 0) or 0)
            temp_c = pwr.get("temp_c")
            if cur_ma != 0:
                pmic_str += " {:+d}mA".format(cur_ma)
            elif vbus_mv > 0:
                pmic_str += " {:.1f}V".format(vbus_mv / 1000.0)
            if temp_c is not None and len(pmic_str) <= 13:
                pmic_str += " {:.0f}C".format(float(temp_c))
            self._pwr_rows = [
                ("Battery:", bat_str),
                ("PMIC:", pmic_str),
                ("Heap:", "{}K (min {}K)".format(heap_kb, min_kb)),
                ("MaxBlk:", "{}K  OOM:{}".format(blk_kb, oom_cnt)),
                ("PSRAM/FS:", "{}K / {}K".format(psram_kb, vfs_kb)),
                ("UI Band:", "{}p/{}s ({}B)".format(
                    cstats.get("pushed", 0),
                    cstats.get("skipped", 0),
                    cstats.get("buf_bytes", 0),
                )),
            ]

        y = 20
        for k, v in self._pwr_rows[: max(4, (cv.height - 34) // 13)]:
            cv.text(k, 6, y, theme.MUTED)
            cv.text(v, 78, y, theme.CYAN, max_chars=max(4, (cv.width - 82) // 8))
            y += 13

    def _draw_imu_monitor(self, cv):
        from pylotos import sensors

        cv.fill(theme.BG_MIDNIGHT)
        dev = sensors.imu(0)
        if dev is None:
            draw_status_bar(cv, "6-Axis IMU")
            draw_footer(cv, "Any key:Back")
            cv.text_center("No onboard IMU on I2C0", cv.height // 2 - 4, theme.MUTED)
            return
        try:
            sample = dev.read()
        except Exception as exc:
            draw_status_bar(cv, "IMU Error")
            draw_footer(cv, "Any key:Back")
            cv.text(str(exc), 6, 24, theme.RED, max_chars=max(6, (cv.width - 12) // 8))
            return

        t_lbl = " {:.1f}C".format(sample["temp_c"]) if sample.get("temp_c") is not None else ""
        draw_status_bar(cv, "{} {}{}".format(sample["chip"], sample["addr"], t_lbl))
        draw_footer(cv, "Any key:Back")

        ax, ay, az = sample["accel"]
        gx, gy, gz = sample["gyro"]
        max_c = max(8, (cv.width - 12) // 8)
        cv.text("Acc(g):", 6, 20, theme.MUTED, max_c)
        cv.text(
            "X:{:+.2f} Y:{:+.2f} Z:{:+.2f}".format(ax, ay, az),
            6,
            32,
            theme.CYAN,
            max_c,
        )
        if cv.height >= 64:
            cv.text("Gyro(dps):", 6, 48, theme.MUTED, max_c)
            cv.text(
                "X:{:+.0f} Y:{:+.0f} Z:{:+.0f}".format(gx, gy, gz),
                6,
                60,
                theme.GOLD_HI,
                max_c,
            )
        if cv.height >= 120 and cv.width >= 160:
            # Visual tilt bubble target on the lower/right area
            r = 18
            cx = cv.width - r - 10
            cy = min(cv.height - r - 18, 92)
            cv.rect(cx - r, cy - r, r * 2, r * 2, theme.BORDER_SLATE)
            cv.hline(cx - r, cy, r * 2, theme.BG_SURFACE)
            cv.vline(cx, cy - r, r * 2, theme.BG_SURFACE)
            bx = cx + max(-r + 3, min(r - 3, int(ax * r)))
            by = cy - max(-r + 3, min(r - 3, int(ay * r)))
            cv.fill_rect(bx - 2, by - 2, 5, 5, theme.GREEN)

    def _draw_coredump_viewer(self, cv):
        cv.fill(theme.BG_MIDNIGHT)
        cd = self.cd_info or {}
        present = bool(cd.get("present", False))
        draw_status_bar(cv, "Crash Core Dump")
        draw_footer(cv, "Enter:Erase  Esc:Back" if present else "Any key:Back")
        max_c = max(8, (cv.width - 12) // 8)
        if not present:
            msg = "No crash dump stored" if cd.get("enabled", True) else "Core dump disabled"
            cv.text_center(msg, cv.height // 2 - 4, theme.GREEN if cd.get("enabled", True) else theme.MUTED)
            return

        size_kb = max(1, int(cd.get("size", 0) or 0) // 1024)
        task = str(cd.get("task", "") or "-")
        pc = str(cd.get("pc", "") or "0x0")
        bt = cd.get("backtrace") or ()
        reason = str(cd.get("reason", "") or "")
        code = format_crash_qr_payload(cd)
        rows = [
            ("Size:", "{} KB (ELF)".format(size_kb), theme.GOLD_HI),
            ("Task:", task, theme.CYAN),
            ("PC:", pc, theme.RED),
        ]
        if bt:
            rows.append(("BT:", " ".join(str(x) for x in bt[:2]), theme.WHITE))
        if reason:
            rows.append(("Why:", reason, theme.MUTED))
        y = 20
        for lbl, val, col in rows[: max(3, (cv.height - 46) // 12)]:
            cv.text(lbl, 6, y, theme.MUTED)
            cv.text(val, 46, y, col, max_chars=max(4, (cv.width - 50) // 8))
            y += 12
        if code and y + 10 <= cv.height - 16:
            cv.text(code, 6, y + 2, theme.CYAN, max_chars=max_c)
