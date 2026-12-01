"""Declarative `/apps/services/` Industrial Modbus TCP & CAN/TWAI Poller.

Polls Holding Registers over `ModbusTcpClient` and checks inbound CAN 2.0B frames,
publishing normalized `industrial.telemetry` events onto `pylotos.events`.
"""

import asyncio

import hal
from pylotos import app_config
from pylotos.events import events
from pylotos.modbus import ModbusTcpClient

SERVICE_MANIFEST = {
    "name": "modbus_can_poller",
    "version": "1.0.0",
    "autostart": False,
    "caps": ["wifi"],
    "restart_on_crash": True,
}


async def run_service(stop_event):
    """Background industrial fieldbus poller."""
    conf = app_config.load(
        defaults={"plc_host": "", "plc_port": 502, "unit_id": 1, "can_tx": 2, "can_rx": 1},
        app_name="modbus_can_poller",
    )
    can_buf = bytearray(8)
    can_ready = False
    try:
        can_ready = bool(hal.can_init(int(conf["can_tx"]), int(conf["can_rx"]), 500000, True))
    except Exception:
        can_ready = False

    plc = None
    if conf.get("plc_host"):
        plc = ModbusTcpClient(conf["plc_host"], port=int(conf["plc_port"]), unit_id=int(conf["unit_id"]))
        await plc.connect()

    try:
        while not stop_event.is_set():
            regs = []
            if plc is not None:
                regs = await plc.read_holding_registers(0, count=4)
            can_evt = None
            if can_ready:
                rx = hal.can_recv_into(can_buf, 0)
                if rx is not None:
                    arb_id, dlc, _ext = rx
                    can_evt = {"id": arb_id, "hex": "".join(f"{b:02x}" for b in can_buf[:dlc])}
            events.publish("industrial.telemetry", {"holding_regs": regs, "can": can_evt})
            await asyncio.sleep(1)
    finally:
        if plc is not None:
            await plc.close()
        if can_ready:
            hal.can_deinit()
