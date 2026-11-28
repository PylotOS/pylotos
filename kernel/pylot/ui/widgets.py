"""Reusable PylotOS UI widgets (`StatusBar`, `FooterHint`, `MenuList`, `TextInput`)."""

import hal

from pylot.ui import theme
from pylot.wifi import wifi


def draw_status_bar(cv, title="PylotOS"):
    """Draw the top 16 px status bar showing screen title, Wi-Fi state, and battery."""
    bar_h = 16
    cv.fill_rect(0, 0, cv.width, bar_h, theme.BG_DARK)
    cv.hline(0, bar_h - 1, cv.width, theme.BORDER_SLATE)

    # Right-side status indicators (Wi-Fi + Battery)
    right_parts = []
    wf = wifi.status()
    if wf.get("connected"):
        right_parts.append("WF")
    elif wf.get("connecting"):
        right_parts.append("..")

    if hasattr(hal, "power_status"):
        try:
            pwr = hal.power_status()
            if pwr.get("present") and pwr.get("battery_mv", 0) > 2500:
                pct = int(pwr.get("battery_pct", 0))
                chg = "+" if pwr.get("charging") else "%"
                right_parts.append("{}{}".format(pct, chg))
        except Exception:
            pass

    right_str = " ".join(right_parts)
    right_px = len(right_str) * 8
    if right_str and cv.width >= 128:
        rx = cv.width - right_px - 4
        col = theme.GREEN if wf.get("connected") else theme.GOLD_HI
        cv.text(right_str, rx, 4, col)
    else:
        rx = cv.width - 2

    avail_chars = max(4, (rx - 8) // 8)
    cv.text(title, 4, 4, theme.CYAN, max_chars=avail_chars)
    return bar_h


def draw_footer(cv, hint):
    """Draw the bottom 13 px key-hint bar when screen height permits (`>= 128`)."""
    if cv.height < 128:
        return 0
    fh = 13
    y = cv.height - fh
    cv.fill_rect(0, y, cv.width, fh, theme.BG_DARK)
    cv.hline(0, y, cv.width, theme.BORDER_SLATE)
    max_c = max(4, (cv.width - 6) // 8)
    cv.text(hint, 4, y + 3, theme.MUTED, max_chars=max_c)
    return fh


class MenuList:
    """Scrollable keyboard-, button-, encoder-, and touch-friendly menu widget."""

    def __init__(self, title, items, footer_hint="Enter:OK  Esc:Back"):
        """Initialize menu with `(label, value_fn_or_str, action_id)` tuples."""
        self.title = title
        self.items = list(items)
        self.footer_hint = footer_hint
        self.index = 0
        self.scroll = 0

    def set_items(self, items):
        """Replace menu rows while preserving valid selection bounds."""
        self.items = list(items)
        if self.index >= len(self.items):
            self.index = max(0, len(self.items) - 1)

    def _visible_metrics(self, cv):
        top = 18
        bot = cv.height - (14 if cv.height >= 128 else 2)
        row_h = 18 if cv.height <= 140 else 22
        vis = max(1, (bot - top) // row_h)
        return top, row_h, vis

    def handle_event(self, evt, cv=None):
        """Process a normalized `(type, code, ch, mod, x, y)` input tuple.

        Returns:
            tuple | None: `("select", action_id)` or `("back", None)` or `("left"|"right", action_id)`.
        """
        if not evt or not self.items:
            return None
        etype, code, ch, _mod, tx, ty = evt
        n = len(self.items)

        if etype == theme.EVT_TOUCH and cv is not None:
            top, row_h, vis = self._visible_metrics(cv)
            if ty < 18:
                return ("back", None)
            idx = self.scroll + (ty - top) // row_h
            if 0 <= idx < min(n, self.scroll + vis):
                self.index = idx
                return ("select", self.items[self.index][2])
            return None

        if etype != theme.EVT_KEY_DOWN:
            return None

        if code == theme.KEY_UP or ch in ("k", ";"):
            self.index = (self.index - 1) % n
        elif code == theme.KEY_DOWN or ch in ("j", "."):
            self.index = (self.index + 1) % n
        elif code == theme.KEY_LEFT:
            return ("left", self.items[self.index][2])
        elif code == theme.KEY_RIGHT:
            return ("right", self.items[self.index][2])
        elif code == theme.KEY_ENTER:
            return ("select", self.items[self.index][2])
        elif code in (theme.KEY_ESC, theme.KEY_BACKSPACE, theme.KEY_HOME):
            return ("back", None)
        return None

    def draw(self, cv):
        """Render the menu header, visible rows, selection pill, and scrollbar."""
        cv.fill(theme.BG_MIDNIGHT)
        draw_status_bar(cv, self.title)
        draw_footer(cv, self.footer_hint)

        top, row_h, vis = self._visible_metrics(cv)
        if self.index < self.scroll:
            self.scroll = self.index
        elif self.index >= self.scroll + vis:
            self.scroll = self.index - vis + 1

        max_row_w = cv.width - 10
        for slot in range(vis):
            idx = self.scroll + slot
            if idx >= len(self.items):
                break
            label, val_src, _act = self.items[idx]
            val = val_src() if callable(val_src) else (val_src or "")
            val = str(val)
            ry = top + slot * row_h
            sel = idx == self.index

            if sel:
                cv.fill_rect(3, ry, max_row_w, row_h - 2, theme.BG_SELECTED)
                cv.fill_rect(3, ry, 3, row_h - 2, theme.GOLD)

            ty = ry + max(2, (row_h - 2 - 8) // 2)
            val_chars = len(val)
            total_chars = max(6, (max_row_w - 12) // 8)
            if val_chars > 0 and total_chars > val_chars + 4:
                vx = 3 + max_row_w - val_chars * 8 - 5
                cv.text(val, vx, ty, theme.GOLD_HI if sel else theme.CYAN)
                lbl_max = max(3, (vx - 12) // 8)
            else:
                lbl_max = total_chars

            prefix = "> " if (sel and cv.width >= 200) else ""
            cv.text(prefix + str(label), 9, ty, theme.WHITE if sel else theme.TEXT, lbl_max)

        # Subtle scrollbar track on right edge when items overflow
        if len(self.items) > vis:
            track_h = vis * row_h - 4
            thumb_h = max(8, (track_h * vis) // len(self.items))
            thumb_y = top + ((track_h - thumb_h) * self.scroll) // max(1, len(self.items) - vis)
            cv.vline(cv.width - 3, top, track_h, theme.BG_SURFACE)
            cv.fill_rect(cv.width - 4, thumb_y, 3, thumb_h, theme.CYAN)


# Compact on-screen character palette for boards without physical QWERTY keyboards
_CHARSET = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_!@#$%&*."


class TextInputModal:
    """Modal text/password editor supporting physical QWERTY AND button/encoder char picker."""

    def __init__(self, prompt, initial="", password=False):
        self.prompt = prompt
        self.value = str(initial or "")
        self.password = password
        self.has_kbd = bool(hal.has_cap("keyboard")) if hasattr(hal, "has_cap") else False
        self.picker_idx = 0  # 0..len(_CHARSET)-1, plus [DEL], [OK], [CANCEL]
        self._extra = ["[DEL]", "[SAVE]", "[ESC]"]

    def handle_event(self, evt):
        """Return `("save", text)`, `("cancel", None)`, or `None` while editing."""
        if not evt or evt[0] != theme.EVT_KEY_DOWN:
            return None
        _t, code, ch, _mod, _x, _y = evt

        # Direct physical keyboard typing (Cardputer ADV / Cardputer)
        if ch and self.has_kbd:
            if len(self.value) < 63:
                self.value += ch
            return None

        if self.has_kbd:
            if code == theme.KEY_BACKSPACE:
                self.value = self.value[:-1]
            elif code == theme.KEY_DEL:
                self.value = ""
            elif code == theme.KEY_ENTER:
                return ("save", self.value)
            elif code == theme.KEY_ESC:
                return ("cancel", None)
            return None

        # Button / Rotary Encoder character wheel for non-QWERTY boards
        total = len(_CHARSET) + len(self._extra)
        if code in (theme.KEY_RIGHT, theme.KEY_DOWN):
            self.picker_idx = (self.picker_idx + 1) % total
        elif code in (theme.KEY_LEFT, theme.KEY_UP):
            self.picker_idx = (self.picker_idx - 1) % total
        elif code == theme.KEY_ESC:
            return ("cancel", None)
        elif code == theme.KEY_ENTER:
            if self.picker_idx < len(_CHARSET):
                if len(self.value) < 63:
                    self.value += _CHARSET[self.picker_idx]
            else:
                act = self._extra[self.picker_idx - len(_CHARSET)]
                if act == "[DEL]":
                    self.value = self.value[:-1]
                elif act == "[SAVE]":
                    return ("save", self.value)
                else:
                    return ("cancel", None)
        return None

    def draw(self, cv):
        """Render the text input box and either QWERTY instructions or character strip."""
        cv.fill(theme.BG_MIDNIGHT)
        draw_status_bar(cv, self.prompt)
        footer = "Enter:Save  Bksp:Del  Esc:Cancel" if self.has_kbd else "Next:Char  Hold/OK:Pick"
        draw_footer(cv, footer)

        shown = ("*" * len(self.value)) if (self.password and len(self.value) > 1) else self.value
        if self.password and len(self.value) >= 1:
            shown = ("*" * (len(self.value) - 1)) + self.value[-1]
        shown_cursor = shown + "_"

        box_y = 28 if cv.height <= 140 else 38
        cv.fill_rect(6, box_y, cv.width - 12, 22, theme.BG_SURFACE)
        cv.rect(6, box_y, cv.width - 12, 22, theme.CYAN)
        max_c = max(6, (cv.width - 22) // 8)
        tail = shown_cursor[-max_c:]
        cv.text(tail, 11, box_y + 7, theme.WHITE)

        if self.has_kbd:
            cv.text("Type on QWERTY keyboard", 8, box_y + 30, theme.MUTED, max_c + 2)
            cv.text("Len: {} chars".format(len(self.value)), 8, box_y + 44, theme.GOLD_HI)
        else:
            # Draw horizontal character wheel around picker_idx
            total = len(_CHARSET) + len(self._extra)
            y_wheel = box_y + 30
            x_cur = 8
            for offset in range(-3, 4):
                idx = (self.picker_idx + offset) % total
                tok = _CHARSET[idx] if idx < len(_CHARSET) else self._extra[idx - len(_CHARSET)]
                if offset == 0:
                    w_tok = len(tok) * 8 + 6
                    cv.fill_rect(x_cur - 2, y_wheel - 2, w_tok, 12, theme.GOLD)
                    cv.text(tok, x_cur + 1, y_wheel, theme.BG_MIDNIGHT)
                    x_cur += w_tok + 4
                else:
                    cv.text(tok, x_cur, y_wheel, theme.TEXT)
                    x_cur += len(tok) * 8 + 6
                if x_cur > cv.width - 16:
                    break
