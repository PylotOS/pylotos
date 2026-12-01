# PylotOS Architecture

PylotOS separates hardware control from application logic across four clean layers while keeping upstream MicroPython completely unmodified as a Git submodule (`micropython/`) and sharing its responsive UI runtime from the external `libs/pylotos-sdk/` submodule.

## 1. Layered Dual-Core System Design

1. **Layer 0 — ESP-IDF `v5.5.6` + FreeRTOS + mbedTLS + LwIP + `espressif__mdns` + `espcoredump`**
   - Targets four Espressif SoC architectures: **`ESP32` (Xtensa LX6)**, **`ESP32-S3` (Xtensa LX7)**, **`ESP32-C3` (RISC-V)**, and **`ESP32-C6` (RISC-V Wi-Fi 6)**.
   - Dual-core workload isolation on `ESP32`/`ESP32-S3`: Core 0 serves high-throughput native C network daemons (`sys_web` HTTP/HTTPS, Web Admin, ACME v2, SSHv2) while Core 1 executes the MicroPython VM, LCD compositor, and user apps.
   - Reproducible builds (`CONFIG_APP_REPRODUCIBLE_BUILD=y`), Flash ELF Core Dump (`coredump @ 0x13000`), and opt-in hardware security overlays (`hmac_nvs`, `prod`, `virtual_efuse`, `tee_c6`) + `--debug-sanitizers`.
2. **Layer 1 — Pure-C Modular HAL (`drivers/` + `boards/`)**
   - Reusable chip drivers expose strict C vtables (`hal_pmic_ops_t`, `hal_display_ops_t`, etc.):
     - **Display DMA (`drivers/display/`):** `ST7789V2`, `ILI9342C`, `ILI9341`, `GC9107`, `GC9A01`, `SSD1306` OLED with `< 100 ms` 2B-2 C boot logo and real-time RLE-565 USB/LAN mirroring.
     - **PMIC & Power (`drivers/pmic/`):** Runtime auto-detecting `AXP192` / `AXP2101` (Core2 v1.0 vs. v1.1 + CoreS3 `AW9523B`), `LP5562` backlight, `LEDC` PWM, calibrated `adc_oneshot` battery sense.
     - **Shared Bus Manager (`drivers/bus/`):** FreeRTOS mutex-guarded `driver/i2c_master.h` and `driver/spi_master.h` (critical where LCD and microSD share SPI).
     - **Input & Audio (`drivers/input/`, `drivers/audio/`):** `TCA8418` (`4×14` 3-layer QWERTY + live 56-key matrix), `74HC138`, `FT6336U`/`FT3267`/`CST816D`/`GT911`/`XPT2046` touch, rotary encoders, trackball, GPIO buttons, `ES8311`/I2S/PWM tone.
     - **Thread-Safe microSD (`drivers/storage/hal_sdcard.c`):** `sdspi` + `sdmmc` block driver guarded by `hal_spi_bus_lock()` across shared-SPI and dedicated-SPI boards.
   - **30 Thin Board Profiles (`boards/<board_id>/`)** spanning **8 hardware brands** (`M5Stack`, `Generic`, `Waveshare`, `Seeed Studio`, `LilyGO`, `Adafruit`, `Heltec`, `Sunton / CYD`), declaring pins, runtime probing, and `HAL_CAP_*` flags.
