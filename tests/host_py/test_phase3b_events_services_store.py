"""Host unit & integration tests for Phase 3B: OS PubSub, App/Service lifecycle, App Store, LVGL profile & QEMU smoke."""

from __future__ import annotations

import asyncio
import base64
import gzip
import hashlib
import importlib
import json
import re
import sys
import types
from pathlib import Path

import build as build_tool
import gen_webui_asset
import pytest
import qemu_smoke

REPO_ROOT = Path(__file__).resolve().parents[2]


def _install_phase3b_mocks(monkeypatch: pytest.MonkeyPatch, apps_dir: Path, *, caps=None) -> dict:
    state: dict = {
        "nvs": {("pylotos", "cfg"): json.dumps({"ota_key": "Pass3B", "theme": "dark"})},
        "ecdsa_ok": True,
    }
    cap_list = list(caps if caps is not None else ["display", "keyboard", "wifi", "ble", "sdcard"])

    hal_mod = types.ModuleType("hal")
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0",
        "caps": list(cap_list),
    }
    hal_mod.has_cap = lambda c: c in cap_list
    hal_mod.display_info = lambda: {"present": False, "width": 0, "height": 0, "controller": "NONE"}
    hal_mod.input_info = lambda: {"keyboard": True}
    hal_mod.input_poll = lambda: None
    hal_mod.mem_info = lambda: {"heap_free_bytes": 180 * 1024, "heap_min_free_bytes": 150 * 1024}
    hal_mod.power_status = lambda: {"present": True, "battery_pct": 85, "charging": False}
    hal_mod.describe = lambda: {**hal_mod.board_info(), "memory": hal_mod.mem_info()}
    hal_mod.nvs_get_str = lambda ns, k: state["nvs"].get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: state["nvs"].__setitem__((ns, k), v)
    hal_mod.nvs_erase = lambda ns, k: state["nvs"].pop((ns, k), None)

    sys_ota_mod = types.ModuleType("sys_ota")
    sys_ota_mod.status = lambda: {"ota_schema": "asym-v1", "ota_state": "IDLE", "slot": "ota_0"}
    sys_ota_mod.verify_ecdsa = lambda _digest, _sig: bool(state["ecdsa_ok"])

    monkeypatch.setitem(sys.modules, "hal", hal_mod)
    monkeypatch.setitem(sys.modules, "sys_ota", sys_ota_mod)

    for mname in (
        "pylotos.config",
        "pylotos.events",
        "pylotos.app_store",
        "pylotos.services",
        "pylotos.apps.app_runner",
        "pylotos.tty",
    ):
        if mname in sys.modules:
            importlib.reload(sys.modules[mname])

    app_store = importlib.import_module("pylotos.app_store")
    app_store.set_root(str(apps_dir))
    app_store.log_buf.clear()

    cfg_mod = importlib.import_module("pylotos.config")
    cfg_mod.cfg.reload()
    return state


