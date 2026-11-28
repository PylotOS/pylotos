# Supported Boards Matrix

PylotOS compiles clean, Dual-OTA firmware images for **12 M5Stack controllers** spanning **ESP32 (Xtensa LX6)**, **ESP32-S3 (Xtensa LX7)**, and **ESP32-C6 (RISC-V)** — all validated automatically on every Pull Request in GitHub Actions.

---

## Complete M5Stack Portfolio

| Board ID | Model | MCU | Flash / PSRAM | Partition Table | USB Flash Offset | Key Peripherals |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `m5stack_cardputer_adv` | **M5Stack Cardputer ADV** | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | ST7789V2 240×135, TCA8418 I2C kbd, BMI270, ES8311, SD, IR |
| `m5stack_cardputer` | **M5Stack Cardputer v1.0/v1.1** | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | ST7789V2 240×135, 74HC138 kbd, NS4168/SPM1423, SD, IR |
| `m5stack_core2` | **M5Stack Core2 (v1.0 & v1.1)** | `esp32` | 16 MiB / 8 MiB | `16MiB-ota` | `0x1000` | ILI9342C 320×240, FT6336U, AXP192/AXP2101, MPU6886, BM8563, SD |
| `m5stack_cores3` | **M5Stack CoreS3 / SE** | `esp32s3` | 16 MiB / 8 MiB Quad | `16MiB-ota` | `0x0` | ILI9342C 320×240, FT6336U, AXP2101, AW9523B, BMI270, BM8563, SD |
| `m5stack_core_basic` | **M5Stack Core Basic** | `esp32` | 16 MiB / – | `16MiB-ota` | `0x1000` | ILI9342C 320×240, IP5306, 3 buttons (A/B/C), SD, DAC speaker |
| `m5stack_fire` | **M5Stack Fire** | `esp32` | 16 MiB / 8 MiB | `16MiB-ota` | `0x1000` | ILI9342C 320×240, IP5306, MPU6886, 3 buttons, RGB bars, SD |
| `m5stack_stickc_plus2` | **M5Stack StickC Plus2** | `esp32` | 8 MiB / 2 MiB | `8MiB-ota` | `0x1000` | ST7789V2 135×240, GPIO4 power-hold, MPU6886, BM8563, buzzer, IR |
| `m5stack_atoms3` | **M5Stack AtomS3** | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | GC9107 128×128, screen button (G41), MPU6886, IR |
| `m5stack_atoms3r` | **M5Stack AtomS3R** | `esp32s3` | 8 MiB / 8 MiB Octal | `8MiB-ota` | `0x0` | GC9107 128×128, screen button (G41), BMI270 + BMM150, IR |
| `m5stack_atom_lite` | **M5Stack Atom Lite / Matrix** | `esp32` | 4 MiB / – | `4MiB-ota` | `0x1000` | Headless, button (G39), SK6812 RGB (G27), IR (G12) |
| `m5stack_dial` | **M5Stack Dial** | `esp32s3` | 8 MiB / – | `8MiB-ota` | `0x0` | GC9A01 240×240 round, FT3267 touch, rotary encoder, RFID, BM8563 |
| `m5stack_nanoc6` | **M5Stack NanoC6** | `esp32c6` | 4 MiB / – | `4MiB-ota` | `0x0` | RISC-V Wi-Fi 6/BLE/802.15.4, headless, button (G9), RGB LED, IR |

---

## Building Any Board Locally

```bash
python3 tools/build.py --board <board_id> --version 0.1.0-local
```

Every board build emits both `pylotos-<board_id>-<version>-full.bin` (initial USB flash) and `pylotos-<board_id>-<version>-ota.bin` (GitHub Releases OTA update).
