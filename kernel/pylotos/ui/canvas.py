"""Adaptive `framebuf.RGB565` display canvas with dirty-band strip composition."""

import gc
import time

import hal

from pylotos.ui import theme

try:
    import framebuf  # type: ignore
except ImportError:
    framebuf = None

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
_ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)

STRIP_HEIGHT = 16


def _hash_slice(buf, off, length):
    """Return a 32-bit FNV-1a hash of `buf[off : off + length]`."""
    fn = getattr(hal, "buf_hash", None)
    if fn is not None:
        return int(fn(buf, off, length))
    h = 2166136261
    mv = memoryview(buf)[off : off + length]
    for b in mv:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


class Canvas:
    """Resolution-adaptive RGB565 drawing surface backed by C DMA `hal.display_blit`.

    Uses a compact 16-row strip buffer on boards without PSRAM (e.g. 7.68 KB on
    240x135 panels, 10.24 KB on 320x240 panels) and a full-frame buffer when PSRAM
    is available. In both modes, every 16-row band is hashed before blitting so
    unchanged bands are skipped cleanly without flicker.
    """

    def __init__(self):
        info = hal.display_info() if hasattr(hal, "display_info") else {"present": False}
        self.present = bool(info.get("present", False)) and framebuf is not None
        self.width = int(info.get("width", 0))
        self.height = int(info.get("height", 0))
        self.controller = str(info.get("controller", "NONE"))
        self.compact = self.width < 180 or self.height < 160
        self._y_off = 0
        self._strip_h = min(STRIP_HEIGHT, self.height) if self.height > 0 else STRIP_HEIGHT
        self._band_h = self.height
        self.buf = None
        self._mv = None
        self.fb = None
        self._band_hashes = []
        self.frame_seq = 0
        self._last_draw_fn = None
        self.stats = {
            "frames": 0,
            "pushed": 0,
            "skipped": 0,
            "last_ms": 0,
            "band_h": 0,
            "strip_h": self._strip_h,
            "buf_bytes": 0,
        }

        if self.present and self.width > 0 and self.height > 0:
            gc.collect()
            full_bytes = self.width * self.height * 2
            has_psram = bool(hal.has_cap("psram")) if hasattr(hal, "has_cap") else False
            if has_psram:
                try:
                    self.buf = bytearray(full_bytes)
                    self._band_h = self.height
                except MemoryError:
                    self.buf = None
            if self.buf is None:
                self._band_h = self._strip_h
                self.buf = bytearray(self.width * self._band_h * 2)
            self._mv = memoryview(self.buf)
            self.fb = framebuf.FrameBuffer(
                self.buf, self.width, self._band_h, framebuf.RGB565
            )
            num_bands = (self.height + self._strip_h - 1) // self._strip_h
            self._band_hashes = [None] * num_bands
            self.stats["band_h"] = self._band_h
            self.stats["buf_bytes"] = len(self.buf)

    @property
    def is_first_band(self):
        """Return True on the top band of a render pass (once per frame)."""
        return self._y_off == 0

    def invalidate(self):
        """Forget cached band hashes so the next render pushes every band."""
        for i in range(len(self._band_hashes)):
            self._band_hashes[i] = None

    def render(self, draw_fn, force=False):
        """Invoke `draw_fn(canvas)` and DMA-flush only changed 16-row bands."""
        if not self.present or self.fb is None:
            return
        self._last_draw_fn = draw_fn
        t0 = _ticks_ms()
        row_bytes = self.width * 2
        strip_h = self._strip_h
        pushed = 0
        skipped = 0

        if self._band_h == self.height:
            # Full-frame buffer (PSRAM): draw once, then diff and blit per 16-row band.
            self._y_off = 0
            draw_fn(self)
            bi = 0
            y0 = 0
            while y0 < self.height:
                sh = min(strip_h, self.height - y0)
                off = y0 * row_bytes
                nbytes = sh * row_bytes
                h = _hash_slice(self.buf, off, nbytes)
                if force or self._band_hashes[bi] != h:
                    hal.display_blit(self._mv[off : off + nbytes], 0, y0, self.width, sh)
                    self._band_hashes[bi] = h
                    pushed += 1
                else:
                    skipped += 1
                y0 += strip_h
                bi += 1
        else:
            # Compact strip buffer (PSRAM-less): compose and diff one band at a time.
            bi = 0
            y0 = 0
            while y0 < self.height:
                sh = min(self._band_h, self.height - y0)
                self._y_off = y0
                draw_fn(self)
                nbytes = sh * row_bytes
                h = _hash_slice(self.buf, 0, nbytes)
                if force or self._band_hashes[bi] != h:
                    hal.display_blit(self.buf, 0, y0, self.width, sh)
                    self._band_hashes[bi] = h
                    pushed += 1
                else:
                    skipped += 1
                y0 += self._band_h
                bi += 1
            self._y_off = 0

        self.stats["frames"] += 1
        self.stats["pushed"] += pushed
        self.stats["skipped"] += skipped
        self.stats["last_ms"] = max(0, _ticks_diff(_ticks_ms(), t0))
        if pushed > 0 or self.frame_seq == 0:
            self.frame_seq += 1

    def capture_bands(self, draw_fn, on_band):
        """Draw without LCD DMA writes and invoke `on_band(mv, x, y, w, h)` per band."""
        if not self.present or self.fb is None:
            return False
        row_bytes = self.width * 2
        strip_h = self._strip_h
        if self._band_h == self.height:
            self._y_off = 0
            draw_fn(self)
            y0 = 0
            while y0 < self.height:
                sh = min(strip_h, self.height - y0)
                off = y0 * row_bytes
                on_band(self._mv[off : off + sh * row_bytes], 0, y0, self.width, sh)
                y0 += strip_h
        else:
            y0 = 0
            while y0 < self.height:
                sh = min(self._band_h, self.height - y0)
                self._y_off = y0
                draw_fn(self)
                on_band(self._mv[0 : sh * row_bytes], 0, y0, self.width, sh)
                y0 += self._band_h
            self._y_off = 0
        return True

    def fill(self, col=theme.BG_MIDNIGHT):
        """Fill the active frame/band with `col`."""
        if self.fb is not None:
            self.fb.fill(col)

    def rect(self, x, y, w, h, col):
        """Draw a 1-pixel outline rectangle."""
        if self.fb is not None and w > 0 and h > 0:
            ry = int(y) - self._y_off
            if ry + h <= 0 or ry >= self._band_h:
                return
            self.fb.rect(int(x), ry, int(w), int(h), col)

    def fill_rect(self, x, y, w, h, col):
        """Draw a solid filled rectangle."""
        if self.fb is not None and w > 0 and h > 0:
            ry = int(y) - self._y_off
            if ry + h <= 0 or ry >= self._band_h:
                return
            self.fb.fill_rect(int(x), ry, int(w), int(h), col)

    def hline(self, x, y, w, col):
        """Draw a 1-pixel horizontal line."""
        if self.fb is not None and w > 0:
            ry = int(y) - self._y_off
            if 0 <= ry < self._band_h:
                self.fb.hline(int(x), ry, int(w), col)

    def vline(self, x, y, h, col):
        """Draw a 1-pixel vertical line."""
        if self.fb is not None and h > 0:
            ry = int(y) - self._y_off
            if ry + h <= 0 or ry >= self._band_h:
                return
            self.fb.vline(int(x), ry, int(h), col)

    def text(self, s, x, y, col=theme.WHITE, max_chars=0):
        """Draw 8x8 crisp monospace text, optionally truncating to `max_chars`."""
        if self.fb is None or not s:
            return
        ry = int(y) - self._y_off
        if ry + 8 <= 0 or ry >= self._band_h:
            return
        txt = str(s)
        if max_chars > 0 and len(txt) > max_chars:
            txt = txt[: max(1, max_chars - 1)] + "~"
        self.fb.text(txt, int(x), ry, col)

    def text_center(self, s, y, col=theme.WHITE):
        """Draw horizontally centered 8x8 text at vertical coordinate `y`."""
        txt = str(s)
        max_c = max(1, (self.width - 4) // 8)
        if len(txt) > max_c:
            txt = txt[: max_c - 1] + "~"
        x = max(0, (self.width - len(txt) * 8) // 2)
        self.text(txt, x, y, col)

    def progress_bar(self, x, y, w, h, pct, fg=theme.CYAN, bg=theme.BG_SURFACE):
        """Draw a clean bordered progress bar (`pct` in `0..100`)."""
        pct = max(0, min(100, int(pct)))
        self.fill_rect(x, y, w, h, bg)
        self.rect(x, y, w, h, theme.BORDER_SLATE)
        inner_w = max(0, ((w - 2) * pct) // 100)
        if inner_w > 0:
            self.fill_rect(x + 1, y + 1, inner_w, max(1, h - 2), fg)
