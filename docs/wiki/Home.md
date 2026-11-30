# Welcome to the PylotOS Wiki

**PylotOS** (`pylotos.org`) is an open-source, multi-board **ESP32 MicroPython OS and kernel** combining a **pure-C modular Hardware Abstraction Layer (HAL)**, a **Python application runtime**, **GitHub Releases Dual-OTA updates**, and a **cloud-free LAN Dev & AI Bridge**.

> All Wiki pages are version-controlled in the main repository under [`docs/wiki/`](https://github.com/PylotOS/pylotos/tree/main/docs/wiki) and synced automatically on every merge to `main`.

---

## Start Here

- **[Getting Started](Getting-Started)** — Clone the repo, run local linters/tests, and build firmware via ESP-IDF or GitHub Actions.
- **[Supported Boards Matrix](Supported-Boards)** — All 12 M5Stack ESP32 / ESP32-S3 / ESP32-C6 boards, memory profiles, and flash offsets.
- **[Tutorial: First Flash on M5Stack Cardputer ADV](Tutorial-First-Flash-Cardputer-ADV)** — Enter ESP32-S3 USB download mode, pre-configure Wi-Fi, flash at `0x0`, and inspect the board.
- **[Tutorial: First Flash on M5Stack Core2](Tutorial-First-Flash-Core2)** — Identify Core2 v1.0 vs. v1.1, flash `*-full.bin` over USB-C at `0x1000`, and explore `pylotos.describe()`.
- **[Tutorial: On-Device UI, Settings & Web Pre-Provisioning](Tutorial-On-Device-UI-and-Settings)** — Explore the 2B-2 Boot Logo, 7-stage POST self-test, on-device `Settings` app, and client-side Web Flasher NVS setup.
- **[Tutorial: LAN App Manager, Per-Device Configs & Git Auto-Pull](Tutorial-LAN-App-and-Config-Manager)** — Deploy shared `/apps/*.py` scripts with per-device JSON configs, live GitHub/IDE watchers, Dev Hooks, and autonomous ESP32 Git Auto-Pull.
- **[Tutorial: USB `pylot>` TTY, Web Console & Hardware Diagnostics](Tutorial-USB-TTY-and-Diagnostics)** — Use the non-blocking USB CLI, browser WebSerial console, and live 56-key matrix & I2C hardware diagnostics.
- **[Tutorial: C HAL & MicroPython Architecture](Tutorial-Architecture-C-and-Python)** — Understand how ESP-IDF, C vtables, `USER_C_MODULES`, and frozen Python packages fit together.
- **[Tutorial: Industry-Standard GitHub PR Workflow](Tutorial-GitHub-PR-Workflow)** — Learn how PylotOS uses feature branches, Conventional Commits, automated CI, and Squash & Merge PRs.
- **[Porting a New Board](Porting-a-New-Board)** — Add a new M5Stack or generic ESP32 board with zero driver duplication.
- **[1-Click Browser Web Flasher](https://pylotos.org/flash/)** — Install PylotOS over USB-C directly from Chrome or Edge onto all 12 M5Stack boards.
- **[PylotOS Website & Docs](https://pylotos.org/)** — Interactive board catalog and searchable documentation.

---

## Current Milestone Status

| Phase | Milestone | Status |
| :--- | :--- | :--- |
| **Phase 1** | Foundation, Dual-OTA Partitions, Core2 Profile, C Modules, CI | **Completed** |
| **Phase 2** | Shared I2C/SPI Bus Manager (`pylotos.bus`) + `AXP192`/`AXP2101` Auto-Detect PMIC | **Completed** |
| **Phase 3** | `esp_lcd` Display DMA (`ST7789V2`/`ILI9342C`/`GC9107`/`GC9A01`), `FT6336U` Touch & Live RLE-565 Stream | **Completed** |
| **Phase 4** | Streaming C `esp_https_ota` + LAN `:8266` Fleet OTA + SHA-256 + Safe-Boot Rollback | **Completed** |
| **Phase 5** | Zero-Touch NVS Provisioning + Preserved `/apps` Partition + `pylotos.org/flash/` Fleet Manager | **Completed** |
| **Phase 6.1–6.4** | LAN Fleet `/apps` Studio (`pylotos.org/apps/`), 3-Layer Configs, Watchers, Dev Hooks & Device Git Auto-Pull | **Completed** |
| **Phase 7** | Multi-Board Expansion across 12 M5Stack `ESP32` / `ESP32-S3` / `ESP32-C6` Boards | **Completed** |