def test_os_pubsub_event_bus_wildcards_wait_for_and_error_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `pylotos.events` exact/wildcard topics, async `wait_for`, and failing-handler isolation."""
    _install_phase3b_mocks(monkeypatch, tmp_path / "apps")
    ev_mod = importlib.import_module("pylotos.events")
    bus = ev_mod.EventBus()

    seen: list[tuple[str, object]] = []
    wild: list[tuple[str, object]] = []

    def _bad(_t, _p):
        raise RuntimeError("boom in subscriber")

    s1 = bus.subscribe(ev_mod.TOPIC_WIFI_CHANGED, lambda t, p: seen.append((t, p)))
    bus.subscribe("app.*", lambda t, p: wild.append((t, p)))
    bus.subscribe("*", _bad)

    delivered = bus.publish(ev_mod.TOPIC_WIFI_CHANGED, {"connected": True, "ip": "192.168.1.9"})
    assert delivered == 1
    assert seen == [("wifi.changed", {"connected": True, "ip": "192.168.1.9"})]
    assert bus.last("wifi.changed")["ip"] == "192.168.1.9"
    assert bus.stats()["errors"] == 1

    bus.publish(ev_mod.TOPIC_APP_STARTED, {"app": "demo"})
    bus.publish(ev_mod.TOPIC_APP_STOPPED, {"app": "demo"})
    assert [t for t, _ in wild] == ["app.started", "app.stopped"]

    s1.unsubscribe()
    bus.publish(ev_mod.TOPIC_WIFI_CHANGED, {"connected": False})
    assert len(seen) == 1

    async def _check_wait_for() -> None:
        async def _pub_later() -> None:
            await asyncio.sleep(0.02)
            bus.publish(ev_mod.TOPIC_OTA_STATE, {"stage": "pulling"})

        asyncio.create_task(_pub_later())
        payload = await bus.wait_for(ev_mod.TOPIC_OTA_STATE, timeout_ms=1000)
        assert payload == {"stage": "pulling"}

    asyncio.run(_check_wait_for())


def test_app_runner_isolation_sys_path_modules_child_tasks_and_soft_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify package `sys.path`, `sys.modules` unloading, tracked task cancellation, and soft-reset NVS."""
    apps_dir = tmp_path / "apps"
    pkg_dir = apps_dir / "pkg_demo"
    pkg_dir.mkdir(parents=True)
    (pkg_dir / "helper_p3b.py").write_text("VALUE = 42\n", encoding="utf-8")
    (pkg_dir / "main.py").write_text(
        """import asyncio
import helper_p3b

bg_cancelled = False

async def _bg():
    global bg_cancelled
    try:
        while True:
            await asyncio.sleep(0.05)
    except asyncio.CancelledError:
        bg_cancelled = True
        raise

async def run(cv):
    print("helper=", helper_p3b.VALUE)
    spawn_task(_bg())
    while not should_stop():
        await asyncio.sleep(0.01)
""",
        encoding="utf-8",
    )

    _install_phase3b_mocks(monkeypatch, apps_dir)
    ev_mod = importlib.import_module("pylotos.events")
    runner_mod = importlib.import_module("pylotos.apps.app_runner")

    lifecycle_events: list[str] = []
    ev_mod.events.subscribe("app.*", lambda t, _p: lifecycle_events.append(t))

    class FakeCV:
        present = False

        def invalidate(self):
            pass

    class FakeShell:
        cv = FakeCV()
        app_running = False
        app_stop_requested = False
        _remote_keys: list = []

        def mark_dirty(self):
            pass

        def render_now(self):
            pass

    runner = runner_mod.AppRunnerScreen(FakeShell())

    async def _exercise() -> None:
        await runner.start_app_async("pkg_demo")
        await asyncio.sleep(0.05)
        assert "helper_p3b" in sys.modules
        assert str(pkg_dir) in sys.path
        assert len(runner._child_tasks) == 1
        await runner.stop_app()
        await asyncio.sleep(0.02)

    asyncio.run(_exercise())

    # Isolation cleanup guarantees
    assert "helper_p3b" not in sys.modules
    assert str(pkg_dir) not in sys.path
    assert runner._child_tasks == []
    assert runner._unloaded_modules >= 1
    assert lifecycle_events == ["app.started", "app.stopped"]

    # Soft-reset one-shot NVS handoff
    assert runner_mod.schedule_soft_reset_app("pkg_demo") == "pkg_demo"
    assert runner_mod.consume_boot_once_app() == "pkg_demo"
    assert runner_mod.consume_boot_once_app() == ""


def test_declarative_background_service_lifecycle_and_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `/apps/<svc>/manifest.json` background service discovery, autostart, stop, and CLI."""
    apps_dir = tmp_path / "apps"
    svc_dir = apps_dir / "mqtt_bridge"
    svc_dir.mkdir(parents=True)
    (svc_dir / "manifest.json").write_text(
        json.dumps(
            {
                "id": "mqtt_bridge",
                "name": "MQTT Bridge",
                "version": "1.2.0",
                "type": "service",
                "on_boot": True,
                "delay_s": 0,
                "max_heap_kb": 32,
            }
        ),
        encoding="utf-8",
    )
    (svc_dir / "main.py").write_text(
        """import asyncio
async def run(ctx):
    ctx.events.publish("mqtt.ready", {"svc": ctx.name})
    while not ctx.should_stop():
        await asyncio.sleep(0.02)
