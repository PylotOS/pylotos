"""Wired Network & Fieldbus HIL Bench App (`examples/apps/wired_hil_bench.py`).

Exercises `hal.net` (W5500 Ethernet / USB-NCM / Wi-Fi failover + Bridge policy),
`hal.can` (filtered TWAI/MCP2515 frames), and `hal.rs485` (hardware DE/RE + DMX512 break)
with deterministic `hal.wired_reset_app_handles()` cleanup verification.
"""

import hal
import pylotos.ui as ui
import pylotos.wired as wired

st = ui.State(
    route="wifi_sta",
    can_rx="0 frames",
    rs485_tx="0 B",
    status="Wired HIL Bench Ready",
)

_can_buf = bytearray(64)
_rs_buf = bytearray(64)


def run_hil_cycle():
    st.route = hal.net.active_route()

    hal.can.open("twai", tx=26, rx=36, bitrate=500000)
    hal.can.set_filter(0x7E8, 0x7F8)
    hal.can.send(0x7E8, bytes((4, 0x41, 0x0C, 0x1F, 0x40, 0, 0, 0)))
    res = hal.can.recv_into(_can_buf, 0)
    if res is not None:
        aid, n, _ext = res
        dec = wired.decode_obd2_pid(_can_buf[:n])
        st.can_rx = f"{aid:03X}: {dec['value']} {dec['unit']}"

    hal.rs485.open(uart=1, tx=17, rx=16, de=21, baudrate=250000, stop_bits=2)
    dmx = wired.pack_dmx512_frame([255, 128, 64, 0])
    hal.rs485.tx_break(92, 12)
    n_wr = hal.rs485.write(dmx, 50)
    st.rs485_tx = f"{n_wr} B (DMX512)"
    st.status = f"HIL OK | route={st.route}"


def reset_app_buses():
    rel = hal.wired_reset_app_handles()
    st.status = f"Released {rel} app handles (OS net={hal.net.active_route()})"


bench_screen = ui.Screen(
    "Wired HIL Bench",
    [
        ui.KeyValue("Active Route", st.bind("route")),
        ui.KeyValue("CAN OBD-II", st.bind("can_rx")),
        ui.KeyValue("RS-485 DMX", st.bind("rs485_tx")),
        ui.Row(
            [
                ui.Button("Run HIL", run_hil_cycle, shortcut="1"),
                ui.Button("Reset App Buses", reset_app_buses, shortcut="2"),
            ]
        ),
        ui.StatusBadge("HIL", st.bind("status"), tone="ok"),
    ],
)

app = ui.App("Wired HIL Bench", [bench_screen], state=st)


async def run(cv):
    await app.run_async(cv)
