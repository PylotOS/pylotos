"""Windowed ANSI Admin TUI (`mc` / Linux `menuconfig` style) (`pylotos.tui`).

Runs with zero external Python dependencies over BOTH:
- USB Serial (`pylot> admin` / `setup` / `menuconfig` / `mc`), with instant
  `Ctrl+A` (`0x01`) Raw-REPL escape so `mpremote` is never blocked.
- Core 0 Native C SSHv2 server (`:22`) via `sys_web.ssh_read` / `ssh_write`
  and `ssh_win_size` dynamic terminal resizing.
"""

from pylotos.admin import CATEGORIES, AdminController
from pylotos.config import SECRET_KEYS, cfg

# Classic Midnight Commander / menuconfig ANSI 16-color palette
_PAL = []
for _c in "0 44;37 46;30;1 40;37 46;30;1 43;30;1 44;33;1 44;36 44;33;1 44;37;1 47;30 46;30;1 41;37;1 42;30;1".split():
    _PAL.append("\x1b[" + _c + "m")
_RST, _C_BG, _C_HDR, _C_BAR, _C_KEY, _C_SEL, _C_ACT, _C_FRM, _C_FRM_F, _C_VAL, _C_MOD, _C_MOD_H, _C_ERR, _C_OK = _PAL

_BOX_UNI = "┌─┐│└┘├┤┬┴"
_BOX_ASC = "+-+|++++++"

_ESC_MAP = {}
for _e in (
    "[A:UP OA:UP [B:DOWN OB:DOWN [C:RIGHT OC:RIGHT [D:LEFT OD:LEFT "
    "OP:F1 [11~:F1 OQ:F2 [12~:F2 [15~:F5 [20~:F9 [21~:F10 [H:HOME [1~:HOME [F:END [4~:END"
).split():
    _k, _v = _e.split(":")
    _ESC_MAP["\x1b" + _k] = _v

_HELP_TEXT = (
    "Arrows / j,k : Move selection\n"
    "Tab          : Switch Categories / Settings pane\n"
    "Enter / Space: Edit field, toggle switch, or run action\n"
    "Left / Right : Cycle Select options or adjust numbers\n"
    "F2 / Ctrl+S  : Validate, save to NVS & live-apply\n"
    "F5 / Ctrl+R  : Refresh live telemetry\n"
    "F9 / Ctrl+C  : Drop to pylot> CLI\n"
    "F10 / q      : Exit Control Center TUI"
)


def _pad_r(text, width):
    s = str(text or "")
    if len(s) > width:
        return s[:width] if width <= 1 else (s[: width - 1] + "~")
    return s + (" " * (width - len(s)))


def _pad_c(text, width):
    s = str(text or "")
    if len(s) >= width:
        return _pad_r(s, width)
    left = (width - len(s)) // 2
    return (" " * left) + s + (" " * (width - len(s) - left))


