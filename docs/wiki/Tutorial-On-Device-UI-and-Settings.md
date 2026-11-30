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

## 3. Unified Control Center Across All 4 Surfaces (`pylotos.admin`)

All device settings share one validated schema (`pylotos.admin`) and one unified **Admin Password / PIN** (`admin_pass`, automatically synchronized with `ota_key`) across four functionally equivalent interfaces:

1. **On-Device Display (`Control Center` — powered by `pylotos.ui` v2):**
   - Replaces legacy Settings & SysInfo with a 7-category adaptive UI (`Overview`, `Network & IP`, `Ports, SSL & SSH`, `Security & PIN`, `Firmware & Boot`, `Display & Power`, `Apps, Git & System`) that renders cleanly across all 8 display archetypes (320×240 TFT, 240×240 Round `GC9A01`, 128×64 / 72×40 1-bit OLED) and 6 input modes.
   - Supports optional **Display PIN Lock** (`ui_pin_lock=True`).
2. **Local Device Web Admin (`:8080` HTTP / `:8443` HTTPS on Core 0):**
   - Dedicated Core 0 C web control panel separate from the `:80`/`:443` user App UI and `:8266` machine REST API.
   - Authenticated with pure-JS SHA-256 nonce challenge-response (zero plaintext passwords on LAN), supports live Wi-Fi AP scanning, Static IPv4, Let's Encrypt ACME / custom PEM upload, Native C SSHv2 config, drag-and-drop `*-ota.bin` flashing, and JSON config backup/restore.
   - **First-Boot Rescue AP:** If **no Wi-Fi SSID is saved** (`wifi_ssid` and `wifi2_ssid` both empty), PylotOS automatically starts `PylotOS-Setup-XXXX` at `http://192.168.4.1:8080`. Once Wi-Fi credentials are stored in NVS, PylotOS **never** opens a Rescue AP during transient router outages.
3. **Windowed ANSI Admin TUI (`mc` / Linux `menuconfig` style) on USB Serial & Native C SSHv2 (`:22`):**
   - Launch from USB Serial with `pylot> admin` (or `setup` / `menuconfig` / `mc`), or connect remotely via `ssh admin@<device-ip>` (ECDH P-256, ECDSA P-256 hostkey, AES-128-CTR, HMAC-SHA2-256, password + `ecdsa-sha2-nistp256` publickey auth).
   - Navigate with Arrow keys, `Tab` (switch panes), `Enter`/`Space` (edit/toggle/action), `F2` / `Ctrl+S` (Save & Apply), `F5` (Refresh), `F9` (CLI), `F10` (Exit). Pressing `Ctrl+A` over USB immediately yields to `mpremote` Raw REPL.
4. **Central Browser Fleet & Bulk Flasher (`https://pylotos.org/flash/`):**
   - **Sequential USB Batch Mode:** Auto-increments `{{index02}}` hostnames and Static IPv4 addresses (`192.168.1.101`, `.102`, ...) after each USB flash, rebuilding the 24 KiB NVS v2 image in browser RAM.
   - **CSV / JSON Fleet Inventory:** Import/export device tables with MAC-first matching and sequential fallback.
   - **LAN Bulk Config Push / Pull & Drift Check:** Pull `/api/admin/state` across selected devices, inspect `IN SYNC` / `DRIFT` badges, push bulk Wi-Fi / IPv4 / Admin Password / SSL / SSH profiles concurrently, or execute **Bulk Locate, Renew SSL, Reboot, Slot Rollback, and Factory Reset** alongside 1-click `:8080`/`:8443` Admin links.

All settings are stored in the dedicated 24 KiB ESP-IDF `nvs` partition (`0x9000`, namespace `"pylotos"`, key `"cfg"`), surviving both soft reboots and Dual-OTA firmware upgrades.

---

## 4. Zero-Touch & Offline Provisioning (`tools/provision.py`)

Before flashing at **[https://pylotos.org/flash/](https://pylotos.org/flash/)**, open **Pre-Configure Wi-Fi & Device Settings** to configure Wi-Fi, Static IPv4, Unified Admin Password, `:8080`/`:8443` Admin, `:22` SSH Public Key, Let's Encrypt ACME, or Sequential Batch Mode. `website/nvs_gen.js` builds a bit-exact 24 KiB ESP-IDF NVS v2 partition (`esp_rom_crc32_le` verified) **100% inside your browser's memory**.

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

Drop any `.py` file into `/apps/` on LittleFS (for example via `mpremote cp my_tool.py :/apps/my_tool.py`) and launch it from **Apps** on the Home screen! Using the `pylotos-sdk` declarative `pylotos.ui.App` API, your app renders automatically on physical displays AND Core 0 `:80`/`:443` Web Dashboards.
