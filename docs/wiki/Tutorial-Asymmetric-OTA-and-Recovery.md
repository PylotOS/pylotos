# Tutorial: Unified Hybrid Asymmetric Recovery-OTA (`asym-v1`)

PylotOS implements an industry-grade **Unified Hybrid Asymmetric Recovery-OTA (`asym-v1`)** architecture across all **30 supported boards** (`4 MiB`, `8 MiB`, and `16 MiB` Flash profiles across `ESP32`, `ESP32-S3`, `ESP32-C3`, and `ESP32-C6`).

Instead of wasting half of flash on two identical symmetrical OS partitions, PylotOS dedicates a compact, permanent **768 KiB pure-C Recovery engine** in `ota_1` (`<= 736 KiB` binary) so `ota_0` and `/vfs` receive maximum room — unlocking Wi-Fi 6 + NimBLE BLE 5.3 coexistence and the full Wireless C HAL even on `4 MiB / 0 PSRAM` RISC-V boards like **M5Stack NanoC6**.

---

## 1. Consolidated `asym-v1` Partition Layout

| Partition | Type / SubType | Offset | 4 MiB Size | 8 MiB Size | 16 MiB Size | Purpose |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| `nvs` | `data/nvs` | `0x9000` | `24 KiB` | `24 KiB` | `24 KiB` | Wi-Fi, OTA staging & fleet config (`provision.py` / `nvs_gen.js` compatible) |
| `otadata` | `data/ota` | `0xF000` | `8 KiB` | `8 KiB` | `8 KiB` | ESP-IDF boot slot selector (`ota_0` vs `ota_1`) |
| `phy_init` | `data/phy` | `0x11000` | `4 KiB` | `4 KiB` | `4 KiB` | RF calibration data |
| `nvs_keys` | `data/nvs_keys` | `0x12000` | `4 KiB` | `4 KiB` | `4 KiB` | HMAC / Flash Encryption NVS keybag |
| `coredump` | `data/coredump` | `0x13000` | `52 KiB` | `52 KiB` | `52 KiB` | Crash ELF Core Dump & panic summary |
| **`ota_0`** | `app/ota_0` | **`0x20000`** | **`2,176 KiB`** | **`3,200 KiB`** | **`4,096 KiB`** | Primary PylotOS Kernel + MicroPython + C HAL |
| **`ota_1`** | `app/ota_1` | `0x240000` / `0x340000` / `0x420000` | **`768 KiB`** | **`768 KiB`** | **`768 KiB`** | Permanent pure-C Hybrid Pull/Push Recovery |
| **`vfs`** | `data/fat` (LittleFS) | After `ota_1` | **`1,024 KiB`** | **`4,096 KiB`** | **`11,392 KiB`** | User `/apps`, `.config`, `.overlays` & data |

> [!WARNING]
> **One-Time Migration from Legacy Symmetric Dual-OTA:** Devices running older pre-`asym-v1` builds must be flashed **once** over USB-C / WebSerial ([pylotos.org/flash](https://pylotos.org/flash/)) with a merged `*-full.bin` image so the new partition table and `ota_1` Recovery image are written. The OTA client enforces `"ota_schema": "asym-v1"` to prevent cross-schema corruption.

---

## 2. How Two-Stage Hybrid Pull & LAN Push OTA Works

1. **GitHub / HTTPS Pull Mode (`sys_ota.stage_pull`):**
   - PylotOS writes target `url`, `sha256`, and optional `ECDSA-P256` `sig` into the shared `pylot_ota` NVS namespace (`cmodules/sys_ota/include/pylot_ota_nvs.h`), switches boot target to `ota_1`, and reboots into **Recovery**.
   - Recovery connects to Wi-Fi, streams `*-ota.bin` into `ota_0`, verifies the ESP-IDF magic header (`0xE9` + `0xABCD5432`), SHA-256 digest, and ECDSA-P256 signature, then boots back into `ota_0`.
2. **LAN Fleet Push Mode (`sys_ota.stage_push` / `:8266/api/ota/push`):**
   - PylotOS generates a one-time cryptographic `push_token` in NVS and reboots into Recovery.
   - Recovery starts a lightweight HTTP receiver on `:8266/api/ota/push`. It **never erases `ota_0`** until `X-Pylot-Token` matches and the first streamed chunk carries valid ESP-IDF magic bytes.

---

## 3. Health-Gated `confirm_boot()` & Safe Mode (`boot_fails >= 3`)

Unlike naive bootloaders that mark an image valid before Python starts, PylotOS defers `sys_ota.confirm_boot()` until **all 7 Power-On Self-Test (POST) stages** complete cleanly (`kernel/pylotos/post.py`).

- Every unconfirmed boot increments `boot_fails`.
- If an update panics or fails POST, the hardware watchdog / bootloader rolls back automatically.
- If a bad `/apps` autostart script causes **`boot_fails >= 3`**, PylotOS enters **Safe Mode** — skipping user `/apps` and background services while keeping USB TTY, `:8080` Admin, and `:8266` LAN recovery online!

---

## 4. Signing Releases (`ECDSA-P256`), Offline SD & Secondary BLE DFU

```bash
# Sign release binaries and embed ECDSA-P256 signatures into manifest.json:
python3 tools/sign_release.py --keygen keys/ota_signing_key.pem
python3 tools/sign_release.py --key keys/ota_signing_key.pem --manifest dist/manifest.json
```

For air-gapped or Wi-Fi-less field maintenance, PylotOS also provides:
- **Offline microSD Recovery:** Place `/sd/update.bin` + `/sd/update.sha256` on a microSD card and run `pylot> sd recover` (or trigger from Admin / Recovery).
- **Secondary NimBLE BLE DFU (`pylotos.ble_dfu`):** Stream chunked, SHA-256 + ECDSA-verified firmware packets over BLE GATT (`50594c4f-5400-4446-5500-000000000001`).
