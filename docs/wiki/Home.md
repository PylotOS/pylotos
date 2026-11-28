# Welcome to the PylotOS Wiki

**PylotOS** (`pylotos.org`) is an open-source, multi-board **ESP32 MicroPython OS and kernel** combining a **pure-C modular Hardware Abstraction Layer (HAL)**, a **Python application runtime**, **GitHub Releases Dual-OTA updates**, and a **cloud-free LAN Dev & AI Bridge**.

> All Wiki pages are version-controlled in the main repository under [`docs/wiki/`](https://github.com/PylotOS/pylotos/tree/main/docs/wiki) and synced automatically on every merge to `main`.

---

## Start Here

- **[Getting Started](Getting-Started)** — Clone the repo, run local linters/tests, and build firmware via ESP-IDF or GitHub Actions.
- **[Supported Boards Matrix](Supported-Boards)** — All 12 M5Stack ESP32 / ESP32-S3 / ESP32-C6 boards, memory profiles, and flash offsets.
- **[Tutorial: First Flash on M5Stack Cardputer ADV](Tutorial-First-Flash-Cardputer-ADV)** — Enter ESP32-S3 USB download mode, flash at `0x0`, and inspect the board in REPL.
- **[Tutorial: First Flash on M5Stack Core2](Tutorial-First-Flash-Core2)** — Identify Core2 v1.0 vs. v1.1, flash `*-full.bin` over USB-C at `0x1000`, and explore `pylot.describe()`.
- **[Tutorial: C HAL & MicroPython Architecture](Tutorial-Architecture-C-and-Python)** — Understand how ESP-IDF, C vtables, `USER_C_MODULES`, and frozen Python packages fit together.
- **[Tutorial: Industry-Standard GitHub PR Workflow](Tutorial-GitHub-PR-Workflow)** — Learn how PylotOS uses feature branches, Conventional Commits, automated CI, and Squash & Merge PRs.
- **[Porting a New Board](Porting-a-New-Board)** — Add a new M5Stack or generic ESP32 board with zero driver duplication.
- **[Brand Guidelines & Assets](https://github.com/PylotOS/pylotos/blob/main/docs/assets/brand/BRAND.md)** — Official Winged Microchip Aviator SVGs, HEX + RGB565 design tokens, favicons, and TFT boot splashes.
- **[PylotOS Website & Docs](https://pylotos.github.io/pylotos/)** — Interactive board catalog and searchable documentation deployed via GitHub Pages.

---

## Current Milestone Status

| Phase | Milestone | Status |
| :--- | :--- | :--- |
| **Phase 1** | Foundation, Dual-OTA Partitions, Core2 Profile, C Modules, CI | **Completed** |
| **Phase 2** | Shared I2C/SPI Bus Manager + AXP192/AXP2101 Auto-Detect PMIC | Next |
| **Phase 3** | `esp_lcd` ILI9342C Display DMA + FT6336U Touch + Shared SPI SD | Planned |
| **Phase 4** | Streaming C `esp_https_ota` + SHA-256 + Hardware Rollback | Planned |
| **Phase 5** | Zero-Touch NVS Provisioning + Staged App OTA + `flash.pylotos.org` | Planned |
| **Phase 6** | Cloud-Free LAN WebSocket Dev Bridge + `skills/pylotos-dev` + MCP | Planned |
| **Phase 7** | Multi-Board Expansion (`generic_esp32`, `m5stack_cores3`, `stickc_plus2`) | Planned |
