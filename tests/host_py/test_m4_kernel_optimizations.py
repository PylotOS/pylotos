"""M4 Frozen Python Kernel Optimization & P0-KERN-1..6 Regression Test Suite."""

from __future__ import annotations

import ast
import asyncio
import importlib
import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KERNEL_DIR = REPO_ROOT / "kernel"
SDK_SRC = REPO_ROOT.parent / "pylotos-sdk" / "src"


def _ensure_paths() -> None:
    for p in (str(KERNEL_DIR), str(SDK_SRC)):
        if p not in sys.path:
            sys.path.insert(0, p)


def _install_minimal_hal(board_id: str = "m5stack_cardputer_adv") -> types.ModuleType:
    _ensure_paths()
    hal = types.ModuleType("hal")
    nvs: dict[tuple[str, str], str] = {}
    hal.board_info = lambda: {
        "board_id": board_id,
        "board_name": "Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0",
        "caps": ["display", "wifi", "ble", "keyboard", "i2c"],
    }
    hal.display_info = lambda: {"present": True, "controller": "ST7789", "width": 240, "height": 135}
    hal.mem_info = lambda: {
        "heap_free_bytes": 196608,
        "heap_min_free_bytes": 163840,
        "heap_largest_block_bytes": 131072,
        "dma_free_bytes": 98304,
        "dma_largest_block_bytes": 65536,
        "psram_bytes": 0,
        "oom_count": 0,
        "oom_last_size": 0,
    }
    hal.power_status = lambda: {"present": True, "pmic": "USB", "battery_mv": 4100, "battery_pct": 95, "charging": True}
    hal.bus_info = lambda: {"i2c": [{"port": 0, "ready": True, "sda": 8, "scl": 9, "freq_hz": 400000}]}
    hal.describe = lambda: {
        **hal.board_info(),
        "memory": hal.mem_info(),
        "ota": {"running_slot": "ota_0", "next_slot": "ota_1", "slot_size": 1572864, "rollback_pending": False},
        "wireless": {},
        "wired": {},
    }
    hal.nvs_get_str = lambda ns, k: nvs.get((ns, k))
    hal.nvs_set_str = lambda ns, k, v: nvs.__setitem__((ns, k), v)
    hal.nvs_erase = lambda ns, k: nvs.pop((ns, k), None)
    hal.has_cap = lambda cap: cap in hal.board_info()["caps"]
    hal.i2c_scan = lambda port=0: [0x34, 0x68]
    hal.display_blit = lambda *a, **kw: None
    hal.display_backlight = lambda *a, **kw: None
    hal.input_poll = lambda: None
    sys.modules["hal"] = hal

    sys_ota = types.ModuleType("sys_ota")
    sys_ota.status = lambda: {"running_slot": "ota_0", "next_slot": "ota_1", "slot_size": 1572864, "rollback_pending": False}
    sys_ota.confirm = lambda: True
    sys.modules["sys_ota"] = sys_ota

    for mod_name in list(sys.modules):
        if mod_name == "pylotos" or mod_name.startswith("pylotos."):
            del sys.modules[mod_name]
    return hal


def test_p0_kern_1_no_latin1_codec_in_kernel() -> None:
    """P0-KERN-1: No kernel module may use unsupported MicroPython latin-1/iso-8859-1 codecs."""
    forbidden = ("latin-1", "latin1", "iso-8859-1")
    for py_path in sorted(KERNEL_DIR.rglob("*.py")):
        if "ui/" in py_path.as_posix():
            continue
        text = py_path.read_text(encoding="utf-8").lower()
        for codec in forbidden:
            assert codec not in text, f"Forbidden codec {codec!r} found in {py_path}"


def test_p0_kern_2_no_str_zfill_in_kernel() -> None:
    """P0-KERN-2: No kernel module may call str.zfill() (absent in MicroPython)."""
    for py_path in sorted(KERNEL_DIR.rglob("*.py")):
        if "ui/" in py_path.as_posix():
            continue
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "zfill":
                pytest.fail(f"Forbidden .zfill() call in {py_path}:{node.lineno}")

    _install_minimal_hal()
    from pylotos import rtc

    assert rtc._fmt_utc(2026, 3, 5, 7, 8, 9) == "2026-03-05T07:08:09Z"
    assert rtc._bcd2bin(0x59) == 59
    assert rtc._bin2bcd(59) == 0x59


