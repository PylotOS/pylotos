# Wired Network & Industrial Fieldbus C HAL (`4E-1..3`)

PylotOS implements a unified pure-C Wired Network and Industrial Fieldbus HAL on top of ESP-IDF v5.5.6 (`drivers/include/hal_wired_core.h`, `drivers/include/hal_wired.h`, `drivers/wired/*`, `cmodules/hal/mod_hal_wired.c`) with strict flash dead-stripping on 4 MiB / 0 PSRAM boards.

> Looking for interactive MicroPython examples and `pylotos-sim` loopback tutorials? Visit **[sdk.pylotos.org](https://sdk.pylotos.org/docs/Tutorial-Wired-Network-Ethernet-and-USB-NCM.html)**.

---

## 1. Architecture & Resource Ownership

| Subsystem | C Driver | Hardware Support | Ownership | Soft-Reset Behavior |
| :--- | :--- | :--- | :--- | :--- |
| **`hal.net`** | `drivers/wired/hal_net_wired.c` | W5500 SPI Ethernet (all 4 SoCs), Classic `esp32` RMII EMAC (`LAN8720`/`IP101`), `esp32s3` TinyUSB CDC-NCM, Wi-Fi STA | **`HAL_OWNER_OS`** | Survives `stop_app()` & soft-reset |
| **`hal.can`** | `drivers/wired/hal_can_bus.c` | Native TWAI (`esp32`/`s3`/`c3`/`c6`) + external SPI `MCP2515` / `MCP2518FD` (CAN FD up to 64 B) | **`HAL_OWNER_APP`** | Released deterministically by `hal.wired_reset_app_handles()` |
| **`hal.rs485`** | `drivers/wired/hal_rs485.c` | Hardware DE/RE `UART_MODE_RS485_HALF_DUPLEX` + microsecond `tx_break()` (DMX512) | **`HAL_OWNER_APP`** | Released deterministically by `hal.wired_reset_app_handles()` |

---

## 2. Multi-Interface Priority & Hot-Plug Failover

Default route priorities in `hal_wired_core.h`:
1. `eth_spi` (W5500 SPI Ethernet) — priority **`100`**
2. `eth_rmii` (Classic ESP32 Internal EMAC) — priority **`90`**
3. `usb_ncm` (ESP32-S3 USB-OTG CDC-NCM) — priority **`80`**
4. `wifi_sta` (Onboard Wi-Fi STA) — priority **`50`**
5. `ppp_uart` (Cellular / Serial PPP) — priority **`20`**

Whenever an `ETHERNET_EVENT_CONNECTED`, `ETHERNET_EVENT_DISCONNECTED`, or `IP_EVENT_ETH_GOT_IP` event fires on Core 0, `hal_net_route_recompute()` selects the highest-priority interface with `link_up && has_ip` and updates LwIP's default netif via `esp_netif_set_default_netif()`.

### Restricting the LAN AI MCP Bridge (`:8266`) to Wired NICs

```python
import hal
from pylotos.policy import policy

hal.net.set_bridge_ifaces(["eth_spi", "eth_rmii", "usb_ncm"])
policy.set_bridge_ifaces(["eth_spi", "eth_rmii", "usb_ncm"])
```

---

## 3. Build Opt-In Flags & 4 MiB Flash Protection

All wired C drivers default to dead-stripped (`=0`) on 4 MiB / 0 PSRAM targets (`esp32c3`, `esp32c6`) so `m5stack_nanoc6` stays comfortably under the `2,195,456 B` CI ceiling.

```bash
# Classic ESP32 with internal RMII EMAC (LAN8720/IP101)
python3 tools/build.py --board m5stack_core2 --enable-rmii

# ESP32-S3 with TinyUSB CDC-NCM Virtual Ethernet NIC
python3 tools/build.py --board m5stack_cores3 --usb-mode ncm

# Enable Hardware DE/RE RS-485 & DMX512 driver
python3 tools/build.py --board m5stack_cores3 --enable-rs485
```

`tools/build.py` enforces SoC compatibility at build time: `--enable-rmii` rejects non-`esp32` boards, and `--usb-mode ncm` rejects non-`esp32s3` boards.

---

## 4. USB TTY Diagnostics & Declarative Overlays

Inspect live wired routes and bus counters over USB Serial (`pylot>`):

```text
pylot> wired status
pylot> wired net
pylot> wired can
pylot> wired rs485
pylot> wired reset
```

Apply verified wired expansion overlays without writing pin boilerplate:

```text
pylot> overlay apply m5stack_lan_w5500 save
pylot> overlay apply grove_can_twai
pylot> overlay apply grove_rs485_unit
```

See also:
- [`examples/overlays/m5stack_lan_w5500.json`](https://github.com/PylotOS/pylotos/blob/main/examples/overlays/m5stack_lan_w5500.json)
- [`examples/overlays/grove_rs485_modbus.json`](https://github.com/PylotOS/pylotos/blob/main/examples/overlays/grove_rs485_modbus.json)
- [`examples/apps/wired_hil_bench.py`](https://github.com/PylotOS/pylotos/blob/main/examples/apps/wired_hil_bench.py)
