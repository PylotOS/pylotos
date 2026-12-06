# Custom Firmware Builder & Modular OTA Guide

PylotOS ships with a **modular firmware build system** that lets you choose exactly which C drivers, network servers, radios, and frozen Python subsystems are compiled into your `ota_0` application partition.

This is especially useful when:
- You want to enable large features such as **`camera`** (~180 KiB), **`lvgl`** (~320 KiB), or **`edge_ai`** (~240 KiB) without running out of `ota_0` flash space.
- You are deploying a **headless IoT node** or **4 MiB Flash board** (such as `m5stack_nanoc6` or `m5stack_atoms3_lite`) and want to strip `display_ui`, `web_ui`, `sshd`, `tui`, or unused radios to gain **350–450 KiB** of free flash and lower RAM overhead.
- You want reproducible, version-controlled custom firmware builds via **GitHub Actions (cloud, zero local install)** or **local ESP-IDF CLI / interactive TUI**.

---

## 1. Protected Core vs. 32 Selectable Modules

Every PylotOS firmware image ALWAYS includes three **Protected Core** subsystems that cannot be disabled:

| Core ID | What it provides | Why it is protected |
|---|---|---|
| `core_hal` | Board initialization, GPIO/I2C/SPI bus manager, PMIC power telemetry, `hal.describe()`, embedded `@@PYLOT_FW_META_V1` metadata | Required to boot hardware safely and report board capabilities/modules. |
| `sys_ota` | Dual-slot Asymmetric Recovery-OTA (`asym-v1`), NVS config store, Wi-Fi STA/AP, LAN OTA REST API (`:8266`), ECDSA-P256 verification | Guarantees you can never brick a board by stripping OTA or Wi-Fi recovery. |
| `core_os` | MicroPython runtime, `pylotos.os`, `pylotos.config`, `pylotos.events`, `pylotos.services`, `pylotos.app_store`, `pylotos.tty` (`pylot>`) | Guarantees USB serial access, `/apps` management, and health-gated boot confirmation. |

On top of the Protected Core, you can enable or disable **32 selectable modules** across 5 categories.

---

## 2. Preset Profiles (Start Here!)

Instead of picking 32 checkboxes by hand, start from one of the **6 built-in profiles** and optionally add (`+module`) or remove (`-module`) individual modules:

| Profile | Best For | Key Modules Included | Notes |
|---|---|---|---|
| `default` | Standard official release | Standard per-SoC set (`display_ui`, `web_ui`, `web_admin`, `acme`, `sshd`, `tui`, `mdns`, `improv`, `git_sync`, `ble_dfu`, `ir`, `sdcard`, `sensors`, `overlays`, `mqtt_ha`, `modbus`, plus Xtensa radios/audio/RS-485) | 100% identical to official GitHub Releases. |
| `minimal` | Ultra-lean 4 MiB / headless nodes | `mdns` only (+ Protected Core) | Saves ~350–450 KiB in `ota_0`. **Requires `ota_key` in NVS** for LAN OTA (no display UI). |
| `vision_camera` | Camera & vision boards (ESP32 / ESP32-S3) | `camera`, `display_ui`, `web_ui`, `sdcard`, `mdns`, `improv` | Strips SSH, TUI, unused radios, and Web Admin to give `camera` generous flash & RAM headroom. |
| `headless_iot` | Sensors, gateways, relays (no screen) | `mdns`, `mqtt_ha`, `modbus`, `sensors`, `overlays`, `sshd`, `improv` | No Display UI or Web UI. **Requires `ota_key` in NVS** for LAN OTA. |
| `industrial` | Fieldbus & wired controllers | `can`, `rs485`, `modbus`, `eth_w5500`, `mqtt_ha`, `sshd`, `web_admin`, `tui`, `overlays`, `mdns` | Ideal for DIN-rail / Ethernet / CAN / RS-485 deployments. |
| `full` | Maximum feature set on 16 MiB + PSRAM boards | Every module compatible with the target board's SoC, Flash, and PSRAM | Automatically skips hardware-incompatible modules (e.g. `ieee802154` on S3, `eth_rmii` on S3/C6). |

---

## 3. Complete Reference: All 32 Selectable Modules

### UI & Media (`ui_media`)

