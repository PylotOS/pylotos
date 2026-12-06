#!/usr/bin/env python3
"""ESP-IDF NVS v2 partition generator and `*-full.bin` provisioner for PylotOS.

Generates a bit-exact 24 KiB (`0x6000` = 6 x 4096-byte pages) ESP-IDF NVS v2
partition containing namespace `"pylotos"` -> key `"cfg"` (`NVS_TYPE_STR = 0x21`)
with PylotOS's JSON configuration schema, and optionally patches an existing
`pylotos-<board>-*-full.bin` image in-place at `0x9000 - flash_offset`.
"""

from __future__ import annotations

import argparse
import json
import struct
import zlib
from pathlib import Path

NVS_PARTITION_OFFSET = 0x9000
NVS_PARTITION_SIZE = 0x6000  # 24,576 bytes (6 x 4096-byte sectors)
NVS_PAGE_SIZE = 4096
NVS_VERSION_V2 = 0xFE
NVS_PAGE_ACTIVE = 0xFFFFFFFE

ITEM_TYPE_U8 = 0x01
ITEM_TYPE_SZ = 0x21
CHUNK_ANY = 0xFF

NVS_NAMESPACE = "pylotos"
NVS_KEY = "cfg"


def esp_crc32(data: bytes, init: int = 0xFFFFFFFF) -> int:
    """Compute ESP32 ROM `esp_rom_crc32_le(init, data, len)` (`zlib.crc32` compatible)."""
    return zlib.crc32(data, init) & 0xFFFFFFFF


def _pack_key(name: str) -> bytes:
    raw = name.encode("utf-8")
    if len(raw) > 15:
        raise ValueError(f"NVS key '{name}' exceeds 15-byte ESP-IDF limit")
    return raw + b"\x00" * (16 - len(raw))


def _mark_entries_written(page: bytearray, start_entry: int, count: int) -> None:
    """Transition 2-bit entry state bitmap slots (`bytes 32..63`) from EMPTY (0b11) to WRITTEN (0b10)."""
    for idx in range(start_entry, start_entry + count):
        byte_idx = 32 + (idx >> 2)
        bit_shift = (idx & 3) * 2
        page[byte_idx] &= ~(1 << bit_shift)


def _pack_item_with_crc(
    ns_index: int, datatype: int, span: int, chunk_idx: int, key: str, data8: bytes
) -> bytes:
    if len(data8) != 8:
        raise ValueError("NVS item inline data field must be exactly 8 bytes")
    head4 = struct.pack("<BBBB", ns_index, datatype, span, chunk_idx)
    key16 = _pack_key(key)
    crc = esp_crc32(head4 + key16 + data8)
    return head4 + struct.pack("<I", crc) + key16 + data8


ALLOWED_KEYS = (
    "hostname",
    "wifi_ssid",
    "wifi_pass",
    "wifi2_ssid",
    "wifi2_pass",
    "wifi_auto",
    "tz",
    "brightness",
    "sound",
    "sleep_sec",
    "boot_mode",
    "post_mode",
    "ota_repo",
    "ota_channel",
    "app_branch",
    "lan_ota",
    "ota_key",
    "ip_mode",
    "ip_addr",
    "ip_mask",
    "ip_gw",
    "ip_dns1",
    "ip_dns2",
    "ntp_server",
    "ap_setup_enabled",
    "admin_enabled",
    "admin_http_port",
    "admin_https",
    "admin_https_port",
    "admin_redirect_https",
    "admin_pass",
    "ui_pin_lock",
    "ssh_enabled",
    "ssh_port",
    "ssh_user",
    "ssh_pubkey",
    "web_ui",
    "web_http_port",
    "web_https",
    "web_https_port",
    "acme_enabled",
    "acme_staging",
    "acme_domain",
    "acme_email",
    "acme_challenge",
    "acme_dns_provider",
    "acme_dns_token",
    "acme_dns_zone_id",
    "acme_dns_webhook",
    "charge_ma",
)


def build_config_payload(overrides: dict[str, object]) -> str:
    """Normalize user provisioning fields into a compact PylotOS JSON config string."""
    doc: dict[str, object] = {"ver": 1}
    for k in ALLOWED_KEYS:
        v = overrides.get(k)
        if v is not None and v != "":
            doc[k] = v
    return json.dumps(doc, separators=(",", ":"), ensure_ascii=False)


