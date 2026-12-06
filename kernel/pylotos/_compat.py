"""Shared MicroPython/CPython compatibility shims (`pylotos._compat`).

Imports only standard library modules (never `pylotos.*`, `hal`, `sys_ota`,
or `sys_web`) so every frozen kernel module can safely import from it at top
level with zero circular dependencies.
"""

import gc
import time


def _imp(a, b):
    try:
        return __import__(a)
    except ImportError:
        return __import__(b)


asyncio = _imp("asyncio", "uasyncio")
json = _imp("json", "ujson")
binascii = _imp("binascii", "ubinascii")
hashlib = _imp("hashlib", "uhashlib")
socket = _imp("socket", "usocket")

TIMEOUT_ERR = getattr(asyncio, "TimeoutError", OSError)

ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)
ticks_add = getattr(time, "ticks_add", lambda a, b: a + b)
sleep_ms = getattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000.0))


def is_coro(obj):
    """Return True if `obj` is a coroutine/generator awaitable."""
    return obj is not None and (hasattr(obj, "send") or hasattr(obj, "__next__"))


def create_task(coro):
    """Schedule a coroutine compatibly across MicroPython `uasyncio` and CPython `asyncio`."""
    return asyncio.create_task(coro) if hasattr(asyncio, "create_task") else asyncio.get_event_loop().create_task(coro)


async def asleep_ms(ms):
    """Cooperatively sleep for `ms` milliseconds on MicroPython or CPython."""
    await (asyncio.sleep_ms(ms) if hasattr(asyncio, "sleep_ms") else asyncio.sleep(ms / 1000.0))


def mem_free():
    """Return free MicroPython GC heap bytes, or `0` on CPython hosts."""
    fn = getattr(gc, "mem_free", None)
    if callable(fn):
        try:
            return int(fn())
        except Exception:
            pass
    return 0


def parse_bool(val):
    """Coerce bool, numeric, or common truthy strings to `bool`."""
    if isinstance(val, bool):
        return val
    return val.strip().lower() in ("1", "true", "yes", "on") if isinstance(val, str) else bool(val)


def sha256_hex(data):
    """Return lowercase 64-char SHA-256 hex digest of bytes or UTF-8 string."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return binascii.hexlify(hashlib.sha256(data).digest()).decode("utf-8").lower()


def hard_reset():
    """Trigger hardware reboot via `machine.reset()` when available."""
    try:
        import machine  # type: ignore

        machine.reset()
    except Exception:
        pass
