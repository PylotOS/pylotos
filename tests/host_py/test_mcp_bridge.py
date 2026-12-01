"""Host unit & end-to-end tests for PylotOS LAN AI MCP Bridge & `pylotos-dev` skill."""

from __future__ import annotations

import asyncio
import base64
import importlib
import io
import json
import socket
import struct
import sys
import threading
import types
import zlib
from pathlib import Path

import pytest
from mcp_bridge.discovery import (
    PYLOTOS_SERVICE,
    _encode_dns_name,
    build_mdns_ptr_query,
    load_configured_devices,
    parse_mdns_packet,
    records_to_devices,
)
from mcp_bridge.frame_decoder import decode_pyfb_to_png
from mcp_bridge.server import McpBridgeServer

REPO_ROOT = Path(__file__).resolve().parents[2]


def _build_synthetic_mdns_response() -> bytes:
    """Build a realistic RFC 6762 mDNS response with PTR, SRV, TXT, and A records."""
    svc = _encode_dns_name("_pylotos._tcp.local.")
    inst = _encode_dns_name("PylotOS-Deck._pylotos._tcp.local.")
    host = _encode_dns_name("cardputer.local.")

    # Header: response (QR=1, AA=1), 0 questions, 4 answers
    header = struct.pack(">HHHHHH", 0, 0x8400, 0, 4, 0, 0)

    # PTR: _pylotos._tcp.local. -> PylotOS-Deck._pylotos._tcp.local.
    rr_ptr = svc + struct.pack(">HHIH", 12, 1, 120, len(inst)) + inst

    # SRV: PylotOS-Deck._pylotos._tcp.local. -> cardputer.local.:8266
    srv_rdata = struct.pack(">HHH", 0, 0, 8266) + host
    rr_srv = inst + struct.pack(">HHIH", 33, 1, 120, len(srv_rdata)) + srv_rdata

    # TXT: board=m5stack_cardputer_adv, chip=esp32s3, ver=0.1.0
    txt_items = [b"board=m5stack_cardputer_adv", b"chip=esp32s3", b"ver=0.1.0"]
    txt_rdata = b"".join(bytes([len(x)]) + x for x in txt_items)
    rr_txt = inst + struct.pack(">HHIH", 16, 1, 120, len(txt_rdata)) + txt_rdata

    # A: cardputer.local. -> 192.168.1.42
    ip_rdata = socket.inet_aton("192.168.1.42")
    rr_a = host + struct.pack(">HHIH", 1, 1, 120, 4) + ip_rdata

    return header + rr_ptr + rr_srv + rr_txt + rr_a


