"""Adaptive `framebuf.RGB565` display canvas with automatic low-RAM band fallback."""

import gc

import hal

from pylot.ui import theme

try:
    import framebuf  # type: ignore
except ImportError:
    framebuf = None


class Canvas:
    """Resolution-adaptive RGB565 drawing surface backed by C DMA `hal.display_blit`.

    Automatically uses a single full-frame buffer on boards with PSRAM or compact
    panels (`<= 64.8 KB`, including Cardputer ADV `240x135`, StickC Plus2 `135x240`,
    and AtomS3 `128x128`), and transparently falls back to 60-row tiled band
    rendering on large displays without PSRAM (such as Core Basic `320x240`).
    """

    def __init__(self):
        info = hal.display_info() if hasattr(hal, "display_info") else {"present": False}
        self.present = bool(info.get("present", False)) and framebuf is not None
        self.width = int(info.get("width", 0))
        self.height = int(info.get("height", 0))
        self.controller = str(info.get("controller", "NONE"))
        self.compact = self.width < 180 or self.height < 160
        self._y_off = 0
        self._band_h = self.height
        self.buf = None
        self.fb = None

        if self.present and self.width > 0 and self.height > 0:
            gc.collect()
            full_bytes = self.width * self.height * 2
            has_psram = bool(hal.has_cap("psram")) if hasattr(hal, "has_cap") else False
            if has_psram or full_bytes <= 65536:
                try:
                    self.buf = bytearray(full_bytes)
                    self._band_h = self.height
                except MemoryError:
                    self.buf = None
            if self.buf is None:
                self._band_h = min(60, self.height)
                self.buf = bytearray(self.width * self._band_h * 2)
            self.fb = framebuf.FrameBuffer(
                self.buf, self.width, self._band_h, framebuf.RGB565
            )

    def render(self, draw_fn):
        """Invoke `draw_fn(canvas)` and DMA-flush all scanlines to the panel."""
        if not self.present or self.fb is None:
            return
        y0 = 0
        while y0 < self.height:
            sh = min(self._band_h, self.height - y0)
            self._y_off = y0
            draw_fn(self)
            hal.display_blit(self.buf, 0, y0, self.width, sh)
            y0 += self._band_h
        self._y_off = 0

    def fill(self, col=theme.BG_MIDNIGHT):
        """Fill the active frame/band with `col`."""
        if self.fb is not None:
            self.fb.fill(col)

    def rect(self, x, y, w, h, col):
        """Draw a 1-pixel outline rectangle."""
        if self.fb is not None and w > 0 and h > 0:
            self.fb.rect(int(x), int(y) - self._y_off, int(w), int(h), col)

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
            self.fb.vline(int(x), int(y) - self._y_off, int(h), col)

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
