# Getting Started

This guide walks you through cloning **PylotOS**, running host-side checks locally, and compiling ESP32 firmware either on your machine or through GitHub Actions.

---

## 1. Clone the Repository

PylotOS pins upstream MicroPython (`v1.29.0`) as an unmodified Git submodule:

```bash
git clone --recursive https://github.com/PylotOS/pylotos.git
cd pylotos
```

If you cloned without `--recursive`, initialize only the required ESP32 submodules (much faster than fetching all MicroPython ports):

```bash
git submodule update --init --depth 1 micropython
git -C micropython submodule update --init --depth 1 lib/berkeley-db-1.xx lib/micropython-lib
```

---

## 2. Run Host Tests & Linters Locally (No ESP-IDF Required)

You can validate all partition tables, board JSON schemas, SemVer parsing, and release manifest generation using standard Python 3.11+:

```bash
python -m venv .venv
# Linux / macOS:
source .venv/bin/activate
# Windows (PowerShell):
.\.venv\Scripts\Activate.ps1

pip install ruff pytest
ruff check tools kernel tests
pytest -v
```

---

## 3. Building Firmware

PylotOS targets **ESP-IDF `v5.5.6`** (paired with pinned MicroPython `v1.29.0` and `CONFIG_APP_REPRODUCIBLE_BUILD=y`). For Python app development without compiling C firmware, install **[`pylotos-sdk` (`sdk.pylotos.org`)](https://sdk.pylotos.org/)** instead!

### Option A: Build with GitHub Actions (Zero Local Toolchain)
Every Pull Request and push to `main` automatically compiles the 4 SoC Recovery binaries (`esp32`, `esp32s3`, `esp32c3`, `esp32c6`), `m5stack_cardputer_adv` (Xtensa S3), and `m5stack_nanoc6` (RISC-V C6 + NimBLE), then boots the ESP32-S3 image live inside QEMU (`tools/qemu_smoke.py`).

### Option B: Build Locally with Docker
```bash
docker run --rm -v "$PWD:/work" -w /work espressif/idf:v5.5.6 \
  bash -c ". /opt/esp/idf/export.sh && python3 tools/build.py --board m5stack_cardputer_adv --version 0.1.0-local"
```

### Option C: Build Locally with Native ESP-IDF `v5.5.6`
Inside an activated ESP-IDF `v5.5.6` shell:
```bash
python3 tools/build.py --board m5stack_cardputer_adv --version 0.1.0-local
```

### Build Outputs (`dist/<board>/`)

| File | Purpose | Flash Target |
| :--- | :--- | :--- |
| `pylotos-<board>-<ver>-full.bin` | Complete merged flash image (bootloader + `asym-v1` partition table + `ota_0` OS + `ota_1` pure-C Recovery) | Initial USB / Web Flasher install (`0x1000` on ESP32, `0x0` on S3/C3/C6) |
| `pylotos-<board>-<ver>-ota.bin` | Application-only OS binary (`ota_0`) | Asymmetric Recovery-OTA updates via LAN Push (`:8266`) or GitHub Releases HTTPS Pull |
| `artifact.json` | Build metadata, byte sizes, `"ota_schema": "asym-v1"`, and SHA-256 checksums | Input for `tools/gen_manifest.py` & `tools/sign_release.py` |

---

## 4. Asymmetric Recovery-OTA Updates (LAN Fleet & GitHub Releases)

PylotOS separates **OS Firmware OTA** (updating `ota_0` via the permanent `ota_1` pure-C Recovery engine while preserving NVS credentials and `/apps` user scripts) from **User App OTA** updates:

- **Browser LAN Fleet Updater (`flash/index.html`):** Scans your local Wi-Fi subnet (`:8266`) and mDNS `.local` hosts directly from Chrome/Edge, verifies `*-ota.bin` headers (`0xE9` + `0xABCD5432`), SHA-256 checksums, and optional `ECDSA-P256` signatures, and updates one device or an entire mixed-board fleet in parallel.
- **Unattended Fleet Key (`ota_key`):** Configure an OTA key during USB pre-provisioning (`tools/provision.py --ota-key ...` or the Web Flasher panel) or in on-device **Settings** to authenticate via SHA-256 challenge-response without pressing buttons on each controller.
- **On-Device GitHub Pull, SD & BLE DFU:** Run `ota status`, `ota check`, `ota update`, `ota rollback`, or `sd recover` from the `pylot>` console. See [Tutorial: Asymmetric Recovery-OTA](Tutorial-Asymmetric-OTA-and-Recovery) for full details.
