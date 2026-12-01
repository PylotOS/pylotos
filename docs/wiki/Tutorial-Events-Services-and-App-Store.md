# Tutorial: OS EventBus, Background Services, App Store & QEMU CI

Phase 3 upgrades the PylotOS Python kernel from a single-script launcher into a structured, event-driven operating system with isolated foreground apps, persistent background daemons, a signed capability-aware App Store, opt-in PSRAM LVGL, and live ESP32-S3 QEMU boot verification.

> Full Python API tutorials and 8 runnable example apps are available on the **[PylotOS Developer SDK portal (`sdk.pylotos.org`)](https://sdk.pylotos.org/)**.

---

## 1. Typed OS PubSub EventBus (`kernel/pylotos/events.py`)

System subsystems (`wifi.py`, `os.py`, `ota.py`, `app_runner.py`, `services.py`) publish state transitions onto `pylotos.events.events`:

```text
pylot> events status
pylot> events last wifi.changed
```

User apps and background services subscribe via `events.subscribe(topic, handler)` or `await events.wait_for(topic, timeout_ms=5000)` without tight polling loops.

---

## 2. Foreground App Isolation & Soft-Reset Mode (`app_runner.py`)

Every foreground `/apps/<name>.py` execution runs inside an isolated session tracker:

1. Tracks all `asyncio.Task` objects created while the app is active and cancels orphans on exit.
2. Snapshots `sys.modules` before launch and evicts app-loaded modules on stop so hot-deployed code updates take effect immediately.
3. Invokes **`hal.wireless_reset_app_handles()`** in C — releasing any app-claimed `SX1262` LoRa, `NFC`, `RMT IR`, `ESP-NOW`, or `attach()` expansion pins while preserving `HAL_OWNER_OS` Wi-Fi, mDNS, `:8266` Bridge, and `:80/:443` Web UI!
4. Optional `boot_app_soft_reset` NVS toggle triggers a clean MicroPython VM soft-reset between app transitions when deterministic zero-fragmentation heap reset is desired.

---

## 3. Declarative Background Services (`/apps/services/*.py`)

Place daemon scripts in `/apps/services/` with a `SERVICE_MANIFEST` dictionary (`name`, `autostart`, `caps`, `restart_on_crash`) and `async def run_service(stop_event)`.

Manage services from the `pylot>` console, `:8080` Web Admin, or `:8266` REST API:

```text
pylot> service list
pylot> service start mqtt_ha
pylot> service stop mqtt_ha
```

---

## 4. Signed App Store Catalog & VFS Quotas (`app_store.py`)

- **Capability Filtering:** `filter_catalog(index_doc, only_compatible=True)` matches package `"caps"` (`["display", "lora"]`, `"chips": ["esp32s3"]`) against `hal.describe()`.
- **Storage Quotas:** `check_quota(extra_bytes, quota_kb)` prevents runaway writes from filling `/vfs` LittleFS and starving system configs.
- **Signed `.pylot-app` Bundles:** Verifies `ECDSA-P256` catalog signatures and per-file `SHA-256` digests before atomic commit.

---

## 5. Opt-In PSRAM LVGL Profile & Live ESP32-S3 QEMU Boot Smoke

- **Opt-In LVGL (`--enable-lvgl`):** Boards with `>= 2 MiB` PSRAM (`m5stack_core2`, `m5stack_cores3`, `lilygo_t_deck`, `m5stack_atoms3r`, etc.) can enable `sdkconfig.lvgl` via `python3 tools/build.py --board m5stack_cores3 --enable-lvgl` at **0 bytes** of cost on 0-PSRAM boards.
- **Automated ESP32-S3 QEMU Smoke Test (`tools/qemu_smoke.py`):** Every Pull Request boots the compiled `pylotos-m5stack_cardputer_adv-*-full.bin` image inside `qemu-system-xtensa -machine esp32s3` (with calibrated virtual eFuse `BLK_VERSION_MAJOR=1`) and asserts clean boot from ROM -> Bootloader -> `ota_0` -> `hal_board_init` with zero panics in ~8.7 seconds:

```bash
python3 tools/qemu_smoke.py --image dist/m5stack_cardputer_adv/pylotos-m5stack_cardputer_adv-0.1.0-dev-full.bin
```
