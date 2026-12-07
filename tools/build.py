#!/usr/bin/env python3
"""Cross-platform firmware build and packaging CLI for PylotOS (`asym-v1`).

Invokes ESP-IDF (`idf.py`) out-of-tree against the unmodified `micropython/`
submodule and the pure-C `recovery/` firmware project, producing:

1. `dist/recovery/recovery-<chip>.bin`: Ultra-minimal board-agnostic Hybrid
   Pull/Push Recovery firmware (`<= 736 KiB` CI gate) embedded into `ota_1`.
2. `dist/<board>/pylotos-<board>-<version>-ota.bin`: Application-only image
   (`micropython.bin`) flashed into `ota_0` by Recovery during OTA updates.
3. `dist/<board>/pylotos-<board>-<version>-full.bin`: Merged flash image
   (bootloader + partition table + `ota_data_initial` + `ota_0` app + `ota_1`
   Recovery at dynamically parsed CSV offsets) for USB / Web Flasher installs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path

_TOOLS_DIR = Path(__file__).resolve().parent
if str(_TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(_TOOLS_DIR))

from calver import read_repo_version, validate_project_ver  # noqa: E402
from module_tui import run_interactive_tui  # noqa: E402
from modules_registry import (  # noqa: E402
    BUILD_PROFILES,
    extract_firmware_meta,
    format_modules_table,
    load_build_config,
    render_cmake_fragment,
    render_frozen_manifest,
    render_fw_meta_header,
    resolve_modules,
    save_build_config,
    write_if_changed,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
MPY_DIR = REPO_ROOT / "micropython"
ESP32_PORT_DIR = MPY_DIR / "ports" / "esp32"
BOARDS_DIR = REPO_ROOT / "boards"
RECOVERY_DIR = REPO_ROOT / "recovery"
CMODULES_CMAKE = REPO_ROOT / "cmodules" / "micropython.cmake"
KERNEL_MANIFEST = REPO_ROOT / "kernel" / "manifest.py"
KERNEL_MANIFEST_4MB = REPO_ROOT / "kernel" / "manifest_4mb.py"
DIST_DIR = REPO_ROOT / "dist"

SUPPORTED_RECOVERY_CHIPS = ("esp32", "esp32s3", "esp32c3", "esp32c6")
RECOVERY_MAX_BYTES = 0xB8000  # 736 KiB hard CI gate inside 768 KiB (0xC0000) ota_1
APP_HEADROOM_BYTES = 0x8000   # 32 KiB minimum safety headroom inside ota_0
ESP_IMAGE_MAGIC = 0xE9
ESP_APP_DESC_MAGIC = 0xABCD5432


def sha256_file(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of a file using 64 KiB chunks."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_board_meta(board: str) -> dict:
    """Load and parse `boards/<board>/board.json`."""
    meta_path = BOARDS_DIR / board / "board.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Board metadata not found: {meta_path}")
    return json.loads(meta_path.read_text(encoding="utf-8"))


def parse_partition_table(csv_path: Path) -> dict[str, dict[str, int | str]]:
    """Parse an ESP-IDF partition CSV into a dict keyed by partition name.

    Offsets and sizes are read dynamically from the CSV so build packaging never
    hardcodes flash addresses.
    """
    if not csv_path.is_file():
        raise FileNotFoundError(f"Partition CSV not found: {csv_path}")
    out: dict[str, dict[str, int | str]] = {}
    for raw in csv_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            raise ValueError(f"Malformed partition row in {csv_path}: {raw!r}")
        out[parts[0]] = {
            "name": parts[0],
            "type": parts[1],
            "subtype": parts[2],
            "offset": int(parts[3], 0),
            "size": int(parts[4], 0),
            "flags": parts[5] if len(parts) > 5 else "",
        }
    return out


def verify_esp_app_header(data: bytes, label: str) -> None:
    """Assert that `data` starts with valid ESP32 image (`0xE9`) + app desc (`0xABCD5432`)."""
    if len(data) < 36:
        raise ValueError(f"{label}: image shorter than 36 bytes")
    if data[0] != ESP_IMAGE_MAGIC:
        raise ValueError(f"{label}: expected 0xE9 magic, got 0x{data[0]:02X}")
    app_magic = struct.unpack_from("<I", data, 32)[0]
    if app_magic != ESP_APP_DESC_MAGIC:
        raise ValueError(
            f"{label}: expected app desc magic 0x{ESP_APP_DESC_MAGIC:08X}, got 0x{app_magic:08X}"
        )


def verify_full_bin_slots(
    full_bin: Path, flash_offset: int, ota0_off: int, ota1_off: int
) -> None:
    """Verify `*-full.bin` contains valid ESP32 app headers at both `ota_0` and `ota_1`."""
    raw = full_bin.read_bytes()
    for slot_name, abs_off in (("ota_0", ota0_off), ("ota_1", ota1_off)):
        rel = abs_off - flash_offset
        if rel < 0 or rel + 36 > len(raw):
            raise ValueError(
                f"{full_bin.name}: {slot_name} offset 0x{abs_off:X} (rel 0x{rel:X}) out of range"
            )
        verify_esp_app_header(raw[rel : rel + 36], f"{full_bin.name}@{slot_name}(0x{abs_off:X})")


def run(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    """Execute a subprocess command with clear logging and strict error propagation."""
    print(f"[pylotos-build] $ {' '.join(cmd)}")
    subprocess.run(cmd, cwd=cwd, env=env, check=True)


def ensure_mpy_cross(jobs: int) -> None:
    """Compile MicroPython's host bytecode compiler (`mpy-cross`) if not already built."""
    mpy_cross_bin = MPY_DIR / "mpy-cross" / "build" / "mpy-cross"
    if os.name == "nt":
        mpy_cross_bin = mpy_cross_bin.with_suffix(".exe")
    if not mpy_cross_bin.is_file():
        make_bin = shutil.which("make") or shutil.which("mingw32-make")
        if make_bin is None:
            raise RuntimeError(
                "GNU 'make' was not found on PATH (required to build micropython/mpy-cross).\n"
                "Recommended ways to build PylotOS firmware on Windows:\n"
                "  1. Run 'PylotOS: Setup / Auto-Install Local Firmware Toolchain' in your IDE\n"
                "  2. Docker (zero local toolchain): python tools/build.py --docker --board <board>\n"
                "  3. WSL2 Ubuntu with ESP-IDF v5.5.6 activated"
            )
        run([make_bin, "-C", str(MPY_DIR / "mpy-cross"), f"-j{jobs}"])


