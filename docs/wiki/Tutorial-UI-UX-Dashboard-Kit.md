# Tutorial: Unified UI/UX & Dashboard Kit (`pylotos.ui` + `pylotos-sdk`)

PylotOS includes the declarative, reactive **`pylotos.ui`** toolkit — maintained in **[PylotOS/pylotos-sdk](https://github.com/PylotOS/pylotos-sdk)**, documented in full at **[sdk.pylotos.org](https://sdk.pylotos.org/)**, and frozen directly into firmware ROM (`libs/pylotos-sdk/src/pylotos/ui`).

Write one Python dashboard and it adapts automatically across:

- **8 Display Archetypes:** Headless (`0×0`), Micro 1-bit OLED (`72×40`), OLED (`128×64`), Square TFT (`128×128`), Portrait TFT (`135×240`), **Round TFT (`240×240` GC9A01)** with chord-safe bounds, Wide Compact TFT (`240×135`..`320×172`), and Standard TFT (`320×240`).
- **6 Input Modes:** 1-Button (`1×` next, `Hold` OK/edit, `2×` back, `3×` home), 2–3 Buttons, Rotary Encoder, Physical QWERTY + Trackball, Capacitive/Resistive Touchscreen (Tap, Drag Slider, Scroll, Swipe Tabs + Touch Keypad), and Desktop / Tablet / Mobile Browsers.
- **HMI Engine:** Runtime `ThemeManager` (`dark`, `light`, `high_contrast`), priority-preempting `NotificationManager` (`info`/`ok`/`warn`/`err`), proportional RLE bitmap fonts (`475 B` ROM + custom Unicode RLE registration), and 20 semantic `16×16`/`24×24` icons (`640 B` ROM).
- **Dual-Core Native C WebServer (`:80`/`:443`) + Let's Encrypt ACME v2:** Runs on **Core 0 (`PRO_CPU`)** using the unified ROM `ui_renderer.js` asset off the MicroPython GIL while **`:8266`** stays a pure REST/JSON API.

---

## 1. Install the SDK & 30-Board Simulator (`sdk.pylotos.org`)

```bash
pip install git+https://github.com/PylotOS/pylotos-sdk.git
```

This provides full PEP 561 IntelliSense (`.pyi` type stubs for `hal`, `sys_web`, `sys_ota`, `pylotos.*`), `pylotos_sim.install_sim(board_id)` unit-test mocks with wireless/NFC/CAN loopback queues, 8 runnable example apps, and the dual-pane async `pylotos-sim` browser preview CLI:

```bash
pylotos-sim my_dashboard.py --board m5stack_dial --port 8080
```

Explore all tutorials, RLE font/icon guides, and the complete API reference at **[sdk.pylotos.org](https://sdk.pylotos.org/)**.

---

## 2. Building an Adaptive Dashboard

```python
import pylotos.ui as ui

st = ui.State(temp=22.4, target=22.0, heat=True, mode="Auto", hist=[21.5, 22.0, 22.4])
app = ui.App(
    "Thermostat",
    state=st,
    shell=shell,
    screens=[
        ui.Screen("Overview", children=[
            ui.Grid(cols=2, children=[
                ui.Metric("Room", st.bind("temp"), unit="C", accent="cyan"),
                ui.Gauge("Target", st.bind("target"), min=16, max=30, unit="C", accent="gold"),
            ]),
            ui.Sparkline("Trend", st.bind("hist"), unit="C"),
        ]),
        ui.Screen("Controls", children=[
            ui.Card("Climate", children=[
                ui.Switch("Heating", st.bind("heat")),
                ui.Slider("Target", st.bind("target"), min=16, max=30, step=0.5, unit="C"),
                ui.Select("Mode", st.bind("mode"), options=["Auto", "Eco", "Comfort"]),
                ui.Button("Boost 25C", on_click=lambda: app.toast("Boost ON"), shortcut="b"),
            ]),
        ]),
    ],
)

async def run(cv):
    await app.run_async(cv, should_stop=should_stop)
```

---

## 3. Native C WebServer (`:80` / `:443`) & Let's Encrypt Auto-Renewal

Every Wi-Fi-connected board exposes the responsive Desktop / Tablet / Mobile dashboard directly on **`:80` (HTTP)** and optionally **`:443` (HTTPS)** from **Core 0**, while **`:8266`** remains a pure JSON API (`/api/ui/state`, `/api/ui/event`, `/api/web/status`).

Configure continuous Let's Encrypt **ACME v2** auto-renewal (`DNS-01` works even behind NAT without opening router ports!):

```text
pylot> web acme set mynode.duckdns.org me@example.com duckdns
pylot> web acme token <duckdns-token>
pylot> web acme enable
pylot> web status
```
