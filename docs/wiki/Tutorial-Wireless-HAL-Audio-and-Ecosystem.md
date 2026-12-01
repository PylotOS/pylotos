# Tutorial: Wireless C HAL, Overlays, DMA Audio & Opt-In Profiles

Phase 4 equips PylotOS with a unified **8-subsystem Pure-C Wireless HAL** (`drivers/wireless/*`), pin-guarded expansion overlays (`kernel/pylotos/overlays.py`), **Core 0 Full-Duplex DMA I2S Audio**, industrial CAN/Modbus & MQTT Home Assistant discovery, and **8 zero-cost opt-in build profiles**.

> For complete Python SDK code examples (`lora_mesh_messenger.py`, `espnow_swarm_radar.py`, `nfc_badge_scanner.py`, `ir_universal_remote.py`, `audio_synth_and_industrial.py`), visit **[sdk.pylotos.org](https://sdk.pylotos.org/)**.

---

## 1. The 8 Wireless C HAL Subsystems (`import hal`)

| Subsystem | Supported Hardware / Protocols | Key C HAL Design Features |
| :--- | :--- | :--- |
| **`hal.net`** | Wi-Fi 4 (`ESP32`/`S3`/`C3`), **Wi-Fi 6 `802.11ax` iTWT** (`ESP32-C6`), `esp_coex` | `HAL_OWNER_OS` protected; never torn down when user apps stop or soft-reset. |
| **`hal.ble`** | **NimBLE BLE 4.2 / 5.0 / 5.3** (2M + Long-Range **Coded PHY S=2/S=8**) | NimBLE-only across all 30 boards (BT Classic excluded to protect 4 MiB / 0 PSRAM targets). |
| **`hal.espnow`** | ESP-NOW v1/v2 broadcast & `AES-128-CCM` peers | Static C SPSC ringbuffer (`hal_wireless_ring.h`) + zero-copy `recv_into(buf, meta)`. |
| **`hal.rf`** | Semtech **`SX1262`** LoRa (Heltec V3, LilyGO T-Deck, Cap LoRa-1262) & **`CC1101`** Sub-GHz | Zero SPI in `DIO1` ISR; `hal_spi_bus_lock()` shared-SPI safety; sliding 1-hour **`EU868` 1% (`36 s/hr`)** duty-cycle enforcer (`hal_rf_reg.h`). |
| **`hal.nfc`** | **`WS1850S`** (`M5Stack Dial @ 0x28`), **`MFRC522`**, **`PN532`** | Mutex-safe shared `I2C0` / `SPI` ISO14443A UID polling & block R/W; NDEF decoding in `pylotos.wireless`. |
| **`hal.ir`** | Hardware **ESP-IDF RMT v2** (`30..60 kHz` carrier TX/RX) | Onboard IR TX ready on Cardputer, Cardputer ADV, StickC Plus2, Atom Lite, AtomS3/R & NanoC6 (`0%` CPU bit-banging). |
| **`hal.gnss`** | Streaming C **NMEA-0183 (`GGA`/`RMC`) & `UBX-NAV-PVT`** parser | Fixed-point `lat_e7` / `lon_e7` / `alt_mm` parser (`hal_gnss_parser.h`) — zero per-second Python string GC churn. |
| **`hal.ieee802154`** | Native **ESP32-C6 IEEE 802.15.4** raw MAC / Thread / Zigbee | Opt-in `--wireless-profile 802154\|thread\|zigbee` keeping default 4 MiB C6 builds lean. |

---

## 2. `board.json` v2, Pin Guard & Hardware Overlays (`pylot> overlay`)

Every board profile in `boards/*/board.json` declares its factory `"radios"` and free `"expansion_ports"` (`grove_a`, `ext_cap`), reflected live in `hal.describe()["wireless"]` and `hal.describe()["expansion_ports"]`.

`hal_pin_guard.h` blocks any runtime `attach()` attempt that collides with Flash/PSRAM, USB D+/D-, LCD SPI, keyboard, or `POWER_HOLD` pins (`OSError(EBUSY)`).

### Interactive `pylot>` CLI Commands

```text
pylot> wireless status
pylot> wireless region EU868
pylot> overlay list
pylot> overlay apply cardputer_adv_cap_lora1262 --persist
pylot> audio info
pylot> audio beep 880 60 50
```

*Safety Highlight:* The built-in `cardputer_adv_cap_lora1262` overlay automatically configures `PI4IOE5V6408 @ 0x43` pin `P0` so the RF antenna switch is driven before `SX1262` PA transmission.

---

## 3. Core 0 Full-Duplex DMA I2S Audio, MQTT-HA & Industrial Buses

- **Core 0 DMA I2S Audio (`drivers/audio/hal_tone.c`):** Full-duplex 16-bit PCM TX/RX (`hal.audio_open`, `audio_write`, `audio_read_into`) for `ES8311` + MEMS mic, `NS4168` + PDM mic, and `AW88298` + `ES7210`, plus click-free envelope `hal.beep()`.
- **MQTT + Home Assistant Auto-Discovery (`kernel/pylotos/mqtt_ha.py`):** Zero-dependency MQTT 3.1.1 client publishing `homeassistant/sensor/pylotos_<node>/*/config` from `hal.describe()` with `policy.py` command validation.
- **CAN/TWAI & Modbus RTU/TCP (`drivers/bus/hal_can_twai.c`, `kernel/pylotos/modbus.py`):** Native CAN 2.0B frame TX/RX and CRC-16 / MBAP PLC communication.

---

## 4. Zero-Cost Opt-In Build Profiles (`tools/build.py`)

Optional subsystems compile to **0 bytes** unless requested at build time (with automatic SoC & Flash-size guards in `tools/build.py`):

```bash
# ESP32-S3 TinyUSB Composite Device (CDC + MSC + HID) or USB Host:
python3 tools/build.py --board m5stack_cores3 --usb-mode cdc_msc_hid
python3 tools/build.py --board m5stack_cores3 --usb-mode host

# ESP32-C6 IEEE 802.15.4 / Thread / Zigbee radio profile:
python3 tools/build.py --board m5stack_nanoc6 --wireless-profile 802154

# Ultra-Low-Power Coprocessor (ESP32-S3 ULP-RISC-V / ESP32-C6 LP-Core):
python3 tools/build.py --board m5stack_cardputer_adv --enable-ulp

# Cellular PPP Modem, CAN/TWAI, Edge AI (SIMD), W5500 Ethernet & WireGuard VPN:
python3 tools/build.py --board lilygo_t_deck --enable-modem --enable-can --enable-edge-ai
python3 tools/build.py --board m5stack_core2 --enable-w5500 --enable-wireguard
```
