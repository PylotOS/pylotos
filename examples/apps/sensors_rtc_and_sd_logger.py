"""Unified 6-Axis IMU, BM8563 Hardware RTC & Mutex-Safe microSD CSV Logger.

Demonstrates PylotOS onboard sensor & storage integration (`pylotos.sensors`,
`pylotos.rtc`, `pylotos.storage`) across Cardputer ADV, Core2, CoreS3, StickC Plus2,
AtomS3/R, T-Deck, and CYD.
"""

import pylotos.ui as ui
from pylotos import rtc, sensors, storage

st = ui.State(
    imu_chip="NONE",
    ax="0.00",
    ay="0.00",
    az="1.00",
    rtc_utc="--:--:--",
    sd_rows=0,
    sd_state="UNMOUNTED",
)


def _sample_sensors():
    dev = sensors.imu(0)
    if dev is not None:
        st.imu_chip = getattr(dev, "name", "IMU")
        ax, ay, az = dev.read_accel_g()
        st.ax = f"{ax:.2f}"
        st.ay = f"{ay:.2f}"
        st.az = f"{az:.2f}"

    rstat = rtc.status()
    st.rtc_utc = str(rstat.get("utc_iso", "00:00:00"))[-9:]


def _append_sd_csv():
    _sample_sensors()
    if not storage.is_sd_mounted():
        try:
            storage.mount_sd()
        except Exception as exc:
            st.sd_state = "ERR"
            app.notify(f"SD mount failed: {exc}", level="warn", icon="sd")
            return

    st.sd_state = "MOUNTED"
    line = f"{st.rtc_utc},{st.ax},{st.ay},{st.az}\n"
    with open("/sd/imu_log.csv", "a") as fp:
        fp.write(line)
    st.sd_rows = st.sd_rows + 1
    app.notify(f"Logged row #{st.sd_rows} to /sd/imu_log.csv", level="ok", icon="sd")


app = ui.App(
    "IMU & SD Logger",
    state=st,
    screens=[
        ui.Screen(
            "Sensors",
            icon="chart",
            children=[
                ui.KeyValue("6-Axis IMU", st.bind("imu_chip")),
                ui.KeyValue("RTC UTC", st.bind("rtc_utc")),
                ui.Card(
                    "Accelerometer (g) & microSD",
                    children=[
                        ui.KeyValue("Accel X / Y / Z", lambda: f"{st.ax} / {st.ay} / {st.az}"),
                        ui.KeyValue("SD Status", lambda: f"{st.sd_state} ({st.sd_rows} rows)"),
                        ui.Button("Append CSV to /sd", on_click=_append_sd_csv, shortcut="l"),
                    ],
                ),
            ],
        ),
    ],
)


@app.every(500)
def _tick():
    _sample_sensors()


async def run(cv):
    await app.run_async(cv)
