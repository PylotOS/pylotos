# Welcome to the PylotOS Wiki

**PylotOS** (`pylotos.org`) is an open-source, multi-brand **ESP32 MicroPython OS and kernel** combining a **pure-C modular Hardware Abstraction Layer (HAL)**, a **Dual-Core native C Web/Admin/SSH engine**, a **frozen Python application runtime (`pylotos` + `pylotos-sdk`)**, and **Dual-OTA GitHub & LAN Fleet updates** across **30 boards from 8 brands**.

> All Wiki pages are version-controlled in the main repository under [`docs/wiki/`](https://github.com/PylotOS/pylotos/tree/main/docs/wiki) and synced automatically on every merge to `main`.

---

## Start Here

- **[Getting Started](Getting-Started)** — Clone the repo, run local linters/tests, and build firmware via ESP-IDF or GitHub Actions.
- **[Supported Boards Matrix](Supported-Boards)** — All **30 boards across 8 brands** (`ESP32`, `ESP32-S3`, `ESP32-C3`, `ESP32-C6`), memory profiles, and flash offsets.
- **[Tutorial: First Flash on M5Stack Cardputer ADV](Tutorial-First-Flash-Cardputer-ADV)** — Enter ESP32-S3 USB download mode, pre-configure Wi-Fi, flash at `0x0`, and inspect the board.
- **[Tutorial: First Flash on M5Stack Core2](Tutorial-First-Flash-Core2)** — Identify Core2 v1.0 vs. v1.1, flash `*-full.bin` over USB-C at `0x1000`, and explore `pylotos.describe()`.
- **[Tutorial: On-Device UI, Settings & Web Pre-Provisioning](Tutorial-On-Device-UI-and-Settings)** — Explore the 2B-2 Boot Logo, 7-stage POST self-test, unified Control Center (`:8080` Web Admin, Display UI, SSH/USB TUI), and client-side Web Flasher NVS setup.
- **[Tutorial: UI/UX & Web Dashboard SDK (`pylotos.ui`)](Tutorial-UI-UX-Dashboard-Kit)** — Build apps that render simultaneously on ESP32 LCD/OLED panels and Core 0's native C `:80`/`:443` WebServer.
- **[Tutorial: LAN App Manager, Per-Device Configs & Git Auto-Pull](Tutorial-LAN-App-and-Config-Manager)** — Deploy shared `/apps/*.py` scripts with per-device JSON configs, live GitHub/IDE watchers, Dev Hooks, and autonomous ESP32 Git Auto-Pull.
- **[Tutorial: USB `pylot>` TTY, Web Console & Hardware Diagnostics](Tutorial-USB-TTY-and-Diagnostics)** — Use the non-blocking USB/Wi-Fi `pylot>` CLI, browser WebSerial console, `imu`/`time`/`sd`/`mdns` tools, and live hardware diagnostics.
- **[Tutorial: C HAL & MicroPython Architecture](Tutorial-Architecture-C-and-Python)** — Understand how ESP-IDF, C vtables, `USER_C_MODULES`, Core 0 `sys_web`, and frozen Python packages fit together.
- **[Tutorial: Industry-Standard GitHub PR Workflow](Tutorial-GitHub-PR-Workflow)** — Learn how PylotOS uses feature branches, Conventional Commits, automated CI, and Squash & Merge PRs.
- **[Porting a New Board](Porting-a-New-Board)** — Add a new ESP32 board with zero driver duplication.
- **[1-Click Browser Web Flasher](https://pylotos.org/flash/)** — Install PylotOS over USB-C directly from Chrome or Edge onto all 30 supported boards.
- **[PylotOS Website & Docs](https://pylotos.org/)** — Interactive board catalog and searchable documentation.

---

## Current Milestone Status

| Phase | Milestone | Status |
| :--- | :--- | :--- |
| **Phase 1–5** | Dual-OTA Partitions, Pure-C HAL (`bus`/`pmic`/`display`/`input`/`audio`), `sys_ota`, Zero-Touch NVS v2 & Web Flasher | **Completed** |
| **Phase 6.1–6.4** | LAN Fleet `/apps` Studio (`pylotos.org/apps/`), 3-Layer Configs, Watchers, Dev Hooks, Wi-Fi CLI & Git Auto-Pull | **Completed** |
| **Phase 7** | 30 Boards / 8 Brands (`ESP32`/`S3`/`C3`/`C6`), `pylotos-sdk` UI v2, Core 0 C `:80/:443` ACME, `:8080/:8443` Admin, `:22` SSHv2 & ANSI TUI | **Completed** |
| **Phase 8.1** | Unified 6-Axis IMU (`BMI270` / `MPU6886` / `QMI8658`) & `BM8563` Hardware RTC + NTP Sync | **Completed** |
| **Phase 8.2** | Pure-C Mutex-Safe microSD HAL (`drivers/storage/hal_sdcard.c`, 11 SD Boards) & `/sd/apps` Runner | **Completed** |
| **Phase 9.1** | Native `espressif__mdns` `.local` & DNS-SD Service Advertisement, Modal Priority & Docs Sync | **Completed** |
