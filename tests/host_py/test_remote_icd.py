"""Host unit & async integration tests for PylotOS Remote ICD (`pylotos.icd` & `mod_hal_icd.c`)."""

from __future__ import annotations

import asyncio
import json
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _install_icd_hal_stub(monkeypatch: pytest.MonkeyPatch) -> dict:
    """Install a deterministic mock `hal` module with GPIO, ADC, I2C, and FreeRTOS tasks."""
    state = {
        "pins": {
            1: {"pin": 1, "level": 0, "out": 0, "dir": "in", "owner": "expansion", "output_capable": True},
            2: {"pin": 2, "level": 1, "out": 1, "dir": "out", "owner": "expansion", "output_capable": True},
            10: {"pin": 10, "level": 1, "out": 1, "dir": "out", "owner": "system", "output_capable": True},
        },
        "i2c_regs": {0x34: bytearray(range(256))},
    }

    hal_mod = types.ModuleType("hal")
    hal_mod.board_info = lambda: {"board_id": "m5stack_cardputer_adv", "chip": "esp32s3", "caps": ["display", "keyboard"]}
    hal_mod.mem_info = lambda: {"heap_free_bytes": 196608, "heap_min_free_bytes": 163840, "heap_largest_block_bytes": 131072, "psram_bytes": 0}
    hal_mod.power_status = lambda: {"battery_mv": 4120, "battery_pct": 92, "pmic": "GPIO_ADC"}
    hal_mod.pm_locks = lambda: {"active": 0}
    hal_mod.bus_info = lambda: {"i2c": [{"port": 0, "tx": 42, "err": 0}]}
    hal_mod.input_matrix = lambda: 0
    hal_mod.gpio_snapshot = lambda: {
        "max_gpio": 49,
        "in_mask_lo": sum((1 << p) for p, d in state["pins"].items() if d["level"]),
        "in_mask_hi": 0,
        "pins": [dict(v) for v in state["pins"].values()],
    }

    def _gpio_mode(pin: int, mode: str = "in", pull: str = "none") -> bool:
        p = state["pins"].get(int(pin))
        if p is None:
            raise ValueError("invalid GPIO number")
        if p["owner"] == "system":
            raise ValueError("GPIO is system-reserved by hal_pin_guard")
        p["dir"] = "out" if mode in ("out", "od", "open_drain") else "in"
        return True

    def _gpio_write(pin: int, level: int) -> bool:
        p = state["pins"].get(int(pin))
        if p is None:
            raise ValueError("invalid GPIO number")
        if p["owner"] == "system":
            raise ValueError("GPIO is system-reserved by hal_pin_guard")
        p["level"] = 1 if level else 0
        p["out"] = p["level"]
        return True

    def _adc_read_mv(pin: int) -> int:
        p = state["pins"].get(int(pin))
        if p is None or p["owner"] == "system":
            raise ValueError("GPIO is system-reserved by hal_pin_guard")
        return 1650 if pin == 1 else 3290

    hal_mod.gpio_mode = _gpio_mode
    hal_mod.gpio_write = _gpio_write
    hal_mod.adc_read_mv = _adc_read_mv
    hal_mod.tasks_info = lambda: [
        {"name": "mp_task", "state": "running", "prio": 1, "stack_hwm_bytes": 6144, "core": 1, "runtime": 100},
        {"name": "sys_web", "state": "blocked", "prio": 5, "stack_hwm_bytes": 4096, "core": 0, "runtime": 25},
    ]
    hal_mod.i2c_scan = lambda port=0: sorted(state["i2c_regs"].keys())
    hal_mod.i2c_recover = lambda port=0: True

    def _i2c_read_mem(port: int, addr: int, reg: int, nbytes: int, addrsize: int = 8) -> bytes:
        mem = state["i2c_regs"][addr]
        return bytes(mem[reg : reg + nbytes])

    def _i2c_write_mem(port: int, addr: int, reg: int, buf: bytes, addrsize: int = 8) -> None:
        mem = state["i2c_regs"][addr]
        mem[reg : reg + len(buf)] = buf

    hal_mod.i2c_readfrom_mem = _i2c_read_mem
    hal_mod.i2c_writeto_mem = _i2c_write_mem

    monkeypatch.setitem(sys.modules, "hal", hal_mod)
    sys_ota_mod = types.ModuleType("sys_ota")
    sys_ota_mod.status = lambda: {"state": "valid", "running_slot": "ota_0", "ota_schema": "asym-v1"}
    monkeypatch.setitem(sys.modules, "sys_ota", sys_ota_mod)
    sys.modules.pop("pylotos.icd", None)
    return state


def test_c_icd_source_exports_and_pin_guard() -> None:
    """Verify mod_hal_icd.c implements all 5 exports with hal_pin_guard checks and Doxygen headers."""
    c_src = (REPO_ROOT / "cmodules" / "hal" / "mod_hal_icd.c").read_text(encoding="utf-8")
    for sym in ("hal_py_gpio_snapshot_obj", "hal_py_gpio_mode_obj", "hal_py_gpio_write_obj", "hal_py_adc_read_mv_obj", "hal_py_tasks_info_obj"):
        assert sym in c_src
    assert "hal_wireless_pin_guard()" in c_src
    assert "GPIO_IS_VALID_GPIO" in c_src
    assert "/**" in c_src


