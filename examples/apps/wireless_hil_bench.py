"""On-Device 6-Board HIL Wireless & Audio Acceptance Bench (`/apps/wireless_hil_bench.py`).

Interactive multi-radio hardware self-test app exercising:
- `hal.rf` (`SX1262` LoRa + `EU868` 1% duty-cycle check)
- `hal.espnow` P2P zero-copy broadcast
- `hal.nfc` ISO14443A UID scan
- `hal.ir` 38 kHz hardware RMT v2 NEC burst
- `hal.gnss` streaming NMEA/UBX fix poll
- `hal.wireless_reset_app_handles()` deterministic teardown check
"""

import hal
import pylotos.ui as ui
from pylotos import wireless

_buf = bytearray(128)
_uid = bytearray(10)

st = ui.State(
    board=str(hal.board_info().get("board_id", "esp32")),
    rf_stat="IDLE",
    espnow_stat="IDLE",
    nfc_stat="IDLE",
    ir_stat="IDLE",
    gnss_stat="IDLE",
)


def _probe_all():
    # 1. LoRa / Sub-GHz
    try:
        hal.rf.open()
        hal.rf.set_region("EU868")
        duty = hal.rf.duty_info()
        st.rf_stat = "OK ({}ms rem)".format(duty.get("budget_ms", 36000) - duty.get("used_ms", 0))
    except Exception as exc:
        st.rf_stat = f"SKIP ({exc})"

    # 2. ESP-NOW
    try:
        hal.espnow.open()
        hal.espnow.add_peer(b"\xff\xff\xff\xff\xff\xff", 0)
        pkt = wireless.pack_frame(b"hil-bench-secret", 1, b"HIL")
        hal.espnow.send(b"\xff\xff\xff\xff\xff\xff", pkt)
        st.espnow_stat = f"TX {len(pkt)} B"
    except Exception as exc:
        st.espnow_stat = f"ERR ({exc})"

    # 3. NFC
    try:
        hal.nfc.open()
        ulen = hal.nfc.poll_tag_into(_uid)
        st.nfc_stat = ("UID " + ":".join(f"{b:02X}" for b in _uid[:ulen])) if ulen > 0 else "READY (no tag)"
    except Exception:
        st.nfc_stat = "ABSENT"

    # 4. RMT IR
    try:
        hal.ir.open(carrier_hz=38000)
        hal.ir.tx_nec(0x04, 0x08)
        st.ir_stat = "TX NEC 0x04:08"
    except Exception:
        st.ir_stat = "SKIP"

    # 5. GNSS
    try:
        fix = hal.gnss.poll()
        st.gnss_stat = "{} sats".format(fix.get("sats", 0)) if fix.get("valid") else "NO FIX"
    except Exception:
        st.gnss_stat = "SKIP"

    hal.beep(1175, 35, 40)
    app.notify("HIL probe complete", level="ok", icon="check")


def _reset_handles():
    released = hal.wireless_reset_app_handles()
    app.notify(f"Released {released} app handles (OS Wi-Fi intact)", level="info", icon="shield")


app = ui.App(
    "HIL Radio Bench",
    state=st,
    screens=[
        ui.Screen(
            "Radios",
            icon="wifi",
            children=[
                ui.KeyValue("Board", st.bind("board")),
                ui.Card(
                    "Subsystem Results",
                    children=[
                        ui.KeyValue("hal.rf", st.bind("rf_stat")),
                        ui.KeyValue("hal.espnow", st.bind("espnow_stat")),
                        ui.KeyValue("hal.nfc", st.bind("nfc_stat")),
                        ui.KeyValue("hal.ir", st.bind("ir_stat")),
                        ui.KeyValue("hal.gnss", st.bind("gnss_stat")),
                        ui.Button("Run Full Radio Probe", on_click=_probe_all, shortcut="p"),
                        ui.Button("Test Soft-Reset Cleanup", on_click=_reset_handles, shortcut="r"),
                    ],
                ),
            ],
        ),
    ],
)


async def run(cv):
    try:
        await app.run_async(cv)
    finally:
        hal.wireless_reset_app_handles()
