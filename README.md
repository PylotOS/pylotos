<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/brand/readme-banner-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/brand/readme-banner-light.svg">
    <img alt="PylotOS — Modular ESP32 MicroPython OS & Dual-OTA Kernel" src="docs/assets/brand/readme-banner-dark.svg" width="100%">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/PylotOS/pylotos/actions/workflows/ci.yml"><img src="https://github.com/PylotOS/pylotos/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/PylotOS/pylotos/actions/workflows/pages.yml"><img src="https://github.com/PylotOS/pylotos/actions/workflows/pages.yml/badge.svg" alt="GitHub Pages"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
  <a href="https://pylotos.org/"><img src="https://img.shields.io/badge/Website-pylotos.org-38BDF8.svg" alt="Website & Docs"></a>
  <a href="https://pylotos.org/flash/"><img src="https://img.shields.io/badge/Web_Flasher-1--Click_USB-F59E0B.svg" alt="Web Flasher"></a>
  <a href="https://github.com/sponsors/PylotOS"><img src="https://img.shields.io/badge/Sponsor-GitHub-EA4AAA.svg" alt="GitHub Sponsors"></a>
  <a href="https://www.patreon.com/PylotOS"><img src="https://img.shields.io/badge/Support-Patreon-FF424D.svg" alt="Patreon"></a>
</p>