3. **Layer 2 — MicroPython C Bindings (`cmodules/` via `USER_C_MODULES`) & Pure-C Recovery (`recovery/`)**
   - **`hal` (`cmodules/hal/mod_hal.c`):** Uniform Python API covering board telemetry (`describe()`, `mem_info()`, `bus_info()`), display DMA & RLE-565 encoder, power/haptics/charge, shared I2C, input, audio, ESP-IDF NVS v2 strings, mutex-safe microSD blocks (`sd_init`, `sd_readblocks`, `sd_writeblocks`), native `espressif__mdns` service advertisement (`mdns_start`, `mdns_stop`), and Flash ELF Core Dump (`coredump_info`, `coredump_read`, `coredump_erase`).
   - **`sys_ota` (`cmodules/sys_ota/`):** Unified Asymmetric Recovery-OTA (`asym-v1`: `stage_pull`, `stage_push`, `update_recovery`, health-gated `confirm_boot`, `boot_fail_inc`/`clear`, optional ECDSA-P256 `PYLOTOS_OTA_PUBKEY_PEM` verification, verified-TLS `http_get`).
   - **`sys_web` (`cmodules/sys_web/`):** Core 0 native C App WebServer (`:80`/`:443`) + Let's Encrypt ACME v2 (`DNS-01`/`HTTP-01`), Device Control Center Web Admin (`:8080`/`:8443` with unified `/api/admin/ota/stage`), and native C SSHv2 daemon (`:22`) with PTY resize + ring-buffer bridge to Core 1.
   - **`recovery/` (`ota_1`):** Ultra-minimal board-agnostic pure-C Recovery firmware (`<= 736 KiB` CI gate, 4 SoC binaries for all 30 boards) supporting both HTTPS/HTTP Pull (with Last-Known-Good self-healing + optional ECDSA-P256 verification) and token-authenticated Hybrid LAN Push (`:8266`).
4. **Layer 3 — Frozen MicroPython Kernel (`kernel/pylotos/` + `libs/pylotos-sdk/`) & Dynamic Apps (`/apps/`, `/sd/apps/`)**
   - Frozen ROM modules survive LittleFS corruption and power-loss crashes:
     - `pylotos.os` (cooperative `asyncio` shell + priority modal compositor + Safe Mode boot-loop guard), `pylotos.config` (ESP-IDF NVS v2 JSON store), `pylotos.post` (7-stage health-gated boot self-test), `pylotos.wifi` (STA failover + Static IPv4 + First-Boot Rescue AP + NTP).
     - `pylotos.mdns` (`<hostname>.local` + `_pylotos._tcp`, `_http._tcp`, `_https._tcp`, `_pylotos-admin._tcp`, `_ssh._tcp`).
     - `pylotos.sensors` (unified 6-axis IMU: `BMI270` / `MPU6886` / `QMI8658`), `pylotos.rtc` (`BM8563` BCD hardware RTC + POSIX timezone), `pylotos.storage` (FAT `/sd` mount + `/sd/apps` discovery).
     - `pylotos.admin` (unified Control Center across Display UI v2, `:8080`/`:8443` Web Admin, USB/SSH ANSI TUI, and `:8266` Fleet REST API), `pylotos.tui`, `pylotos.tty`, `pylotos.lan_ota`, `pylotos.ota`, `pylotos.git_sync`, `pylotos.web_service`.
   - User apps live on LittleFS (`/apps/`) or microSD (`/sd/apps/`) with 3-layer config merging, rollback backups, crash isolation, and autonomous Git Auto-Pull.

## 2. Unified Asymmetric Recovery-OTA Partition Profiles (`asym-v1`)

All 30 boards share the same `0x9000`–`0x20000` prefix — preserving 100% Web Flasher NVS v2 compatibility (`nvs @ 0x9000 / 24 KiB`) while reclaiming the `0x12000..0x20000` alignment gap for `nvs_keys` (`4 KiB`) and `coredump` (`52 KiB`):

| Profile | Target Boards | `ota_0` (Main PylotOS) | `ota_1` (Pure-C Recovery) | `vfs` (LittleFS) |
| :--- | :--- | :--- | :--- | :--- |
| `partitions_16MiB_asym_ota.csv` | 7 × 16 MiB boards (Core2, CoreS3, Fire, T-Deck, T-Embed…) | **3.875 MiB** (`0x3E0000`) | **768 KiB** (`0xC0000` @ `0x400000`) | **11.25 MiB** (`0xB40000`) |
| `partitions_8MiB_asym_ota.csv` | 9 × 8 MiB boards (Cardputer/ADV, StickC Plus2, AtomS3…) | **3.125 MiB** (`0x320000`) | **768 KiB** (`0xC0000` @ `0x340000`) | **4.0 MiB** (`0x400000`) |
| `partitions_4MiB_asym_ota.csv` | 14 × 4 MiB boards (NanoC6, Atom Lite, CYD, XIAO, Generic…) | **2.125 MiB** (`0x220000`) | **768 KiB** (`0xC0000` @ `0x240000`) | **1.0 MiB** (`0x100000`) |