""",
        encoding="utf-8",
    )

    _install_phase3b_mocks(monkeypatch, apps_dir)
    ev_mod = importlib.import_module("pylotos.events")
    svc_mod = importlib.import_module("pylotos.services")
    tty_mod = importlib.import_module("pylotos.tty")

    states: list[str] = []
    ev_mod.events.subscribe(ev_mod.TOPIC_SERVICE_STATE, lambda _t, p: states.append(p["state"]))

    async def _run() -> None:
        started = await svc_mod.services.start_boot_services()
        assert started == ["mqtt_bridge"]
        await asyncio.sleep(0.05)
        st = svc_mod.services.status("mqtt_bridge")
        assert st["running"] is True
        assert ev_mod.events.last("mqtt.ready") == {"svc": "mqtt_bridge"}

        out, _act = tty_mod.execute_command("svc list")
        assert "mqtt_bridge" in out and "running" in out

        assert await svc_mod.services.stop("mqtt_bridge") is True
        assert svc_mod.services.status("mqtt_bridge")["state"] == "stopped"

    asyncio.run(_run())
    assert "running" in states and "stopped" in states


def test_app_store_catalog_hal_cap_filtering_quota_and_bundle_install(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify `apps-index.json` HAL_CAP filtering, ECDSA signature gate, `.pylot-app` install, and quota."""
    apps_dir = tmp_path / "apps"
    state = _install_phase3b_mocks(monkeypatch, apps_dir, caps=["display", "wifi"])
    app_store = importlib.import_module("pylotos.app_store")

    main_src = b'print("from store")\n'
    bundle_obj = {
        "format": "pylot-app-v1",
        "id": "weather_dash",
        "name": "Weather Dashboard",
        "version": "1.0.0",
        "type": "app",
        "requires_caps": ["display", "wifi"],
        "files": {
            "main.py": {
                "sha256": hashlib.sha256(main_src).hexdigest(),
                "content_b64": base64.b64encode(main_src).decode("ascii"),
            }
        },
    }
    bundle_bytes = json.dumps(bundle_obj).encode("utf-8")
    bundle_sha = hashlib.sha256(bundle_bytes).hexdigest()

    catalog = {
        "schema_version": 1,
        "name": "Official PylotOS Store",
        "signature": "ab" * 64,
        "apps": [
            {
                "id": "weather_dash",
                "name": "Weather Dashboard",
                "version": "1.0.0",
                "requires_caps": ["display", "wifi"],
                "bundle_url": "https://example.invalid/weather_dash.pylot-app",
                "bundle_sha256": bundle_sha,
            },
            {
                "id": "touch_paint",
                "name": "Touch Paint",
                "version": "1.0.0",
                "requires_caps": ["display", "touch"],
                "bundle_url": "https://example.invalid/touch_paint.pylot-app",
            },
        ],
    }

    filtered = app_store.filter_catalog(catalog)
    by_id = {a["id"]: a for a in filtered["apps"]}
    assert by_id["weather_dash"]["compatible"] is True
    assert by_id["touch_paint"]["compatible"] is False
    assert by_id["touch_paint"]["missing_caps"] == ["touch"]

    # Incompatible app rejected
    with pytest.raises(ValueError, match="incompatible"):
        app_store.install_from_catalog("touch_paint", catalog, fetch_fn=lambda _u: bundle_bytes)

    # Tampered catalog signature rejected
    state["ecdsa_ok"] = False
    with pytest.raises(ValueError, match="signature"):
        app_store.install_from_catalog("weather_dash", catalog, fetch_fn=lambda _u: bundle_bytes)
    state["ecdsa_ok"] = True

    # Valid install writes main.py + auto manifest.json + .meta provenance
    res = app_store.install_from_catalog(
        "weather_dash", catalog, fetch_fn=lambda _u: bundle_bytes, quota_kb=64
    )
    assert res["ok"] is True
    assert (apps_dir / "weather_dash" / "main.py").read_bytes() == main_src
    assert (apps_dir / "weather_dash" / "manifest.json").is_file()

    # Quota enforcement blocks oversized write
    w = app_store.AtomicFileWriter()
    w.begin("too_big.py", quota_kb=1)
    with pytest.raises(ValueError, match="quota exceeded"):
        w.write(b"x" * 2048)
    w.abort()


