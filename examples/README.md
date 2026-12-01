# PylotOS OS, Service, Hardware Overlay & Host Examples (`examples/`)

This folder provides production-ready examples for **OS-level services, declarative hardware overlays, multi-radio HIL verification, onboard sensors/SD logging, AI MCP automation, and signed App Store packaging**.

> Looking for **18 interactive UI, Wireless, Wired, Audio & Industrial dashboard apps** you can run right in your browser with `pylotos-sim`? Visit **[sdk.pylotos.org/examples](https://sdk.pylotos.org/examples/index.html)** (or `libs/pylotos-sdk/examples/`).

## Directory Overview

| Path | Target | What It Demonstrates |
| :--- | :---: | :--- |
| [`overlays/cardputer_adv_cap_lora1262.json`](overlays/cardputer_adv_cap_lora1262.json) | `/apps/.overlays/` | Declarative `SX1262` LoRa + `PI4IOE5V6408 @ 0x43 P0` RF-switch guard for Cardputer ADV |
| [`overlays/lilygo_t_embed_cc1101.json`](overlays/lilygo_t_embed_cc1101.json) | `/apps/.overlays/` | Custom `CC1101` Sub-GHz SPI expansion overlay for LilyGO T-Embed |
| [`overlays/m5stack_lan_w5500.json`](overlays/m5stack_lan_w5500.json) | `/apps/.overlays/` | Declarative `W5500` SPI Ethernet (`hal.net.attach_eth`) M-Bus overlay |
| [`overlays/grove_rs485_modbus.json`](overlays/grove_rs485_modbus.json) | `/apps/.overlays/` | Hardware DE/RE `RS-485` (`hal.rs485`) half-duplex Modbus RTU / DMX512 overlay |
| [`services/mqtt_ha_bridge_service.py`](services/mqtt_ha_bridge_service.py) | `/apps/services/` | Background daemon publishing Home Assistant Auto-Discovery + live state over MQTT 3.1.1 |
| [`services/modbus_can_poller_service.py`](services/modbus_can_poller_service.py) | `/apps/services/` | Background industrial `ModbusTcpClient` + CAN/TWAI poller publishing onto `pylotos.events` |
| [`apps/wireless_hil_bench.py`](apps/wireless_hil_bench.py) | `/apps/` | On-device 6-board HIL acceptance bench (`rf`, `espnow`, `nfc`, `ir`, `gnss`, soft-reset cleanup) |
| [`apps/wired_hil_bench.py`](apps/wired_hil_bench.py) | `/apps/` | On-device Wired C HAL HIL bench (`hal.net` routing, filtered `hal.can`, `hal.rs485` DMX512 & reset) |
| [`apps/sensors_rtc_and_sd_logger.py`](apps/sensors_rtc_and_sd_logger.py) | `/apps/` | Unified 6-axis IMU (`BMI270`/`MPU6886`/`QMI8658`), `BM8563` RTC & `/sd/imu_log.csv` writer |
| [`host/mcp_ai_client_demo.py`](host/mcp_ai_client_demo.py) | Host PC | Programmatic JSON-RPC 2.0 stdio client talking to `python3 -m tools.mcp_bridge` (15 tools) |
| [`host/pack_and_sign_app_store.py`](host/pack_and_sign_app_store.py) | Host PC | Packages a `.pylot-app` bundle and signs `apps-index.json` with `ECDSA-P256` |
