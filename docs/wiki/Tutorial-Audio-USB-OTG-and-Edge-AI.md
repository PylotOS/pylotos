# Tutorial: Core 0 Full-Duplex DMA Audio, USB OTG & Edge AI (`ESP32-S3`)

This guide covers PylotOS's Core 0 I2S digital audio engine, ESP32-S3 TinyUSB Device/Host profiles, cellular PPP modem support, and SIMD Edge AI acceleration.

---

## 1. Core 0 Full-Duplex DMA I2S Audio (`drivers/audio/hal_tone.c`)

On boards with digital I2S codecs (`m5stack_cardputer_adv` & `lilygo_t_embed` with `ES8311` + MEMS mic, `m5stack_core2` & `m5stack_stickc_plus2` with `NS4168` + PDM mic, `m5stack_cores3` with `AW88298` + `ES7210`), PylotOS streams 16-bit PCM audio via DMA buffers pinned to **Core 0** so Python UI rendering on Core 1 never stutters:

```text
pylot> audio info
pylot> audio beep 880 50 45
```

From MicroPython (`import hal`):
- `hal.audio_open(sample_rate=16000, channels=1, enable_rx=True, volume_pct=75)`
- `hal.audio_write(pcm_bytes, timeout_ms=20)`
- `hal.audio_read_into(mic_bytearray, timeout_ms=20)`
- `hal.audio_set_volume(pct)` / `hal.audio_close()`

---

## 2. ESP32-S3 TinyUSB Composite Device & USB OTG Host (`--usb-mode`)

All 16 `esp32s3` boards default to lightweight hardware `USB-Serial-JTAG` (`0 B` TinyUSB flash cost) and support two opt-in USB OTG modes via `tools/build.py`:

```bash
# 1. Composite USB Device (CDC Serial + Mass Storage + HID Keyboard/Mouse/Gamepad):
python3 tools/build.py --board m5stack_cardputer_adv --usb-mode cdc_msc_hid

# 2. USB OTG Host (external USB keyboards, HID barcode scanners, USB-Serial adapters):
python3 tools/build.py --board m5stack_cores3 --usb-mode host
```

---

## 3. Edge AI SIMD (`--enable-edge-ai`) & Cellular PPP (`--enable-modem`)

```bash
# Enable ESP32-S3 PIE 128-bit INT8 SIMD Edge AI profile (PSRAM S3 boards: CoreS3, T-Deck, AtomS3R):
python3 tools/build.py --board m5stack_cores3 --enable-edge-ai

# Enable esp_modem + lwIP PPP for UART LTE-M / NB-IoT modems (>= 8 MiB Flash boards):
python3 tools/build.py --board lilygo_t_deck --enable-modem
```

`tools/build.py` automatically validates chip family, Flash capacity, and PSRAM presence before invoking CMake so incompatible flag combinations fail fast with a clear message.
