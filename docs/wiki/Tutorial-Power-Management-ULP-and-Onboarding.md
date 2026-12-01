# Tutorial: Power Management (`esp_pm`), ULP Coprocessors & Zero-Touch Onboarding

This guide details Phase 2B & Phase 4B power management, ultra-low-power coprocessors, zero-touch Wi-Fi onboarding, and offline microSD recovery.

---

## 1. `esp_pm` DFS, Tickless Light Sleep & `sleep_sec` Dimming

All 30 boards build with `CONFIG_PM_ENABLE=y` and `CONFIG_FREERTOS_USE_TICKLESS_IDLE=y` (`boards/common/sdkconfig.common`):

- **Automatic Idle Lifecycle (`sleep_sec`):** Set `sleep_sec` (e.g., `60`) in Settings or via `pylot> config set sleep_sec 60`. At `75%` of the timeout, PylotOS smoothly dims the LCD backlight; at `100%`, it puts the panel to sleep (`hal.display_sleep(True)`) and enables low-power CPU scaling until any key, touch, encoder, or button event arrives.
- **C HAL Peripheral Locks:** Active SPI DMA, RMT IR, and SX1262 LoRa transactions acquire `ESP_PM_APB_FREQ_MAX` only for the duration of the burst, allowing FreeRTOS to enter Automatic Light Sleep during `asyncio` idle waits.
- **Python Control:** Call `hal.pm_configure(max_mhz=240, min_mhz=80, light_sleep=True)`, `hal.pm_locks()`, `hal.light_sleep(ms)`, or `hal.deep_sleep(ms)`.

---

## 2. ULP-RISC-V (`ESP32-S3`) & LP-Core (`ESP32-C6`) (`--enable-ulp`)

Compile with `--enable-ulp` (`drivers/ulp/hal_ulp.c`) to run `7–15 µA` threshold monitors while the main cores sleep:

```bash
python3 tools/build.py --board m5stack_cardputer_adv --enable-ulp
```

Exchange 32-bit state words safely between MicroPython and the ULP program via `hal.ulp_write_shared(idx, val)` and `hal.ulp_read_shared(idx)`.

---

## 3. Captive Portal DNS (`:53`), Improv Wi-Fi & Offline SD Recovery

1. **Web Flasher NVS v2 (`pylotos.org/flash/`):** Client-side `24 KiB` NVS image (`nvs_gen.js`) pre-configures primary/secondary Wi-Fi SSIDs, hostname, timezone, and fleet `ota_key`.
2. **Captive Portal DNS (`kernel/pylotos/captive_dns.py`):** When unconfigured, PylotOS opens SoftAP `PylotOS-<MAC4>` and answers UDP `:53` DNS queries so mobile phones and laptops automatically open the setup portal.
3. **Improv Wi-Fi (`kernel/pylotos/improv.py`):** Supports both **Improv Serial** (over USB-CDC/UART) and **Improv BLE** (over NimBLE GATT, including all 5 `ESP32-C6` boards).
4. **Offline microSD Recovery (`kernel/pylotos/storage.py`):** Place `/sd/update.bin` + `/sd/update.sha256` (and optional `/sd/config.json`) on FAT32 microSD and run `pylot> sd recover`.
