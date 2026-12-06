"""Host unit tests for the lightweight asyncio Telnet CLI server (`kernel/pylotos/telnet_srv.py`)."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
KERNEL_DIR = REPO_ROOT / "kernel"
if str(KERNEL_DIR) not in sys.path:
    sys.path.insert(0, str(KERNEL_DIR))


@pytest.fixture(autouse=True)
def _stub_hw_modules(monkeypatch):
    if "hal" not in sys.modules:
        hal_stub = types.ModuleType("hal")
        hal_stub.describe = lambda: {"board_id": "test", "chip": "esp32s3"}
        hal_stub.nvs_get = lambda k, d=None: d
        hal_stub.nvs_set = lambda k, v: True
        monkeypatch.setitem(sys.modules, "hal", hal_stub)
    if "sys_ota" not in sys.modules:
        ota_stub = types.ModuleType("sys_ota")
        ota_stub.status = lambda: {"state": "valid", "running_slot": "ota_0"}
        monkeypatch.setitem(sys.modules, "sys_ota", ota_stub)


def test_strip_telnet_iac_sequences() -> None:
    from pylotos.telnet_srv import strip_telnet_iac

    # Plain ASCII untouched
    assert strip_telnet_iac(b"help\r\n") == b"help\r\n"
    # 3-byte WILL/DO/WONT/DONT stripped
    raw = bytes([0xFF, 0xFB, 0x1F, 0xFF, 0xFD, 0x01]) + b"status\r\n"
    assert strip_telnet_iac(raw) == b"status\r\n"
    # Subnegotiation IAC SB ... IAC SE stripped
    sub = bytes([0xFF, 0xFA, 0x1F, 0x00, 0x50, 0x00, 0x18, 0xFF, 0xF0]) + b"mem\n"
    assert strip_telnet_iac(sub) == b"mem\n"
    # Escaped IAC IAC -> single 0xFF
    assert strip_telnet_iac(b"a\xff\xffb") == b"a\xffb"


def test_telnet_server_auth_and_cli_dispatch(monkeypatch) -> None:
    from pylotos import telnet_srv
    from pylotos.config import cfg

    monkeypatch.setattr(cfg, "effective_admin_pass", lambda: "s3cr3t")
    monkeypatch.setattr(
        telnet_srv,
        "execute_command",
        lambda line, shell=None: f"ECHO:{line}",
    )

    async def _run() -> None:
        srv = telnet_srv.TelnetServer(shell=None)
        await srv.start(host="127.0.0.1", port=0)
        sock = srv._server.sockets[0]
        port = sock.getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            banner = await asyncio.wait_for(reader.readuntil(b"Password: "), timeout=3)
            assert b"PylotOS Telnet" in banner

            # Send Telnet IAC negotiation + valid password
            writer.write(bytes([0xFF, 0xFB, 0x18]) + b"s3cr3t\r\n")
            await writer.drain()
            prompt = await asyncio.wait_for(reader.readuntil(b"pylot> "), timeout=3)
            assert b"Authenticated." in prompt

            # Dispatch a CLI command
            writer.write(b"status\r\n")
            await writer.drain()
            resp = await asyncio.wait_for(reader.readuntil(b"pylot> "), timeout=3)
            assert b"ECHO:status" in resp

            # Clean exit
            writer.write(b"quit\r\n")
            await writer.drain()
            bye = await asyncio.wait_for(reader.read(256), timeout=3)
            assert b"Bye." in bye
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    asyncio.run(_run())


def test_telnet_server_refuses_when_no_password(monkeypatch) -> None:
    from pylotos import telnet_srv
    from pylotos.config import cfg

    monkeypatch.setattr(cfg, "effective_admin_pass", lambda: "")

    async def _run() -> None:
        srv = telnet_srv.TelnetServer(shell=None)
        await srv.start(host="127.0.0.1", port=0)
        port = srv._server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            out = await asyncio.wait_for(reader.read(512), timeout=3)
            assert b"Access denied" in out
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    asyncio.run(_run())


def test_telnet_server_launches_and_exits_tui(monkeypatch) -> None:
    from pylotos import telnet_srv, tui
    from pylotos.config import cfg

    monkeypatch.setattr(cfg, "effective_admin_pass", lambda: "s3cr3t")
    monkeypatch.setattr(
        telnet_srv,
        "execute_command",
        lambda line, shell=None: ("", "tui") if line in ("admin", "mc", "setup") else (f"OK:{line}", None),
    )

    class _FakeTUI:
        def __init__(self, shell=None, write_fn=None, transport="telnet"):
            self._write = write_fn
            self.active = False

        def open(self):
            self.active = True
            self._write("\x1b[?1049hFAKE_TUI_SCREEN")

        def feed(self, data):
            if b"q" in data:
                self.close()
                return "exit"
            return None

        def flush_esc(self):
            return None

        def close(self):
            if self.active:
                self.active = False
                self._write("\x1b[?1049l")

    monkeypatch.setattr(tui, "AdminTUI", _FakeTUI)

    async def _run() -> None:
        srv = telnet_srv.TelnetServer(shell=None)
        await srv.start(host="127.0.0.1", port=0)
        port = srv._server.sockets[0].getsockname()[1]
        try:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            await asyncio.wait_for(reader.readuntil(b"Password: "), timeout=3)
            writer.write(b"s3cr3t\r\n")
            await writer.drain()
            await asyncio.wait_for(reader.readuntil(b"pylot> "), timeout=3)

            writer.write(b"mc\r\n")
            await writer.drain()
            tui_frame = await asyncio.wait_for(reader.readuntil(b"FAKE_TUI_SCREEN"), timeout=3)
            assert b"\xff\xfb\x01\xff\xfb\x03" in tui_frame
            assert b"\x1b[?1049h" in tui_frame

            writer.write(b"q")
            await writer.drain()
            back = await asyncio.wait_for(reader.readuntil(b"pylot> "), timeout=3)
            assert b"\x1b[?1049l" in back
            assert b"\xff\xfc\x01\xff\xfc\x03" in back

            writer.write(b"quit\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()
        finally:
            await srv.stop()

    asyncio.run(_run())