class AdminTUI:
    """Non-blocking two-pane windowed ANSI Control Center for USB Serial & SSHv2."""

    def __init__(self, shell=None, write_fn=None, cols=80, rows=24, ascii_only=False, transport="usb"):
        self.shell = shell
        self.admin = getattr(shell, "admin", None) or AdminController(shell)
        self._write_fn = write_fn
        self.cols = max(60, int(cols))
        self.rows = max(18, int(rows))
        self.ascii_only = bool(ascii_only)
        self.transport = str(transport or "usb")

        self.active = False
        self.pane = 0  # 0 = left categories, 1 = right fields
        self.cat_idx = 0
        self.field_idx = 0
        self.scroll = 0
        self.draft = {}
        self._snapshot = None
        self._status_msg = "Tab:Switch Pane  Enter:Edit  F2:Save & Apply  F10:Exit"
        self._status_err = False
        self._esc_buf = ""
        self._popup = None  # None | dict(kind=...)

    def _emit(self, text):
        if self._write_fn is not None and text:
            self._write_fn(text)

    def _box(self):
        return _BOX_ASC if self.ascii_only else _BOX_UNI

    def open(self):
        """Enter alternate screen buffer, hide cursor, load live snapshot, and draw."""
        self.active = True
        self.draft = {}
        self._popup = None
        self._esc_buf = ""
        self._snapshot = self.admin.get_full_snapshot()
        self._emit("\x1b[?1049h\x1b[?25l")
        self.render()

    def close(self):
        """Restore terminal cursor & normal screen buffer cleanly."""
        if self.active:
            self.active = False
            self._emit(_RST + "\x1b[?25h\x1b[?1049l")

    def resize(self, cols, rows):
        nc = max(60, int(cols))
        nr = max(18, int(rows))
        if nc != self.cols or nr != self.rows:
            self.cols = nc
            self.rows = nr
            if self.active:
                self.render()

    def _current_fields(self):
        return CATEGORIES[self.cat_idx]["fields"]

    def _effective_val(self, key):
        return self.draft[key] if key in self.draft else cfg.get(key)

    def _set_status(self, msg, is_err=False):
        self._status_msg = str(msg or "")
        self._status_err = bool(is_err)

    def _save_draft(self):
        if not self.draft:
            self._set_status("No unsaved changes to apply.")
            return
        try:
            res = self.admin.apply_patch(self.draft)
            self.draft = {}
            self._snapshot = res.get("snapshot") or self.admin.get_full_snapshot()
            self._set_status("Saved & applied {} setting(s).".format(len(res.get("updated", ()))))
        except Exception as exc:
            self._set_status("Validation error: {}".format(exc), True)

    def _run_action(self, act_name, args=None):
        try:
            res = self.admin.run_action(act_name, args)
            self._snapshot = self.admin.get_full_snapshot()
            if act_name == "wifi_scan":
                items = []
                for n in res.get("networks") or ():
                    items.append(("{} ({} dBm {})".format(n["ssid"], n["rssi"], "Open" if n["open"] else "WPA2"), n))
                if not items:
                    self._set_status("No 2.4 GHz Wi-Fi networks found.", True)
                else:
                    self._popup = {
                        "kind": "list",
                        "title": "Select 2.4 GHz Wi-Fi AP",
                        "items": items,
                        "idx": 0,
                        "on_pick": "wifi_join",
                    }
                return None
            if act_name == "i2c_scan":
                lines = []
                for d in res.get("devices") or ():
                    lines.append("{}  {}".format(d["addr"], d["name"]))
                self._popup = {"kind": "info", "title": "I2C Bus 0 Scan", "lines": lines or ["No I2C devices detected on Bus 0."]}
                return None
            if act_name == "ota_check":
                rel = res.get("release") or {}
                self._popup = {
                    "kind": "info",
                    "title": "GitHub OTA Check",
                    "lines": [
                        "Latest:  {}".format(rel.get("release_version", "?")),
                        "Channel: {}".format(cfg.get("ota_channel", "stable")),
                        "Update?: {}".format("YES" if rel.get("update_available") else "Up to date"),
                    ],
                }
                return None
            self._set_status(res.get("message") or ("Action '{}' completed.".format(act_name)))
            return "reboot" if res.get("action") == "reboot" else None
        except Exception as exc:
            self._set_status("Error: {}".format(exc), True)
            return None

    def _activate_field(self):
        fields = self._current_fields()
        if not fields or self.field_idx >= len(fields):
            return None
        f = fields[self.field_idx]
        kind, key = f["kind"], f["key"]

        if kind in ("bool", "select"):
            self._adjust_field(1)
            self._set_status("Modified {} (press F2 to Save & Apply)".format(key))
            return None
        if kind in ("text", "password", "int"):
            ev = self._effective_val(key)
            self._popup = {
                "kind": "input",
                "title": f["label"],
                "key": key,
                "field_kind": kind,
                "buf": "" if kind == "password" or ev is None else str(ev),
                "password": kind == "password",
                "min": f.get("min"),
                "max": f.get("max"),
            }
            return None
        if kind == "action":
            act = f["action"]
            if f.get("confirm"):
                self._popup = {
                    "kind": "confirm",
                    "title": f["label"],
                    "message": "Proceed with '{}'?".format(f["label"]),
                    "action": act,
                    "yes": False,
                }
                return None
            return self._run_action(act)
        return None

    def _adjust_field(self, delta):
        fields = self._current_fields()
        if not fields or self.field_idx >= len(fields):
            return
        f = fields[self.field_idx]
        kind, key = f["kind"], f["key"]
        if kind == "bool":
            self.draft[key] = not bool(self._effective_val(key))
        elif kind == "select":
            opts = f.get("options") or ()
            if opts:
                cur = self._effective_val(key)
                self.draft[key] = opts[((opts.index(cur) if cur in opts else 0) + delta) % len(opts)]
        elif kind == "int":
            step = int(f.get("step", 1) or 1)
            self.draft[key] = max(int(f.get("min", 0)), min(int(f.get("max", 65535)), int(self._effective_val(key) or 0) + delta * step))

    def _handle_popup_key(self, key):
        p = self._popup
        if p is None:
            return None
        pk = p["kind"]

        if pk == "info":
            if key in ("ENTER", "ESC", "SPACE", "q"):
                self._popup = None
            return None

        if pk == "confirm":
            if key in ("LEFT", "RIGHT", "TAB", "SPACE"):
                p["yes"] = not p["yes"]
            elif key in ("ESC", "n", "N"):
                self._popup = None
            elif key in ("ENTER", "y", "Y"):
                act = p["action"]
                ok = True if key in ("y", "Y") else p["yes"]
                self._popup = None
                if ok:
                    return self._run_action(act)
            return None

        if pk == "list":
            items = p["items"]
            if key == "UP" and items:
                p["idx"] = (p["idx"] - 1) % len(items)
            elif key == "DOWN" and items:
                p["idx"] = (p["idx"] + 1) % len(items)
            elif key == "ESC":
                self._popup = None
            elif key == "ENTER" and items:
                ap = items[p["idx"]][1]
                self._popup = None
                if p.get("on_pick") == "wifi_join":
                    self.draft["wifi_ssid"] = ap["ssid"]
                    if ap.get("open"):
                        self.draft["wifi_pass"] = ""
                        self._save_draft()
                    else:
                        self._popup = {
                            "kind": "input",
                            "title": "Wi-Fi Pass: " + ap["ssid"],
                            "key": "wifi_pass",
                            "field_kind": "password",
                            "buf": "",
                            "password": True,
                            "auto_save": True,
                        }
            return None

        if pk == "input":
            if key == "ESC":
                self._popup = None
            elif key == "ENTER":
                val, fkey, fk = p["buf"], p["key"], p["field_kind"]
                auto_save = p.get("auto_save", False)
                self._popup = None
                if fk == "int":
                    try:
                        iv = int(val.strip())
                        if p.get("min") is not None and iv < p["min"]:
                            raise ValueError("min {}".format(p["min"]))
                        if p.get("max") is not None and iv > p["max"]:
                            raise ValueError("max {}".format(p["max"]))
                        self.draft[fkey] = iv
                    except Exception as exc:
                        self._set_status("Invalid number: {}".format(exc), True)
                        return None
                else:
                    self.draft[fkey] = val
                if auto_save:
                    self._save_draft()
                else:
                    self._set_status("Staged {} (press F2 to Save & Apply)".format(fkey))
            elif key == "BACKSPACE":
                p["buf"] = p["buf"][:-1]
            elif len(key) == 1 and 0x20 <= ord(key) <= 0x7E and len(p["buf"]) < 240:
                p["buf"] += key
        return None

    def handle_key(self, key):
        """Process a single decoded logical key (`UP`, `F2`, `ENTER`, char, etc.)."""
        if key == "CTRL_A":
            self.close()
            return "raw_repl"
        if key in ("CTRL_C", "F9"):
            self.close()
            return "cli"
        if key == "F10":
            self.close()
            return "exit"

        if self._popup is not None:
            res = self._handle_popup_key(key)
            self.render()
            return res

        if key == "F1":
            self._popup = {"kind": "info", "title": "PylotOS Control Center TUI Help", "lines": _HELP_TEXT.split("\n")}
        elif key in ("F2", "CTRL_S"):
            self._save_draft()
        elif key in ("F5", "CTRL_R"):
            self._snapshot = self.admin.get_full_snapshot()
            self._set_status("Refreshed live device state.")
        elif key == "q":
            self.close()
            return "exit"
        elif key == "TAB":
            self.pane = 1 - self.pane
        elif self.pane == 0:
            if key in ("UP", "k", "DOWN", "j"):
                self.cat_idx = (self.cat_idx + (-1 if key in ("UP", "k") else 1)) % len(CATEGORIES)
                self.field_idx = 0
                self.scroll = 0
            elif key in ("ENTER", "RIGHT"):
                self.pane = 1
            elif key == "ESC":
                self.close()
                return "exit"
        else:
            fields = self._current_fields()
            if key in ("UP", "k", "DOWN", "j") and fields:
                self.field_idx = (self.field_idx + (-1 if key in ("UP", "k") else 1)) % len(fields)
            elif key == "LEFT":
                f = fields[self.field_idx] if fields else None
                if f and f["kind"] in ("bool", "select", "int"):
                    self._adjust_field(-1)
                else:
                    self.pane = 0
            elif key == "RIGHT":
                self._adjust_field(1)
            elif key == "ESC":
                self.pane = 0
            elif key in ("ENTER", "SPACE"):
                if self._activate_field() == "reboot":
                    self.close()
                    return "reboot"

        self.render()
        return None

    def feed(self, data):
        """Feed raw bytes/str from USB Serial or SSH channel into the VT100 decoder."""
        if not data:
            return None
        text = data.decode("utf-8", "ignore") if isinstance(data, (bytes, bytearray)) else str(data)

        for ch in text:
            code = ord(ch)
            # Instant Ctrl+A escape for mpremote Raw REPL
            if code in (0x01, 0x03, 0x12, 0x13):
                k = {0x01: "CTRL_A", 0x03: "CTRL_C", 0x12: "CTRL_R", 0x13: "CTRL_S"}[code]
                res = self.handle_key(k)
                if res or code in (0x01, 0x03):
                    return res
                continue

            if self._esc_buf:
                self._esc_buf += ch
                seq = self._esc_buf
                if len(seq) == 2 and seq[1] not in ("[", "O"):
                    self._esc_buf = ""
                    res = self.handle_key("ESC")
                    if res:
                        return res
                    continue
                matched = _ESC_MAP.get(seq)
                if matched:
                    self._esc_buf = ""
                    res = self.handle_key(matched)
                    if res:
                        return res
                elif len(seq) >= 6 or (len(seq) >= 3 and (ch.isalpha() or ch == "~")):
                    self._esc_buf = ""
                continue

            if code == 0x1B:
                self._esc_buf = "\x1b"
                continue
            if ch in ("\r", "\n"):
                res = self.handle_key("ENTER")
            elif ch == "\t":
                res = self.handle_key("TAB")
            elif code in (0x08, 0x7F):
                res = self.handle_key("BACKSPACE")
            elif ch == " ":
                res = self.handle_key("SPACE" if self._popup is None or self._popup["kind"] != "input" else " ")
            elif 0x20 <= code <= 0x7E:
                res = self.handle_key(ch)
            else:
                res = None
            if res:
                return res
        return None

    def flush_esc(self):
        """If a bare ESC has been sitting without following CSI bytes, treat it as ESC key."""
        if self._esc_buf == "\x1b":
            self._esc_buf = ""
            return self.handle_key("ESC")
        return None

    def render(self):
        """Render the complete two-pane ANSI frame (plus optional centered modal)."""
        tl, hl, tr, vl, bl, br, _lt, _rt, tt, bt = self._box()
        w, h = self.cols, self.rows
        left_w = 24
        right_w = max(30, w - left_w - 3)
        list_h = max(4, max(8, h - 5) - 1)

        snap = self._snapshot or self.admin.get_full_snapshot()
        hn = cfg.get("hostname", "") or "pylotos"
        ip_lbl = snap.get("wifi", {}).get("ip", "") or "Offline"
        heap_kb = snap.get("memory", {}).get("heap_free_kb", 0)
        dirty_tag = " [UNSAVED:{}]".format(len(self.draft)) if self.draft else ""

        c_l = _C_FRM_F if self.pane == 0 else _C_FRM
        c_r = _C_FRM_F if self.pane == 1 else _C_FRM
        cat = CATEGORIES[self.cat_idx]
        fields = cat["fields"]
        if self.field_idx < self.scroll:
            self.scroll = self.field_idx
        elif self.field_idx >= self.scroll + list_h:
            self.scroll = max(0, self.field_idx - list_h + 1)

        out = [
            "\x1b[H",
            _C_HDR + _pad_r(" PylotOS Control Center -- {} ({}) -- RAM:{}KB{}".format(hn, ip_lbl, heap_kb, dirty_tag), w) + _RST + "\r\n",
            c_l + tl + (hl * left_w) + _C_FRM + tt + c_r + (hl * right_w) + tr + _RST + "\r\n",
            c_l + vl + _C_BG + _pad_r(" Categories", left_w) + _C_FRM + vl + _C_BG + _pad_r(" " + cat["title"], right_w) + c_r + vl + _RST + "\r\n",
        ]

        lbl_w = min(22, max(12, right_w // 2 - 2))
        for row_i in range(list_h):
            if row_i < len(CATEGORIES):
                citem = CATEGORIES[row_i]
                ltxt = _pad_r("{}{}. {}".format("> " if row_i == self.cat_idx else "  ", row_i + 1, citem["short"]), left_w)
                lseg = ((_C_SEL if self.pane == 0 else _C_ACT) if row_i == self.cat_idx else _C_BG) + ltxt
            else:
                lseg = _C_BG + (" " * left_w)

            fi = self.scroll + row_i
            if fi < len(fields):
                f = fields[fi]
                fk, key = f["kind"], f["key"]
                if fk == "action":
                    rtxt = " [ {} ]".format(f["label"])
                else:
                    val = self._effective_val(key)
                    if fk == "bool":
                        vstr = "[x] ON" if val else "[ ] OFF"
                    elif fk == "select":
                        vstr = "< {} >".format(val)
                    elif fk == "password":
                        vstr = "[{}]".format("********" if (val or (key in SECRET_KEYS and cfg.get(key))) else "")
                    else:
                        vstr = "[{}]".format("" if val is None else val)
                    rtxt = "{}{} : {}".format("*" if key in self.draft else " ", _pad_r(f["label"], lbl_w), vstr)
                rtxt = _pad_r(rtxt, right_w)
                rseg = (_C_SEL if fi == self.field_idx and self.pane == 1 else (_C_ACT if fi == self.field_idx else _C_VAL)) + rtxt
            else:
                rseg = _C_BG + (" " * right_w)

            out.append(c_l + vl + lseg + _C_FRM + vl + rseg + c_r + vl + _RST + "\r\n")

        out.append(_C_FRM + bl + (hl * left_w) + bt + (hl * right_w) + br + _RST + "\r\n")
        st_col = _C_ERR if self._status_err else (_C_OK if "Saved" in self._status_msg else _C_BG)
        out.append(st_col + _pad_r(" " + self._status_msg, w) + _RST + "\r\n")

        bar = []
        used = 0
        for kn, kl in (
            ("1", "Help "), ("2", "Save "), ("5", "Refresh "),
            ("Tab", "Pane "), ("Ent", "Edit "), ("9", "CLI "), ("10", "Quit"),
        ):
            if used + len(kn) + len(kl) + 1 > w:
                break
            bar.append(_C_KEY + kn + _C_BAR + kl)
            used += len(kn) + len(kl)
        if used < w:
            bar.append(_C_BAR + (" " * (w - used)))
        out.append("".join(bar) + _RST)

        if self._popup is not None:
            out.append(self._render_popup())
        self._emit("".join(out))

    def _render_popup(self):
        tl, hl, tr, vl, bl, br = self._box()[:6]
        p = self._popup
        pw = min(self.cols - 6, 56)
        inner_w = pw - 2
        lines = []
        btn_line = ""

        if p["kind"] == "input":
            shown = ("*" * len(p["buf"])) if p.get("password") else p["buf"]
            if len(shown) > inner_w - 4:
                shown = shown[-(inner_w - 4) :]
            lines = ["", " [" + _pad_r(shown + "_", inner_w - 4) + "] ", "", _pad_c("Enter: Accept   Esc: Cancel", inner_w)]
        elif p["kind"] == "confirm":
            y_btn = (_C_SEL if p["yes"] else _C_MOD) + "[  YES  ]" + _C_MOD
            n_btn = (_C_SEL if not p["yes"] else _C_MOD) + "[  NO   ]" + _C_MOD
            lines = ["", _pad_c(p["message"], inner_w), "", "__BUTTONS__"]
            pad_l = (inner_w - 20) // 2
            btn_line = (" " * max(0, pad_l)) + y_btn + "  " + n_btn + (" " * max(0, inner_w - 20 - pad_l))
        elif p["kind"] == "list":
            for i, (lbl, _obj) in enumerate(p["items"][:8]):
                lines.append(("__SEL__" if i == p["idx"] else "") + _pad_r(" " + lbl, inner_w))
            lines.append(_pad_c("Up/Dn:Choose  Enter:Join  Esc:Back", inner_w))
        else:
            for ln in p.get("lines", ())[:10]:
                lines.append(_pad_r(" " + str(ln), inner_w))
            lines.extend(("", _pad_c("[ OK — Press Enter or Esc ]", inner_w)))

        ph = len(lines) + 2
        px = max(2, (self.cols - pw) // 2)
        py = max(2, (self.rows - ph) // 2)

        buf = ["\x1b[{};{}H{}{}{}{}{}".format(py, px, _C_MOD_H, tl, _pad_c(" " + p["title"] + " ", inner_w), tr, _RST)]
        for idx, ln in enumerate(lines):
            if ln == "__BUTTONS__":
                body = btn_line
            elif ln.startswith("__SEL__"):
                body = _C_SEL + ln[7:] + _C_MOD
            else:
                body = _pad_r(ln, inner_w)
            buf.append("\x1b[{};{}H{}{}{}{}{}{}".format(py + 1 + idx, px, _C_MOD, vl, body, vl, _RST, ""))
        buf.append("\x1b[{};{}H{}{}{}{}{}".format(py + ph - 1, px, _C_MOD, bl, hl * inner_w, br, _RST))
        return "".join(buf)