All app slots are 64 KiB (`0x10000`) aligned. USB / Web Flasher `*-full.bin` images bundle both `ota_0` and the SoC-matched `recovery-<chip>.bin` in `ota_1` (optionally pre-patched with client-side NVS v2 at `0x9000`); GitHub Releases and LAN Push OTA updates stream **only** `*-ota.bin` (`0xE9` + `0xABCD5432` verified) into `ota_0` via Recovery while preserving `/apps` and NVS settings.

## 3. Multi-Board Releases & Web Flasher (`pylotos.org/flash/`)

Every CI build and GitHub Release emits a unified `schema_version: 1`, `ota_schema: "asym-v1"` `manifest.json` keyed by `board_id` (plus SoC-level `recovery` entries for `esp32`, `esp32s3`, `esp32c3`, `esp32c6`), containing chip target, `min_kernel_version`, `min_ota0_size`, asset filenames, byte sizes, and SHA-256 checksums.

## 4. Health-Gated Boot & Self-Healing LKG Rollback

1. On boot, `post.py` runs the 7-stage hardware/memory/storage self-test **without** confirming the OTA slot prematurely.
2. Only after `Memory` (`>= 32 KB`), `Storage` (`/` mounted), and the first cooperative UI frame/tick in `PylotOSShell.run_async()` succeed does `pylotos.safe_boot_check(health_ok=True)` call `sys_ota.confirm_boot()`, cancelling bootloader rollback and promoting `target_*` to `lkg_*`.
3. If a bad `ota_0` image crashes or panics before confirmation, the ESP-IDF bootloader rolls back to `ota_1` Recovery, which detects `ota_state == VERIFYING` and automatically downloads and restores `lkg_url` into `ota_0`.

## 5. Roadmap Status