def test_hw_snapshot_gpio_and_i2c_inspect(monkeypatch: pytest.MonkeyPatch) -> None:
    """Hardware snapshot, pin-guarded GPIO/ADC control, and I2C register dump/write work end-to-end."""
    _install_icd_hal_stub(monkeypatch)
    import pylotos.icd as icd_mod

    snap = icd_mod.hw_snapshot()
    assert snap["board"]["board_id"] == "m5stack_cardputer_adv"
    assert len(snap["gpio"]["pins"]) == 3
    assert len(snap["tasks"]) == 2

    # Expansion pin writable & readable via ADC
    assert icd_mod.gpio_control("mode", 1, mode="out")["ok"] is True
    assert icd_mod.gpio_control("write", 1, level=1)["level"] == 1
    assert icd_mod.gpio_control("toggle", 1)["level"] == 0
    assert icd_mod.gpio_control("adc", 1)["mv"] == 1650

    # System-reserved pin strictly rejected
    with pytest.raises(ValueError, match="system-reserved"):
        icd_mod.gpio_control("write", 10, level=0)

    # I2C scan, register dump, and write
    scan = icd_mod.i2c_inspect("scan", port=0)
    assert 0x34 in scan["addresses"]
    dumped = icd_mod.i2c_inspect("dump", port=0, addr=0x34, reg=0x10, length=4)
    assert dumped["bytes"] == [0x10, 0x11, 0x12, 0x13]
    icd_mod.i2c_inspect("write", port=0, addr=0x34, reg=0x10, data="a55a")
    dumped2 = icd_mod.i2c_inspect("dump", port=0, addr=0x34, reg=0x10, length=2)
    assert dumped2["bytes"] == [0xA5, 0x5A]


def test_cooperative_async_breakpoints_stepping_logpoints_and_eval(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify cooperative async breakpoints, conditional BP, logpoints, stepping, and secret-guarded eval."""
    _install_icd_hal_stub(monkeypatch)
    import pylotos.icd as icd_mod

    src = """async def run():
    total = 0
    for i in range(3):
        total = total + i
        label = "step-" + str(i)
    return total
"""
    instrumented = icd_mod.instrument_source(src, "/apps/demo.py")
    # Exact 1:1 line count preserved for accurate breakpoint & traceback line mapping
    assert len(instrumented.split("\n")) == len(src.split("\n"))
    assert 'await __icd_hit__(4, "run", locals());' in instrumented

    eng = icd_mod.IcdDebugEngine()
    eng.set_breakpoints(
        "/apps/demo.py",
        [
            {"line": 4, "log_message": "i={i} total={total}"},
            {"line": 5, "condition": "i == 2"},
        ],
    )

    ns: dict = {"__icd_hit__": eng.hit, "__icd_trace__": eng.trace, "hal": sys.modules["hal"]}
    eng.begin_session("demo", "/apps/demo.py", ns, stop_on_entry=False)
    exec(compile(instrumented, "/apps/demo.py", "exec"), ns)

    async def _driver() -> int:
        app_task = asyncio.create_task(ns["run"]())
        # Wait until conditional breakpoint at line 5 (i == 2) triggers
        for _ in range(100):
            if eng.paused:
                break
            await asyncio.sleep(0.01)
        assert eng.paused is True
        assert eng.current_line == 5
        assert eng.stop_reason == "breakpoint"

        # Inspect locals and evaluate expressions while paused
        locs = eng.get_variables("locals")
        assert locs["i"] == 2
        assert locs["total"] == 3
        ev = eng.evaluate("total * 10 + i")
        assert ev["ok"] is True and ev["value"] == 32

        # Secret access must be hard-denied even during interactive ICD eval
        with pytest.raises(PermissionError):
            eng.evaluate("hal.nvs_get_str('pylotos', 'wifi_pass')")

        # Logpoints should have emitted for i=0, 1, 2 without stopping
        st = eng.get_state()
        logpoints = [e for e in st["events"] if e["type"] == "logpoint"]
        assert len(logpoints) == 3
        assert logpoints[2]["text"] == "i=2 total=1"

        # Continue to completion
        eng.continue_run()
        res = await app_task
        eng.end_session("ok")
        return res

    result = asyncio.run(_driver())
    assert result == 3


def test_tty_icd_json_command(monkeypatch: pytest.MonkeyPatch) -> None:
    """`pylot> icd hw` and `pylot> icd cmd {...}` execute cleanly over USB TTY."""
    _install_icd_hal_stub(monkeypatch)
    import pylotos.icd as icd_mod

    hw_out = json.loads(icd_mod.handle_tty_icd(["hw"]))
    assert hw_out["board"]["chip"] == "esp32s3"

    bp_out = json.loads(
        icd_mod.handle_tty_icd(["cmd", json.dumps({"cmd": "set_breakpoints", "file": "main.py", "breakpoints": [10]})])
    )
    assert bp_out["ok"] is True
    assert bp_out["breakpoints"][0]["line"] == 10
