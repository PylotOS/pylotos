# Tutorial: C HAL & MicroPython Architecture

This tutorial explains how **PylotOS** combines deterministic **pure-C hardware drivers** with an ergonomic **MicroPython OS & app runtime** without modifying a single file inside the upstream `micropython/` repository.

---

## 1. The Four Layers

```text
Layer 3: Python Runtime     -> kernel/pylot/ (frozen ROM OS, POST, UI, Settings, TTY) + /vfs/apps/
Layer 2: C <-> Python Glue  -> cmodules/hal/, cmodules/sys_ota/
Layer 1: Pure-C HAL         -> drivers/ (bus, display, pmic, input, audio) + boards/ (12 profiles)
Layer 0: ESP-IDF v5.5.2     -> FreeRTOS, esp_lcd, i2c_master, spi_master, adc_oneshot, esp_https_ota
```

### Why Separate `drivers/` from `boards/`?
In many embedded projects, LCD, touch, keyboard, battery, and audio drivers are copy-pasted into every board directory. In PylotOS:
- **`drivers/include/*.h`** defines clean C configuration structs and vtables (`hal_pmic_ops_t`, `hal_display_ops_t`, `hal_board_desc_t`, `hal_input_cfg_t`).
- **`drivers/<subsystem>/`** implements reusable chip drivers (`panel_mipi_spi.c`, `boot_splash.c`, `hal_power.c`, `hal_input.c`, `hal_tone.c`, `hal_bus.c`) parameterized by GPIO, I2C, and SPI handles — never hardcoded pins.
- **`boards/<board_id>/`** only defines pinouts (`board_config.h`), flash/PSRAM/partition settings (`sdkconfig.board`), and a concise `board_init.c` wiring the board's peripherals together.

---

## 2. Sub-100 ms Boot Splash & USB-CDC Ordering

1. **ESP-IDF Bootloader** reads `otadata` (`0xF000`) and boots the active app slot (`ota_0` or `ota_1`).
2. **Instant Pure-C Boot Splash (`MICROPY_BOARD_STARTUP`):**
   - `mpconfigboard.h` hooks `MICROPY_BOARD_STARTUP` to `pylotos_board_startup()`.
   - Before the MicroPython VM even starts, `hal_board_init()` initializes shared `i2c_master` / `spi_master` buses, turns on PMIC / LEDC backlight rails, initializes the MIPI-DCS display (`ST7789V2`, `ILI9342C`, `GC9107`, or `GC9A01`), and renders the **PylotOS 2B-2 Winged Microchip Aviator** boot splash in zero-heap scanline strips (`drivers/display/boot_splash.c`).
3. **USB-CDC Enumeration (`mp_usbd_init()`):**
   - `_boot.py` mounts `/vfs` (`LittleFS`) and returns immediately so TinyUSB CDC enumerates on ESP32-S3 (`PylotOS Cardputer ADV`, etc.) without delay.
4. **Power-On Self-Test (POST) & Python OS Shell (`main.py` -> `pylot.os.start()`):**
   - Runs hardware verification, confirms Dual-OTA boot health (`esp_ota_mark_app_valid_cancel_rollback`), and enters the cooperative `uasyncio` UI + USB `pylot>` CLI loop.

---

## 3. Complete `import hal` Python Reference

| Function | Returns | Description |
|---|---|---|
| `hal.board_info()` | `dict` | Board ID, name, SoC, hardware revision (`v1.0`/`v1.1`), kernel version, capability list |
| `hal.has_cap(name)` | `bool` | Check capability (`"display"`, `"keyboard"`, `"touch"`, `"battery"`, `"audio"`, `"psram"`, …) |
| `hal.describe()` | `dict` | Full telemetry snapshot including free heap, PSRAM size, and active Dual-OTA slot |
| `hal.display_info()` | `dict` | `{present, controller, width, height}` |
| `hal.display_backlight(pct)` | `None` | Smooth `0..100%` backlight control via LEDC PWM, AXP192/AXP2101 LDO, or LP5562 I2C |
| `hal.display_fill(rgb565)` | `None` | Fast DMA full-screen solid fill |
| `hal.display_blit(buf, x, y, w, h)` | `None` | Byte-swaps & DMA-streams a little-endian `framebuf.RGB565` buffer (internal SRAM or PSRAM) |
| `hal.power_status()` | `dict` | `{pmic, present, battery_mv, battery_pct, charging}` |
| `hal.power_off()` | `None` | Clean PMIC / power-hold battery shutdown |
| `hal.i2c_scan([port=0])` | `list[int]` | Thread-safe scan of 7-bit I2C addresses (`0x08..0x77`) on shared `i2c_master` bus |
| `hal.input_poll()` | `tuple \| None` | `(type, code, char, modifiers, x, y)` normalized across QWERTY, touch, encoder, and buttons |
| `hal.input_matrix()` | `int` | 64-bit bitmask of held keys on the `4x14` (56-key) Cardputer / Cardputer ADV matrix |
| `hal.boot_btn_pressed()` | `bool` | True if `G0` / `BtnA` is held during boot (triggers detailed interactive POST pause) |
| `hal.beep([freq, ms, vol])` | `None` | Plays tone via `ES8311` I2S codec, direct `NS4168` I2S, or LEDC PWM buzzer |
| `hal.nvs_get_str(ns, key)` | `str \| None` | Reads an ESP-IDF NVS `NVS_TYPE_STR` entry (including Web Flasher pre-provisioned config) |
| `hal.nvs_set_str(ns, key, val)` | `bool` | Writes & commits an ESP-IDF NVS `NVS_TYPE_STR` entry |
| `hal.nvs_erase(ns, key)` | `bool` | Erases & commits an NVS key |
