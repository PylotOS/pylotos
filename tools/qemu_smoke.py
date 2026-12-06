#!/usr/bin/env python3
"""Automated ESP32-S3 QEMU boot & POST smoke harness for PylotOS (`tools/qemu_smoke.py`).

Pads a compiled `*-full.bin` image into a power-of-2 virtual SPI flash image, boots
it under Espressif's `qemu-system-xtensa -machine esp32s3`, and verifies:
  1. ESP32-S3 ROM & ESP-IDF 2nd-stage bootloader start and load `ota_0 @ 0x20000`.
  2. Early C-HAL initialization (`hal_board_init`) completes cleanly.
  3. MicroPython / PylotOS boots with zero Guru Meditation / panic / abort loops.
  4. Interactive `pylot>` TTY / POST health milestones when UART0 REPL is attached.
"""

from __future__ import annotations

import argparse
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

PANIC_MARKERS = (
    "Guru Meditation Error",
    "abort() was called",
    "Core  0 panic'ed",
    "Core  1 panic'ed",
    "assert failed:",
    "Traceback (most recent call last):",
    "ImportError:",
)


@dataclass
class QemuSmokeResult:
    """Structured outcome of an ESP32-S3 QEMU boot smoke run."""

    ok: bool
    rom_booted: bool = False
    ota0_loaded: bool = False
    hal_initialized: bool = False
    prompt_seen: bool = False
    tty_responded: bool = False
    panicked: bool = False
    panic_line: str = ""
    elapsed_s: float = 0.0
    lines: list[str] = field(default_factory=list)


def prepare_virtual_flash(
    full_bin: Path,
    out_flash: Path,
    *,
    flash_size_mb: int = 8,
    flash_offset: int = 0,
) -> Path:
    """Embed `full_bin` at `flash_offset` inside a `flash_size_mb` MiB `0xFF`-filled raw image."""
    if not full_bin.is_file():
        raise FileNotFoundError(f"Full firmware binary not found: {full_bin}")
    total_bytes = int(flash_size_mb) * 1024 * 1024
    raw = full_bin.read_bytes()
    if flash_offset < 0 or flash_offset + len(raw) > total_bytes:
        raise ValueError(
            f"Image ({len(raw)} B @ 0x{flash_offset:X}) exceeds {flash_size_mb} MiB virtual flash"
        )
    buf = bytearray(b"\xff") * total_bytes
    buf[flash_offset : flash_offset + len(raw)] = raw
    out_flash.parent.mkdir(parents=True, exist_ok=True)
    out_flash.write_bytes(buf)
    return out_flash


def prepare_virtual_efuse(out_efuse: Path) -> Path:
    """Create a 1024-byte ESP32-S3 virtual eFuse image with factory ADC calib v1 & MAC.

    Real ESP32-S3 silicon ships with ``BLK_VERSION_MAJOR=1`` burned into BLOCK2
    (``EFUSE_RD_SYS_PART1_DATA4_REG`` = ``0x6C``, offset ``0x40`` from ``0x2C``).
    With an all-zero eFuse file, ESP-IDF's early ``adc2_init_code_calibration()``
    constructor falls back to self-calibration and spins on SAR ADC hardware flags
    that QEMU does not emulate. Supplying factory eFuse bits boots stock production
    firmware unmodified.
    """
    buf = bytearray(1024)
    # BLOCK1 (0x18..0x1D): locally-administered unicast MAC 02:50:59:4C:4F:54 ("02:PYLOT")
    buf[0x18:0x1E] = bytes((0x54, 0x4F, 0x4C, 0x59, 0x50, 0x02))
    # BLOCK2 bit 128..129 (0x30 + 16 = 0x40): BLK_VERSION_MAJOR = 1 (ADC calib V1)
    buf[0x40] = 0x01
    out_efuse.parent.mkdir(parents=True, exist_ok=True)
    out_efuse.write_bytes(buf)
    return out_efuse


def analyze_boot_log(lines: list[str]) -> QemuSmokeResult:
    """Evaluate captured ESP32-S3 QEMU UART lines against PylotOS boot milestones."""
    res = QemuSmokeResult(ok=False, lines=list(lines))
    for line in lines:
        low = line.lower()
        for pm in PANIC_MARKERS:
            if pm.lower() in low:
                res.panicked = True
                res.panic_line = line
        if "esp-rom:esp32s3" in low or "esp-idf v5." in low or "boot: chip revision" in low:
            res.rom_booted = True
        if "loaded app from partition at offset 0x20000" in low or "offset 0x20000" in low:
            res.ota0_loaded = True
        if "early hal init done" in low or "booting m5stack" in low or "pylotos" in low:
            res.hal_initialized = True
        if "pylot>" in line:
            res.prompt_seen = True
        if (
            "board:" in low
            or "heap:" in low
            or "pylotos " in low
            or "post" in low
            or "confirmed" in low
        ) and res.prompt_seen:
            res.tty_responded = True

    # Core boot pass gate: bootloader -> ota_0 @ 0x20000 -> C-HAL init -> zero panics
    res.ok = (not res.panicked) and res.rom_booted and res.ota0_loaded and res.hal_initialized
    return res