- **Phase 1–5 (Completed):** Public monorepo, MicroPython submodule, pure-C HAL (`hal_bus`, `hal_power`, `panel_mipi_spi`, `boot_splash`, `hal_input`, `hal_tone`), Zero-Touch NVS v2 pre-provisioning, and `pylotos.org/flash/` Web Flasher.
- **Phase 6.1–6.4 (Completed):** LAN `:8266` REST API & Fleet Manager, `/apps` Studio (`pylotos.org/apps/`), 3-layer per-device configs, live IDE/GitHub watchers, Dev Hooks, Wi-Fi `pylot>` terminal, and autonomous ESP32 Git Auto-Pull.
- **Phase 7 (Completed):** Multi-brand expansion to **30 boards across 8 brands** (`ESP32`, `ESP32-S3`, `ESP32-C3`, `ESP32-C6`), `pylotos-sdk` UI v2, Core 0 native C `:80`/`:443` WebServer + Let's Encrypt ACME v2, `:8080`/`:8443` Web Admin, `:22` SSHv2, ANSI TUI, Static IPv4, First-Boot Rescue AP, and NTP.
- **Phase 8.1–8.2 (Completed):** Unified 6-axis IMU (`BMI270`/`MPU6886`/`QMI8658`) & `BM8563` hardware RTC (`pylotos.sensors`, `pylotos.rtc`); pure-C mutex-safe microSD HAL (`drivers/storage/hal_sdcard.c`, all 11 SD-capable boards) & `/sd/apps` runner (`pylotos.storage`).
- **Phase 9.1 (Completed):** Native C `espressif__mdns` service advertisement (`<hostname>.local`, `_pylotos._tcp`, `_http._tcp`, `_https._tcp`, `_pylotos-admin._tcp`, `_ssh._tcp`), confirmation modal priority while apps run, and full architecture/Wiki synchronization.
- **Phase 10 / `asym-v1` (Completed):** Unified Hybrid Asymmetric Recovery-OTA across all 30 boards (4-SoC pure-C Recovery in `ota_1`), future-proof `nvs_keys` + `coredump` partitions, health-gated boot confirmation, and Safe Mode boot-loop guard.
- **Phase 2A & 2B (Completed):** ESP-IDF `v5.5.6`, reproducible builds, ECDSA-P256 OTA signing & opt-in HMAC NVS / Secure Boot v2 / ESP-TEE security overlays, Flash ELF Core Dump + `PYLOT-CRASH|...` QR diagnostics, runtime `pylotos.policy` enforcement, `esp_pm` DFS + Tickless Light Sleep + `sleep_sec`, Captive Portal DNS + Improv Wi-Fi (Serial & BLE across all 5 ESP32-C6 boards), offline microSD Recovery, zero-dependency LAN AI MCP Bridge (`tools/mcp_bridge/`), and repo-packaged AI agent skill (`skills/pylotos-dev/SKILL.md`).
- **Phase 3 (Completed):** Typed OS PubSub event bus (`pylotos.events`), structured App isolation (`sys.path`, `sys.modules` unloading, tracked `asyncio` child task cancellation, clean-heap soft-reset launch), declarative background `Service` manager (`pylotos.services`), `/apps` storage quota & `apps-index.json` / `.pylot-app` App Store catalog with `HAL_CAP_*` filtering, `pylotos-sdk` RLE bitmap fonts / 16×16 & 24×24 icon atlas / `ThemeManager` / `NotificationManager`, unified `ui_renderer.js` in `webui_assets.h`, opt-in `--enable-lvgl` PSRAM build profile, pixel-accurate async 30-board `pylotos-sim`, and automated ESP32-S3 QEMU CI boot smoke testing (`tools/qemu_smoke.py`).
- **Phase 4 (Completed):** Unified **Wireless C HAL – MicroPython** subsystem (`drivers/wireless/`, `cmodules/hal/mod_hal_wireless.c`) exposing zero-copy, `MP_STREAM_POLL`-pollable `hal.net` (coex + C6 Wi-Fi 6 iTWT), `hal.ble` (NimBLE Coded PHY), `hal.espnow`, `hal.rf` (`SX1262` shared-SPI + Cardputer ADV Cap `PI4IOE5V6408 P0` guard + `CC1101` + `EU868`/`US915` ISM duty-cycle enforcer), `hal.nfc` (`WS1850S`/`MFRC522`/`PN532`), `hal.ir` (RMT v2 hardware carrier), `hal.gnss` (NMEA/UBX fixed-point parser), and `hal.ieee802154` (C6 raw MAC), backed by `hal_pin_guard.h` runtime `attach()` protection, `board.json` v2 across all 30 boards, and deterministic soft-reset `HAL_OWNER_APP` cleanup; plus Core 0 DMA full-duplex I2S TX/RX audio (`drivers/audio/hal_tone.c`), declarative hardware overlays (`pylotos.overlays`), secondary NimBLE BLE DFU OTA (`pylotos.ble_dfu`), async MQTT 3.1.1 + Home Assistant Auto-Discovery (`pylotos.mqtt_ha`), industrial Modbus RTU/TCP (`pylotos.modbus`) & CAN/TWAI (`drivers/bus/hal_can_twai.c`), ULP-RISC-V / C6 LP-Core (`drivers/ulp/hal_ulp.c`), and opt-in `tools/build.py` profiles for ESP32-S3 TinyUSB Device/Host, C6 `802.15.4`, Cellular `esp_modem` PPP, W5500, WireGuard, and S3 Edge AI (`ulab`/ESP-NN/DL/SR).