| Module ID | Est. Flash | Requirements | Dependencies | What It Does |
|---|---:|---|---|---|
| `display_ui` | ~95 KiB | Any | — | SPI/I2C LCD & OLED panel driver, boot splash, dirty-band `Canvas`, Launcher, Settings, Diagnostics, and on-device `ConfirmDialog`. |
| `lvgl` | ~320 KiB | `>= 4 MiB PSRAM` | `display_ui` | Full LVGL C graphics engine for rich widgets and smooth animations. |
| `audio_stream` | ~35 KiB | Any | — | Core 0 DMA full-duplex I2S audio subsystem (speaker playback & microphone capture). |
| `camera` | ~180 KiB | `ESP32` / `ESP32-S3` (4+ MiB PSRAM recommended) | — | Hardware-independent Camera C-HAL slot (`hal_camera.h`, `HAL_CAP_CAMERA`, `sdkconfig.camera` PSRAM/DMA tuning). |

### Web, Network & Security (`web_net`)

| Module ID | Est. Flash | Requirements | Dependencies | What It Does |
|---|---:|---|---|---|
| `web_ui` | ~85 KiB | Any | — | Native Core 0 App Web Dashboard (`:80` / `:443`) with live UI mirroring and `pylotos.ui` renderer. |
| `web_admin` | ~95 KiB | Any | — | Native Core 0 Web Control Center (`:8080` / `:8443`) for full device administration. |
| `acme` | ~35 KiB | Any | `web_ui` or `web_admin` | Automatic Let's Encrypt ACME v2 TLS certificates (HTTP-01 & DNS-01). |
| `sshd` | ~45 KiB | Any | — | Native C SSHv2 server (`:22`) with password or Ed25519/ECDSA pubkey login. |
| `tui` | ~22 KiB | Any | — | Full-screen windowed ANSI Admin TUI (`pylot> admin` / `mc` over USB or SSH). |
| `mdns` | ~28 KiB | Any | — | Native mDNS responder (`<hostname>.local`) & DNS-SD discovery for Web Flasher and MCP bridge. |
| `improv` | ~18 KiB | Any | — | Improv Wi-Fi BLE & Serial provisioning plus first-boot Captive Portal UDP `:53` responder. |
| `git_sync` | ~16 KiB | Any | — | Automatic GitHub repository polling & `/apps` sync with rollback protection. |
| `wireguard` | ~30 KiB | Any | — | Opt-in WireGuard VPN client tunnel (`sdkconfig.wireguard`). |
| `modem_ppp` | ~45 KiB | Any | — | Cellular LTE/NB-IoT `esp_modem` PPPoS dial-up WAN driver (`sdkconfig.modem_ppp`). |

### Wireless & Radios (`wireless`)

| Module ID | Est. Flash | Requirements | Dependencies | What It Does |
|---|---:|---|---|---|
| `ble_dfu` | ~14 KiB | Any | — | Bluetooth LE DFU service for offline field firmware updates. |
| `ir` | ~18 KiB | Any | — | Hardware RMT Infrared transmitter & receiver (`NEC`, raw pulse trains). |
| `rf_sx1262` | ~22 KiB | Any | — | LoRa SX1262 Sub-GHz transceiver C HAL with ISM duty-cycle & power regulatory guard. |
| `rf_cc1101` | ~14 KiB | Any | — | TI CC1101 Sub-GHz FSK/OOK transceiver C HAL. |
| `nfc` | ~16 KiB | Any | — | 13.56 MHz NFC / RFID reader C HAL (`WS1850S`, `MFRC522`, `PN532`). |
| `gnss` | ~10 KiB | Any | — | Streaming NMEA-0183 & binary UBX-NAV-PVT GPS/GNSS parser. |
| `ieee802154` | ~65 KiB | `ESP32-C6` only | — | Native IEEE 802.15.4 / Thread / Zigbee radio stack (`sdkconfig.c6_802154`). |
| `mqtt_ha` | ~15 KiB | Any | — | Async MQTT client with Home Assistant auto-discovery helpers. |

### Storage & Sensors (`storage_sensors`)

| Module ID | Est. Flash | Requirements | Dependencies | What It Does |
|---|---:|---|---|---|
| `sdcard` | ~35 KiB | Any | — | microSD FAT32 mounting (`/sd`), SD app runner, and offline `/sd/pylotos-recovery.bin` restore. |
| `sensors` | ~14 KiB | Any | — | Onboard 6-axis IMU (`BMI270` / `MPU6886` / `QMI8658`) & hardware RTC (`BM8563`). |
| `overlays` | ~12 KiB | Any | — | Declarative JSON hardware overlays (`pylotos.overlays`) & wireless/wired SDK helpers. |

### Wired, Industrial & Coprocessor/AI (`wired_industrial`, `coproc_ai`)

