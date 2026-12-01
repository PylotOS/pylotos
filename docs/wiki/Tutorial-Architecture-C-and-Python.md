# Tutorial: C HAL & MicroPython Architecture

This tutorial explains how **PylotOS** combines deterministic **pure-C hardware drivers** with an ergonomic **MicroPython OS & app runtime** without modifying a single file inside the upstream `micropython/` repository.

---

## 1. The Four Layers

```text
Layer 3: Python Runtime     -> kernel/pylotos/ + pylotos-sdk (UI, Wireless, Events, Services, Store, TTY) + /vfs/apps/
Layer 2: C <-> Python Glue  -> cmodules/hal/ (core + wireless + audio + ulp + can), cmodules/sys_ota/, cmodules/sys_web/
Layer 1: Pure-C HAL         -> drivers/ (bus, display, pmic, input, audio, storage, ulp, wireless) + boards/ (30 profiles)
Layer 0: ESP-IDF v5.5.6     -> FreeRTOS, esp_lcd, i2c_master, spi_master, esp_pm, esp_coex, NimBLE, RMT v2, I2S DMA
```

> Full Python SDK & `import hal` API documentation is hosted at **[sdk.pylotos.org](https://sdk.pylotos.org/)**.

### Why Separate `drivers/` from `boards/`?
In many embedded projects, LCD, touch, keyboard, battery, radio, and audio drivers are copy-pasted into every board directory. In PylotOS:
- **`drivers/include/*.h`** defines clean C configuration structs, lock-free SPSC packet ringbuffers (`hal_wireless_ring.h`), GPIO pin guards (`hal_pin_guard.h`), ISM duty-cycle calculators (`hal_rf_reg.h`), and vtables (`hal_pmic_ops_t`, `hal_display_ops_t`, `hal_rf_ops_t`, `hal_nfc_ops_t`).
- **`drivers/<subsystem>/`** implements reusable chip drivers (`panel_mipi_spi.c`, `boot_splash.c`, `hal_power.c`, `hal_input.c`, `hal_tone.c`, `hal_sdcard.c`, `hal_wireless_core.c`, `hal_rf_sx1262.c`, `hal_rf_cc1101.c`, `hal_nfc_mfrc522.c`, `hal_ir_rmt.c`, `hal_gnss.c`) parameterized by GPIO, I2C, and SPI handles — never hardcoded pins.
- **`boards/<board_id>/`** only defines pinouts (`board_config.h`), declarative v2 capabilities (`board.json` with `radios` and `expansion_ports`), flash/PSRAM/partition settings (`sdkconfig.board`), and a concise `board_init.c`.

---

## 2. Sub-100 ms Boot Splash & USB-CDC Ordering

1. **ESP-IDF Bootloader** reads `otadata` (`0xF000`) and boots the active app slot (`ota_0` or `ota_1`).
2. **Instant Pure-C Boot Splash (`MICROPY_BOARD_STARTUP`):**
   - `mpconfigboard.h` hooks `MICROPY_BOARD_STARTUP` to `pylotos_board_startup()`.
   - Before the MicroPython VM even starts, `hal_board_init()` initializes shared `i2c_master` / `spi_master` buses, turns on PMIC / LEDC backlight rails, initializes the MIPI-DCS display (`ST7789V2`, `ILI9342C`, `GC9107`, or `GC9A01`), and renders the **PylotOS 2B-2 Winged Microchip Aviator** boot splash in zero-heap scanline strips (`drivers/display/boot_splash.c`).
3. **USB-CDC Enumeration (`mp_usbd_init()`):**
   - `_boot.py` mounts `/vfs` (`LittleFS`) and returns immediately so TinyUSB CDC enumerates on ESP32-S3 (`PylotOS Cardputer ADV`, etc.) without delay.
4. **Power-On Self-Test (POST) & Python OS Shell (`main.py` -> `pylotos.os.start()`):**
   - Runs hardware verification, confirms Dual-OTA boot health (`esp_ota_mark_app_valid_cancel_rollback`), and enters the cooperative `uasyncio` UI + USB `pylot>` CLI loop.

---

## 3. Complete `import hal` Python Reference

| Function | Returns | Description |
|---|---|---|
| `hal.board_info()` | `dict` | Board ID, name, SoC, hardware revision (`v1.0`/`v1.1`), kernel version, capability list |
| `hal.has_cap(name)` | `bool` | Check capability (`"display"`, `"keyboard"`, `"touch"`, `"battery"`, `"audio"`, `"psram"`, …) |
| `hal.describe()` | `dict` | Full telemetry snapshot (`api_version: 3`) including heap/DMA/PSRAM, `buses`, and active Dual-OTA slot |
| `hal.bus_info()` | `dict` | Shared `I2C0`/`I2C1` & `SPI` pinouts, transaction/error/recovery counters, Grove `Port.A`, and microSD CS |
| `hal.display_info()` | `dict` | `{present, controller, width, height}` |
| `hal.display_backlight(pct)` | `None` | Smooth `0..100%` backlight control via LEDC PWM, AXP192/AXP2101 LDO, or LP5562 I2C |
| `hal.display_fill(rgb565)` | `None` | Fast DMA full-screen solid fill |
| `hal.display_blit(buf, x, y, w, h)` | `None` | Byte-swaps & DMA-streams a little-endian `framebuf.RGB565` buffer (internal SRAM or PSRAM) |
| `hal.power_status()` | `dict` | `{pmic, present, battery_mv, battery_pct, charging, vbus_present, vbus_mv, current_ma, temp_c}` |
| `hal.power_off()` | `None` | Clean PMIC / power-hold battery shutdown |
| `hal.vibrate(pct[, ms])` | `bool` | Vibration motor control on `AXP192` (`LDO3`) and `AXP2101` (`DLDO1` on Core2 v1.1); alias `hal.power_vibrate` |
| `hal.power_set_charge_ma(ma)` | `bool` | Configure LiPo constant-current charge limit on `AXP192` / `AXP2101` |
| `hal.i2c_init([port, sda, scl, freq])` | `bool` | Initialize or attach to a shared `i2c_master` bus (including on-demand Grove `Port.A`) |
| `hal.i2c_recover([port=0])` | `bool` | 9-clock SCL + STOP bus unstick recovery and controller FIFO reset |
| `hal.i2c_scan([port=0])` | `list[int]` | Thread-safe scan of 7-bit I2C addresses (`0x08..0x77`) on shared `i2c_master` bus |
| `hal.i2c_writeto(port, addr, buf)` | `int` | Mutex-locked raw I2C write via persistent C device handle cache |
| `hal.i2c_readfrom(port, addr, n)` | `bytes` | Mutex-locked raw I2C read via persistent C device handle cache |
| `hal.i2c_writeto_mem(p, a, reg, buf[, addrsize])` | `None` | 8-bit or 16-bit register write without per-call heap churn |
| `hal.i2c_readfrom_mem(p, a, reg, n[, addrsize])` | `bytes` | 8-bit or 16-bit register read (`write-then-read` repeated-START) |
| `hal.input_poll()` | `tuple \| None` | `(type, code, char, modifiers, x, y)` normalized across QWERTY, touch, encoder, and buttons |
| `hal.input_matrix()` | `int` | 64-bit bitmask of held keys on the `4x14` (56-key) Cardputer / Cardputer ADV matrix |
| `hal.boot_btn_pressed()` | `bool` | True if `G0` / `BtnA` is held during boot (triggers detailed interactive POST pause) |
| `hal.beep([freq, ms, vol])` | `None` | Plays tone via `ES8311` I2S codec, direct `NS4168` I2S, or LEDC PWM buzzer |
| `hal.nvs_get_str(ns, key)` | `str \| None` | Reads an ESP-IDF NVS `NVS_TYPE_STR` entry (including Web Flasher pre-provisioned config) |
| `hal.nvs_set_str(ns, key, val)` | `bool` | Writes & commits an ESP-IDF NVS `NVS_TYPE_STR` entry |
| `hal.nvs_erase(ns, key)` | `bool` | Erases & commits an NVS key |

---

## 4. Sharing Internal & Grove `Port.A` I2C Buses from Python (`pylotos.bus`)

Because ESP-IDF v5.5's `i2c_master` driver claims hardware I2C controllers exclusively, user apps should use `pylotos.bus.SharedI2C` or `pylotos.bus.grove_i2c()` instead of `machine.I2C(0)` so Python sensor drivers synchronize cleanly with C HAL polling (`AXP192`/`AXP2101`, `TCA8418`, `FT6336U`):

```python
from pylotos.bus import SharedI2C, grove_i2c

# Share internal I2C0 safely alongside C keyboard/PMIC/touch drivers:
internal = SharedI2C(0)
who_am_i = internal.readfrom_mem(0x68, 0x00, 1)

# Initialize external HY2.0-4P Grove Port.A on demand (board-independent!):
grove = grove_i2c()
print("Grove devices:", [hex(a) for a in grove.scan()])
```
