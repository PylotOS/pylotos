# Tutorial: USB `pylot>` TTY, Web Console & Hardware Diagnostics

**PylotOS** provides both an interactive on-device **Diagnostics** app and a non-blocking USB Serial **`pylot>`** command-line interface that runs concurrently with the LCD UI at `115200` baud.

---

## 1. Connecting to the USB `pylot>` CLI

You can connect over USB-C in two ways:
1. **Zero-Install Browser Console:** Open **[https://pylotos.org/flash/#web-tty](https://pylotos.org/flash/#web-tty)** in Chrome or Edge and click **Connect USB TTY**.
2. **Terminal (`mpremote`, PuTTY, `screen`, `tio`):**
   ```bash
   mpremote connect auto repl
   ```

Press `Enter` to see the `pylot>` prompt (the LCD UI continues running smoothly in the background!):

```text
pylot> status
Board:    M5Stack Cardputer ADV (esp32s3 v1.0)
Kernel:   0.1.0-dev  |  OTA Slot: ota_0
Memory:   184 KB free heap  |  0 KB PSRAM
Battery:  4120 mV (94%) [GPIO_ADC]
Wi-Fi:    MyLabWiFi  IP=192.168.1.42
```

### Built-In `pylot>` Commands

| Command | Description |
|---|---|
| `help` | List all available `pylot>` commands |
| `status` | Concise summary of board, RAM/PSRAM, battery, Wi-Fi IP, and OTA slot |
| `info` | Machine-readable JSON output of `pylotos.describe()` |
| `selftest` | Run all 7 POST hardware checks and print the ASCII report table |
| `i2c [0\|1\|grove\|info\|recover]` | Scan shared I2C buses, initialize Grove `Port.A` on demand, inspect tx/error counters, or run 9-clock bus recovery |
| `screenshot` / `stream [on\|off]` | Capture or live-mirror the RGB565 LCD over USB-CDC (`@@PYFB` RLE-565) |
| `wifi scan` | Scan nearby 2.4 GHz Wi-Fi access points sorted by RSSI |
| `wifi set <ssid> [pass]` | Save primary Wi-Fi credentials to NVS and connect immediately |
| `config` | Print persisted NVS settings (with Wi-Fi passwords masked) |
| `set <key> <val>` | Update any NVS setting live (e.g. `set brightness 100`, `set sound false`) |
| `reset-config` | Erase NVS settings and restore factory defaults |
| `apps` | List user Python apps installed under `/apps` |
| `beep [hz]` | Play a short test tone on the speaker or buzzer |
| `repl` (or `Ctrl+C`) | Exit `pylot>` into the standard MicroPython `>>>` REPL |
| `reboot` | Soft-reset the microcontroller |

> **Seamless `mpremote` Coexistence:** Whenever `mpremote` (or Thonny / PyMakr) sends `Ctrl+A` (`0x01`) to enter Raw REPL for file transfers (`mpremote ls`, `mpremote cp`), `pylotos.tty` detects it instantaneously and yields the serial stream cleanly!

---

## 2. Interactive On-Device `Diagnostics` App

Select **Diagnostics** on the PylotOS Home screen to test every hardware peripheral interactively:

1. **Input / Key Matrix Tester:**
   - On **Cardputer ADV** (`TCA8418`) and **Cardputer** (`74HC138`), renders a live **`4×14` (56-key) matrix map** at 30 FPS — every physical key lights up in Aviator Gold as you hold it, while the header displays the decoded character, keycode, and active modifiers (`Shift`, `Fn`, `Opt`, `Ctrl`, `Alt`). Press `Esc` (`Fn + `` ` ``) twice to return to the menu.
   - On **Core2 / CoreS3 / Dial**, renders live capacitive touch crosshairs (`X, Y`) and rotary encoder / button events.
2. **Display Color Bars:** Cycles through the official PylotOS 2B-2 color palette bars, pure RGB primaries, white backlight uniformity, and a 1-pixel edge-alignment border test.
3. **I2C Bus Scanner:** Probes `0x08..0x77` on `I2C0` and disambiguates shared M5Stack addresses per board and auto-detected PMIC (`0x34 TCA8418-Kbd` on Cardputer ADV vs `0x34 AXP192-PMIC` on Core2 v1.0 vs `0x34 AXP2101-PMIC` on Core2 v1.1 / CoreS3, and `0x40 INA3221-Mon` vs `0x40 ES7210-ADC`).
4. **Battery & Memory Monitor:** Live-updating auto-detected PMIC (`AXP192`, `AXP2101`, `GPIO_ADC`, `NONE`), battery millivolts (`mV`), state-of-charge (`%`), net charge/discharge current (`mA`), VBUS / PMIC die temperature, free/min/largest-block heap, PSRAM, and LittleFS free space.
5. **Speaker Tone Test:** Plays a 3-note ascending chime (`523 Hz -> 659 Hz -> 784 Hz`) through the board's `ES8311` codec, `NS4168` I2S amp, or PWM buzzer.
