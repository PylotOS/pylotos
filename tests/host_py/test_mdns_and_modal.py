"""Host unit tests for Phase 9.1: native C mDNS service advertisement, modal priority, and docs sync."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
KERNEL_ROOT = REPO_ROOT / "kernel"
SDK_SRC = REPO_ROOT / "libs" / "pylotos-sdk" / "src"
for p in (str(KERNEL_ROOT), str(SDK_SRC)):
    if p not in sys.path:
        sys.path.insert(0, p)


class _MdnsMockHal:
    """Minimal mock `hal` tracking `mdns_start` / `mdns_stop` calls and input events."""

    def __init__(self, *, has_display: bool = True):
        self.has_display = has_display
        self.nvs: dict[tuple[str, str], str] = {}
        self.mdns_calls: list[tuple] = []
        self.mdns_stops: int = 0
        self.events: list[tuple] = []
        self.blits: int = 0

    def board_info(self) -> dict:
        return {
            "board_id": "m5stack_cardputer_adv",
            "board_name": "M5Stack Cardputer ADV",
            "chip": "esp32s3",
            "hw_revision": "v1.0",
            "kernel_version": "0.1.0-test",
            "caps_mask": 0,
        }

    def has_cap(self, name: str) -> bool:
        return name == "display" and self.has_display

    def describe(self) -> dict:
        return {
            **self.board_info(),
            "capabilities": ["display"] if self.has_display else [],
            "memory": {"heap_free_bytes": 200 * 1024, "psram_bytes": 0},
            "ota": {"running_slot": "ota_0", "pending_verify": False, "rollback_enabled": True},
        }

    def mem_info(self) -> dict:
        return {
            "heap_free_bytes": 200 * 1024,
            "heap_min_free_bytes": 160 * 1024,
            "heap_largest_block_bytes": 120 * 1024,
            "dma_free_bytes": 80 * 1024,
            "dma_largest_block_bytes": 64 * 1024,
            "psram_bytes": 0,
            "oom_count": 0,
            "oom_last_size": 0,
        }

    def display_info(self) -> dict:
        if not self.has_display:
            return {"present": False, "width": 0, "height": 0, "backlight": 0}
        return {"present": True, "width": 240, "height": 135, "backlight": 80}

    def display_backlight(self, pct: int) -> None:
        pass

    def display_fill(self, color: int) -> None:
        pass

    def display_blit(self, buf, x: int, y: int, w: int, h: int) -> None:
        self.blits += 1

    def power_status(self) -> dict:
        return {"battery_mv": 4120, "battery_pct": 92, "charging": False, "usb_present": True, "pmic": "ADC"}

    def input_info(self) -> dict:
        return {"keyboard": True, "touch": False, "encoder": False, "buttons": 1, "single_btn": False}

    def input_poll(self):
        return self.events.pop(0) if self.events else None

    def boot_btn_pressed(self) -> bool:
        return False

    def beep(self, freq: int = 880, ms: int = 45, vol: int = 40) -> None:
        pass

    def nvs_get_str(self, ns: str, key: str):
        return self.nvs.get((ns, key))

    def nvs_set_str(self, ns: str, key: str, val: str) -> bool:
        self.nvs[(ns, key)] = val
        return True

    def nvs_erase(self, ns: str, key: str) -> bool:
        self.nvs.pop((ns, key), None)
        return True

    def mdns_start(self, hostname: str, instance: str, services) -> bool:
        self.mdns_calls.append((hostname, instance, tuple(services)))
        return True

    def mdns_stop(self) -> bool:
        self.mdns_stops += 1
        return True


def _install_mock_env(monkeypatch, *, has_display: bool = True) -> _MdnsMockHal:
    mhal = _MdnsMockHal(has_display=has_display)
    ota_st = {
        "running_slot": "ota_0",
        "next_slot": "ota_1",
        "pending_verify": False,
        "rollback_enabled": True,
    }
    msys = SimpleNamespace(
        info=lambda: dict(ota_st),
        status=lambda: dict(ota_st),
        mark_valid=lambda: True,
        rollback=lambda: False,
    )
    monkeypatch.setitem(sys.modules, "hal", mhal)
    monkeypatch.setitem(sys.modules, "sys_ota", msys)
    for mod in list(sys.modules):
        if mod == "pylotos" or mod.startswith("pylotos."):
            monkeypatch.delitem(sys.modules, mod, raising=False)
    return mhal


def test_c_hal_exposes_native_mdns_bindings() -> None:
    """Ensure `cmodules/hal/mod_hal.c` exposes `mdns_start`/`mdns_stop` and prevents duplicates."""
    src = (REPO_ROOT / "cmodules" / "hal" / "mod_hal.c").read_text(encoding="utf-8")
    assert "MP_QSTR_mdns_start" in src
    assert "MP_QSTR_mdns_stop" in src
    assert "mdns_service_remove_all()" in src
    assert "mdns_service_add(" in src


def test_mdns_hostname_sanitization_and_lifecycle(monkeypatch) -> None:
    """Verify hostname normalization, DNS-SD records, idempotent sync, admin re-sync, and CLI."""
    mhal = _install_mock_env(monkeypatch)
    from pylotos.admin import AdminController
    from pylotos.config import cfg
    from pylotos.mdns import mdns, sanitize_hostname
    from pylotos.tty import execute_command
    from pylotos.wifi import wifi

    assert sanitize_hostname("  My_Board 01.LOCAL ") == "my-board-01"
    assert sanitize_hostname("!!!") == "pylotos"

    # Offline -> sync() returns False without calling C mdns_start
    monkeypatch.setattr(wifi, "is_connected", lambda: False)
    assert mdns.sync() is False
    assert mhal.mdns_calls == []

    # Online -> registers _pylotos, _http, _pylotos-admin (SSH is opt-in by default)
    monkeypatch.setattr(wifi, "is_connected", lambda: True)
    assert mdns.sync() is True
    assert len(mhal.mdns_calls) == 1
    hn, inst, svcs = mhal.mdns_calls[0]
    assert hn == "pylot-cardputer-adv"
    assert "Cardputer ADV" in inst
    svc_types = {f"{s[0]}.{s[1]}": s[2] for s in svcs}
    assert svc_types["_pylotos._tcp"] == 8266
    assert svc_types["_http._tcp"] == 80
    assert svc_types["_pylotos-admin._tcp"] == 8080
    assert "_ssh._tcp" not in svc_types

    # Second sync with unchanged config is a zero-cost no-op
    assert mdns.sync() is True
    assert len(mhal.mdns_calls) == 1

    # AdminController hostname + port patch triggers immediate mDNS re-sync
    ctrl = AdminController()
    ctrl.apply_patch(
        {"hostname": "Lab_Node.local", "ssh_enabled": True, "ssh_port": 2222, "web_https": True}
    )
    assert len(mhal.mdns_calls) == 2
    hn2, _, svcs2 = mhal.mdns_calls[1]
    assert hn2 == "lab-node"
    svc_types2 = {f"{s[0]}.{s[1]}": s[2] for s in svcs2}
    assert svc_types2["_ssh._tcp"] == 2222
    assert svc_types2["_https._tcp"] == 443

    # CLI `mdns json`, `mdns status`, and `status` expose live mDNS details
    out_json, _ = execute_command("mdns json")
    parsed = json.loads(out_json)
    assert parsed["active"] is True
    assert parsed["fqdn"] == "lab-node.local"
    assert any(s["type"] == "_pylotos._tcp" and s["port"] == 8266 for s in parsed["services"])

    out_status, _ = execute_command("status")
    assert "lab-node.local" in out_status

    # Going offline cleans up advertised services
    monkeypatch.setattr(wifi, "is_connected", lambda: False)
    assert mdns.sync() is False
    assert mdns.active is False
    assert mhal.mdns_stops == 1
    assert cfg.get("hostname") == "Lab_Node.local"


def test_modal_takes_priority_over_running_app(monkeypatch) -> None:
    """Confirm dialogs must intercept input and render even while a `/apps` app is running."""
    mhal = _install_mock_env(monkeypatch, has_display=True)
    from pylotos.os import PylotOSShell
    from pylotos.ui import theme

    shell = PylotOSShell()
    shell.app_running = True
    invalidated = {"count": 0}
    orig_inv = shell.cv.invalidate

    def _track_inv():
        invalidated["count"] += 1
        orig_inv()

    shell.cv.invalidate = _track_inv

    results: list[bool] = []
    shell.request_confirmation("ota.push", target="fw.bin", on_result=results.append)
    assert shell._modal is not None

    # Modal renders even while `app_running == True`
    blits_before = mhal.blits
    shell.render_now()
    assert mhal.blits > blits_before

    # Remote/injected Enter resolves the modal instead of queuing into `_remote_keys`
    assert shell.inject_key(theme.KEY_ENTER) is True
    assert results == [True]
    assert shell._modal is None
    assert shell._remote_keys == []
    assert invalidated["count"] == 1


def test_headless_modal_physical_approval_while_app_running(monkeypatch) -> None:
    """Headless boards with an autostarted app must still allow BOOT button modal approval."""
    mhal = _install_mock_env(monkeypatch, has_display=False)
    from pylotos.os import PylotOSShell
    from pylotos.ui import theme

    shell = PylotOSShell()
    shell.app_running = True
    results: list[bool] = []

    def _on_res(approved: bool):
        results.append(approved)
        shell.running = False

    shell.request_confirmation("apps.write", target="demo", on_result=_on_res)
    # Queue a single physical button press on a headless board
    mhal.events.append((theme.EVT_KEY_DOWN, theme.KEY_ESC, "", 0, 0, 0))
    asyncio.run(shell.run_async())
    assert results == [True]
    assert shell._modal is None


def test_supported_boards_wiki_covers_all_board_manifests() -> None:
    """Every `boards/*/board.json` profile must be documented in `docs/wiki/Supported-Boards.md`."""
    wiki_text = (REPO_ROOT / "docs" / "wiki" / "Supported-Boards.md").read_text(encoding="utf-8")
    board_ids = sorted(p.parent.name for p in (REPO_ROOT / "boards").glob("*/board.json"))
    assert len(board_ids) >= 30
    missing = [bid for bid in board_ids if f"`{bid}`" not in wiki_text]
    assert missing == [], f"Boards missing from Supported-Boards.md: {missing}"
