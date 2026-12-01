"""Pure-stdlib `@@PYFB:` RLE-565 framebuffer decoder and PNG encoder."""

from __future__ import annotations

import base64
import struct
import zlib
from dataclasses import dataclass


@dataclass(frozen=True)
class DecodedFrame:
    """Decoded RGB888 display snapshot and encoded PNG payload."""

    width: int
    height: int
    rgb24: bytes
    png_bytes: bytes
    band_count: int


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", crc)


def encode_rgb24_to_png(width: int, height: int, rgb24: bytes) -> bytes:
    """Encode a packed 24-bit RGB buffer into a valid standard PNG byte string."""
    if width <= 0 or height <= 0:
        raise ValueError("PNG dimensions must be positive")
    row_bytes = width * 3
    if len(rgb24) != row_bytes * height:
        raise ValueError(f"Expected {row_bytes * height} RGB bytes, got {len(rgb24)}")

    raw = bytearray((row_bytes + 1) * height)
    dst = 0
    for y in range(height):
        raw[dst] = 0  # Filter type 0 (None)
        dst += 1
        src = y * row_bytes
        raw[dst : dst + row_bytes] = rgb24[src : src + row_bytes]
        dst += row_bytes

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _rgb565_to_rgb888(lo: int, hi: int) -> tuple[int, int, int]:
    px = lo | (hi << 8)
    r5 = (px >> 11) & 0x1F
    g6 = (px >> 5) & 0x3F
    b5 = px & 0x1F
    return (
        (r5 << 3) | (r5 >> 2),
        (g6 << 2) | (g6 >> 4),
        (b5 << 3) | (b5 >> 2),
    )


def _decode_rle565(data: bytes, expected_pixels: int) -> list[tuple[int, int, int]]:
    pixels: list[tuple[int, int, int]] = []
    pos = 0
    n = len(data)
    while pos < n and len(pixels) < expected_pixels:
        ctrl = data[pos]
        pos += 1
        count = (ctrl & 0x7F) + 1
        if ctrl & 0x80:
            if pos + 2 > n:
                break
            rgb = _rgb565_to_rgb888(data[pos], data[pos + 1])
            pos += 2
            take = min(count, expected_pixels - len(pixels))
            pixels.extend([rgb] * take)
        else:
            take = min(count, expected_pixels - len(pixels))
            for _ in range(take):
                if pos + 2 > n:
                    break
                pixels.append(_rgb565_to_rgb888(data[pos], data[pos + 1]))
                pos += 2
    return pixels


def decode_pyfb_to_png(payload: bytes | str) -> DecodedFrame:
    """Decode `@@PYFB:R,...` RLE-565 bands from `/api/display/frame` into PNG bytes."""
    text = payload.decode("utf-8", "ignore") if isinstance(payload, (bytes, bytearray)) else str(payload)
    scr_w = 0
    scr_h = 0
    bands: list[tuple[int, int, int, int, bytes]] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if line.startswith("@@PYFB:R,"):
            parts = line[9:].split(",", 6)
            if len(parts) != 7:
                continue
            bw_scr, bh_scr, bx, by, bw, bh = (int(parts[i]) for i in range(6))
            if bw_scr > 0 and bh_scr > 0:
                scr_w = bw_scr
                scr_h = bh_scr
            raw_rle = base64.b64decode(parts[6])
            bands.append((bx, by, bw, bh, raw_rle))
        elif line.startswith("@@PYFB:S,"):
            parts = line[9:].split(",")
            if len(parts) >= 2:
                sw, sh = int(parts[0]), int(parts[1])
                if sw > 0 and sh > 0:
                    scr_w = sw
                    scr_h = sh

    if scr_w <= 0 or scr_h <= 0:
        raise ValueError("No valid @@PYFB display frame dimensions found")

    rgb = bytearray(scr_w * scr_h * 3)
    for bx, by, bw, bh, raw_rle in bands:
        if bw <= 0 or bh <= 0:
            continue
        pixels = _decode_rle565(raw_rle, bw * bh)
        idx = 0
        total = len(pixels)
        for row in range(bh):
            py = by + row
            if py < 0 or py >= scr_h:
                idx += bw
                continue
            for col in range(bw):
                if idx >= total:
                    break
                px_x = bx + col
                if 0 <= px_x < scr_w:
                    r, g, b = pixels[idx]
                    off = (py * scr_w + px_x) * 3
                    rgb[off] = r
                    rgb[off + 1] = g
                    rgb[off + 2] = b
                idx += 1

    rgb_bytes = bytes(rgb)
    png_bytes = encode_rgb24_to_png(scr_w, scr_h, rgb_bytes)
    return DecodedFrame(
        width=scr_w,
        height=scr_h,
        rgb24=rgb_bytes,
        png_bytes=png_bytes,
        band_count=len(bands),
    )