def run_qemu_smoke(
    full_bin: Path,
    *,
    flash_size_mb: int = 8,
    flash_offset: int = 0,
    timeout_s: float = 30.0,
    qemu_bin: str = "qemu-system-xtensa",
    require_prompt: bool = False,
) -> QemuSmokeResult:
    """Boot `full_bin` inside `qemu-system-xtensa -machine esp32s3` and verify milestones."""
    resolved_qemu = shutil.which(qemu_bin)
    if not resolved_qemu:
        raise FileNotFoundError(
            f"{qemu_bin!r} not found on PATH (install with `idf_tools.py install qemu-xtensa`)"
        )

    with tempfile.TemporaryDirectory(prefix="pylotos-qemu-") as tmp:
        flash_img = prepare_virtual_flash(
            full_bin,
            Path(tmp) / "flash.bin",
            flash_size_mb=flash_size_mb,
            flash_offset=flash_offset,
        )
        efuse_img = prepare_virtual_efuse(Path(tmp) / "efuse.bin")
        cmd = [
            resolved_qemu,
            "-display",
            "none",
            "-monitor",
            "none",
            "-machine",
            "esp32s3",
            "-drive",
            f"file={flash_img},if=mtd,format=raw",
            "-drive",
            f"file={efuse_img},if=none,format=raw,id=efuse",
            "-global",
            "driver=nvram.esp32s3.efuse,property=drive,value=efuse",
            "-global",
            "driver=timer.esp32s3.timg,property=wdt_disable,value=true",
            "-no-reboot",
            "-serial",
            "stdio",
        ]
        print(f"[pylotos-qemu] $ {' '.join(cmd)}", flush=True)
        t0 = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        line_q: queue.Queue[str | None] = queue.Queue()

        def _reader() -> None:
            assert proc.stdout is not None
            buf = bytearray()
            while True:
                ch = proc.stdout.read(1)
                if not ch:
                    if buf:
                        line_q.put(buf.decode("utf-8", "replace"))
                    line_q.put(None)
                    return
                buf.extend(ch)
                if ch == b"\n" or buf.endswith(b"pylot> "):
                    line_q.put(buf.decode("utf-8", "replace").rstrip("\r\n"))
                    buf.clear()

        rt = threading.Thread(target=_reader, daemon=True)
        rt.start()

        lines: list[str] = []
        sent_status = False
        hal_seen_at: float | None = None

        try:
            while time.monotonic() - t0 < timeout_s:
                try:
                    item = line_q.get(timeout=0.25)
                except queue.Empty:
                    if proc.poll() is not None:
                        break
                    # If HAL initialized cleanly and we've waited 8s post-HAL without crash, check exit
                    if hal_seen_at is not None and not require_prompt and (time.monotonic() - hal_seen_at) >= 8.0:
                        break
                    continue

                if item is None:
                    break
                lines.append(item)
                print(f"[qemu-uart] {item}", flush=True)

                cur = analyze_boot_log(lines)
                if cur.panicked:
                    break
                if cur.hal_initialized and hal_seen_at is None:
                    hal_seen_at = time.monotonic()
                if cur.prompt_seen and not sent_status and proc.stdin is not None:
                    sent_status = True
                    try:
                        proc.stdin.write(b"status\r\n")
                        proc.stdin.flush()
                    except OSError:
                        pass
                if cur.tty_responded:
                    break
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)

        res = analyze_boot_log(lines)
        res.elapsed_s = round(time.monotonic() - t0, 2)
        if require_prompt and not res.prompt_seen:
            res.ok = False
        return res


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Boot a PylotOS ESP32-S3 full.bin in QEMU.")
    parser.add_argument("full_bin", type=Path, help="Path to pylotos-*-full.bin image")
    parser.add_argument("--flash-mb", type=int, default=8, help="Virtual flash size in MiB (default 8)")
    parser.add_argument("--offset", type=lambda s: int(s, 0), default=0, help="Flash image offset (default 0x0)")
    parser.add_argument("--timeout", type=float, default=35.0, help="Max QEMU runtime in seconds")
    parser.add_argument("--qemu-bin", default=os.environ.get("QEMU_XTENSA", "qemu-system-xtensa"))
    parser.add_argument("--require-prompt", action="store_true", help="Fail if `pylot>` prompt is not seen")
    args = parser.parse_args(argv)

    res = run_qemu_smoke(
        args.full_bin,
        flash_size_mb=args.flash_mb,
        flash_offset=args.offset,
        timeout_s=args.timeout,
        qemu_bin=args.qemu_bin,
        require_prompt=args.require_prompt,
    )
    print(
        f"[pylotos-qemu] Summary ({res.elapsed_s}s): "
        f"rom={res.rom_booted} ota0={res.ota0_loaded} hal={res.hal_initialized} "
        f"prompt={res.prompt_seen} tty={res.tty_responded} panic={res.panicked}"
    )
    if not res.ok:
        if res.panicked:
            print(f"[pylotos-qemu] FAIL: panic detected: {res.panic_line}", file=sys.stderr)
        else:
            print("[pylotos-qemu] FAIL: required boot milestones not reached", file=sys.stderr)
        return 1
    print("[pylotos-qemu] PASS: ESP32-S3 virtual flash boot verified!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