def test_mdns_query_and_dns_sd_response_parser(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify RFC 6762 query builder, PTR/SRV/TXT/A decoding, and config loading."""
    query = build_mdns_ptr_query(PYLOTOS_SERVICE)
    assert len(query) > 12
    assert struct.unpack(">HHHHHH", query[:12])[2] == 1  # QDCOUNT = 1

    pkt = _build_synthetic_mdns_response()
    parsed = parse_mdns_packet(pkt)
    devs = records_to_devices(parsed)
    assert len(devs) == 1
    d = devs[0]
    assert d.host == "192.168.1.42"
    assert d.port == 8266
    assert d.hostname == "cardputer.local"
    assert d.board_id == "m5stack_cardputer_adv"
    assert d.chip == "esp32s3"
    assert d.version == "0.1.0"
    assert d.source == "mdns"

    cfg_file = tmp_path / "devices.json"
    cfg_file.write_text(json.dumps({"devices": [{"host": "10.0.0.5", "port": 8266}]}), encoding="utf-8")
    monkeypatch.setenv("PYLOTOS_DEVICES", "deck.local,10.0.0.8:9000")
    loaded = load_configured_devices(extra_hosts=["http://192.168.4.1:8266"], config_path=cfg_file)
    pairs = [(x.host, x.port) for x in loaded]
    assert pairs == [("192.168.4.1", 8266), ("deck.local", 8266), ("10.0.0.8", 9000), ("10.0.0.5", 8266)]


def test_pyfb_rle565_decoder_produces_valid_pixel_accurate_png(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify @@PYFB:R RLE-565 bands from `os._encode_rle_band_py` decode to exact PNG pixels."""
    if "hal" not in sys.modules:
        stub_hal = types.ModuleType("hal")
        stub_hal.board_info = lambda: {"board_id": "test", "chip": "esp32s3", "caps": []}
        stub_hal.has_cap = lambda _c: False
        stub_hal.display_info = lambda: {"present": False}
        stub_hal.input_info = lambda: {}
        stub_hal.nvs_get_str = lambda _ns, _k: None
        monkeypatch.setitem(sys.modules, "hal", stub_hal)
    if "sys_ota" not in sys.modules:
        monkeypatch.setitem(sys.modules, "sys_ota", types.ModuleType("sys_ota"))
    from pylotos.os import _encode_rle_band_py

    w, h = 4, 2
    # RGB565 little-endian: Red=0xF800, Green=0x07E0, Blue=0x001F, White=0xFFFF
    row0 = [0xF800, 0xF800, 0x07E0, 0x001F]
    row1 = [0xFFFF, 0x0000, 0xF800, 0x07E0]
    buf0 = b"".join(struct.pack("<H", p) for p in row0)
    buf1 = b"".join(struct.pack("<H", p) for p in row1)

    payload = (
        _encode_rle_band_py(w, h, 0, 0, 4, 1, buf0)
        + _encode_rle_band_py(w, h, 0, 1, 4, 1, buf1)
        + b"@@PYFB:S,4,2\r\n"
    )
    frame = decode_pyfb_to_png(payload)
    assert frame.width == 4
    assert frame.height == 2
    assert frame.band_count == 2
    assert frame.png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

    # Verify IHDR dimensions & PNG chunk CRCs
    ihdr_len = struct.unpack(">I", frame.png_bytes[8:12])[0]
    assert ihdr_len == 13
    assert frame.png_bytes[12:16] == b"IHDR"
    pw, ph, depth, ctype = struct.unpack(">IIBB", frame.png_bytes[16:26])
    assert (pw, ph, depth, ctype) == (4, 2, 8, 2)
    ihdr_crc = struct.unpack(">I", frame.png_bytes[29:33])[0]
    assert ihdr_crc == (zlib.crc32(frame.png_bytes[12:29]) & 0xFFFFFFFF)

    # Pixel (0,0) = Red (255,0,0), (2,0) = Green (0,255,0), (3,0) = Blue (0,0,255), (0,1) = White
    assert tuple(frame.rgb24[0:3]) == (255, 0, 0)
    assert tuple(frame.rgb24[6:9]) == (0, 255, 0)
    assert tuple(frame.rgb24[9:12]) == (0, 0, 255)
    assert tuple(frame.rgb24[12:15]) == (255, 255, 255)
    assert tuple(frame.rgb24[15:18]) == (0, 0, 0)


def _install_live_device_mocks(monkeypatch: pytest.MonkeyPatch, apps_dir: Path) -> dict:
    """Install fake `hal` and `sys_ota` modules and return mutable state."""
    state = {
        "nvs": {("pylotos", "cfg"): json.dumps({"ota_key": "secret-pass", "lan_ota": True})},
        "stage_pulls": [],
        "keys": [],
        "identified": False,
        "running_app": None,
    }

    hal_mod = types.ModuleType("hal")
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "1.0",
        "kernel_version": "0.1.0",
        "caps": ["display", "keyboard", "wifi", "ble", "sdcard"],
    }
    hal_mod.has_cap = lambda c: c in ("display", "keyboard", "wifi", "ble", "sdcard")
    hal_mod.display_info = lambda: {"present": True, "width": 4, "height": 2, "controller": "ST7789V2"}
    hal_mod.mem_info = lambda: {"heap_free_bytes": 160 * 1024, "heap_min_free_bytes": 120 * 1024}
    hal_mod.power_status = lambda: {"present": True, "battery_pct": 91, "charging": True}
    hal_mod.describe = lambda: {**hal_mod.board_info(), "memory": hal_mod.mem_info()}
    hal_mod.nvs_get_str = lambda ns, k: state["nvs"].get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: state["nvs"].__setitem__((ns, k), v)
    hal_mod.nvs_erase = lambda ns, k: state["nvs"].pop((ns, k), None)
    hal_mod.beep = lambda *_a, **_kw: None
    hal_mod.coredump_info = lambda: {
        "enabled": True,
        "present": True,
        "size": 1024,
        "task": "mp_task",
        "pc": "0x42001234",
        "exc_cause": 28,
        "sha256": "a" * 64,
    }
    hal_mod.coredump_erase = lambda: True

    sys_ota_mod = types.ModuleType("sys_ota")
    sys_ota_mod.status = lambda: {
        "ota_schema": "asym-v1",
        "ota_state": "IDLE",
        "slot": "ota_0",
        "next_slot": "ota_0",
        "ota_0_size": 3276800,
        "ota_1_size": 786432,
        "slot_size": 3276800,
        "recovery_present": True,
    }
    sys_ota_mod.stage_pull = lambda url, sha, size=0, sig="": (
        state["stage_pulls"].append((url, sha, size, sig)) or True
    )
    sys_ota_mod.boot_fail_count = lambda: 0

    monkeypatch.setitem(sys.modules, "hal", hal_mod)
    monkeypatch.setitem(sys.modules, "sys_ota", sys_ota_mod)

    for mod_name in ("pylotos.config", "pylotos.ota", "pylotos.lan_ota", "pylotos.app_store"):
        if mod_name in sys.modules:
            importlib.reload(sys.modules[mod_name])

    app_store = importlib.import_module("pylotos.app_store")
    app_store.set_root(str(apps_dir))
    app_store.log_buf.clear()
    app_store.log_buf.append("boot ready", "stdout")

    cfg_mod = importlib.import_module("pylotos.config")
    cfg_mod.cfg.reload()
    return state