**PylotOS** ([pylotos.org](https://pylotos.org/) · [1-Click Web Flasher](https://pylotos.org/flash/)) is an open-source, multi-board **ESP32 MicroPython operating system and kernel** designed with a classic, clean separation between a **pure-C modular Hardware Abstraction Layer (HAL)** and a **Python application runtime**, featuring first-class **GitHub Releases Dual-OTA updates**, **live USB/WLAN display mirroring & PNG screenshots**, and **in-browser Wi-Fi NVS pre-configuration**.

> **Status:** Active development — **30 ESP32 boards across 8 brands** (**M5Stack**, **Generic**, **Waveshare**, **Seeed Studio**, **LilyGO**, **Sunton / CYD**, **Adafruit**, **Heltec**) are supported across `ESP32`, `ESP32-S3`, `ESP32-C3`, and `ESP32-C6`; live website, Web Flasher, App Studio, and USB/WLAN Terminal are live at **[pylotos.org/flash](https://pylotos.org/flash/)**.

---

## Core Design Principles

1. **Pure-C Hardware Layer, Python Runtime:** Time-critical drivers (PMIC, SPI DMA display, capacitive touch, IMU, RTC, shared SPI/I2C bus locking, and HTTPS OTA) live in pure C via ESP-IDF and MicroPython `USER_C_MODULES`. Application logic runs in MicroPython.
2. **Zero Driver Duplication Across Boards:** Reusable chip drivers (`drivers/`) implement strict C vtables (`hal_pmic_ops_t`, `hal_display_ops_t`, etc.) while each board (`boards/<board_id>/`) is a thin declarative profile with runtime hardware probing (e.g., auto-detecting M5Stack Core2 v1.0 `AXP192` vs. v1.1 `AXP2101`).
3. **Anti-Brick GitHub Dual-OTA:** Native C `esp_https_ota` with ESP-IDF's full root CA bundle (`esp_crt_bundle`), HTTP 302 redirect handling, SHA-256 verification, dual `ota_0`/`ota_1` slots, and hardware bootloader rollback (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE`).
4. **Cloud-Free Dev & AI Ecosystem:** Planned LAN WebSocket JSON-RPC bridge (`mDNS` + on-screen 6-digit PIN), self-describing `hal.board.describe()`, repo-bundled `skills/pylotos-dev/SKILL.md`, and local MCP tooling compatible with any AI coding agent or IDE.
5. **Zero-Touch First Flash:** One-click Web Flasher (`flash.pylotos.org`) with client-side NVS Wi-Fi & OTA repo provisioning plus automatic Captive Portal fallback.

---

## Supported Boards (Multi-Brand ESP32 & Generic Portfolio)

PylotOS targets the entire ESP32 family (`ESP32`, `ESP32-S3`, `ESP32-C3`, `ESP32-C6`, and future `ESP32-P4`). All **30 board profiles** below are discovered dynamically by our full-portfolio and release workflows:

### Display, OLED & Handheld Boards (LilyGO, Sunton CYD, Waveshare LCD, Adafruit, Heltec)

| Board ID | Brand | MCU | Display & Input | Flash / PSRAM | USB Offset |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `lilygo_t_deck` | LilyGO | `esp32s3` | 2.8" `320×240` ST7789 + GT911 Touch + QWERTY + Trackball | 16 MiB / 8 MiB Octal | `0x0` |
| `lilygo_t_embed` | LilyGO | `esp32s3` | 1.9" `320×170` ST7789 + Rotary Encoder | 16 MiB / 8 MiB Octal | `0x0` |
| `cyd_esp32_2432s028` | Sunton / CYD | `esp32` | 2.8" `320×240` ILI9341 + XPT2046 Touch | 4 MiB / – | `0x1000` |
| `waveshare_esp32s3_touch_lcd_2` | Waveshare | `esp32s3` | 2.0" `320×240` ST7789 + CST816D Touch | 16 MiB / 8 MiB Octal | `0x0` |
| `waveshare_esp32c6_lcd_147` | Waveshare | `esp32c6` | 1.47" `320×172` ST7789 + microSD | 4 MiB / – | `0x0` |
| `adafruit_feather_esp32s3_tft` | Adafruit | `esp32s3` | 1.14" `240×135` ST7789 + STEMMA QT | 4 MiB / 2 MiB Quad | `0x0` |
| `heltec_wifi_lora_32_v3` | Heltec | `esp32s3` | 0.96" `128×64` SSD1306 I2C OLED + SX1262 LoRa | 8 MiB / – | `0x0` |
| `generic_esp32c3_oled_042` | Generic | `esp32c3` | 0.42" `72×40` SSD1306 I2C OLED | 4 MiB / – | `0x0` |

### Generic ESP32 Line (DevKitC, SuperMini, WROOM, N8/N16)

| Board ID | MCU | Flash / PSRAM | Partition Profile | USB Offset | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `generic_esp32` | `esp32` | 4 MiB / – | `4MiB-ota` | `0x1000` | **CI Verified** |
| `generic_esp32s3` | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | **CI Verified** |
| `generic_esp32c3` | `esp32c3` | 4 MiB / – | `4MiB-ota` | `0x0` | **CI Verified** |
| `generic_esp32c6` | `esp32c6` | 4 MiB / – | `4MiB-ota` | `0x0` | **CI Verified** |

### Seeed Studio XIAO & Waveshare Zero (5 Compact Boards)

| Board ID | Brand | MCU | Flash / PSRAM | Partition Profile | USB Offset |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `seeed_xiao_esp32c3` | Seeed Studio | `esp32c3` | 4 MiB / – | `4MiB-ota` | `0x0` |
| `seeed_xiao_esp32s3` | Seeed Studio | `esp32s3` | 8 MiB / 8 MiB Octal | `8MiB-ota` | `0x0` |
| `seeed_xiao_esp32c6` | Seeed Studio | `esp32c6` | 4 MiB / – | `4MiB-ota` | `0x0` |
| `waveshare_esp32s3_zero` | Waveshare | `esp32s3` | 4 MiB / 2 MiB Quad | `4MiB-ota` | `0x0` |
| `waveshare_esp32c6_zero` | Waveshare | `esp32c6` | 4 MiB / – | `4MiB-ota` | `0x0` |

### M5Stack Portfolio (13 Boards)

| Board ID | MCU | Flash / PSRAM | Partition Profile | USB Offset | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `m5stack_cardputer_adv` | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | **CI Verified (Active Reference)** |
| `m5stack_cardputer` | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | **CI Verified** |
| `m5stack_core2` *(v1.0 & v1.1)* | `esp32` | 16 MiB / 8 MiB | `16MiB-ota` | `0x1000` | **CI Verified (Active Reference)** |
| `m5stack_cores3` | `esp32s3` | 16 MiB / 8 MiB Quad | `16MiB-ota` | `0x0` | **CI Verified** |
| `m5stack_core_basic` | `esp32` | 16 MiB / – | `16MiB-ota` | `0x1000` | **CI Verified** |
| `m5stack_fire` | `esp32` | 16 MiB / 8 MiB | `16MiB-ota` | `0x1000` | **CI Verified** |
| `m5stack_stickc_plus2` | `esp32` | 8 MiB / 2 MiB | `8MiB-ota` | `0x1000` | **CI Verified** |
| `m5stack_atoms3` | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | **CI Verified** |
| `m5stack_atoms3r` | `esp32s3` | 8 MiB / 8 MiB Octal | `8MiB-ota` | `0x0` | **CI Verified** |
| `m5stack_atom_lite` | `esp32` | 4 MiB / – | `4MiB-ota` | `0x1000` | **CI Verified** |
| `m5stack_dial` | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | **CI Verified** |
| `m5stack_nanoc6` | `esp32c6` | 4 MiB / – | `4MiB-ota` | `0x0` | **CI Verified** |
| `m5stack_stamp_c3` | `esp32c3` | 4 MiB / – | `4MiB-ota` | `0x0` | **Full Matrix** |

Full pinout notes and flashing guides are in [Supported Boards](docs/wiki/Supported-Boards.md).

---

## Repository Layout

```text
pylotos/
├── boards/          # Thin board profiles (sdkconfig, mpconfigboard, board_init.c)
├── cmodules/        # MicroPython USER_C_MODULES (hal, sys_ota, sys_bridge)
├── docs/            # Version-controlled Wiki tutorials & Brand Kit (docs/assets/brand/)
├── drivers/         # Reusable pure-C ESP-IDF chip drivers & vtable headers
├── kernel/          # Frozen MicroPython OS layer (boot.py, OTA, Wi-Fi, AppLoader)
├── partitions/      # Standard 4 / 8 / 16 MiB Dual-OTA partition tables
├── tools/           # Build, manifest, provisioning, and static site generator CLIs
├── website/         # GitHub Pages stylesheet & site assets (deployed via Actions)
├── tests/           # Host unit tests (pytest) and on-device self-tests
└── micropython/     # Upstream MicroPython Git submodule (unmodified)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for the full technical design, partition tables, OTA manifest schema, and 7-phase roadmap.

---

## Tutorials & GitHub Wiki

All tutorials and guides live in [`docs/wiki/`](docs/wiki/) and are automatically mirrored to the **[PylotOS GitHub Wiki](https://github.com/PylotOS/pylotos/wiki)**:

- [Getting Started](docs/wiki/Getting-Started.md) — Clone, test locally, and build firmware
- [Supported Boards Matrix](docs/wiki/Supported-Boards.md) — All 12 M5Stack ESP32 / S3 / C6 profiles
- [Tutorial: First Flash on M5Stack Cardputer ADV](docs/wiki/Tutorial-First-Flash-Cardputer-ADV.md) — ESP32-S3 USB download mode, flashing at `0x0`, and REPL verification
- [Tutorial: First Flash on M5Stack Core2](docs/wiki/Tutorial-First-Flash-Core2.md) — Core2 v1.0 vs. v1.1, USB flashing at `0x1000`, and REPL walkthrough
- [Tutorial: C HAL & MicroPython Architecture](docs/wiki/Tutorial-Architecture-C-and-Python.md) — How C vtables, `USER_C_MODULES`, and frozen Python connect
- [Tutorial: GitHub PR Workflow](docs/wiki/Tutorial-GitHub-PR-Workflow.md) — Feature branches, Conventional Commits, CI, and Squash & Merge
- [Porting a New Board](docs/wiki/Porting-a-New-Board.md) — Add another M5Stack or ESP32 board with zero driver duplication
- [Brand Guidelines & Assets](docs/assets/brand/BRAND.md) — Master SVGs, HEX & ESP32 RGB565 palette, favicons, and embedded TFT boot splashes

---

## Quick Start (Building from Source)

### Prerequisites
- **ESP-IDF `v5.5.2`** (matching pinned MicroPython `v1.29.0`) or Docker (`espressif/idf:v5.5.2`)
- **Python 3.11+** and **Git**

### Clone & Build

```bash
git clone --recursive https://github.com/PylotOS/pylotos.git
cd pylotos

# Inside an activated ESP-IDF v5.5.2 environment:
python3 tools/build.py --board m5stack_core2
```

Build outputs are written to `dist/m5stack_core2/`:
- `pylotos-m5stack_core2-<version>-full.bin` — Full merged image for initial USB / Web Flasher installation (`0x1000` on ESP32, `0x0` on ESP32-S3).
- `pylotos-m5stack_core2-<version>-ota.bin` — Application-only image for GitHub Releases OTA updates.

### Running Host Tests & Linters

```bash
python -m pip install pytest ruff
ruff check tools kernel tests
pytest
```

---

## Contributing & Security

- Please read [CONTRIBUTING.md](CONTRIBUTING.md) before opening a Pull Request. All merges to `main` go through Squash & Merge PRs with passing CI.
- Security guidelines and vulnerability reporting are documented in [SECURITY.md](SECURITY.md).
- Licensed under the [MIT License](LICENSE).

*M5Stack and ESP32 are trademarks of their respective owners. PylotOS is an independent open-source project and is not affiliated with or endorsed by M5Stack or Espressif.*
