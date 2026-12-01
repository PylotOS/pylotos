# Tutorial: Security Hardening, Crash Diagnostics & LAN AI MCP Bridge

This guide covers PylotOS's opt-in hardware security profiles, runtime capability policy gate, Flash ELF Core Dump + QR crash diagnostics, tickless power management, zero-touch Wi-Fi onboarding, and the **15-tool LAN AI Model Context Protocol (MCP) Bridge**.

---

## 1. Opt-In Hardware Security Profiles (`tools/build.py`)

Compile firmware with Espressif hardware-backed security overlays (`ESP-IDF v5.5.6`, `CONFIG_APP_REPRODUCIBLE_BUILD=y`):

```bash
# 1. HMAC-derived NVS Encryption (protects Wi-Fi, ACME, MQTT & fleet keys at rest):
python3 tools/build.py --board m5stack_cardputer_adv --security-profile hmac_nvs

# 2. Secure Boot v2 (RSA-3072 / ECDSA-P256) + XTS-AES Flash Encryption:
python3 tools/build.py --board m5stack_cores3 --security-profile sbv2_fe

# 3. ESP32-C6 Hardware Trusted Execution Environment (ESP-TEE):
python3 tools/build.py --board m5stack_nanoc6 --security-profile tee
```

---

## 2. Runtime Capability Policy Gate (`pylotos.policy`)

Every remote action arriving over `:8266` LAN REST, MQTT command topics, or the AI MCP Bridge passes through `pylotos.policy.evaluate(action, target, source)`:

- **`ALLOW`:** Read-only telemetry (`board.describe`, `sys.mem`, `apps.list`, `apps.logs`, `display.screenshot`, `diag.coredump`).
- **`ASK`:** State-mutating operations (`apps.write`, `apps.run`, `ota.flash`, `sys.reboot`) — prompts for physical on-screen confirmation (`ConfirmDialog`) unless authenticated via `ota_key` challenge-response or an approved local session.
- **`DENY` (Non-Overridable):** Remote reads of secret credentials (`wifi_pass`, `ota_key`, `admin_pass`, `gh_token`, `acme_dns_token`, `mqtt_pass`, or any `*_pass`/`*_token`/`*_secret` key) are **hard-denied** even when session-wide approval is active.

---

## 3. Flash ELF Core Dump (`0x13000`) & On-Screen Crash QR

All 30 boards reserve a dedicated **52 KiB `coredump` partition** (`CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH=y` in ELF format):

- On boot after an unexpected panic or watchdog reset, PylotOS inspects `hal.coredump_info()`, displays a scannable **Crash Summary QR Code** on TFT/OLED panels, and exposes raw ELF download via `:8266/api/diag/coredump` or `pylot> diag coredump`.

---

## 4. Tickless Light Sleep (`esp_pm`) & Zero-Touch Wi-Fi Onboarding

- **Dynamic Frequency Scaling & Automatic Light Sleep:** Configure `sleep_sec` in Settings or call `hal.pm_configure(max_mhz=240, min_mhz=80, light_sleep=True)` to drop idle power automatically between `asyncio` events while smooth-dimming the display before sleep.
- **3 Zero-Touch Wi-Fi Provisioning Paths:**
  1. **Browser Web Flasher NVS v2** (`pylotos.org/flash/`).
  2. **Captive Portal DNS (`:53`):** Connect any phone/laptop to `PylotOS-<XXXX>` AP — captive portal opens the setup wizard automatically.
  3. **Improv Wi-Fi Standard (USB Serial & NimBLE BLE):** Provision Wi-Fi directly from Chrome/Edge or Home Assistant without reflashing.

---

## 5. LAN AI MCP Bridge (`tools/mcp_bridge/` + `skills/pylotos-dev/`)

Connect **Claude Code**, **Cursor**, **Windsurf**, or **Gemini CLI** directly to live PylotOS boards on your LAN with zero cloud dependencies and zero third-party Python packages:

### Configure Your MCP Client (`.mcp.json` / `claude_desktop_config.json`)

```json
{
  "mcpServers": {
    "pylotos": {
      "command": "python3",
      "args": ["-m", "tools.mcp_bridge"],
      "cwd": "/path/to/pylotos"
    }
  }
}
```

### All 15 Exposed MCP Tools
- **Discovery & Telemetry:** `discover_devices` (mDNS `_pylotos._tcp.local.`), `describe_board`, `get_ui_state`, `capture_screenshot` (returns live PNG image directly into AI vision context!), `get_coredump`.
- **App Development Loop:** `list_apps`, `read_app_file`, `deploy_app` (atomic SHA-256 upload + `.bak` crash rollback guard), `run_app`, `stop_app`, `rollback_app`, `read_app_logs`.
- **Config & Fleet OTA:** `get_app_config`, `set_app_config`, `trigger_ota_check`.

Pair this with the repository skill at [`skills/pylotos-dev/SKILL.md`](https://github.com/PylotOS/pylotos/blob/main/skills/pylotos-dev/SKILL.md) and the **[PylotOS Developer SDK (`sdk.pylotos.org`)](https://sdk.pylotos.org/)** so AI agents build, test in `pylotos-sim`, deploy, and visually verify ESP32 apps autonomously.
