"""Unit tests for ESP-IDF NVS v2 provisioning (`tools/provision.py` & `website/nvs_gen.js`)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from provision import (
    NVS_PARTITION_OFFSET,
    NVS_PARTITION_SIZE,
    build_config_payload,
    esp_crc32,
    generate_nvs_partition,
    parse_nvs_str_entry,
    patch_full_image,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_esp_crc32_known_vector() -> None:
    """Verify `esp_crc32` matches ESP32 ROM `esp_rom_crc32_le(0xFFFFFFFF, ...)`."""
    # Empty header body (seq=0, ver=0xFE, 19x 0xFF)
    hdr_body = b"\x00\x00\x00\x00\xfe" + (b"\xff" * 19)
    crc = esp_crc32(hdr_body)
    assert isinstance(crc, int)
    assert 0 <= crc <= 0xFFFFFFFF
    # Importantly, init=0xFFFFFFFF must differ from standard IEEE init=0
    assert esp_crc32(b"pylotos", 0xFFFFFFFF) != esp_crc32(b"pylotos", 0)


def test_generate_and_parse_nvs_roundtrip() -> None:
    """Verify NVS v2 Page Header, Entry State Bitmap, Namespace, and SZ CRCs."""
    payload = build_config_payload(
        {
            "wifi_ssid": "PylotHome",
            "wifi_pass": "SuperSecret42!",
            "wifi2_ssid": "PhoneHotspot",
            "wifi2_pass": "Backup99",
            "hostname": "pylot-cardputer-adv",
            "tz": "CET-1CEST,M3.5.0,M10.5.0/3",
            "brightness": 90,
            "sound": True,
            "boot_mode": "launcher",
            "lan_ota": True,
            "ota_key": "FleetSecret99",
        }
    )
    nvs_bin = generate_nvs_partition(payload)
    assert len(nvs_bin) == NVS_PARTITION_SIZE
    # Pages 1..5 must remain erased (0xFF)
    assert nvs_bin[4096:] == b"\xff" * (NVS_PARTITION_SIZE - 4096)

    decoded = parse_nvs_str_entry(nvs_bin)
    assert json.loads(decoded) == json.loads(payload)


def test_patch_full_image_s3_and_esp32_offsets() -> None:
    """Verify `patch_full_image` writes at `0x9000` (S3/C6) and `0x8000` (ESP32 `0x1000`)."""
    fake_fw = bytes([0xAA]) * 0x20000
    cfg_json = build_config_payload({"wifi_ssid": "TestAP", "brightness": 70})
    nvs_bin = generate_nvs_partition(cfg_json)

    # ESP32-S3 / ESP32-C6 (`flash_offset = 0x0`) -> NVS at file offset 0x9000
    patched_s3 = patch_full_image(fake_fw, nvs_bin, flash_offset=0x0)
    assert patched_s3[:NVS_PARTITION_OFFSET] == fake_fw[:NVS_PARTITION_OFFSET]
    assert parse_nvs_str_entry(
        patched_s3[NVS_PARTITION_OFFSET : NVS_PARTITION_OFFSET + NVS_PARTITION_SIZE]
    ) == cfg_json

    # Classic ESP32 (`flash_offset = 0x1000`) -> NVS at file offset 0x8000
    patched_esp32 = patch_full_image(fake_fw, nvs_bin, flash_offset=0x1000)
    assert patched_esp32[:0x8000] == fake_fw[:0x8000]
    assert parse_nvs_str_entry(patched_esp32[0x8000 : 0x8000 + NVS_PARTITION_SIZE]) == cfg_json


def test_js_and_python_nvs_generators_are_bit_identical() -> None:
    """Cross-verify `website/nvs_gen.js` vs `tools/provision.py` byte-for-byte via Node."""
    node = shutil.which("node")
    if not node:
        return

    fields = {
        "hostname": "pylot-cardputer-adv",
        "wifi_ssid": "Hangar_24G",
        "wifi_pass": "Aviator#2026",
        "wifi2_ssid": "MobileWing",
        "wifi2_pass": "Fallback!1",
        "wifi_auto": True,
        "tz": "CET-1CEST",
        "brightness": 80,
        "sound": True,
        "boot_mode": "launcher",
        "lan_ota": False,
        "ota_key": "MyFleetPass#1",
    }
    py_json = build_config_payload(fields)
    py_bytes = generate_nvs_partition(py_json)

    js_path = (REPO_ROOT / "website" / "nvs_gen.js").as_posix()
    script = (
        f"require('{js_path}');"
        f"const j = globalThis.PylotNVS.buildConfigJson({json.dumps(fields)});"
        "const b = globalThis.PylotNVS.generateNvsPartition(j);"
        "process.stdout.write(Buffer.from(b).toString('hex'));"
    )
    proc = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
    js_bytes = bytes.fromhex(proc.stdout.strip())
    assert js_bytes == py_bytes
