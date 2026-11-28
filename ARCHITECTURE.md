# PylotOS Architecture

PylotOS separates hardware control from application logic across four clean layers while keeping upstream MicroPython completely unmodified as a Git submodule.

## 1. Layered System Design

1. **Layer 0 — ESP-IDF `v5.5.2` + FreeRTOS + mbedTLS + LwIP**
   - Supports multiple Espressif targets (`esp32`, `esp32s3`, `esp32c3`, `esp32c6`, `esp32p4`).
2. **Layer 1 — Pure-C Modular HAL (`drivers/` + `boards/`)**
   - Reusable chip drivers (`axp192`, `axp2101`, `ili9342c`, `st7789v2`, `ft6336u`, `bm8563`, `mpu6886`, `bmi270`) expose strict C vtables (`hal_pmic_ops_t`, `hal_display_ops_t`, `hal_touch_ops_t`, etc.).
   - Shared bus managers (`hal_i2c`, `hal_spi`) enforce FreeRTOS mutex locking (critical on boards like M5Stack Core2 where LCD and SD share VSPI).
   - Thin board profiles (`boards/<board_id>/`) bind pins, perform runtime hardware probing (e.g., Core2 v1.0 vs. v1.1 PMIC detection), and declare capability flags (`HAL_CAP_*`).
3. **Layer 2 — MicroPython C Bindings (`cmodules/` via `USER_C_MODULES`)**
   - `hal`: Uniform Python API (`hal.board`, `hal.power`, `hal.display`, `hal.input`, `hal.sensors`, `hal.storage`) including self-describing `hal.board.describe()`.
   - `sys_ota`: Native C HTTPS OTA (`esp_https_ota`, `esp_crt_bundle`, HTTP 302 redirect handling, streaming SHA-256 verification, rollback status & confirmation).
   - `sys_bridge`: Optional cloud-free LAN WebSocket JSON-RPC 2.0 server (`esp_http_server` + `mdns` + 6-digit ephemeral PIN).
4. **Layer 3 — Frozen MicroPython Kernel (`kernel/`) & Dynamic Apps (`/vfs/apps/`)**
   - Frozen ROM modules (`boot.py`, `wifi_mgr.py`, `ota_mgr.py`, `dev_bridge.py`, `app_mgr.py`) survive filesystem corruption and power-loss crashes.
   - User apps live in LittleFS (`/vfs/apps/`) or SD (`/sd/apps/`) with staged atomic app OTA and automatic fallback.

## 2. Standard Dual-OTA Partition Profiles

| Profile | Target Boards | `ota_0` | `ota_1` | `vfs` (LittleFS) |
| :--- | :--- | :--- | :--- | :--- |
| `partitions_16MiB_ota.csv` | M5Stack Core2, CoreS3 | 4 MiB (`0x400000`) | 4 MiB (`0x400000`) | 7.875 MiB (`0x7E0000`) |
| `partitions_8MiB_ota.csv` | Cardputer, StickC Plus2, AtomS3 | 3 MiB (`0x300000`) | 3 MiB (`0x300000`) | 1.875 MiB (`0x1E0000`) |
| `partitions_4MiB_ota.csv` | Atom Lite, NanoC6, Generic ESP32 | 1.8125 MiB (`0x1D0000`) | 1.8125 MiB (`0x1D0000`) | 256 KiB (`0x40000`) |

All app slots are 64 KiB (`0x10000`) aligned. USB / Web Flasher installations write `*-full.bin`; GitHub OTA updates write **only** the app image `*-ota.bin`.

## 3. Multi-Board GitHub Releases Manifest (`manifest.json`)

Every GitHub Release publishes a single `manifest.json` keyed by `board_id`, containing chip target, `min_kernel_version`, asset filenames, byte sizes, and SHA-256 checksums. Devices verify both `board_id` and `chip` before downloading, preventing cross-board flashing errors.

## 4. Roadmap

- **Phase 1:** Public monorepo foundation, MicroPython `v1.29.0` submodule, Dual-OTA partitions, `m5stack_core2` base build, CMake/C module stubs, GitHub Actions CI.
- **Phase 2:** C bus manager (`hal_i2c`, `hal_spi`) and PMIC HAL (`axp192` + `axp2101` runtime auto-detect) + `hal.board.describe()`.
- **Phase 3:** C display (`esp_lcd` `ili9342c` + DMA/PSRAM framebuffer), capacitive touch (`ft6336u` + A/B/C zones), shared VSPI SD, RTC, IMU.
- **Phase 4:** Native C `sys_ota` (`esp_https_ota` + SHA-256 + rollback), Safe-Boot & Hardware Recovery mode.
- **Phase 5:** Zero-Touch NVS provisioning (`tools/provision.py`), staged Python App OTA, `release.yml`, and `flash.pylotos.org` Web Flasher.
- **Phase 6:** Cloud-free LAN Dev Bridge (`sys_bridge` WS/mDNS/PIN), `skills/pylotos-dev/`, and local MCP server (`tools/mcp_bridge/`).
- **Phase 7:** Multi-board expansion (`generic_esp32`, `m5stack_cores3`, `m5stack_stickc_plus2`).