def test_p0_kern_3_web_service_schedules_reboot_on_admin_actions_and_ota_stage() -> None:
    """P0-KERN-3: WebService.pump_admin_requests must schedule reboot via create_task on rebooting actions & OTA stage."""
    _install_minimal_hal()
    import pylotos.web_service as ws_mod
    from pylotos.ota import ota_mgr

    scheduled: list[int] = []
    orig_sched = ota_mgr.schedule_reboot

    async def _fake_sched(delay_ms: int = 400, reboot_fn: Any = None) -> None:
        scheduled.append(delay_ms)

    ota_mgr.schedule_reboot = _fake_sched  # type: ignore[method-assign]
    replies: list[tuple[int, int, bytes]] = []
    reqs = [
        (1, "POST", "/api/admin/action", "tok1", json.dumps({"action": "reboot"}).encode("utf-8")),
        (2, "POST", "/api/admin/ota/stage", "tok1", json.dumps({"sha256": "a" * 64, "size": 4096}).encode("utf-8")),
    ]
    sys_web = types.ModuleType("sys_web")
    sys_web.admin_poll_req = lambda: reqs.pop(0) if reqs else None
    sys_web.admin_reply = lambda rid, sc, body: replies.append((rid, sc, body))
    sys.modules["sys_web"] = sys_web
    sys.modules["sys_ota"].stage_push = lambda sha, tok, sz, port, auto_reboot: {"mode": "asym_push", "port": port}

    class _FakeAdmin:
        def run_action(self, act: str, args: Any = None) -> dict[str, Any]:
            return {"ok": True, "action": act, "rebooting": act == "reboot"}

    class _FakeLan:
        bound_port = 8266
        ota = ota_mgr

        def _verify_dev_token(self, hdrs: dict[str, str]) -> bool:
            return hdrs.get("x-pylot-token") == "tok1"

    try:
        async def _run() -> None:
            ws = ws_mod.WebService()
            handled = ws.pump_admin_requests(_FakeAdmin(), _FakeLan())
            assert handled == 2
            await asyncio.sleep(0)

        asyncio.run(_run())
        assert len(replies) == 2
        assert replies[0][1] == 200 and json.loads(replies[0][2])["rebooting"] is True
        assert replies[1][1] == 200 and json.loads(replies[1][2])["rebooting"] is True
        assert len(scheduled) == 2
    finally:
        ota_mgr.schedule_reboot = orig_sched  # type: ignore[method-assign]
        sys.modules.pop("sys_web", None)


def test_p0_kern_4_app_store_install_from_catalog_unpacks_3_tuple_http_get(tmp_path: Path) -> None:
    """P0-KERN-4: install_from_catalog must unpack 3-tuple (status, body, etag) from sys_ota.http_get."""
    _install_minimal_hal()
    from pylotos import app_store

    app_store.set_root(str(tmp_path))
    bundle = {
        "format": "pylot-app-v1",
        "id": "demo_cat",
        "name": "Demo Cat",
        "version": "1.2.3",
        "files": {"main.py": "print('hi')\n"},
    }
    raw_bundle = json.dumps(bundle).encode("utf-8")
    sys.modules["sys_ota"].http_get = lambda url, hdrs, lim: (200, raw_bundle, '"etag-1"')

    catalog = {
        "schema_version": 1,
        "apps": [
            {
                "id": "demo_cat",
                "name": "Demo Cat",
                "version": "1.2.3",
                "bundle_url": "https://example.com/demo_cat.pylot-app",
            }
        ],
    }
    res = app_store.install_from_catalog("demo_cat", catalog)
    assert res["ok"] is True
    assert res["app"] == "demo_cat"
    assert (tmp_path / "demo_cat" / "main.py").exists()