def run_in_docker(raw_argv: list[str], image: str = "espressif/idf:v5.5.6") -> int:
    """Re-invoke `tools/build.py` inside the pinned Espressif ESP-IDF Docker container."""
    if shutil.which("docker") is None:
        raise RuntimeError(
            "Docker CLI was not found on PATH. Install Docker Desktop or use GitHub Actions Cloud Build."
        )
    forwarded = [a for a in raw_argv if a != "--docker"]
    cmd = [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{REPO_ROOT.resolve()}:/work",
        "-w",
        "/work",
        image,
        "bash",
        "-lc",
        "git config --global --add safe.directory '*' && python3 tools/build.py "
        + " ".join(forwarded),
    ]
    print(f"[pylotos-build] $ {' '.join(cmd)}")
    return subprocess.call(cmd)


SUPPORTED_SECURITY_PROFILES = ("hmac_nvs", "prod", "virtual_efuse", "tee_c6")


def build_recovery(
    chip: str,
    version: str,
    clean: bool = False,
    security_profile: str | None = None,
    filename_tag: str | None = None,
) -> Path:
    """Compile a SoC-specific ultra-minimal pure-C Recovery binary (`<= 736 KiB`).

    Args:
        chip: Espressif target (`esp32`, `esp32s3`, `esp32c3`, `esp32c6`).
        version: Semantic version string embedded into `PROJECT_VER`.
        clean: If True, remove `build/recovery/<chip>` before building.
        security_profile: Optional opt-in profile (`hmac_nvs`, `virtual_efuse`, etc.)
            mirrored into Recovery so NVS encryption stays synchronized with `ota_0`.

    Returns:
        Path to `dist/recovery/recovery-<chip>.bin`.
    """
    if chip not in SUPPORTED_RECOVERY_CHIPS:
        raise ValueError(f"Unsupported recovery chip: {chip!r}")

    build_dir = REPO_ROOT / "build" / "recovery" / chip
    if clean and build_dir.exists():
        shutil.rmtree(build_dir)

    sdk_list = ["sdkconfig.defaults", f"sdkconfig.defaults.{chip}"]
    if security_profile in ("hmac_nvs", "virtual_efuse", "prod"):
        sec_path = (BOARDS_DIR / "common" / f"sdkconfig.security_{security_profile}").resolve()
        if sec_path.is_file():
            sdk_list.append(str(sec_path))
    sdk_defaults = ";".join(sdk_list)

    idf_cmd = [
        "idf.py",
        "-C",
        str(RECOVERY_DIR),
        "-B",
        str(build_dir),
        f"-DIDF_TARGET={chip}",
        f"-DSDKCONFIG_DEFAULTS={sdk_defaults}",
        f"-DPYLOTOS_VERSION={version}",
        "build",
    ]
    run(idf_cmd)

    src_bin = build_dir / "pylotos_recovery.bin"
    if not src_bin.is_file():
        raise FileNotFoundError(f"Expected recovery binary missing: {src_bin}")

    size = src_bin.stat().st_size
    verify_esp_app_header(src_bin.read_bytes()[:36], f"recovery-{chip}.bin")
    if size > RECOVERY_MAX_BYTES:
        raise RuntimeError(
            f"recovery-{chip}.bin ({size:,} B) exceeds CI hard limit "
            f"({RECOVERY_MAX_BYTES:,} B / 736 KiB)"
        )

    out_dir = DIST_DIR / "recovery"
    out_dir.mkdir(parents=True, exist_ok=True)
    bin_name = f"recovery-{chip}-{filename_tag}.bin" if filename_tag else f"recovery-{chip}.bin"
    dst_bin = out_dir / bin_name
    shutil.copy2(src_bin, dst_bin)
    if filename_tag:
        shutil.copy2(src_bin, out_dir / f"recovery-{chip}.bin")

    meta = {
        "chip": chip,
        "version": version,
        "bin": bin_name,
        "size": size,
        "sha256": sha256_file(dst_bin),
        "max_size": RECOVERY_MAX_BYTES,
    }
    (out_dir / f"recovery-{chip}.json").write_text(
        json.dumps(meta, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"[pylotos-build] Packaged Recovery {chip}: {bin_name} "
        f"({size:,} / {RECOVERY_MAX_BYTES:,} B, sha256={meta['sha256'][:16]}...)"
    )
    return dst_bin


def build_board(
    board: str,
    version: str,
    jobs: int,
    clean: bool = False,
    recovery_bin: Path | None = None,
    security_profile: str | None = None,
    debug_sanitizers: bool = False,
    enable_lvgl: bool = False,
    usb_mode: str = "jtag",
    wireless_profile: str | None = None,
    enable_ulp: bool = False,
    enable_modem: bool = False,
    enable_can: bool = False,
    enable_rs485: bool = False,
    enable_edge_ai: bool = False,
    enable_w5500: bool = False,
    enable_rmii: bool = False,
    enable_wireguard: bool = False,
    profile: str = "default",
    modules: str | list[str] | None = None,
    filename_tag: str | None = None,
) -> Path:
    """Compile and package `asym-v1` OTA + merged FULL firmware binaries for a single board."""
    meta = load_board_meta(board)
    chip = meta["chip"]
    part_csv = REPO_ROOT / meta["partition_table"]
    parts = parse_partition_table(part_csv)
    ota0_off = int(parts["ota_0"]["offset"])
    ota0_size = int(parts["ota_0"]["size"])
    ota1_off = int(parts["ota_1"]["offset"])
    ota1_size = int(parts["ota_1"]["size"])
    flash_offset = int(meta["flash_offset"], 0)

    resolved = resolve_modules(
        meta,
        profile=profile,
        module_specs=modules,
        legacy_flags={
            "enable_lvgl": enable_lvgl,
            "usb_mode": usb_mode,
            "wireless_profile": wireless_profile,
            "enable_ulp": enable_ulp,
            "enable_modem": enable_modem,
            "enable_can": enable_can,
            "enable_rs485": enable_rs485,
            "enable_edge_ai": enable_edge_ai,
            "enable_w5500": enable_w5500,
            "enable_rmii": enable_rmii,
            "enable_wireguard": enable_wireguard,
        },
        ota0_size=ota0_size,
        app_headroom_bytes=APP_HEADROOM_BYTES,
    )

    board_dir = BOARDS_DIR / board
    is_canonical_default = resolved.variant_slug == "default"
    build_dir = (
        REPO_ROOT / "build" / board
        if is_canonical_default
        else REPO_ROOT / "build" / f"{board}__{resolved.variant_slug}"
    )

    if clean and build_dir.exists():
        shutil.rmtree(build_dir)

    ensure_mpy_cross(jobs)

    # Generate incremental-build-safe module CMake fragment, fw meta header, and frozen manifest
    modules_cmake_path = build_dir / "pylotos_modules.cmake"
    fw_meta_hdr_path = build_dir / "pylotos_fw_meta.h"
    manifest_gen_path = build_dir / "manifest.generated.py"
    write_if_changed(modules_cmake_path, render_cmake_fragment(resolved, meta, version))
    write_if_changed(fw_meta_hdr_path, render_fw_meta_header(resolved, version))
    write_if_changed(manifest_gen_path, render_frozen_manifest(resolved, REPO_ROOT))

    print(
        f"[pylotos-build] Board={board} Profile={resolved.profile} "
        f"Variant={resolved.variant_slug} Modules={len(resolved.enabled_modules)} "
        f"Est={resolved.estimated_ota_bytes:,}/{resolved.ota0_limit:,} B"
    )
    for warn_msg in resolved.warnings:
        print(f"[pylotos-build] WARNING: {warn_msg}")

    # Locate or build the SoC-specific Recovery binary for `ota_1`
    rec_path = recovery_bin or (DIST_DIR / "recovery" / f"recovery-{chip}.bin")
    rec_json_path = DIST_DIR / "recovery" / f"recovery-{chip}.json"
    if not rec_path.is_file() and rec_json_path.is_file():
        rec_meta = json.loads(rec_json_path.read_text(encoding="utf-8"))
        cand = DIST_DIR / "recovery" / str(rec_meta.get("bin", ""))
        if cand.is_file():
            rec_path = cand
    if not rec_path.is_file():
        rec_path = build_recovery(
            chip=chip,
            version=version,
            clean=False,
            security_profile=security_profile,
            filename_tag=filename_tag,
        )
    rec_size = rec_path.stat().st_size
    if rec_size > min(RECOVERY_MAX_BYTES, ota1_size):
        raise RuntimeError(
            f"Recovery {rec_path} ({rec_size:,} B) exceeds ota_1/CI limit "
            f"({min(RECOVERY_MAX_BYTES, ota1_size):,} B)"
        )

    idf_cmd = [
        "idf.py",
        "-C",
        str(ESP32_PORT_DIR),
        "-B",
        str(build_dir),
        f"-DMICROPY_BOARD={board}",
        f"-DMICROPY_BOARD_DIR={board_dir}",
        f"-DUSER_C_MODULES={CMODULES_CMAKE}",
        f"-DMICROPY_FROZEN_MANIFEST={manifest_gen_path}",
        f"-DPYLOTOS_MODULES_CMAKE={modules_cmake_path}",
        f"-DPYLOTOS_VERSION={version}",
    ]
    if security_profile:
        idf_cmd.append(f"-DPYLOTOS_SECURITY_PROFILE={security_profile}")
    if debug_sanitizers:
        idf_cmd.append("-DPYLOTOS_DEBUG_SANITIZERS=ON")
    if resolved.has("lvgl") or enable_lvgl:
        idf_cmd.append("-DPYLOTOS_ENABLE_LVGL=ON")
    if usb_mode and usb_mode != "jtag":
        idf_cmd.append(f"-DPYLOTOS_USB_MODE={usb_mode}")
    if wireless_profile:
        idf_cmd.append(f"-DPYLOTOS_WIRELESS_PROFILE={wireless_profile}")
    elif resolved.has("ieee802154"):
        idf_cmd.append("-DPYLOTOS_WIRELESS_PROFILE=802154")
    if resolved.has("ulp") or enable_ulp:
        idf_cmd.append("-DPYLOTOS_ENABLE_ULP=ON")
    if resolved.has("modem_ppp") or enable_modem:
        idf_cmd.append("-DPYLOTOS_ENABLE_MODEM=ON")
    if resolved.has("can") or enable_can:
        idf_cmd.append("-DPYLOTOS_ENABLE_CAN=ON")
    if resolved.has("rs485") or enable_rs485:
        idf_cmd.append("-DPYLOTOS_ENABLE_RS485=ON")
    if resolved.has("edge_ai") or enable_edge_ai:
        idf_cmd.append("-DPYLOTOS_ENABLE_EDGE_AI=ON")
    if resolved.has("eth_w5500") or enable_w5500:
        idf_cmd.append("-DPYLOTOS_ENABLE_W5500=ON")
    if resolved.has("eth_rmii") or enable_rmii:
        idf_cmd.append("-DPYLOTOS_ENABLE_RMII=ON")
    if resolved.has("wireguard") or enable_wireguard:
        idf_cmd.append("-DPYLOTOS_ENABLE_WIREGUARD=ON")
    if resolved.has("camera"):
        idf_cmd.append("-DPYLOTOS_ENABLE_CAMERA=ON")
    idf_cmd.append("build")
    run(idf_cmd)

    out_dir = DIST_DIR / board
    out_dir.mkdir(parents=True, exist_ok=True)

    ota_src = build_dir / "micropython.bin"
    if not ota_src.is_file():
        raise FileNotFoundError(f"Expected OTA app image missing: {ota_src}")

    ota_bytes = ota_src.read_bytes()
    ota_size = len(ota_bytes)
    app_limit = ota0_size - APP_HEADROOM_BYTES
    if ota_size > app_limit:
        raise RuntimeError(
            f"{board} ota.bin ({ota_size:,} B) exceeds ota_0 CI limit "
            f"({app_limit:,} B; slot={ota0_size:,} B)"
        )
    verify_esp_app_header(ota_bytes[:36], f"{board}-ota.bin")
    embedded_meta = extract_firmware_meta(ota_bytes)
    if embedded_meta is None:
        print("[pylotos-build] WARNING: @@PYLOT_FW_META_V1 marker not found in compiled binary")
    elif embedded_meta.get("board_id") != board:
        raise RuntimeError(
            f"Embedded firmware metadata board_id mismatch: {embedded_meta.get('board_id')!r} != {board!r}"
        )

    name_ver = filename_tag or version
    if is_canonical_default:
        ota_name = f"pylotos-{board}-{name_ver}-ota.bin"
        full_name = f"pylotos-{board}-{name_ver}-full.bin"
        artifact_path = out_dir / "artifact.json"
    else:
        ota_name = f"pylotos-{board}-{resolved.variant_slug}-{name_ver}-ota.bin"
        full_name = f"pylotos-{board}-{resolved.variant_slug}-{name_ver}-full.bin"
        artifact_path = out_dir / f"artifact-{resolved.variant_slug}.json"
    ota_dst = out_dir / ota_name
    full_dst = out_dir / full_name
    shutil.copy2(ota_src, ota_dst)

    # Always merge via esptool using ESP-IDF's `flash_args` + dynamic CSV `ota_1` Recovery offset.
    flash_args = build_dir / "flash_args"
    if not flash_args.is_file():
        raise FileNotFoundError(f"Expected ESP-IDF flash_args missing: {flash_args}")

    merge_args = flash_args.read_text(encoding="utf-8").split()
    merge_args.extend([f"0x{ota1_off:x}", str(rec_path.resolve())])
    merge_cmd = [
        sys.executable,
        "-m",
        "esptool",
        "--chip",
        chip,
        "merge_bin",
        "-o",
        str(full_dst),
    ]
    if flash_offset:
        merge_cmd.extend(["--target-offset", f"0x{flash_offset:x}"])
    merge_cmd.extend(merge_args)
    run(merge_cmd, cwd=build_dir)
    verify_full_bin_slots(full_dst, flash_offset, ota0_off, ota1_off)

    artifact_meta = {
        "board_id": board,
        "chip": chip,
        "version": version,
        "ota_schema": "asym-v1",
        "build_profile": resolved.profile,
        "variant": resolved.variant_slug,
        "modules": list(resolved.enabled_modules),
        "min_kernel_version": meta.get("min_kernel_version", "0.1.0"),
        "min_ota0_size": ota0_size,
        "ota_0_offset": f"0x{ota0_off:X}",
        "ota_1_offset": f"0x{ota1_off:X}",
        "ota_bin": ota_name,
        "ota_size": ota_dst.stat().st_size,
        "ota_sha256": sha256_file(ota_dst),
        "full_bin": full_name,
        "full_size": full_dst.stat().st_size,
        "full_sha256": sha256_file(full_dst),
        "recovery_bin": rec_path.name,
        "recovery_sha256": sha256_file(rec_path),
    }
    artifact_path.write_text(json.dumps(artifact_meta, indent=2) + "\n", encoding="utf-8")
    print(f"[pylotos-build] Packaged {board} ({resolved.variant_slug}, asym-v1) -> {out_dir}")
    print(
        f"  OTA : {ota_name} ({artifact_meta['ota_size']:,} / {app_limit:,} B, "
        f"sha256={artifact_meta['ota_sha256'][:16]}...)"
    )
    print(f"  FULL: {full_name} ({artifact_meta['full_size']:,} B, includes {rec_path.name}@0x{ota1_off:X})")
    return out_dir


def default_dev_version() -> str:
    """Return the CalVer version from root `VERSION` (expanding `.dev0` -> `.devYYYYMMDD`)."""
    if (REPO_ROOT / "VERSION").is_file():
        return read_repo_version(REPO_ROOT)
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if sha:
            return f"0.1.0-dev.{sha}"
    except (OSError, subprocess.SubprocessError):
        pass
    return "0.1.0-dev"


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `python3 tools/build.py`."""
    parser = argparse.ArgumentParser(description="Build PylotOS asym-v1 firmware or Recovery.")
    parser.add_argument(
        "--board", default=None, help="Board ID under boards/ (e.g., m5stack_core2)"
    )
    parser.add_argument(
        "--build-recovery",
        default=None,
        choices=[*SUPPORTED_RECOVERY_CHIPS, "all"],
        help="Build SoC-specific pure-C Recovery binary (or 'all' 4 SoCs)",
    )
    parser.add_argument(
        "--recovery-bin",
        type=Path,
        default=None,
        help="Optional prebuilt recovery-<chip>.bin path to embed into full.bin",
    )
    parser.add_argument(
        "--security-profile",
        default=None,
        choices=list(SUPPORTED_SECURITY_PROFILES),
        help="Optional hardware security sdkconfig overlay (hmac_nvs, prod, virtual_efuse, tee_c6)",
    )
    parser.add_argument(
        "--debug-sanitizers",
        action="store_true",
        help="Enable heap poisoning, stack smashing protection, GDB stub, and JTAG tracing",
    )
    parser.add_argument(
        "--enable-lvgl",
        action="store_true",
        help="Enable opt-in LVGL C-HAL profile (requires >= 4 MiB PSRAM display board)",
    )
    parser.add_argument(
        "--usb-mode",
        default="jtag",
        choices=["jtag", "cdc_msc_hid", "host", "ncm"],
        help="ESP32-S3 USB OTG mode (default: jtag; cdc_msc_hid, host, or ncm require esp32s3)",
    )
    parser.add_argument(
        "--wireless-profile",
        default=None,
        choices=["802154", "thread", "zigbee"],
        help="Opt-in ESP32-C6 IEEE 802.15.4 / Thread / Zigbee profile",
    )
    parser.add_argument(
        "--enable-ulp",
        action="store_true",
        help="Enable ULP-RISC-V (S3) or LP-Core (C6) coprocessor profile",
    )
    parser.add_argument(
        "--enable-modem",
        action="store_true",
        help="Enable Cellular esp_modem + lwIP PPPoS profile",
    )
    parser.add_argument(
        "--enable-can",
        action="store_true",
        help="Enable Industrial CAN 2.0A/B (TWAI) C HAL driver",
    )
    parser.add_argument(
        "--enable-rs485",
        action="store_true",
        help="Enable hardware DE/RE half-duplex RS-485 UART driver (opt-in on 4 MiB C3/C6)",
    )
    parser.add_argument(
        "--enable-edge-ai",
        action="store_true",
        help="Enable ESP32-S3 Edge AI / INT8 SIMD profile (ulab/ESP-NN/DL/SR; >= 8 MiB flash)",
    )
    parser.add_argument(
        "--enable-w5500",
        action="store_true",
        help="Enable W5500 SPI Ethernet driver",
    )
    parser.add_argument(
        "--enable-rmii",
        action="store_true",
        help="Enable Classic ESP32 native RMII EMAC Ethernet profile (LAN8720 / IP101)",
    )
    parser.add_argument(
        "--enable-wireguard",
        action="store_true",
        help="Enable WireGuard VPN (Curve25519 + ChaCha20-Poly1305) profile",
    )
    parser.add_argument(
        "--profile",
        default="default",
        choices=list(BUILD_PROFILES.keys()),
        help="Named firmware module preset (default, minimal, vision_camera, headless_iot, industrial, full)",
    )
    parser.add_argument(
        "--modules",
        default=None,
        help="Module selection: '+camera,-nfc,-sshd' delta on --profile OR explicit comma list",
    )
    parser.add_argument(
        "--build-config",
        type=Path,
        default=None,
        help="Load board/profile/modules from a saved .json or .toml build config",
    )
    parser.add_argument(
        "--save-config",
        type=Path,
        default=None,
        help="Save resolved board/profile/modules configuration to .json or .toml",
    )
    parser.add_argument(
        "--list-modules",
        action="store_true",
        help="Print resolved module table and estimated ota_0 size without compiling",
    )
    parser.add_argument(
        "-i",
        "--configure",
        action="store_true",
        help="Launch interactive terminal module configurator (menuconfig-style)",
    )
    parser.add_argument(
        "--version",
        default=None,
        help="CalVer/SemVer version string (defaults to VERSION file)",
    )
    parser.add_argument(
        "--filename-tag",
        default=None,
        help="Optional commit-stamped asset filename slug (e.g. 'devel-a1b2c3d' or 'feat--ota-a1b2c3d')",
    )
    parser.add_argument(
        "-j", "--jobs", type=int, default=os.cpu_count() or 4, help="Parallel build jobs"
    )
    parser.add_argument("--clean", action="store_true", help="Clean build directory before building")
    parser.add_argument(
        "--docker",
        action="store_true",
        help="Run the build inside the pinned espressif/idf:v5.5.6 Docker container (recommended on Windows)",
    )
    args = parser.parse_args(argv)

    if args.docker:
        return run_in_docker(list(argv) if argv is not None else sys.argv[1:])

    # Apply saved build config if specified (CLI flags take precedence where explicitly passed)
    cfg_modules: str | list[str] | None = args.modules
    if args.build_config is not None:
        bcfg = load_build_config(args.build_config)
        if not args.board and bcfg.get("board"):
            args.board = str(bcfg["board"])
        if args.profile == "default" and bcfg.get("profile"):
            args.profile = str(bcfg["profile"])
        if cfg_modules is None and bcfg.get("modules") is not None:
            cfg_modules = bcfg["modules"]

    if args.configure and not args.board:
        boards = sorted(p.parent.name for p in BOARDS_DIR.glob("*/board.json"))
        print("Available boards:")
        for idx, bname in enumerate(boards, start=1):
            print(f"  {idx:2d}. {bname}")
        raw_choice = input("Select board number or ID [m5stack_atoms3r]: ").strip()
        if not raw_choice:
            args.board = "m5stack_atoms3r"
        elif raw_choice.isdigit() and 1 <= int(raw_choice) <= len(boards):
            args.board = boards[int(raw_choice) - 1]
        else:
            args.board = raw_choice

    if not args.board and not args.build_recovery:
        parser.error("Specify --board <board_id> and/or --build-recovery <chip|all>")

    legacy_flags = {
        "enable_lvgl": args.enable_lvgl,
        "usb_mode": args.usb_mode,
        "wireless_profile": args.wireless_profile,
        "enable_ulp": args.enable_ulp,
        "enable_modem": args.enable_modem,
        "enable_can": args.enable_can,
        "enable_rs485": args.enable_rs485,
        "enable_edge_ai": args.enable_edge_ai,
        "enable_w5500": args.enable_w5500,
        "enable_rmii": args.enable_rmii,
        "enable_wireguard": args.enable_wireguard,
    }

    if args.configure:
        meta = load_board_meta(args.board)
        parts = parse_partition_table(REPO_ROOT / meta["partition_table"])
        ota0_size = int(parts["ota_0"]["size"])
        action, tui_state = run_interactive_tui(
            board_meta=meta,
            ota0_size=ota0_size,
            initial_profile=args.profile,
            initial_modules=cfg_modules,
            save_default=args.save_config,
        )
        if action != "build":
            return 0
        tui_res = tui_state.resolved()
        args.profile = tui_res.profile
        cfg_modules = list(tui_res.enabled_modules)

    if args.board and (args.list_modules or args.save_config is not None):
        meta = load_board_meta(args.board)
        parts = parse_partition_table(REPO_ROOT / meta["partition_table"])
        ota0_size = int(parts["ota_0"]["size"])
        resolved = resolve_modules(
            meta,
            profile=args.profile,
            module_specs=cfg_modules,
            legacy_flags=legacy_flags,
            ota0_size=ota0_size,
            app_headroom_bytes=APP_HEADROOM_BYTES,
        )
        if args.save_config is not None:
            save_build_config(
                args.save_config,
                {
                    "board": args.board,
                    "profile": resolved.profile,
                    "variant": resolved.variant_slug,
                    "modules": list(resolved.enabled_modules),
                },
            )
            print(f"[pylotos-build] Saved build config -> {args.save_config}")
        if args.list_modules:
            print(format_modules_table(resolved, meta))
            return 0
        if not args.configure:
            return 0

    version = validate_project_ver(args.version or default_dev_version())

    if args.build_recovery:
        chips = SUPPORTED_RECOVERY_CHIPS if args.build_recovery == "all" else (args.build_recovery,)
        for chip in chips:
            build_recovery(
                chip=chip,
                version=version,
                clean=args.clean,
                security_profile=args.security_profile,
                filename_tag=args.filename_tag,
            )

    if args.board:
        build_board(
            board=args.board,
            version=version,
            jobs=args.jobs,
            clean=args.clean,
            recovery_bin=args.recovery_bin,
            security_profile=args.security_profile,
            debug_sanitizers=args.debug_sanitizers,
            enable_lvgl=args.enable_lvgl,
            usb_mode=args.usb_mode,
            wireless_profile=args.wireless_profile,
            enable_ulp=args.enable_ulp,
            enable_modem=args.enable_modem,
            enable_can=args.enable_can,
            enable_rs485=args.enable_rs485,
            enable_edge_ai=args.enable_edge_ai,
            enable_w5500=args.enable_w5500,
            enable_rmii=args.enable_rmii,
            enable_wireguard=args.enable_wireguard,
            profile=args.profile,
            modules=cfg_modules,
            filename_tag=args.filename_tag,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