| Module ID | Est. Flash | Requirements | Dependencies | What It Does |
|---|---:|---|---|---|
| `rs485` | ~12 KiB | Any | — | Half-duplex RS-485 UART driver with automatic DE/RE direction control. |
| `modbus` | ~12 KiB | Any | — | Modbus RTU / TCP master & slave protocol helpers. |
| `can` | ~24 KiB | Any | — | ESP-IDF TWAI CAN 2.0A/B bus driver with hardware acceptance filters. |
| `eth_w5500` | ~38 KiB | Any | — | WIZnet W5500 SPI Ethernet MAC/PHY driver + multi-NIC failover (`sdkconfig.w5500`). |
| `eth_rmii` | ~36 KiB | Classic `ESP32` only | — | Classic ESP32 native EMAC RMII Ethernet (`LAN8720` / `IP101`, `sdkconfig.rmii_eth`). |
| `ulp` | ~28 KiB | `ESP32-S3` / `ESP32-C6` | — | ULP-RISC-V / LP-Core ultra-low-power coprocessor loader (`sdkconfig.ulp`). |
| `edge_ai` | ~240 KiB | `ESP32-S3` + `>= 8 MiB Flash` | — | ESP32-S3 INT8 SIMD Edge AI profile (`ulab` / ESP-NN / ESP-DL / ESP-SR). |

---

## 4. How to Build Custom Firmware (4 Ways)

### Method 1 — Web Flasher Interactive Wizard (Easiest!)

