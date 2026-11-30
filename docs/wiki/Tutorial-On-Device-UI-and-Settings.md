# Tutorial: On-Device UI, Settings & Web Pre-Provisioning

Every display-equipped **PylotOS** controller boots into a responsive, English-language graphical operating environment powered by pure-C SPI DMA (`hal.display_blit`) and an adaptive `framebuf.RGB565` widget toolkit (`kernel/pylotos/ui/`).

---

## 1. Boot Sequence: Sub-100 ms Splash & 7-Stage POST

1. **Instant Pure-C Boot Logo (`< 100 ms`):**
   - Right inside `hal_board_init()`, `drivers/display/boot_splash.c` initializes the display (`ST7789V2`, `ILI9342C`, `GC9107`, or `GC9A01`), turns on the backlight, and draws the **PylotOS 2B-2 Winged Microchip Aviator** splash screen in scanline strips with zero heap overhead.
2. **Power-On Self-Test (`pylotos.post`):**
   - Once USB-CDC and LittleFS (`/`) come online, PylotOS runs a quick (~0.6 s) visual progress bar checking **7 subsystems**:
     1. **Kernel & Dual-OTA Slot** (`ota_0` / `ota_1` + automatic `safe_boot_check()` rollback confirmation)
     2. **Memory** (Free internal SRAM heap + Octal/Quad PSRAM)
     3. **Display Engine** (Controller family & resolution)
     4. **Power & Battery** (`AXP192`, `AXP2101`, or calibrated `adc_oneshot` voltage & percentage)
     5. **Internal I2C0 Bus** (Probes expected onboard sensors/codecs/touch/keyboard ICs)
     6. **LittleFS Storage** (`/` free space in KiB)
     7. **Wi-Fi Auto-Connect** (Starts non-blocking background connection to Primary or Backup SSID)
   - **Tip:** Hold **`G0` (Cardputer ADV)** or **`BtnA`** during boot (or set **Boot Self-Test** to `full` in **Settings**) to pause on the detailed on-screen POST report!

---

## 2. Navigation Across Board Families

| Board Family | Up / Down | Select (`Enter`) | Back (`Esc`) |
|---|---|---|---|
| **Cardputer ADV / Cardputer** | `Fn + ;` / `Fn + .` (or `k` / `j`) | `Enter` | ``Fn + ` `` (`Esc`) or `Backspace` |
| **Core2 / CoreS3** | Tap row directly / bezel `BtnA` | Tap row / bezel `BtnB` | Tap top bar / bezel `BtnC` |
| **Dial** | Rotate bezel clockwise / counter-CW | Press bezel (`GPIO42`) or tap | Long-press bezel (`600 ms`) |
| **Core Basic / Fire / StickC Plus2** | `BtnA` (Up) / `BtnC` or `BtnB` (Down) | Front/middle button | Long-press any button (`600 ms`) |
| **AtomS3 / AtomS3R** | Short-press screen button (`GPIO41`) | Long-press screen (`600 ms`) | Select `<- Back` at top of menu |

---

## 3. On-Device `Settings` App & NVS Persistence

Open **Settings** from the PylotOS Home Launcher to configure:
- **Wi-Fi Scan & Join:** Scans nearby 2.4 GHz networks with live RSSI (`dBm`), prompts for a WPA2 password (using the physical QWERTY keyboard on Cardputer ADV or the on-screen character wheel on button/rotary boards), saves credentials to ESP-IDF NVS, and connects immediately.
- **Primary & Backup Wi-Fi:** Configure both a primary network (e.g. home/office) and a secondary fallback network (e.g. phone hotspot).
- **Brightness & System Sound:** Adjust backlight PWM / PMIC brightness (`20%..100%`) in real time and toggle system audio tones.
- **Startup Mode:** Choose between `launcher` (default GUI), `app` (`/apps` runner), or `repl` (pure MicroPython `>>>` mode).
- **Hostname & OTA Channel:** Customize the DHCP/mDNS hostname and switch between `stable`, `beta`, and `dev` release channels.
- **LAN OTA & OTA Key:** Toggle the local network HTTP OTA service (`:8266`) and optionally set a Fleet OTA Key for SHA-256 challenge-response updates without on-device confirmation prompts.

All settings are stored in the dedicated 24 KiB ESP-IDF `nvs` partition (`0x9000`, namespace `"pylotos"`, key `"cfg"`), surviving both soft reboots and Dual-OTA firmware upgrades.

---

## 4. Zero-Touch Pre-Provisioning in the Web Flasher

Before flashing at **[https://pylotos.org/flash/](https://pylotos.org/flash/)**, click **Pre-Configure Wi-Fi & Device Settings**:

1. Enter your **Primary Wi-Fi**, optional **Backup Hotspot**, **Hostname**, **Timezone**, **Brightness**, and optional **Fleet OTA Key**.
2. Click **Apply Settings to Firmware**.
3. `website/nvs_gen.js` builds a bit-exact 24 KiB ESP-IDF NVS v2 partition (`esp_rom_crc32_le` verified) **100% inside your browser's memory** and patches the `*-full.bin` image at `0x9000 - flash_offset`. Passwords never leave your computer!
4. Click **Connect & Flash PylotOS** (or **Download Configured `*-full.bin`**). On first boot, your board automatically joins your Wi-Fi network!

You can also provision firmware images offline from the command line using `tools/provision.py`:

```bash
python3 tools/provision.py \
  --wifi-ssid "MyLabWiFi" \
  --wifi-pass "SecretPass123" \
  --hostname "pylot-cardputer-adv" \
  --in-bin pylotos-m5stack_cardputer_adv-0.1.0-full.bin \
  --out-bin configured-full.bin \
  --flash-offset 0x0
```

---

## 5. Writing Custom On-Device Python Apps (`/apps/*.py`)

Drop any `.py` file into `/apps/` on LittleFS (for example via `mpremote cp my_tool.py :/apps/my_tool.py`) and launch it from **Apps** on the Home screen! If your script defines `def run(cv):`, PylotOS passes the active `Canvas` instance directly and isolates any uncaught exception so a buggy script never crashes the OS.
