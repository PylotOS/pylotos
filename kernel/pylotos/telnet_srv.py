"""Ultra-lightweight pure-Python asyncio Telnet CLI server (`:23`).

Unencrypted LAN-only counterpart to Core 0 Native C SSHv2 (`:22`), designed for
0-PSRAM boards (e.g. Cardputer ADV) where ~2 KB RAM is preferred over TLS/SSH
crypto overhead. Disabled by default (`telnet_enabled: False`) and gated by the
unified `admin_pass` / `ota_key` password.
"""

from pylotos._compat import asyncio, hard_reset
from pylotos.config import cfg
from pylotos.lan_ota import constant_time_eq
from pylotos.tty import execute_command

DEFAULT_TELNET_PORT = 23
_MAX_LINE_BYTES = 512
_MAX_AUTH_TRIES = 5


def strip_telnet_iac(raw):
    """Strip RFC 854 Telnet IAC (0xFF) option/subnegotiation sequences from `raw`."""
    if not raw or 0xFF not in raw:
        return raw
    out = bytearray()
    n = len(raw)
    i = 0
    while i < n:
        b = raw[i]
        if b != 0xFF:
            out.append(b)
            i += 1
            continue
        if i + 1 >= n:
            break
        cmd = raw[i + 1]
        if cmd == 0xFF:
            out.append(0xFF)
            i += 2
        elif cmd in (0xFB, 0xFC, 0xFD, 0xFE):
            i += 3
        elif cmd == 0xFA:
            i += 2
            while i + 1 < n:
                if raw[i] == 0xFF and raw[i + 1] == 0xF0:
                    i += 2
                    break
                i += 1
            else:
                i = n
        else:
            i += 2
    return bytes(out)


class TelnetServer:
    """Async TCP `:23` Telnet server bridging authenticated clients to `pylot>` CLI."""

    def __init__(self, shell=None):
        self.shell = shell
        self._server = None
        self.bound_port = DEFAULT_TELNET_PORT
        self._client_active = False

    @property
    def is_running(self):
        return self._server is not None

    async def start(self, host="0.0.0.0", port=None):
        if self._server is not None:
            return
        bind_port = (
            int(port)
            if port is not None
            else int(cfg.get("telnet_port", DEFAULT_TELNET_PORT) or DEFAULT_TELNET_PORT)
        )
        self._server = await asyncio.start_server(self._handle_client, host, bind_port)
        self.bound_port = bind_port

    async def stop(self):
        if self._server is not None:
            try:
                self._server.close()
                if hasattr(self._server, "wait_closed"):
                    await self._server.wait_closed()
            except Exception:
                pass
            self._server = None

    async def _send(self, writer, text):
        if isinstance(text, str):
            data = text.replace("\r\n", "\n").replace("\n", "\r\n").encode("utf-8")
        else:
            data = text
        writer.write(data)
        await writer.drain()

    async def _read_line(self, reader):
        buf = bytearray()
        while len(buf) < _MAX_LINE_BYTES:
            chunk = await reader.readline()
            if not chunk:
                return None if not buf else buf.decode("utf-8", "ignore").strip()
            cleaned = strip_telnet_iac(chunk)
            if not cleaned:
                continue
            buf.extend(cleaned)
            if b"\n" in cleaned or b"\r" in cleaned:
                break
        return buf.decode("utf-8", "ignore").strip("\r\n ")

    async def _handle_client(self, reader, writer):
        if self._client_active:
            try:
                await self._send(writer, "Busy: another Telnet session is active.\n")
            except Exception:
                pass
            await self._close_writer(writer)
            return

        self._client_active = True
        need_reboot = False
        try:
            secret = cfg.effective_admin_pass()
            await self._send(
                writer,
                "PylotOS Telnet (unencrypted LAN shell) - type 'help' or 'quit'\n",
            )
            if not secret:
                await self._send(
                    writer,
                    "Access denied: set admin_pass (or ota_key) before using Telnet.\n",
                )
                return

            authed = False
            tries = 0
            while tries < _MAX_AUTH_TRIES:
                await self._send(writer, "Password: ")
                pw = await self._read_line(reader)
                if pw is None:
                    return
                if constant_time_eq(pw, secret):
                    authed = True
                    break
                tries += 1
                await self._send(writer, "Invalid password.\n")
                await asyncio.sleep(1)

            if not authed:
                await self._send(writer, "Too many failed attempts.\n")
                return

            await self._send(writer, "Authenticated.\n")
            while True:
                await self._send(writer, "pylot> ")
                line = await self._read_line(reader)
                if line is None:
                    break
                if not line:
                    continue
                low = line.lower()
                if low in ("exit", "quit", "logout"):
                    await self._send(writer, "Bye.\n")
                    break
                if low == "repl":
                    await self._send(writer, "Raw REPL is only available over USB Serial.\n")
                    continue
                res = execute_command(line, shell=self.shell)
                if isinstance(res, tuple):
                    out, action = res[0], res[1]
                    if out:
                        await self._send(writer, str(out) + "\n")
                    if action == "tui":
                        if await self._run_tui(reader, writer):
                            need_reboot = True
                            break
                        continue
                    if action == "reboot":
                        need_reboot = True
                        break
                elif res:
                    await self._send(writer, str(res) + "\n")
        except Exception:
            pass
        finally:
            self._client_active = False
            await self._close_writer(writer)
            if need_reboot:
                await asyncio.sleep(0.2)
                hard_reset()

    async def _run_tui(self, reader, writer):
        """Run full-screen ANSI `AdminTUI` over Telnet in character-at-a-time mode."""
        try:
            from pylotos.tui import AdminTUI
        except ImportError:
            await self._send(writer, "AdminTUI module is not compiled in this firmware.\n")
            return False

        tx = []

        def _write(chunk):
            if chunk:
                tx.append(chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk))

        async def _flush():
            if not tx:
                return
            writer.write(b"".join(tx))
            tx[:] = []
            await writer.drain()

        # Switch Telnet client (PuTTY / telnet) to raw character mode (WILL ECHO + WILL SGA)
        writer.write(b"\xff\xfb\x01\xff\xfb\x03")
        await writer.drain()

        tui = AdminTUI(self.shell, write_fn=_write, transport="telnet")
        want_reboot = False
        try:
            tui.open()
            await _flush()
            while tui.active:
                try:
                    raw = await asyncio.wait_for(reader.read(64), 0.15)
                except Exception:
                    if tui.flush_esc() in ("cli", "exit"):
                        await _flush()
                        break
                    await _flush()
                    continue
                if not raw:
                    break
                cleaned = strip_telnet_iac(raw)
                if not cleaned:
                    continue
                act = tui.feed(cleaned)
                await _flush()
                if act == "reboot":
                    want_reboot = True
                    break
                if act in ("cli", "exit", "raw_repl"):
                    break
        finally:
            if tui.active:
                tui.close()
            try:
                await _flush()
                # Restore line-buffered local-echo mode for `pylot>` CLI
                writer.write(b"\xff\xfc\x01\xff\xfc\x03")
                await writer.drain()
            except Exception:
                pass
        return want_reboot

    async def _close_writer(self, writer):
        try:
            writer.close()
            if hasattr(writer, "wait_closed"):
                await writer.wait_closed()
        except Exception:
            pass
