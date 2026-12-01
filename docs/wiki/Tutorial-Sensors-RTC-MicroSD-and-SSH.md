# Tutorial: 6-Axis IMU, Hardware RTC, microSD `/sd/apps` & Core 0 Web/ACME/SSHv2

This guide covers PylotOS's onboard inertial/timekeeping sensors, mutex-safe microSD storage, and Dual-Core native C network servers (`:80/:443` HTTPS + ACME v2, `:8080/:8443` Admin, and `:22` SSHv2).

---

## 1. Unified 6-Axis IMU (`kernel/pylotos/sensors.py`) & `BM8563` RTC (`rtc.py`)

`sensors.imu(port=0)` automatically probes and initializes **`BMI270`** (including its 328-byte ASIC config upload on Cardputer ADV & CoreS3), **`MPU6886`** (Core2, StickC Plus2, AtomS3), or **`QMI8658`** (Waveshare Touch LCD 2) over mutex-locked `SharedI2C`:

```text
pylot> imu
pylot> time status
pylot> time sync
```

See [`examples/apps/sensors_rtc_and_sd_logger.py`](https://github.com/PylotOS/pylotos/blob/main/examples/apps/sensors_rtc_and_sd_logger.py) for a complete app logging `BMI270`/`MPU6886`/`QMI8658` acceleration and `BM8563` UTC timestamps to `/sd/imu_log.csv`.

---

## 2. Pure-C Mutex-Safe microSD HAL & `/sd/apps` Runner (`drivers/storage/hal_sdcard.c`)

Supported across 11 SD-equipped boards (including **shared-SPI** boards like `m5stack_core2`, `lilygo_t_deck`, and `cyd_esp32_2432s028` via `hal_spi_bus_lock()`):

```text
pylot> sd mount
pylot> sd status
pylot> sd ls /sd/apps
```

Apps placed in `/sd/apps/` appear seamlessly in the Launcher and App Manager without consuming internal LittleFS `/vfs` flash!

---

## 3. Core 0 Native C `:80/:443` ACME HTTPS, `:8080` Admin & `:22` SSHv2 (`cmodules/sys_web/`)

All network servers run natively in C on **Core 0 (`PRO_CPU`)** off the MicroPython GIL:

- **`:80` / `:443` Responsive Web Dashboard:** Serves the unified gzipped `ui_renderer.js` ROM asset + automatic Let's Encrypt **ACME v2 (`DNS-01` / `HTTP-01`)** TLS certificate renewal (`pylot> web acme set ...`).
- **`:8080` / `:8443` Unified Web Control Center:** System telemetry, Wi-Fi, OTA, services, and NVS settings.
- **`:22` Native C SSHv2 Server & ANSI TUI:** Connect from any terminal (`ssh admin@pylotos-cardputer.local`) to access the interactive ANSI Control Center or `pylot>` shell.
