/**
 * PylotOS USB Display Mirror & Screenshot Decoder (`@@PYFB:` RLE-565 + Base64).
 *
 * Matches the zero-heap C encoder in `drivers/display/panel_mipi_spi.c`.
 * Exports `window.PylotFB` in the browser and `module.exports` in Node.js.
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) {
    module.exports = factory();
  } else {
    root.PylotFB = factory();
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const MAGIC = '@@PYFB:';

  function decodeBase64(b64) {
    if (typeof atob === 'function') {
      const bin = atob(b64);
      const out = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) {
        out[i] = bin.charCodeAt(i);
      }
      return out;
    }
    return new Uint8Array(Buffer.from(b64, 'base64'));
  }

  function rgb565ToRgba(px) {
    const r5 = (px >> 11) & 0x1f;
    const g6 = (px >> 5) & 0x3f;
    const b5 = px & 0x1f;
    return [
      (r5 << 3) | (r5 >> 2),
      (g6 << 2) | (g6 >> 4),
      (b5 << 3) | (b5 >> 2),
      255,
    ];
  }

  /**
   * Decode RLE-565 byte stream into an RGBA `Uint8ClampedArray` of length `w * h * 4`.
   * Control byte `hdr`:
   *   - `hdr & 0x80`: repeat `(hdr & 0x7F) + 1` copies of the next LE RGB565 pixel.
   *   - else: `hdr + 1` literal LE RGB565 pixels follow.
   */
  function decodeRle565ToRgba(rleBytes, width, height) {
    const totalPixels = width * height;
    const rgba = new Uint8ClampedArray(totalPixels * 4);
    let inPos = 0;
    let pxIdx = 0;
    const len = rleBytes.length;

    while (inPos < len && pxIdx < totalPixels) {
      const hdr = rleBytes[inPos++];
      if (hdr & 0x80) {
        const count = (hdr & 0x7f) + 1;
        if (inPos + 2 > len) break;
        const px = rleBytes[inPos] | (rleBytes[inPos + 1] << 8);
        inPos += 2;
        const r5 = (px >> 11) & 0x1f;
        const g6 = (px >> 5) & 0x3f;
        const b5 = px & 0x1f;
        const r = (r5 << 3) | (r5 >> 2);
        const g = (g6 << 2) | (g6 >> 4);
        const b = (b5 << 3) | (b5 >> 2);
        const end = Math.min(totalPixels, pxIdx + count);
        for (let p = pxIdx; p < end; p++) {
          const o = p * 4;
          rgba[o] = r;
          rgba[o + 1] = g;
          rgba[o + 2] = b;
          rgba[o + 3] = 255;
        }
        pxIdx = end;
      } else {
        const count = hdr + 1;
        const end = Math.min(totalPixels, pxIdx + count);
        for (let p = pxIdx; p < end; p++) {
          if (inPos + 2 > len) break;
          const px = rleBytes[inPos] | (rleBytes[inPos + 1] << 8);
          inPos += 2;
          const r5 = (px >> 11) & 0x1f;
          const g6 = (px >> 5) & 0x3f;
          const b5 = px & 0x1f;
          const o = p * 4;
          rgba[o] = (r5 << 3) | (r5 >> 2);
          rgba[o + 1] = (g6 << 2) | (g6 >> 4);
          rgba[o + 2] = (b5 << 3) | (b5 >> 2);
          rgba[o + 3] = 255;
        }
        pxIdx = end;
      }
    }
    return rgba;
  }

  /** Parse a single stripped `@@PYFB:...` packet line. */
  function parsePacketLine(line) {
    if (!line || !line.startsWith(MAGIC)) return null;
    const body = line.slice(MAGIC.length);
    const kind = body.charAt(0);
    if (kind === 'R') {
      const parts = body.split(',');
      if (parts.length < 8) return null;
      const scrW = parseInt(parts[1], 10);
      const scrH = parseInt(parts[2], 10);
      const x = parseInt(parts[3], 10);
      const y = parseInt(parts[4], 10);
      const w = parseInt(parts[5], 10);
      const h = parseInt(parts[6], 10);
      if (!(scrW > 0 && scrH > 0 && w > 0 && h > 0 && x >= 0 && y >= 0)) return null;
      const b64 = parts.slice(7).join(',').trim();
      const rle = decodeBase64(b64);
      return {
        type: 'R',
        scrW,
        scrH,
        x,
        y,
        w,
        h,
        rgba: decodeRle565ToRgba(rle, w, h),
      };
    }
    if (kind === 'F') {
      const parts = body.split(',');
      if (parts.length < 4) return null;
      const scrW = parseInt(parts[1], 10);
      const scrH = parseInt(parts[2], 10);
      const rgb565 = parseInt(parts[3], 16) & 0xffff;
      if (!(scrW > 0 && scrH > 0)) return null;
      return {
        type: 'F',
        scrW,
        scrH,
        rgb565,
        rgba: rgb565ToRgba(rgb565),
      };
    }
    if (kind === 'S') {
      const parts = body.split(',');
      if (parts.length < 3) return null;
      const scrW = parseInt(parts[1], 10);
      const scrH = parseInt(parts[2], 10);
      if (!(scrW > 0 && scrH > 0)) return null;
      return { type: 'S', scrW, scrH };
    }
    return null;
  }

  /**
   * Stateful chunk splitter that cleanly separates `@@PYFB:...` frame packets
   * from normal USB TTY terminal text with zero terminal spam and zero prompt latency.
   */
  function createStreamSplitter(onText, onPacket) {
    let buf = '';

    function findPartialMagicSuffix(s) {
      const maxLen = Math.min(s.length, MAGIC.length - 1);
      for (let len = maxLen; len >= 1; len--) {
        if (s.endsWith(MAGIC.slice(0, len))) {
          return s.length - len;
        }
      }
      return -1;
    }

    return {
      push(chunk) {
        if (!chunk) return;
        buf += chunk;

        let nlIdx;
        while ((nlIdx = buf.indexOf('\n')) !== -1) {
          let line = buf.slice(0, nlIdx);
          buf = buf.slice(nlIdx + 1);
          const cleanLine = line.endsWith('\r') ? line.slice(0, -1) : line;
          const mIdx = cleanLine.indexOf(MAGIC);
          if (mIdx !== -1) {
            if (mIdx > 0) {
              onText(cleanLine.slice(0, mIdx));
            }
            const pkt = parsePacketLine(cleanLine.slice(mIdx));
            if (pkt) {
              onPacket(pkt);
            }
          } else {
            onText(line + '\n');
          }
        }

        if (buf.length > 0) {
          const mIdx = buf.indexOf(MAGIC);
          if (mIdx !== -1) {
            if (mIdx > 0) {
              onText(buf.slice(0, mIdx));
              buf = buf.slice(mIdx);
            }
            return;
          }
          const suffixIdx = findPartialMagicSuffix(buf);
          if (suffixIdx !== -1) {
            if (suffixIdx > 0) {
              onText(buf.slice(0, suffixIdx));
              buf = buf.slice(suffixIdx);
            }
            return;
          }
          onText(buf);
          buf = '';
        }
      },
      reset() {
        buf = '';
      },
    };
  }

  return {
    MAGIC,
    decodeBase64,
    rgb565ToRgba,
    decodeRle565ToRgba,
    parsePacketLine,
    createStreamSplitter,
  };
});