1. Open **[https://pylotos.org/flash/](https://pylotos.org/flash/)** in Chrome or Edge.
2. Select your board from the **Board Selector** at the top (e.g. `M5Stack AtomS3R` or `M5Stack Cardputer ADV`).
3. Open the **Custom Firmware Wizard** panel (`Custom Firmware Wizard & Module Configurator`).
4. **Step 1 (Preset):** Click a Preset Card (e.g. `vision_camera` or `minimal`).
5. **Step 2 (Modules):** Check or uncheck individual modules. Hover or click any module to see its full explanation, dependencies, and Flash cost. Watch the live **`ota_0` Size** meter stay green.
6. **Step 3 (Build):** Pick **Cloud Build (GitHub Actions)** (no local tools required) or **Local CLI / TUI**, and click **Copy** on the generated field values or command.
7. **Step 4 (Flash):** Once built, upload `*-ota.bin` in the **LAN OTA** section (wireless) or flash `*-full.bin` over USB.

---

### Method 2 — GitHub Actions Cloud Builder (No Local ESP-IDF Needed!)

You can compile any custom combination in the cloud for free in ~2–3 minutes:

1. Open the **[Custom Firmware Builder workflow](https://github.com/PylotOS/pylotos/actions/workflows/custom-firmware.yml)** on GitHub.
2. Click the **`Run workflow`** dropdown button on the right side.
3. Fill in the form fields (you can copy these exact values from the Web Flasher Wizard):
   - **`board`**: Exact board folder ID (e.g. `m5stack_cardputer_adv`, `m5stack_atoms3r`, `m5stack_nanoc6`).
   - **`profile`**: One of `default`, `minimal`, `vision_camera`, `headless_iot`, `industrial`, `full`.
   - **`modules`** *(optional)*:
     - **Delta syntax** (adds/removes relative to `profile`): `+camera,-sshd,-nfc`
     - **Explicit list** (replaces `profile` completely): `display_ui,camera,mdns,sdcard`
   - **`security_profile`**: Usually `none` (or `secure_boot_v2` / `flash_enc_dev` / `flash_enc_release`).
   - **`usb_mode`**: Usually `jtag` (ESP32-S3 also supports `cdc_msc_hid`, `host`, `ncm`).
4. Click the green **`Run workflow`** button and wait ~2–3 minutes.
5. Click the finished workflow run, scroll to **Artifacts**, and download **`pylotos-custom-<board>-<profile>.zip`**.
6. Extract the ZIP:
   - **`pylotos-<board>-...-full.bin`** -> For first-time USB flashing (`esptool` or Web Flasher).
   - **`pylotos-<board>-...-ota.bin`** -> For wireless LAN OTA updates (`pylotos.org/flash/` -> LAN OTA -> Upload Custom `.bin`).

Or trigger the exact same cloud build from your terminal using GitHub CLI (`gh`):

```bash
gh workflow run custom-firmware.yml \
  -f board=m5stack_atoms3r \
  -f profile=vision_camera \
  -f modules=+mqtt_ha,-improv
```

---

### Method 3 — Local CLI (`tools/build.py`)

Requires ESP-IDF `v5.5.6` sourced in your shell (`. $IDF_PATH/export.sh`):

```bash
# 1. Inspect available modules, compatibility, and estimated ota_0 usage (works without ESP-IDF!)
python3 tools/build.py --board m5stack_atoms3r --profile vision_camera --list-modules

# 2. Build a preset profile
python3 tools/build.py --board m5stack_atoms3r --profile vision_camera

# 3. Build using delta modifiers (+add, -remove) on top of a profile
python3 tools/build.py --board m5stack_cardputer_adv --profile default --modules +camera,-sshd,-nfc,-rf_cc1101

# 4. Save a reusable JSON or TOML build config
python3 tools/build.py --board m5stack_atoms3r --profile vision_camera --modules +mqtt_ha --save-config my_cam.json

# 5. Rebuild later from the saved config
python3 tools/build.py --build-config my_cam.json
```

Output binaries are written to `dist/<board>/`:
- Default builds keep canonical filenames (`pylotos-<board>-<ver>-ota.bin`, `artifact.json`).
- Custom/profile builds write variant filenames (`pylotos-<board>-<variant>-<ver>-ota.bin`, `artifact-<variant>.json`) and build in an isolated `build/<board>__<variant>/` directory so they never clobber your default build cache.

---

### Method 4 — Interactive Terminal Configurator (`--configure` / `-i`)

Launch a `menuconfig`-style terminal UI (works on Windows PowerShell/Terminal, Linux, and macOS without extra dependencies):

```bash
python3 tools/build.py --board m5stack_cardputer_adv --configure
```

| Key | Action |
|---|---|
| `↑` / `↓` (or `j` / `k`) | Move cursor between modules |
| `Space` / `Enter` | Toggle highlighted module ON / OFF (incompatible modules are locked `[-]`) |
| `1` – `6` | Switch preset profile (`1:default`, `2:minimal`, `3:vision_camera`, `4:headless_iot`, `5:industrial`, `6:full`) |
| `C` | Cycle category filter (`all` -> `ui_media` -> `web_net` -> `wireless` -> `storage_sensors` -> `wired_industrial` -> `coproc_ai`) |
| `S` | Save current selection to a JSON/TOML config file |
| `B` | Confirm selection and immediately start building |
| `Q` | Quit without building |

---

## 5. Module-Aware OTA & Safety Rules

### Inspecting Compiled Modules on a Running Device

Every firmware embeds a self-describing `@@PYLOT_FW_META_V1:{...}` JSON marker in `.rodata` and exposes its profile and modules at runtime:

```text
pylot> modules
Build profile: vision_camera
Caps:          display, camera, sdcard
Modules:       display_ui, camera, web_ui, mdns, improv, sdcard

pylot> modules json
{"build_profile": "vision_camera", "modules": ["display_ui", "camera", ...], "caps": [...]}
```

### Module Drift Guard (`409 module_drift`)

When updating over GitHub Pull OTA or LAN Push OTA (`:8266`), PylotOS compares the running module set against the target firmware's `modules` list:
- If the target firmware **drops any currently active module**, OTA **blocks with HTTP `409 Conflict` (`code: "module_drift"`)** and lists:
  - `missing_modules`: modules that would disappear
  - `added_modules`: newly added modules
  - `affected_apps`: installed `/apps` scripts whose `manifest.json` (`requires_modules`) or imports depend on a removed module
- To proceed intentionally (e.g. switching from `default` to `minimal`), confirm the drift warning in the Web Flasher (`force_module_change: true`) or pass `allow_module_loss=True`.

### Headless Builds (`-display_ui`) & Recovery `:8266` Rescue Push

- **Strict Key Rule:** If `display_ui` is omitted (or no display panel is attached), on-device `ConfirmDialog` approval is impossible. You **must** configure `ota_key` (or `admin_pass`) in NVS (via Web Flasher NVS Pre-Provisioning or `pylot> set ota_key <secret>`). Without a key, LAN OTA returns **`403 Forbidden`**.
- **Recovery Rescue Push (`ota_1`):** If `ota_0` crashes and `lkg_url` is unavailable, Recovery (`ota_1`) checks NVS for `ota_key`/`admin_pass`. If a key is configured, it opens an authenticated `:8266` Rescue Push window (90 s) so the Web Flasher can push a fixed `*-ota.bin` wirelessly. If no key is set, Recovery never opens an unauthenticated port.
- **`boot_app` Isolation:** After switching to a slimmer firmware profile, if an autostarted user app in `/apps` raises `ImportError` for a removed module, PylotOS pauses that app cleanly and still confirms the `ota_0` boot (`safe_boot_check`) instead of triggering a rollback loop.
