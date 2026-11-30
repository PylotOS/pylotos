# Supported Boards Matrix

PylotOS compiles clean, Dual-OTA firmware images for **30 boards across 8 hardware brands** spanning **ESP32 (Xtensa LX6)**, **ESP32-S3 (Xtensa LX7)**, **ESP32-C3 (RISC-V)**, and **ESP32-C6 (RISC-V Wi-Fi 6)** — all discoverable in the **[1-Click Web Flasher](https://pylotos.org/flash/)** and automated release matrix.

---

## M5Stack (13 Boards)

| Board ID | Model | MCU | Flash / PSRAM | Partition Table | USB Offset | Key Peripherals |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `m5stack_cardputer_adv` | **M5Stack Cardputer ADV** | `esp32s3` | 8 MiB / – | `8MiB_ota` | `0x0` | ST7789V2 240×135, TCA8418 I2C QWERTY, BMI270 IMU, ES8311 audio, microSD, IR |
| `m5stack_cardputer` | **M5Stack Cardputer (v1.0 / v1.1)** | `esp32s3` | 8 MiB / – | `8MiB_ota` | `0x0` | ST7789V2 240×135, 74HC138 QWERTY, NS4168/SPM1423 audio, microSD, IR |
| `m5stack_core2` | **M5Stack Core2 (v1.0 & v1.1)** | `esp32` | 16 MiB / 8 MiB | `16MiB_ota` | `0x1000` | ILI9342C 320×240, FT6336U touch, AXP192/AXP2101 auto-detect, MPU6886, BM8563 RTC, microSD |
| `m5stack_cores3` | **M5Stack CoreS3 / CoreS3 SE** | `esp32s3` | 16 MiB / 8 MiB | `16MiB_ota` | `0x0` | ILI9342C 320×240, FT6336U touch, AXP2101 + AW9523B, BMI270, BM8563 RTC, microSD |
| `m5stack_core_basic` | **M5Stack Core Basic (v2.6 / v2.7)** | `esp32` | 16 MiB / – | `16MiB_ota` | `0x1000` | ILI9342C 320×240, IP5306, 3 buttons (A/B/C), microSD, DAC speaker |
| `m5stack_fire` | **M5Stack Fire (v2.6 / v2.7)** | `esp32` | 16 MiB / 8 MiB | `16MiB_ota` | `0x1000` | ILI9342C 320×240, IP5306, MPU6886 IMU, 3 buttons, RGB bars, microSD |
| `m5stack_stickc_plus2` | **M5Stack StickC Plus2** | `esp32` | 8 MiB / 2 MiB | `8MiB_ota` | `0x1000` | ST7789V2 135×240, GPIO4 power-hold, MPU6886 IMU, BM8563 RTC, buzzer, IR |
| `m5stack_atoms3` | **M5Stack AtomS3** | `esp32s3` | 8 MiB / – | `8MiB_ota` | `0x0` | GC9107 128×128, screen button (G41), MPU6886 IMU, IR |
| `m5stack_atoms3r` | **M5Stack AtomS3R** | `esp32s3` | 8 MiB / 8 MiB | `8MiB_ota` | `0x0` | GC9107 128×128, LP5562 backlight, screen button (G41), BMI270 + BMM150, IR |
| `m5stack_atom_lite` | **M5Stack Atom Lite / Matrix** | `esp32` | 4 MiB / – | `4MiB_ota` | `0x1000` | Headless, button (G39), SK6812 RGB (G27), IR (G12) |
| `m5stack_dial` | **M5Stack Dial** | `esp32s3` | 8 MiB / – | `8MiB_ota` | `0x0` | GC9A01 240×240 round, FT3267 touch, rotary encoder, RFID, BM8563 RTC |
| `m5stack_nanoc6` | **M5Stack NanoC6** | `esp32c6` | 4 MiB / – | `4MiB_ota` | `0x0` | RISC-V Wi-Fi 6 / 802.15.4, headless, button (G9), RGB LED, IR |
| `m5stack_stamp_c3` | **M5Stack Stamp C3 / C3U** | `esp32c3` | 4 MiB / – | `4MiB_ota` | `0x0` | RISC-V ultra-compact module, headless, button (G9), RGB LED |

---

## Generic ESP32 DevKits (5 Boards)

| Board ID | Model | MCU | Flash / PSRAM | Partition Table | USB Offset | Key Peripherals |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `generic_esp32` | **Generic ESP32 (4 MiB)** | `esp32` | 4 MiB / – | `4MiB_ota` | `0x1000` | Headless DevKit / WROOM / NodeMCU, UART0 console, BOOT button |
| `generic_esp32s3` | **Generic ESP32-S3 (8 MiB+)** | `esp32s3` | 8 MiB / – | `8MiB_ota` | `0x0` | Headless DevKitC, simultaneous USB-Serial/JTAG + UART0 console |
| `generic_esp32c3` | **Generic ESP32-C3 (4 MiB)** | `esp32c3` | 4 MiB / – | `4MiB_ota` | `0x0` | Headless SuperMini / DevKitM, USB-Serial/JTAG + UART0 console |
| `generic_esp32c3_oled_042` | **Generic ESP32-C3 0.42" OLED** | `esp32c3` | 4 MiB / – | `4MiB_ota` | `0x0` | 72×40 SSD1306 I2C OLED, BOOT button, USB-Serial/JTAG + UART0 |
| `generic_esp32c6` | **Generic ESP32-C6 (4 MiB)** | `esp32c6` | 4 MiB / – | `4MiB_ota` | `0x0` | Headless Wi-Fi 6 DevKitC, USB-Serial/JTAG + UART0 console |

---

## Waveshare (4 Boards)

| Board ID | Model | MCU | Flash / PSRAM | Partition Table | USB Offset | Key Peripherals |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `waveshare_esp32s3_touch_lcd_2` | **Waveshare ESP32-S3-Touch-LCD-2** | `esp32s3` | 16 MiB / 8 MiB | `16MiB_ota` | `0x0` | 320×240 ST7789T3 + CST816D touch, QMI8658 IMU, microSD |
| `waveshare_esp32s3_zero` | **Waveshare ESP32-S3-Zero** | `esp32s3` | 4 MiB / 2 MiB | `4MiB_ota` | `0x0` | Ultra-compact stamp, headless, RGB LED, USB-Serial/JTAG |
| `waveshare_esp32c6_lcd_147` | **Waveshare ESP32-C6-LCD-1.47** | `esp32c6` | 4 MiB / – | `4MiB_ota` | `0x0` | 320×172 ST7789V2 LCD, microSD, RGB LED, Wi-Fi 6 |
| `waveshare_esp32c6_zero` | **Waveshare ESP32-C6-Zero** | `esp32c6` | 4 MiB / – | `4MiB_ota` | `0x0` | Ultra-compact Wi-Fi 6 stamp, headless, RGB LED |

---

## Seeed Studio (3 Boards)

| Board ID | Model | MCU | Flash / PSRAM | Partition Table | USB Offset | Key Peripherals |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `seeed_xiao_esp32s3` | **Seeed Studio XIAO ESP32S3** | `esp32s3` | 8 MiB / 8 MiB | `8MiB_ota` | `0x0` | Thumb-sized XIAO form factor, headless, USB-C native |
| `seeed_xiao_esp32c3` | **Seeed Studio XIAO ESP32C3** | `esp32c3` | 4 MiB / – | `4MiB_ota` | `0x0` | Thumb-sized RISC-V XIAO, headless, USB-C native |
| `seeed_xiao_esp32c6` | **Seeed Studio XIAO ESP32C6** | `esp32c6` | 4 MiB / – | `4MiB_ota` | `0x0` | Thumb-sized Wi-Fi 6 XIAO, headless, USB-C native |

---

## LilyGO, Adafruit, Heltec & Sunton / CYD (5 Boards)

| Board ID | Brand & Model | MCU | Flash / PSRAM | Partition Table | USB Offset | Key Peripherals |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `lilygo_t_deck` | **LilyGO T-Deck / T-Deck Plus** | `esp32s3` | 16 MiB / 8 MiB | `16MiB_ota` | `0x0` | 320×240 ST7789V2, GT911 touch, I2C QWERTY, trackball, microSD |
| `lilygo_t_embed` | **LilyGO T-Embed** | `esp32s3` | 16 MiB / 8 MiB | `16MiB_ota` | `0x0` | 320×170 ST7789V2, rotary encoder, dedicated-SPI microSD |
| `adafruit_feather_esp32s3_tft` | **Adafruit Feather ESP32-S3 TFT** | `esp32s3` | 4 MiB / 2 MiB | `4MiB_ota` | `0x0` | 240×135 ST7789V2 TFT, STEMMA QT I2C, LiPo monitor |
| `heltec_wifi_lora_32_v3` | **Heltec WiFi LoRa 32 V3** | `esp32s3` | 8 MiB / – | `8MiB_ota` | `0x0` | 128×64 SSD1306 OLED, SX1262 LoRa, Vext power control |
| `cyd_esp32_2432s028` | **Sunton CYD 2.8" (ESP32-2432S028)** | `esp32` | 4 MiB / – | `4MiB_ota` | `0x1000` | 320×240 ILI9341, XPT2046 resistive touch, dedicated-SPI microSD |

---

## Building Any Board Locally

```bash
python3 tools/build.py --board <board_id> --version 0.1.0-local
```

Every board build emits both `pylotos-<board_id>-<version>-full.bin` (initial USB flash) and `pylotos-<board_id>-<version>-ota.bin` (GitHub / LAN OTA update).
