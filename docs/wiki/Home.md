# Welcome to the PylotOS Wiki

**PylotOS** (`pylotos.org` · **[SDK Docs & 18 Examples at `sdk.pylotos.org`](https://sdk.pylotos.org/)**) is an open-source, multi-brand **ESP32 MicroPython OS and kernel** combining a **pure-C modular Hardware, Wireless & Wired Abstraction Layer (HAL)**, a **Dual-Core native C Web/Admin/SSH engine**, a **frozen Python application runtime (`pylotos` + `pylotos-sdk`)**, and **Unified Hybrid Asymmetric Recovery-OTA (`asym-v1`)** across **30 boards from 8 brands**.

> All Wiki pages are version-controlled in [`docs/wiki/`](https://github.com/PylotOS/pylotos/tree/main/docs/wiki), OS/Service/Overlay/Host examples live in [`examples/`](https://github.com/PylotOS/pylotos/tree/main/examples), and the 18 interactive SDK UI/Wireless/Wired/Audio apps live at **[sdk.pylotos.org](https://sdk.pylotos.org/)**.

---

## Start Here & Complete Tutorial Index

### Getting Started & First Flash
- **[PylotOS Developer SDK (`sdk.pylotos.org`)](https://sdk.pylotos.org/)** — 20 SDK tutorials, complete `.pyi` API reference, 18 runnable MicroPython apps, and the 30-board `pylotos-sim` simulator.
- **[Getting Started](Getting-Started)** & **[Supported Boards Matrix (30 Boards)](Supported-Boards)**
- **[First Flash on M5Stack Cardputer ADV](Tutorial-First-Flash-Cardputer-ADV)** & **[First Flash on M5Stack Core2](Tutorial-First-Flash-Core2)**
- **[On-Device UI, Settings & Web Pre-Provisioning](Tutorial-On-Device-UI-and-Settings)**

### OTA, Security, AI MCP & Power Management
- **[Custom Firmware Builder & Modular OTA Guide](Tutorial-Custom-Firmware-and-Modules)** — Protected Core + 32 selectable modules (`camera`, `lvgl`, `edge_ai`, radios, fieldbus), 6 presets, Web Wizard, GitHub Actions Cloud Builder, local CLI/TUI, `409 module_drift` guard & Recovery `:8266` Rescue Push.
- **[Unified Hybrid Asymmetric Recovery-OTA (`asym-v1`)](Tutorial-Asymmetric-OTA-and-Recovery)** — 4/8/16 MiB partitions, 736 KiB pure-C Pull/Push Recovery, ECDSA-P256 signing, health-gated `confirm_boot()`, Safe Mode, SD & BLE DFU recovery.
- **[Security Hardening, Policy Gate & Crash CoreDump QR](Tutorial-Security-Diagnostics-and-MCP-Bridge)** — HMAC NVS / SBv2+FlashEnc / C6 ESP-TEE profiles, `policy.py` (`ALLOW`/`ASK`/`DENY`), and `0x13000` ELF Core Dump + QR.
- **[LAN AI MCP Bridge (15 Tools) & Agent Skills](Tutorial-LAN-AI-MCP-Bridge)** — Autonomous mDNS discovery, atomic deploy + `.bak` rollback, log streaming & live PNG vision screenshots for Claude/Cursor/Windsurf/Gemini.
- **[Power Management (`esp_pm`), ULP Coprocessors & Zero-Touch Onboarding](Tutorial-Power-Management-ULP-and-Onboarding)** — DFS + Tickless Light Sleep, `sleep_sec` dim/sleep, ULP-RISC-V / LP-Core, Captive Portal `:53` & Improv Wi-Fi (Serial & BLE).

### OS Runtime, Wireless & Wired C HAL, Audio, USB & Industrial
- **[OS EventBus, Background Services, App Store & QEMU CI](Tutorial-Events-Services-and-App-Store)** — PubSub `events.py`, isolated `app_runner`, `/apps/services/`, signed `.pylot-app` catalog, PSRAM LVGL & ESP32-S3 QEMU boot smoke CI.
- **[Wireless C HAL (`4W-1..3`) Overview](Tutorial-Wireless-HAL-Audio-and-Ecosystem)** — `hal.net/ble/espnow/rf/nfc/ir/gnss/ieee802154`, zero-copy `MP_STREAM_POLL` `asyncio`, `EU868` 1% duty-cycle & opt-in profiles.
- **[Wired Network & Fieldbus C HAL (`4E-1..3`)](Tutorial-Wired-C-HAL-Ethernet-CAN-RS485)** — Multi-interface `hal.net` (`W5500`/RMII/USB-NCM failover + Bridge policy), unified `hal.can` (TWAI/MCP2515/CAN FD), hardware DE/RE `hal.rs485` & DMX512.
- **[Hardware Overlays (`overlays.py`), `board.json` v2 & GPIO Pin Guard](Tutorial-Hardware-Overlays-and-Pin-Guard)** — Pin-guarded runtime `attach()`, `cardputer_adv_cap_lora1262` RF-switch safety & `/apps/.overlays/*.json`.
- **[Smart Home (`MQTT + Home Assistant`), Modbus RTU/TCP & CAN](Tutorial-Smart-Home-MQTT-and-Industrial-Buses)** — Zero-dep `mqtt_ha.py` Auto-Discovery, `modbus.py` CRC-16/MBAP, `hal_can_twai.c`, W5500 & WireGuard.
- **[Core 0 Full-Duplex DMA I2S Audio, USB OTG & Edge AI](Tutorial-Audio-USB-OTG-and-Edge-AI)** — `ES8311`/`NS4168`/`AW88298`+`ES7210` DMA audio, S3 TinyUSB `cdc_msc_hid`/`host`/`ncm`, Cellular PPP & S3 SIMD Edge AI.
- **[6-Axis IMU, Hardware RTC, microSD `/sd/apps` & Core 0 Web/ACME/SSHv2](Tutorial-Sensors-RTC-MicroSD-and-SSH)** — `BMI270`/`MPU6886`/`QMI8658`, `BM8563` RTC, mutex-safe SD HAL, Let's Encrypt ACME v2 & `:22` SSHv2.
- **[UI/UX & Web Dashboard SDK (`pylotos.ui`)](Tutorial-UI-UX-Dashboard-Kit)** · **[LAN App & Config Manager](Tutorial-LAN-App-and-Config-Manager)** · **[USB `pylot>` TTY & Diagnostics](Tutorial-USB-TTY-and-Diagnostics)**
- **[C HAL & MicroPython Architecture](Tutorial-Architecture-C-and-Python)** · **[Porting a New Board](Porting-a-New-Board)** · **[GitHub PR Workflow](Tutorial-GitHub-PR-Workflow)**

---

## Current Milestone Status

| Phase | Milestone | Status |
| :--- | :--- | :--- |
| **Foundation** | 30 Boards / 8 Brands (`ESP32`/`S3`/`C3`/`C6`), Pure-C HAL (`bus`/`pmic`/`display`/`input`/`imu`/`rtc`/`sdcard`), Core 0 C `:80/:443` ACME, `:8080/:8443` Admin, `:22` SSHv2 & C mDNS | **Completed** |
| **Phase 1 (`asym-v1`)** | Unified Hybrid Asymmetric Recovery-OTA (`ota_0` + `<= 736 KiB` 4-SoC pure-C Recovery in `ota_1`), Health-Gated `confirm_boot()` & Safe Mode | **Completed** |
| **Phase 2A & 2B** | ESP-IDF `v5.5.6`, `ECDSA-P256` OTA Signing, HMAC NVS / SBv2 / C6 TEE, Policy Gate, Flash ELF Core Dump + QR, 15-Tool LAN AI MCP Bridge, `esp_pm` Light Sleep, Captive DNS, Improv Wi-Fi & SD Recovery | **Completed** |
| **Phase 3A & 3B** | OS `EventBus` PubSub, Isolated App/Service Lifecycle, Signed App Store + Quotas, RLE Fonts/Icons/Themes/Notifications, 30-Board Async `pylotos-sim`, Opt-In LVGL & Live ESP32-S3 QEMU Smoke CI | **Completed** |
| **Phase 4 (`4W-1..3`, `4E-1..3`)** | 8-Subsystem Wireless C HAL + Wired Network/Fieldbus C HAL (`hal.net` W5500/RMII/USB-NCM failover, `hal.can`, hardware DE/RE `hal.rs485`/DMX512), Pin-Guarded `attach()` & Overlays, `EU868` Duty-Cycle, Core 0 DMA Audio, BLE DFU, MQTT-HA, Modbus, ULP & Opt-In Profiles | **Completed** |