def test_unified_webui_asset_embeds_sdk_ui_renderer_and_lvgl_psram_guard() -> None:
    """Verify `webui_assets.h` embeds canonical `ui_renderer.js` and `--enable-lvgl` validates PSRAM."""
    hdr = (REPO_ROOT / "cmodules" / "sys_web" / "webui_assets.h").read_text(encoding="utf-8")
    m = re.search(r"PYLOT_WEBUI_INDEX_GZ\[\d+\]\s*=\s*\{([^}]+)\}", hdr)
    assert m is not None
    raw_bytes = bytes(int(h, 16) for h in re.findall(r"0x([0-9a-fA-F]{2})", m.group(1)))
    html = gzip.decompress(raw_bytes).decode("utf-8")
    assert "PylotUIRenderer" in html
    assert "data-pui-theme" in html
    assert "ICON_PATHS" in html
    assert gen_webui_asset.build_index_html() == html

    # Opt-in LVGL overlay exists & CMake references it
    assert (REPO_ROOT / "boards" / "common" / "sdkconfig.lvgl").is_file()
    cmake = (REPO_ROOT / "boards" / "common" / "pylotos_common.cmake").read_text(encoding="utf-8")
    assert "PYLOTOS_ENABLE_LVGL" in cmake and "sdkconfig.lvgl" in cmake

    # Non-PSRAM board rejected cleanly by --enable-lvgl guard
    with pytest.raises(ValueError, match="requires >= 4 MiB PSRAM"):
        build_tool.build_board("m5stack_cardputer_adv", "0.1.0", jobs=1, enable_lvgl=True)


def test_qemu_smoke_flash_builder_and_log_analyzer(tmp_path: Path) -> None:
    """Verify `tools/qemu_smoke.py` flash padding, milestone detection, panic rejection, and CI wiring."""
    fake_full = tmp_path / "fw-full.bin"
    fake_full.write_bytes(b"\xe9\x04\x02\x20" + b"\xaa" * 1020)
    flash_img = qemu_smoke.prepare_virtual_flash(fake_full, tmp_path / "flash.bin", flash_size_mb=8)
    data = flash_img.read_bytes()
    assert len(data) == 8 * 1024 * 1024
    assert data[:4] == b"\xe9\x04\x02\x20"
    assert data[-4:] == b"\xff\xff\xff\xff"

    efuse_img = qemu_smoke.prepare_virtual_efuse(tmp_path / "efuse.bin")
    efuse = efuse_img.read_bytes()
    assert len(efuse) == 1024
    assert efuse[0x40] == 0x01  # BLK_VERSION_MAJOR = 1 (ADC calib V1)
    assert efuse[0x18:0x1E] == bytes((0x54, 0x4F, 0x4C, 0x59, 0x50, 0x02))

    good = qemu_smoke.analyze_boot_log(
        [
            "ESP-ROM:esp32s3-20210327",
            "I (44) boot: ESP-IDF v5.5.6 2nd stage bootloader",
            "I (120) boot: Loaded app from partition at offset 0x20000",
            "W (310) pylotos: Booting M5Stack Cardputer ADV (0.1.0)...",
            "W (420) pylotos: Early HAL init done (i2c=0, disp=ST7789V2, bl_gpio=38)",
            "pylot> ",
            "Board: m5stack_cardputer_adv | Heap: 180 KB",
        ]
    )
    assert good.ok is True and good.prompt_seen is True and good.tty_responded is True

    bad = qemu_smoke.analyze_boot_log(
        [
            "ESP-ROM:esp32s3-20210327",
            "I (120) boot: Loaded app from partition at offset 0x20000",
            "W (310) pylotos: Early HAL init done",
            "Guru Meditation Error: Core  0 panic'ed (LoadProhibited).",
        ]
    )
    assert bad.ok is False and bad.panicked is True

    ci_yml = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "qemu-smoke:" in ci_yml and "tools/qemu_smoke.py" in ci_yml
