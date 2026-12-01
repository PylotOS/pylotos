# Welcome to the PylotOS Wiki

**PylotOS** (`pylotos.org` · **[SDK Docs at `sdk.pylotos.org`](https://sdk.pylotos.org/)**) is an open-source, multi-brand **ESP32 MicroPython OS and kernel** combining a **pure-C modular Hardware & Wireless Abstraction Layer (HAL)**, a **Dual-Core native C Web/Admin/SSH engine**, a **frozen Python application runtime (`pylotos` + `pylotos-sdk`)**, and **Unified Hybrid Asymmetric Recovery-OTA (`asym-v1`)** across **30 boards from 8 brands**.

> All Wiki pages are version-controlled in the main repository under [`docs/wiki/`](https://github.com/PylotOS/pylotos/tree/main/docs/wiki) and synced automatically on every merge to `main`.

---

## Start Here

- **[PylotOS Developer SDK (`sdk.pylotos.org`)](https://sdk.pylotos.org/)** — Official Python SDK portal: `.pyi` IDE type stubs, `pylotos.ui` HMI, `pylotos.wireless` zero-copy helpers, 8 runnable example apps, and the 30-board `pylotos-sim` simulator.
- **[Getting Started](Getting-Started)** — Clone the repo, run local linters/tests, and build firmware via ESP-IDF `v5.5.6` or GitHub Actions.
- **[Supported Boards Matrix](Supported-Boards)** — All **30 boards across 8 brands** (`ESP32`, `ESP32-S3`, `ESP32-C3`, `ESP32-C6`), memory profiles, and flash offsets.
- **[Tutorial: First Flash on M5Stack Cardputer ADV](Tutorial-First-Flash-Cardputer-ADV)** — Enter ESP32-S3 USB download mode, pre-configure Wi-Fi, flash at `0x0`, and inspect the board.
- **[Tutorial: First Flash on M5Stack Core2](Tutorial-First-Flash-Core2)** — Identify Core2 v1.0 vs. v1.1, flash `*-full.bin` over USB-C at `0x1000`, and explore `pylotos.describe()`.
- **[Tutorial: Unified Hybrid Asymmetric Recovery-OTA (`asym-v1`)](Tutorial-Asymmetric-OTA-and-Recovery)** — Consolidated 4/8/16 MiB partitions, 736 KiB pure-C Pull/Push Recovery, ECDSA-P256 signing, health-gated `confirm_boot()`, Safe Mode, SD & BLE DFU recovery.
- **[Tutorial: Security Hardening, Crash Diagnostics & LAN AI MCP Bridge](Tutorial-Security-Diagnostics-and-MCP-Bridge)** — HMAC NVS / SBv2+FlashEnc / C6 ESP-TEE profiles, runtime `policy.py`, Flash ELF Core Dump + QR, `esp_pm` Light Sleep, Captive Portal / Improv Wi-Fi, and the 15-tool AI MCP Bridge.
- **[Tutorial: OS EventBus, Background Services, App Store & QEMU CI](Tutorial-Events-Services-and-App-Store)** — Typed `pylotos.events` PubSub, isolated `app_runner`, `/apps/services/` daemons, signed `.pylot-app` catalog, PSRAM LVGL, and live ESP32-S3 QEMU boot smoke tests.
- **[Tutorial: Wireless C HAL, Overlays, DMA Audio & Opt-In Profiles](Tutorial-Wireless-HAL-Audio-and-Ecosystem)** — `hal.net/ble/espnow/rf/nfc/ir/gnss/ieee802154`, pin-guarded `attach()`, Cap LoRa-1262 overlay, `EU868` 1% duty-cycle, Core 0 full-duplex I2S audio, MQTT-HA, CAN/Modbus, ULP & TinyUSB.
- **[Tutorial: UI/UX & Web Dashboard SDK (`pylotos.ui`)](Tutorial-UI-UX-Dashboard-Kit)** — Adaptive 8-display UI, RLE fonts, 20 semantic icons, `ThemeManager`, `NotificationManager`, and Core 0 `:80/:443` Web UI.
- **[Tutorial: On-Device UI, Settings & Web Pre-Provisioning](Tutorial-On-Device-UI-and-Settings)** — Explore the 2B-2 Boot Logo, 7-stage POST self-test, unified Control Center, and client-side Web Flasher NVS setup.
- **[Tutorial: LAN App Manager, Per-Device Configs & Git Auto-Pull](Tutorial-LAN-App-and-Config-Manager)** — Deploy shared `/apps/*.py` scripts with per-device JSON configs, live watchers, Dev Hooks, and Git Auto-Pull.
- **[Tutorial: USB `pylot>` TTY, Web Console & Hardware Diagnostics](Tutorial-USB-TTY-and-Diagnostics)** — Use the non-blocking `pylot>` CLI (`imu`, `time`, `sd`, `mdns`, `wireless`, `overlay`, `audio`) and live diagnostics.
- **[Tutorial: C HAL & MicroPython Architecture](Tutorial-Architecture-C-and-Python)** — Understand how ESP-IDF `v5.5.6`, C vtables, `USER_C_MODULES`, Core 0 `sys_web`, and frozen Python packages fit together.
- **[Tutorial: Industry-Standard GitHub PR Workflow](Tutorial-GitHub-PR-Workflow)** — Feature branches, Conventional Commits, automated CI, and Squash & Merge PRs.
- **[Porting a New Board](Porting-a-New-Board)** — Add a new ESP32 board with zero driver duplication.
- **[1-Click Browser Web Flasher](https://pylotos.org/flash/)** — Install PylotOS over USB-C directly from Chrome or Edge onto all 30 supported boards.

---

## Current Milestone Status

| Phase | Milestone | Status |
| :--- | :--- | :--- |
| **Foundation** | 30 Boards / 8 Brands (`ESP32`/`S3`/`C3`/`C6`), Pure-C HAL (`bus`/`pmic`/`display`/`input`/`imu`/`rtc`/`sdcard`), Core 0 C `:80/:443` ACME, `:8080/:8443` Admin, `:22` SSHv2 & C mDNS | **Completed** |
| **Phase 1 (`asym-v1`)** | Unified Hybrid Asymmetric Recovery-OTA (`ota_0` + `<= 736 KiB` 4-SoC pure-C Recovery in `ota_1`), Health-Gated `confirm_boot()` & Safe Mode | **Completed** |
| **Phase 2A & 2B** | ESP-IDF `v5.5.6`, `ECDSA-P256` OTA Signing, HMAC NVS / SBv2 / C6 TEE, Policy Gate, Flash ELF Core Dump + QR, 15-Tool LAN AI MCP Bridge, `esp_pm` Light Sleep, Captive DNS, Improv Wi-Fi & SD Recovery | **Completed** |
| **Phase 3A & 3B** | OS `EventBus` PubSub, Isolated App/Service Lifecycle, Signed App Store + Quotas, RLE Fonts/Icons/Themes/Notifications, 30-Board Async `pylotos-sim`, Opt-In LVGL & Live ESP32-S3 QEMU Smoke CI | **Completed** |
| **Phase 4 (`4W-1..3`)** | 8-Subsystem Wireless C HAL (`net`/`ble`/`espnow`/`rf`/`nfc`/`ir`/`gnss`/`ieee802154`), Pin-Guarded `attach()` & Overlays, `EU868` Duty-Cycle, Core 0 Full-Duplex DMA I2S Audio, BLE DFU, MQTT-HA, CAN/Modbus, ULP & Opt-In Profiles | **Completed** |