def generate_nvs_partition(
    config_json: str,
    namespace: str = NVS_NAMESPACE,
    key: str = NVS_KEY,
    partition_size: int = NVS_PARTITION_SIZE,
) -> bytes:
    """Generate a complete ESP-IDF NVS v2 partition binary containing `namespace:key`."""
    if partition_size < NVS_PAGE_SIZE or partition_size % NVS_PAGE_SIZE != 0:
        raise ValueError("partition_size must be a positive multiple of 4096")

    str_bytes = config_json.encode("utf-8") + b"\x00"
    data_size = len(str_bytes)
    data_entries = (data_size + 31) // 32
    total_span = 1 + data_entries
    if 1 + total_span > 126:
        raise ValueError(f"Config JSON too large for single NVS page ({data_size} bytes)")

    page = bytearray(b"\xFF" * NVS_PAGE_SIZE)

    # 1. Page 0 Header (bytes 0..31)
    hdr_body = struct.pack("<IB", 0, NVS_VERSION_V2) + (b"\xFF" * 19)
    hdr_crc = esp_crc32(hdr_body)
    page[0:32] = struct.pack("<I", NVS_PAGE_ACTIVE) + hdr_body + struct.pack("<I", hdr_crc)

    # 2. Entry 0 (bytes 64..95): Namespace definition (`nsIndex=0`, `U8`, id=`1`)
    ns_data = bytes([1]) + (b"\xFF" * 7)
    page[64:96] = _pack_item_with_crc(0, ITEM_TYPE_U8, 1, CHUNK_ANY, namespace, ns_data)

    # 3. Entry 1 (bytes 96..127): String item header (`nsIndex=1`, `SZ=0x21`)
    data_crc = esp_crc32(str_bytes)
    sz_meta = struct.pack("<HHI", data_size, 0xFFFF, data_crc)
    page[96:128] = _pack_item_with_crc(1, ITEM_TYPE_SZ, total_span, CHUNK_ANY, key, sz_meta)

    # 4. Data Span Entries (bytes 128..128 + data_entries*32)
    page[128 : 128 + data_size] = str_bytes

    # 5. Mark Entry 0 (namespace) + Entry 1..total_span as WRITTEN (0b10)
    _mark_entries_written(page, 0, 1 + total_span)

    rest = b"\xFF" * (partition_size - NVS_PAGE_SIZE)
    return bytes(page) + rest


def patch_full_image(
    full_bin: bytes,
    nvs_bytes: bytes,
    flash_offset: int = 0x0,
) -> bytes:
    """Inject a 24 KiB NVS partition into a merged `*-full.bin` firmware image."""
    if len(nvs_bytes) != NVS_PARTITION_SIZE:
        raise ValueError(f"Expected {NVS_PARTITION_SIZE} NVS bytes, got {len(nvs_bytes)}")
    file_offset = NVS_PARTITION_OFFSET - flash_offset
    if file_offset < 0 or file_offset + NVS_PARTITION_SIZE > len(full_bin):
        raise ValueError("Firmware binary is smaller than NVS partition end offset")
    buf = bytearray(full_bin)
    buf[file_offset : file_offset + NVS_PARTITION_SIZE] = nvs_bytes
    return bytes(buf)


