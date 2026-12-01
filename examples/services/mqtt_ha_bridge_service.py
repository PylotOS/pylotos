"""Declarative `/apps/services/` MQTT + Home Assistant Auto-Discovery Daemon.

Copy onto a PylotOS device at `/apps/services/mqtt_ha_bridge_service.py` and configure
`mqtt_host` (plus optional `mqtt_user` / `mqtt_pass`) in Settings or NVS.
"""

import asyncio
import time

import hal
from pylotos.config import cfg
from pylotos.events import events
from pylotos.mqtt_ha import MqttHaService

SERVICE_MANIFEST = {
    "name": "mqtt_ha_bridge",
    "version": "1.0.0",
    "autostart": False,
    "caps": ["wifi"],
    "restart_on_crash": True,
}

_t0 = getattr(time, "ticks_ms", lambda: int(time.time() * 1000))()


def _uptime_sec():
    if hasattr(time, "ticks_diff"):
        return max(0, time.ticks_diff(time.ticks_ms(), _t0) // 1000)
    return int(time.time())


async def run_service(stop_event):
    """Connect to MQTT broker, publish Home Assistant discovery, and stream state."""
    host = cfg.get("mqtt_host", "")
    if not host:
        return

    svc = MqttHaService(
        host=host,
        port=int(cfg.get("mqtt_port", 1883)),
        username=cfg.get("mqtt_user", ""),
        password=cfg.get("mqtt_pass", ""),
    )
    await svc.connect()
    await svc.publish_ha_discovery()

    try:
        while not stop_event.is_set():
            mem = hal.mem_info()
            pwr = hal.power_status()
            state = {
                "heap_free": mem.get("heap_free_bytes", 0),
                "uptime_s": _uptime_sec(),
                "battery_pct": pwr.get("battery_pct", 100),
            }
            await svc.publish_state(state)
            events.publish("mqtt.ha_synced", state)
            await asyncio.sleep(15)
    finally:
        await svc.close()