def test_mcp_bridge_end_to_end_against_live_lan_ota_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Drive McpBridgeServer JSON-RPC 2.0 stdio end-to-end against real `LanOtaServer`."""
    state = _install_live_device_mocks(monkeypatch, tmp_path / "apps")
    lan_ota = importlib.import_module("pylotos.lan_ota")
    ota_mod = importlib.import_module("pylotos.ota")
    from pylotos.os import _encode_rle_band_py

    class FakeCanvas:
        present = True
        width = 4
        height = 2
        frame_seq = 7

        def render(self, *_args, **_kwargs) -> None:
            pass

    class FakeAppsScreen:
        def __init__(self) -> None:
            self.active_app = None

        def refresh(self) -> None:
            pass

        def get_app_state(self) -> dict:
            return {
                "running": self.active_app is not None,
                "active_app": self.active_app,
                "last_exit": "idle",
                "last_error": "",
                "heap_delta_kb": 0,
            }

    class FakeShell:
        def __init__(self) -> None:
            self.cv = FakeCanvas()
            self._modal = None
            self.app_running = False
            self.active_name = "launcher"
            self._apps = FakeAppsScreen()
            self._screens = {"apps": self._apps}

        def show_identify(self, _ms: int) -> None:
            state["identified"] = True

        def inject_key(self, code: int) -> bool:
            state["keys"].append(code)
            return True

        def render_now(self) -> None:
            self.cv.frame_seq += 1

        def mark_dirty(self) -> None:
            pass

        async def start_app_async(self, app_name: str, rollback_guard_ms: int = 0) -> None:
            self.app_running = True
            self._apps.active_app = app_name
            state["running_app"] = app_name

        async def stop_app(self) -> bool:
            self.app_running = False
            self._apps.active_app = None
            state["running_app"] = None
            return True

        def encode_rle_frame(self):
            buf = b"".join(struct.pack("<H", 0x3DFF) for _ in range(8))
            return (self.cv.frame_seq, 4, 2, _encode_rle_band_py(4, 2, 0, 0, 4, 2, buf) + b"@@PYFB:S,4,2\r\n")

    shell = FakeShell()
    ready = threading.Event()
    port_box: list[int] = []
    loop_box: list[asyncio.AbstractEventLoop] = []
    stop_evt_box: list[asyncio.Event] = []

    def _run_server() -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop_box.append(loop)

        async def _serve() -> None:
            stop_evt = asyncio.Event()
            stop_evt_box.append(stop_evt)
            srv = lan_ota.LanOtaServer(
                shell=shell, port=0, ota_manager=ota_mod.OtaManager(), reboot_fn=lambda: None
            )
            await srv.start("127.0.0.1", 0)
            port_box.append(srv.bound_port)
            ready.set()
            await stop_evt.wait()
            await srv.stop()

        loop.run_until_complete(_serve())
        loop.close()

    t = threading.Thread(target=_run_server, daemon=True)
    t.start()
    assert ready.wait(timeout=5.0)
    port = port_box[0]

    try:
        mcp = McpBridgeServer(default_host="127.0.0.1", default_port=port, ota_key="secret-pass")

        # 1. JSON-RPC stdio handshake & listing
        init = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}
        )
        assert init is not None
        assert init["result"]["protocolVersion"] == "2024-11-05"
        assert mcp.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None

        tools = mcp.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert tools is not None
        tool_names = {x["name"] for x in tools["result"]["tools"]}
        assert {
            "discover_devices",
            "describe_board",
            "deploy_app",
            "read_logs",
            "capture_screenshot",
            "run_tty",
            "trigger_ota",
        }.issubset(tool_names)

        # 2. discover_devices (probe live server)
        disc = mcp.call_tool("discover_devices", {"use_mdns": False, "probe": True})
        disc_data = json.loads(disc["content"][0]["text"])
        assert disc_data["devices"][0]["online"] is True
        assert disc_data["devices"][0]["board_id"] == "m5stack_cardputer_adv"

        # 3. describe_board
        board = json.loads(mcp.call_tool("describe_board", {})["content"][0]["text"])
        assert board["board_id"] == "m5stack_cardputer_adv"
        assert board["ota"]["ota_schema"] == "asym-v1"

        # 4. deploy_app + read_app_file + list_apps + read_logs + stop_app
        src = 'print("hello from mcp")\n'
        dep = json.loads(
            mcp.call_tool("deploy_app", {"path": "mcp_demo.py", "content": src, "run": True})["content"][0]["text"]
        )
        assert dep["ok"] is True
        assert dep["started"] is True
        assert state["running_app"] == "mcp_demo"

        rf = json.loads(mcp.call_tool("read_app_file", {"path": "mcp_demo.py"})["content"][0]["text"])
        assert rf["content"] == src

        logs = json.loads(mcp.call_tool("read_logs", {"since": 0})["content"][0]["text"])
        assert any("boot ready" in str(x) for x in logs.get("lines", []))

        stopped = json.loads(mcp.call_tool("stop_app", {})["content"][0]["text"])
        assert stopped["stopped"] is True

        # 5. delete_app safety guard (dry-run vs confirmed)
        del_dry = json.loads(mcp.call_tool("delete_app", {"app": "mcp_demo"})["content"][0]["text"])
        assert del_dry["dry_run"] is True
        del_ok = json.loads(mcp.call_tool("delete_app", {"app": "mcp_demo", "confirm": True})["content"][0]["text"])
        assert del_ok["ok"] is True

        # 6. capture_screenshot returns valid base64 PNG image block
        shot = mcp.call_tool("capture_screenshot", {})
        assert len(shot["content"]) == 2
        assert shot["content"][1]["type"] == "image"
        assert shot["content"][1]["mimeType"] == "image/png"
        png_bytes = base64.b64decode(shot["content"][1]["data"])
        assert png_bytes.startswith(b"\x89PNG\r\n\x1a\n")

        # 7. send_input + identify_device + read_coredump + run_tty
        key_res = json.loads(mcp.call_tool("send_input", {"key": "down"})["content"][0]["text"])
        assert key_res["ok"] is True
        assert len(state["keys"]) == 1

        id_res = json.loads(mcp.call_tool("identify_device", {})["content"][0]["text"])
        assert id_res["ok"] is True and state["identified"] is True

        cd = json.loads(mcp.call_tool("read_coredump", {})["content"][0]["text"])
        assert cd["present"] is True and cd["crash_code"].startswith("PYLOT-CRASH|")

        tty = json.loads(mcp.call_tool("run_tty", {"cmd": "status"})["content"][0]["text"])
        assert tty["ok"] is True

        # 8. trigger_ota dry-run vs confirmed asymmetric pull
        ota_dry = json.loads(
            mcp.call_tool(
                "trigger_ota",
                {"url": "https://example.invalid/fw.bin", "sha256": "b" * 64, "size": 100000},
            )["content"][0]["text"]
        )
        assert ota_dry["dry_run"] is True
        assert len(state["stage_pulls"]) == 0

        ota_go = json.loads(
            mcp.call_tool(
                "trigger_ota",
                {
                    "url": "https://example.invalid/fw.bin",
                    "sha256": "b" * 64,
                    "size": 100000,
                    "confirm": True,
                },
            )["content"][0]["text"]
        )
        assert ota_go["pull"]["ok"] is True
        assert len(state["stage_pulls"]) == 1

        # 9. MCP resources/read & stdio loop smoke
        res = mcp.read_resource(f"pylotos://device/127.0.0.1:{port}/info")
        assert json.loads(res["contents"][0]["text"])["board_id"] == "m5stack_cardputer_adv"

        stdin = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 99, "method": "ping"}) + "\n")
        stdout = io.StringIO()
        assert mcp.serve_stdio(stdin=stdin, stdout=stdout) == 0
        assert json.loads(stdout.getvalue().strip()) == {"jsonrpc": "2.0", "id": 99, "result": {}}
    finally:
        loop_box[0].call_soon_threadsafe(stop_evt_box[0].set)
        t.join(timeout=5.0)


def test_pylotos_dev_skill_frontmatter_and_structure() -> None:
    """Validate repo-packaged `skills/pylotos-dev/SKILL.md` exists with valid frontmatter."""
    skill_path = REPO_ROOT / "skills" / "pylotos-dev" / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert "name: pylotos-dev\n" in text
    assert "description:" in text
    assert "tools.mcp_bridge" in text
    assert "asym-v1" in text
    assert "micropython/" in text
