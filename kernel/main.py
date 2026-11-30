"""Frozen PylotOS post-USB-init entrypoint (`main.py`).

Executed by MicroPython's `main.c` AFTER `_boot.py`, `boot.py`, and `mp_usbd_init()`,
ensuring native ESP32-S3 USB-CDC enumerates immediately before the OS UI starts.
Automatically skipped when `mpremote` enters Raw REPL mode.
"""

import os

_LEGACY_SAMPLE_APP = """\"\"\"Sample PylotOS app (`/apps/hello_pylot.py`).\"\"\"
import time
import hal
from pylotos.ui import theme


def run(cv):
    if hal.has_cap("audio"):
        hal.beep(880, 45, 35)
    if cv and cv.present:
        def _draw(c):
            c.fill(theme.BG_MIDNIGHT)
            c.fill_rect(0, 0, c.width, 16, theme.BG_DARK)
            c.text_center("HELLO PYLOTOS!", 4, theme.GOLD_HI)
            c.text_center(hal.board_info()["board_name"], c.height // 2 - 8, theme.CYAN)
            c.text_center("Press any key to exit", c.height - 14, theme.MUTED)
        cv.render(_draw)
        for _ in range(200):
            evt = hal.input_poll()
            if evt and evt[0] in (1, 3):
                break
            time.sleep_ms(50)
    else:
        print("Hello from PylotOS app on", hal.board_info()["board_name"])
"""

_SAMPLE_APP = """\"\"\"Sample PylotOS app (`/apps/hello_pylot.py`).\"\"\"
try:
    import asyncio
except ImportError:
    import uasyncio as asyncio
import hal
from pylotos.ui import theme


async def run(cv):
    if hal.has_cap("audio"):
        hal.beep(880, 45, 35)
    if cv and cv.present:
        def _draw(c):
            c.fill(theme.BG_MIDNIGHT)
            c.fill_rect(0, 0, c.width, 16, theme.BG_DARK)
            c.text_center("HELLO PYLOTOS!", 4, theme.GOLD_HI)
            c.text_center(hal.board_info()["board_name"], c.height // 2 - 8, theme.CYAN)
            c.text_center("Press any key to exit", c.height - 14, theme.MUTED)
        cv.render(_draw)
        poll = shell.poll_input if "shell" in globals() and hasattr(shell, "poll_input") else hal.input_poll
        sleep = getattr(asyncio, "sleep_ms", lambda ms: asyncio.sleep(ms / 1000.0))
        for _ in range(200):
            evt = poll()
            if evt and evt[0] in (1, 3):
                break
            await sleep(50)
    else:
        print("Hello from PylotOS app on", hal.board_info()["board_name"])
"""


def _ensure_apps_dir():
    try:
        entries = os.listdir("/")
        if "apps" not in entries:
            os.mkdir("/apps")
        if "hello_pylot.py" not in os.listdir("/apps"):
            with open("/apps/hello_pylot.py", "w") as fp:
                fp.write(_SAMPLE_APP)
        else:
            with open("/apps/hello_pylot.py", "r") as fp:
                existing = fp.read()
            if existing == _LEGACY_SAMPLE_APP:
                with open("/apps/hello_pylot.py", "w") as fp:
                    fp.write(_SAMPLE_APP)
    except Exception:
        pass


_ensure_apps_dir()

try:
    import pylotos.os

    pylotos.os.start()
except KeyboardInterrupt:
    print("\n[PylotOS] Dropped to MicroPython REPL (run `import pylotos.os; pylotos.os.start()` to resume).")
