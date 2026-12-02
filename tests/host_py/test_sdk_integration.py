"""Integration tests verifying `libs/pylotos-sdk` submodule, C HAL input/display extensions, and live UI sync."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

from test_ota_lan import _http_call, _install_ota_mocks

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_sdk_submodule_manifest_and_c_hal_extensions() -> None:
    """Verify `kernel/manifest.py` freezes `libs/pylotos-sdk/src/pylotos/ui` and C HAL exposes gestures/caps."""
    manifest = (REPO_ROOT / "kernel" / "manifest.py").read_text(encoding="utf-8")
    assert 'package("pylotos", base_path=".")' in manifest
    assert 'package("pylotos/ui", base_path="../libs/pylotos-sdk/src")' in manifest

    sdk_ui = REPO_ROOT / "libs" / "pylotos-sdk" / "src" / "pylotos" / "ui"
    assert (sdk_ui / "__init__.py").is_file()
    assert (sdk_ui / "app.py").is_file()
    assert (sdk_ui / "components.py").is_file()
    assert (sdk_ui / "profile.py").is_file()
    assert not (REPO_ROOT / "kernel" / "pylotos" / "ui").exists()

    hal_h = (REPO_ROOT / "drivers" / "include" / "hal_input.h").read_text(encoding="utf-8")
    assert "HAL_EVT_TOUCH_MOVE" in hal_h
    assert "HAL_EVT_TOUCH_UP" in hal_h
    assert "hal_input_get_caps" in hal_h

    hal_c = (REPO_ROOT / "drivers" / "input" / "hal_input.c").read_text(encoding="utf-8")
    assert "touch_emit_point" in hal_c
    assert "touch_emit_release" in hal_c
    assert "s_sbtn_clicks" in hal_c
    assert "hal_input_get_caps" in hal_c

    mod_hal = (REPO_ROOT / "cmodules" / "hal" / "mod_hal.c").read_text(encoding="utf-8")
    assert "hal_py_input_info" in mod_hal
    assert "color_mode" in mod_hal and "shape" in mod_hal


def test_pylotos_ui_app_live_sync_with_shell_and_8266_api() -> None:
    """Run a declarative `pylotos.ui.App` attached to `PylotOSShell` and control it over `:8266`."""
    _install_ota_mocks(ota_key="")
    os_mod = importlib.import_module("pylotos.os")
    ui = importlib.import_module("pylotos.ui")

    shell = os_mod.PylotOSShell()
    st = ui.State(temp=21.5, target=22, heat=False)
    app = ui.App(
        "Climate",
        state=st,
        shell=shell,
        screens=[
            ui.Screen(
                "Main",
                children=[
                    ui.Metric("Temp", st.bind("temp"), unit="C"),
                    ui.Switch("Heat", st.bind("heat"), id="sw_heat"),
                    ui.Slider("Target", st.bind("target"), min=16, max=30, step=1, id="sl_target"),
                ],
            )
        ],
    )

    async def _scenario():
        await shell.lan_ota.start(host="127.0.0.1", port=0)
        port = shell.lan_ota.bound_port
        task = asyncio.create_task(app.run_async(shell.cv))
        try:
            await asyncio.sleep(0.08)
            c1, h1, b1 = await _http_call(port, "GET", "/api/ui/state")
            assert c1 == 200
            doc = json.loads(b1.decode("utf-8"))
            assert doc["title"] == "Climate"
            rev1 = int(h1["x-pylot-ui-rev"])

            # Control Switch and Slider remotely over `:8266 /api/ui/event`
            c2, _, _ = await _http_call(
                port,
                "POST",
                "/api/ui/event",
                body=json.dumps({"id": "sw_heat", "type": "change", "value": True}).encode("utf-8"),
            )
            assert c2 == 200 and st.heat is True

            c3, _, _ = await _http_call(
                port,
                "POST",
                "/api/ui/event",
                body=json.dumps({"id": "sl_target", "type": "change", "value": 25}).encode("utf-8"),
            )
            assert c3 == 200 and st.target == 25

            # Subsequent state fetch reflects higher revision & updated widget values
            c4, h4, b4 = await _http_call(port, "GET", f"/api/ui/state?since={rev1}")
            assert c4 == 200 and int(h4["x-pylot-ui-rev"]) > rev1
            assert '"value": 25' in b4.decode("utf-8") or '"value":25' in b4.decode("utf-8")
        finally:
            app.stop()
            await task
            await shell.lan_ota.stop()

    asyncio.run(_scenario())


def test_app_runner_binds_shell_and_runs_smart_thermostat_state_cleanly(tmp_path: Path) -> None:
    """Verify AppRunner auto-binds `app.shell` and runs `smart_thermostat.py` with MicroPython-safe `State`."""
    _install_ota_mocks(ota_key="")
    os_mod = importlib.import_module("pylotos.os")
    runner_mod = importlib.import_module("pylotos.apps.app_runner")

    shell = os_mod.PylotOSShell()
    runner = runner_mod.AppRunnerScreen(shell)
    thermo_src = (REPO_ROOT / "libs" / "pylotos-sdk" / "examples" / "smart_thermostat.py").read_text(encoding="utf-8")
    script_path = tmp_path / "smart_thermostat.py"
    script_path.write_text(thermo_src, encoding="utf-8")

    async def _run_once():
        task = asyncio.create_task(runner._exec_script_async(str(script_path), shell.cv))
        await asyncio.sleep(0.08)
        assert runner.last_error == "", f"smart_thermostat crashed: {runner.last_error}"
        assert shell.active_ui_app is not None
        assert shell.active_ui_app.shell is shell
        assert shell.active_ui_app.state.temp != 0
        shell.app_stop_requested = True
        await task
        assert runner.last_exit == "stopped"

    asyncio.run(_run_once())
