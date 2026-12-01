# Tutorial: Smart Home (`MQTT + Home Assistant`) & Industrial Fieldbuses (`Modbus` & `CAN`)

PylotOS includes lightweight, zero-bloat industrial and smart-home protocols ready for both foreground dashboards ([sdk.pylotos.org/examples](https://sdk.pylotos.org/examples/index.html)) and headless `/apps/services/` background daemons ([`examples/services/`](https://github.com/PylotOS/pylotos/tree/main/examples/services)).

---

## 1. MQTT 3.1.1 + Home Assistant Auto-Discovery (`kernel/pylotos/mqtt_ha.py`)

Configure broker credentials via `pylot>` or Web Admin (`mqtt_pass` is automatically masked in public config responses and protected by `policy.py`):

```text
pylot> config set mqtt_host 192.168.1.10
pylot> config set mqtt_port 1883
pylot> config set mqtt_user homeassistant
pylot> config set mqtt_pass <secret>
```

Deploy [`examples/services/mqtt_ha_bridge_service.py`](https://github.com/PylotOS/pylotos/blob/main/examples/services/mqtt_ha_bridge_service.py) to `/apps/services/` and start it:

```text
pylot> service start mqtt_ha_bridge
```

Home Assistant immediately discovers the device (`manufacturer: PylotOS`, `model: <board_id>`) along with `Heap Free`, `Uptime`, `Battery`, and `Wi-Fi RSSI` entities!

---

## 2. Industrial Modbus RTU (`CRC-16`) & Modbus TCP (`MBAP`) (`kernel/pylotos/modbus.py`)

- **Modbus RTU:** `build_rtu_frame(unit_id, func_code, pdu)` & `parse_rtu_frame(raw)` implement polynomial `0xA001` CRC-16 framing for RS-485 transceivers (`M5Stack RS485 Unit`).
- **Modbus TCP (`:502`):** `ModbusTcpClient(host, port=502, unit_id=1)` provides async `read_holding_registers(start_addr, count)` over Wi-Fi or `--enable-w5500` SPI Ethernet.

---

## 3. Native CAN 2.0B / TWAI, W5500 Ethernet & WireGuard VPN

Compile optional industrial interfaces at zero cost to standard builds:

```bash
# Enable CAN/TWAI + W5500 SPI Ethernet + WireGuard encrypted tunnel:
python3 tools/build.py --board m5stack_core2 --enable-can --enable-w5500 --enable-wireguard
```

See [`examples/services/modbus_can_poller_service.py`](https://github.com/PylotOS/pylotos/blob/main/examples/services/modbus_can_poller_service.py) for a complete background daemon combining `ModbusTcpClient` and `hal.can_recv_into()`.