def parse_nvs_str_entry(nvs_bytes: bytes, namespace: str = NVS_NAMESPACE, key: str = NVS_KEY) -> str:
    """Validate Page/Entry CRCs in `nvs_bytes` and decode `namespace:key` (`NVS_TYPE_STR`)."""
    if len(nvs_bytes) < NVS_PAGE_SIZE:
        raise ValueError("Buffer smaller than 4096-byte NVS page")
    page = nvs_bytes[:NVS_PAGE_SIZE]
    state = struct.unpack_from("<I", page, 0)[0]
    if state != NVS_PAGE_ACTIVE:
        raise ValueError(f"Unexpected page state: 0x{state:08X}")
    hdr_crc_expected = struct.unpack_from("<I", page, 28)[0]
    if esp_crc32(page[4:28]) != hdr_crc_expected:
        raise ValueError("NVS Page Header CRC32 mismatch")

    # Verify Entry 0 (namespace)
    e0 = page[64:96]
    if esp_crc32(e0[0:4] + e0[8:32]) != struct.unpack_from("<I", e0, 4)[0]:
        raise ValueError("Entry 0 (namespace) CRC32 mismatch")
    ns_name = e0[8:24].split(b"\x00", 1)[0].decode("utf-8")
    ns_id = e0[24]
    if ns_name != namespace:
        raise ValueError(f"Expected namespace '{namespace}', found '{ns_name}'")

    # Verify Entry 1 (string header)
    e1 = page[96:128]
    if esp_crc32(e1[0:4] + e1[8:32]) != struct.unpack_from("<I", e1, 4)[0]:
        raise ValueError("Entry 1 (string header) CRC32 mismatch")
    if e1[0] != ns_id or e1[1] != ITEM_TYPE_SZ:
        raise ValueError("Entry 1 is not a matching SZ record")
    key_name = e1[8:24].split(b"\x00", 1)[0].decode("utf-8")
    if key_name != key:
        raise ValueError(f"Expected key '{key}', found '{key_name}'")

    data_size, _res, data_crc = struct.unpack_from("<HHI", e1, 24)
    raw = page[128 : 128 + data_size]
    if esp_crc32(raw) != data_crc:
        raise ValueError("String payload CRC32 mismatch")
    return raw[:-1].decode("utf-8")


def main() -> int:
    """CLI entrypoint for generating NVS binaries or patching `*-full.bin` images."""
    parser = argparse.ArgumentParser(
        description="Generate a PylotOS ESP-IDF NVS v2 config partition or patch *-full.bin."
    )
    parser.add_argument("--wifi-ssid", default="", help="Primary 2.4 GHz Wi-Fi SSID")
    parser.add_argument("--wifi-pass", default="", help="Primary Wi-Fi password")
    parser.add_argument("--wifi2-ssid", default="", help="Optional backup Wi-Fi SSID")
    parser.add_argument("--wifi2-pass", default="", help="Optional backup Wi-Fi password")
    parser.add_argument("--hostname", default="", help="Custom device mDNS/DHCP hostname")
    parser.add_argument("--tz", default="UTC0", help="POSIX TZ string (default: UTC0)")
    parser.add_argument("--brightness", type=int, default=80, help="Display brightness 5..100")
    parser.add_argument("--no-sound", action="store_true", help="Mute boot/UI tones")
    parser.add_argument(
        "--boot-mode",
        choices=("launcher", "app", "repl"),
        default="launcher",
        help="Default screen after POST",
    )
    parser.add_argument("--ota-key", default="", help="Optional Fleet LAN OTA key/password")
    parser.add_argument(
        "--no-lan-ota",
        action="store_true",
        help="Disable the device LAN HTTP OTA server (:8266)",
    )
    parser.add_argument("--out-nvs", type=Path, help="Write standalone 24 KiB NVS binary")
    parser.add_argument("--in-bin", type=Path, help="Input *-full.bin firmware to patch")
    parser.add_argument("--out-bin", type=Path, help="Destination patched *-full.bin")
    parser.add_argument(
        "--flash-offset",
        default="0x0",
        help="Flash offset of --in-bin (0x0 for S3/C6, 0x1000 for ESP32)",
    )
    args = parser.parse_args()

    cfg_json = build_config_payload(
        {
            "wifi_ssid": args.wifi_ssid,
            "wifi_pass": args.wifi_pass,
            "wifi2_ssid": args.wifi2_ssid,
            "wifi2_pass": args.wifi2_pass,
            "hostname": args.hostname,
            "tz": args.tz,
            "brightness": max(5, min(100, args.brightness)),
            "sound": not args.no_sound,
            "boot_mode": args.boot_mode,
            "lan_ota": not args.no_lan_ota,
            "ota_key": args.ota_key,
        }
    )
    nvs_bin = generate_nvs_partition(cfg_json)

    if args.out_nvs:
        args.out_nvs.write_bytes(nvs_bin)
        print(f"Wrote {len(nvs_bin)} bytes NVS image -> {args.out_nvs}")

    if args.in_bin:
        dest = args.out_bin or args.in_bin
        patched = patch_full_image(
            args.in_bin.read_bytes(), nvs_bin, int(args.flash_offset, 16)
        )
        dest.write_bytes(patched)
        print(f"Patched {dest} at NVS offset 0x{NVS_PARTITION_OFFSET:X}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