def test_p0_kern_5_services_uses_mem_free_compat() -> None:
    """P0-KERN-5: services.py must use _compat.mem_free() safely when hal.mem_info/gc.mem_free are absent."""
    hal = _install_minimal_hal()
    delattr(hal, "mem_info")
    from pylotos import services as svc_mod

    assert svc_mod._free_heap_kb() >= 0
    mgr = svc_mod.ServiceManager()
    assert isinstance(mgr.status(), dict)


def test_p0_kern_6_mqtt_ha_publish_discovery_alias_and_async_packets() -> None:
    """P0-KERN-6: MqttHaService.publish_discovery/publish_ha_discovery must publish retained HA discovery packets."""
    _install_minimal_hal()
    from pylotos.mqtt_ha import MqttHaService

    written: list[bytes] = []

    class _FakeWriter:
        def write(self, data: bytes) -> None:
            written.append(data)

        async def drain(self) -> None:
            await asyncio.sleep(0)

    svc = MqttHaService(host="127.0.0.1", node_id="testnode")
    svc.connected = True
    svc._writer = _FakeWriter()
    cnt = asyncio.run(svc.publish_discovery())
    assert cnt == 3  # heap_free, uptime_s, wifi_rssi (battery not in minimal caps)
    assert len(written) == 3
    assert all(pkt[0] == 0x31 for pkt in written)  # QoS-0 PUBLISH with retain=True


def test_compat_module_is_stdlib_only_and_functional() -> None:
    """_compat.py must import only stdlib modules and export all shared MicroPython/CPython helpers."""
    src = (KERNEL_DIR / "pylotos" / "_compat.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not str(node.module or "").startswith("pylotos")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name not in ("hal", "sys_ota", "sys_web")

    _install_minimal_hal()
    compat = importlib.import_module("pylotos._compat")
    assert compat.parse_bool("true") is True
    assert compat.parse_bool("0") is False
    assert len(compat.sha256_hex("abc")) == 64
    assert compat.ticks_diff(compat.ticks_add(100, 50), 100) == 50
    assert compat.mem_free() >= 0
    assert compat.is_coro(None) is False


def test_zero_comprehensions_in_kernel() -> None:
    """All kernel modules (excluding kernel/pylotos/ui/**) should avoid comprehension sub-code objects."""
    comp_types = (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
    found: list[str] = []
    for py_path in sorted(KERNEL_DIR.rglob("*.py")):
        if "ui/" in py_path.as_posix():
            continue
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, comp_types):
                found.append(f"{py_path.relative_to(KERNEL_DIR)}:{node.lineno}:{type(node).__name__}")
    assert not found, f"Unexpected comprehensions in kernel: {found}"


def test_packed_metadata_tables_integrity() -> None:
    """Verify packed ROM specs in policy, admin, overlays, post, and sensors decode cleanly."""
    _install_minimal_hal()
    from pylotos import admin, overlays, policy, post, sensors

    assert len(admin.CATEGORIES) == 7
    assert "cardputer_adv_cap_lora1262" in overlays.BUILTIN_OVERLAYS
    assert len(overlays.BUILTIN_OVERLAYS) == 13
    assert overlays.BUILTIN_OVERLAYS["cardputer_adv_cap_lora1262"]["params"]["rf_sw_addr"] == 0x43
    assert post.resolve_i2c_chip_name(0x34, "m5stack_cardputer_adv", "") == "TCA8418-Kbd"
    assert post.resolve_i2c_chip_name(0x34, "m5stack_core2", "AXP192") == "AXP192-PMIC"
    assert policy.policy.is_hard_denied("config.get", "wifi_pass", source="lan") is True
    assert policy.policy.is_hard_denied("nvs.get", "custom_secret", source="lan") is True
    assert policy.policy.is_hard_denied("config.get", "hostname", source="lan") is False
    assert policy.evaluate("sys.status", source="lan")[0] == policy.ALLOW
    assert policy.evaluate("ota.flash", source="lan")[0] == policy.ASK
    assert len(sensors._BMI270_MAX_FIFO_CFG) == 328
    assert all(hasattr(sensors, cls) for cls in ("BMI270", "MPU6886", "QMI8658"))
