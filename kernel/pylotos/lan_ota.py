"""Cooperative LAN HTTP OTA server for PylotOS (`pylotos.lan_ota`).

Listens on TCP port `8266` whenever Wi-Fi is connected and `cfg.get("lan_ota", True)`
is enabled, allowing the browser Web Flasher (`flash/index.html`) to discover,
identify, and update single devices or entire fleets over the local network:

- Zero plaintext passwords on the wire: when `ota_key` is set in NVS, `/api/ota/prepare`
  uses single-use `nonce` + firmware `sha256` SHA-256 challenge-response auth.
- When `ota_key` is unset, `/api/ota/prepare` triggers an on-device `ConfirmDialog`
  (keyboard, touchscreen, or physical button) before opening `/api/ota/push` or `/api/ota/pull`.
- Emits full CORS + Chromium Private Network Access (`Access-Control-Allow-Private-Network: true`)
  headers so browsers can interact directly with LAN devices.
"""

try:
    import asyncio
except ImportError:
    import uasyncio as asyncio  # type: ignore

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import gc
import time

import hal

from pylotos import app_store
from pylotos.admin import AdminController
from pylotos.config import cfg
from pylotos.git_sync import git_sync
from pylotos.ota import constant_time_eq, ota_mgr, random_hex, sha256_hex
from pylotos.policy import DENY
from pylotos.policy import evaluate as policy_evaluate
from pylotos.post import format_crash_qr_payload
from pylotos.ui import theme

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
_ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)
_ticks_add = getattr(time, "ticks_add", lambda a, b: a + b)

DEFAULT_LAN_OTA_PORT = 8266
_NONCE_TTL_MS = 60000
_TOKEN_TTL_MS = 120000
_DEV_SESSION_TTL_MS = 1800000
_MAX_NONCES = 8
_MAX_DEV_SESSIONS = 4
_MAX_HEADER_BYTES = 8192
_HEADER_READ_TIMEOUT_S = 5.0
_TIMEOUT_ERR = getattr(asyncio, "TimeoutError", OSError)
_PUSH_CHUNK_BYTES = 4096
_APP_CHUNK_BYTES = 2048
_MAX_APP_UPLOAD_BYTES = 524288

_REMOTE_KEYS = {
    "up": theme.KEY_UP,
    "down": theme.KEY_DOWN,
    "left": theme.KEY_LEFT,
    "right": theme.KEY_RIGHT,
    "enter": theme.KEY_ENTER,
    "ok": theme.KEY_ENTER,
    "esc": theme.KEY_ESC,
    "back": theme.KEY_ESC,
    "home": theme.KEY_HOME,
    "tab": theme.KEY_TAB,
}

_STATUS_TEXT = {
    200: "OK",
    204: "No Content",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    405: "Method Not Allowed",
    409: "Conflict",
    413: "Payload Too Large",
    422: "Unprocessable Entity",
    500: "Internal Server Error",
}

_CORS_HEADERS = (
    "Access-Control-Allow-Origin: *\r\n"
    "Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n"
    "Access-Control-Allow-Headers: Content-Type, X-Pylot-Token, X-Pylot-SHA256, "
    "X-Pylot-Board, X-Pylot-Version, X-Pylot-Auth, X-Pylot-Nonce, X-Pylot-Meta\r\n"
    "Access-Control-Expose-Headers: X-Pylot-Frame, X-Pylot-SHA256, X-Pylot-UI-Rev\r\n"
    "Access-Control-Allow-Private-Network: true\r\n"
    "Access-Control-Max-Age: 600\r\n"
    "Cache-Control: no-store\r\n"
    "Connection: close\r\n"
)


def _url_decode(val):
    raw = str(val or "").replace("+", " ")
    if "%" not in raw:
        return raw
    out = bytearray()
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if ch == "%" and i + 2 < n:
            hx = raw[i + 1 : i + 3]
            try:
                out.append(int(hx, 16))
                i += 3
                continue
            except ValueError:
                pass
        out.extend(ch.encode("utf-8"))
        i += 1
    return bytes(out).decode("utf-8", "ignore")


def _parse_query(qs):
    params = {}
    if not qs:
        return params
    for pair in str(qs).split("&"):
        if not pair:
            continue
        if "=" in pair:
            k, v = pair.split("=", 1)
            params[_url_decode(k)] = _url_decode(v)
        else:
            params[_url_decode(pair)] = ""
    return params


async def _sleep_ms(ms):
    if hasattr(asyncio, "sleep_ms"):
        await asyncio.sleep_ms(ms)
    else:
        await asyncio.sleep(ms / 1000.0)


def _create_task(coro):
    if hasattr(asyncio, "create_task"):
        return asyncio.create_task(coro)
    return asyncio.get_event_loop().create_task(coro)


def _is_readonly_tty_cmd(cmdline):
    """Return True if a `pylot>` CLI command is safe without dev-session auth."""
    parts = (cmdline or "").strip().split()
    if not parts:
        return True
    cmd = parts[0].lower()
    if cmd in ("help", "?", "status", "mem", "info", "selftest", "post", "config", "beep", "splash", "imu"):
        return True
    if cmd in ("time", "rtc", "date"):
        return len(parts) == 1 or parts[1].lower() in ("status", "json")
    if cmd == "sd":
        return len(parts) == 1 or parts[1].lower() in ("status", "json", "ls")
    if cmd == "mdns":
        return len(parts) == 1 or parts[1].lower() in ("status", "json")
    if cmd == "coredump":
        return len(parts) == 1 or parts[1].lower() in ("status", "json")
    if cmd == "pm":
        return len(parts) == 1 or parts[1].lower() in ("status", "json")
    if cmd == "improv":
        return len(parts) == 1 or parts[1].lower() == "status"
    if cmd == "i2c":
        return len(parts) == 1 or parts[1].lower() in ("0", "1", "grove", "info", "json")
    if cmd == "wifi":
        return len(parts) == 1 or parts[1].lower() in ("status", "scan")
    if cmd == "apps":
        if len(parts) == 1:
            return True
        sub = parts[1].lower()
        if sub in ("list", "ls", "logs"):
            return True
        if sub == "config" and len(parts) == 3:
            return True
        if sub == "git" and (len(parts) == 2 or parts[2].lower() == "status"):
            return True
        return False
    if cmd == "ota":
        return len(parts) == 1 or parts[1].lower() in ("status", "check")
    if cmd == "stream":
        return len(parts) == 1 or parts[1].lower() == "status"
    if cmd == "web":
        return len(parts) == 1 or parts[1].lower() == "status"
    if cmd == "svc":
        return len(parts) == 1 or parts[1].lower() in ("list", "status", "json")
    if cmd == "events":
        return len(parts) == 1 or parts[1].lower() in ("stats", "topics")
    if cmd == "theme":
        return len(parts) == 1
    if cmd == "store":
        return len(parts) == 1 or parts[1].lower() == "quota"
    return False


class LanOtaServer:
    """Async HTTP OTA endpoint on port `8266` with challenge-response & UI confirmation."""

    def __init__(self, shell=None, port=DEFAULT_LAN_OTA_PORT, ota_manager=None, reboot_fn=None):
        self.shell = shell
        self.port = int(port)
        self.bound_port = int(port)
        self.ota = ota_manager or ota_mgr
        self._reboot_fn = reboot_fn
        self._server = None
        self._nonces = {}
        self._dev_sessions = {}
        self._active_token = None
        self._fail_count = 0
        self._confirming = False

    @property
    def is_running(self):
        return self._server is not None

    async def start(self, host="0.0.0.0", port=None):
        """Start listening for LAN OTA requests if not already running."""
        if self._server is not None:
            return True
        bind_port = self.port if port is None else int(port)
        self._server = await asyncio.start_server(self._handle_client, host, bind_port)
        sockets = getattr(self._server, "sockets", None)
        if sockets:
            try:
                self.bound_port = int(sockets[0].getsockname()[1])
            except Exception:
                self.bound_port = bind_port
        else:
            self.bound_port = bind_port
        return True

    async def stop(self):
        """Stop the LAN OTA server and clear pending nonces/tokens."""
        if self._server is None:
            return
        srv = self._server
        self._server = None
        self._nonces.clear()
        self._dev_sessions.clear()
        self._active_token = None
        try:
            srv.close()
            if hasattr(srv, "wait_closed"):
                await srv.wait_closed()
        except Exception:
            pass

    def _issue_nonce(self):
        now = _ticks_ms()
        expired = [k for k, exp in self._nonces.items() if _ticks_diff(exp, now) <= 0]
        for k in expired:
            self._nonces.pop(k, None)
        while len(self._nonces) >= _MAX_NONCES:
            oldest = next(iter(self._nonces))
            self._nonces.pop(oldest, None)
        nonce = random_hex(16)
        self._nonces[nonce] = _ticks_add(now, _NONCE_TTL_MS)
        return nonce

    def _consume_nonce(self, nonce):
        if not nonce or nonce not in self._nonces:
            return False
        exp = self._nonces.pop(nonce, 0)
        return _ticks_diff(exp, _ticks_ms()) > 0

    def _consume_token(self, token, expected_mode):
        tok = self._active_token
        if not tok or not token:
            return None
        if not constant_time_eq(token, tok.get("token", "")):
            return None
        self._active_token = None
        if tok.get("mode") != expected_mode:
            return None
        if _ticks_diff(tok.get("expires_ms", 0), _ticks_ms()) <= 0:
            return None
        return tok

    async def _send_response(
        self, writer, status, body=b"", content_type="application/json", extra_headers=""
    ):
        if isinstance(body, str):
            body = body.encode("utf-8")
        reason = _STATUS_TEXT.get(status, "OK")
        hdr = (
            "HTTP/1.1 {} {}\r\n"
            "{}{}"
            "Content-Type: {}\r\n"
            "Content-Length: {}\r\n\r\n"
        ).format(status, reason, _CORS_HEADERS, extra_headers, content_type, len(body))
        writer.write(hdr.encode("utf-8") + body)
        await writer.drain()

    async def _send_json(self, writer, status, payload):
        await self._send_response(
            writer, status, json.dumps(payload), content_type="application/json"
        )

    async def _read_headers(self, reader):
        raw_lines = []
        total = 0
        wait_for = getattr(asyncio, "wait_for", None)
        while True:
            try:
                if wait_for is not None:
                    line = await wait_for(reader.readline(), _HEADER_READ_TIMEOUT_S)
                else:
                    line = await reader.readline()
            except _TIMEOUT_ERR:
                return None, None, "", {}
            if not line:
                return None, None, "", {}
            total += len(line)
            if total > _MAX_HEADER_BYTES:
                raise ValueError("HTTP headers too large")
            if line in (b"\r\n", b"\n"):
                break
            raw_lines.append(line.decode("utf-8", "ignore").rstrip("\r\n"))

        if not raw_lines:
            return None, None, "", {}
        parts = raw_lines[0].split()
        if len(parts) < 2:
            return None, None, "", {}
        method = parts[0].upper()
        if "?" in parts[1]:
            path, query_str = parts[1].split("?", 1)
        else:
            path, query_str = parts[1], ""
        headers = {}
        for hline in raw_lines[1:]:
            if ":" in hline:
                k, v = hline.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        return method, path, query_str, headers

    async def _read_exact_bytes(self, reader, length):
        chunks = bytearray()
        rem = int(length)
        while rem > 0:
            chunk = await reader.read(min(_PUSH_CHUNK_BYTES, rem))
            if not chunk:
                raise ValueError("Unexpected EOF while reading request body")
            chunks.extend(chunk)
            rem -= len(chunk)
        return bytes(chunks)

    def _peer_label(self, writer):
        try:
            peer = writer.get_extra_info("peername")
            if isinstance(peer, tuple) and peer:
                return str(peer[0])
        except Exception:
            pass
        return "LAN"

    def _issue_dev_session(self):
        now = _ticks_ms()
        expired = [k for k, exp in self._dev_sessions.items() if _ticks_diff(exp, now) <= 0]
        for k in expired:
            self._dev_sessions.pop(k, None)
        while len(self._dev_sessions) >= _MAX_DEV_SESSIONS:
            oldest = next(iter(self._dev_sessions))
            self._dev_sessions.pop(oldest, None)
        token = random_hex(16)
        self._dev_sessions[token] = _ticks_add(now, _DEV_SESSION_TTL_MS)
        return token

    def _verify_dev_token(self, headers):
        tok = headers.get("x-pylot-token", "")
        if not tok:
            return False
        now = _ticks_ms()
        expired = [k for k, exp in self._dev_sessions.items() if _ticks_diff(exp, now) <= 0]
        for k in expired:
            self._dev_sessions.pop(k, None)
        for k in list(self._dev_sessions):
            if constant_time_eq(tok, k):
                self._dev_sessions[k] = _ticks_add(now, _DEV_SESSION_TTL_MS)
                return True
        return False

    async def _authorize_request(
        self, body, writer, action="ota.flash", target=None, fixed_subject=None
    ):
        """Validate policy gate plus unified Admin Password / OTA key challenge-response OR ConfirmDialog."""
        decision, reason = policy_evaluate(action, target=target, source="lan")
        if decision == DENY:
            return (False, 403, reason)
        ota_key = cfg.effective_admin_pass()
        if ota_key:
            nonce = str(body.get("nonce", "") or "")
            digest = str(body.get("auth_digest", "") or "").lower()
            if fixed_subject is not None:
                subject = fixed_subject
            else:
                sha_sub = str(body.get("sha256", "") or "").strip().lower()
                subject = sha_sub or str(body.get("url", "") or "").strip()
            if not self._consume_nonce(nonce):
                self._fail_count += 1
                if self._fail_count >= 3:
                    await _sleep_ms(1500)
                return (False, 401, "Invalid or expired challenge nonce")
            expected = sha256_hex("{}:{}:{}".format(nonce, ota_key, subject))
            if not constant_time_eq(digest, expected):
                self._fail_count += 1
                if self._fail_count >= 3:
                    await _sleep_ms(1500)
                return (False, 401, "Invalid OTA key signature")
            self._fail_count = 0
            return (True, 200, "authorized_by_key")

        # No OTA key set -> require explicit physical confirmation on device
        if self.shell is None or not hasattr(self.shell, "request_confirmation"):
            return (False, 403, "No ota_key configured and no interactive shell available")
        if self._confirming:
            return (False, 409, "Confirmation dialog already pending on device")

        self._confirming = True
        state = {"approved": None}
        dlg_target = target if target is not None else str(body.get("version", "") or "LAN OTA")
        peer = self._peer_label(writer)
        try:
            def _on_confirm(ok):
                state["approved"] = bool(ok)

            self.shell.request_confirmation(
                action,
                target=dlg_target,
                source=peer,
                timeout_ms=30000,
                on_result=_on_confirm,
            )
            waited_ms = 0
            while state["approved"] is None and waited_ms < 31000:
                await _sleep_ms(50)
                waited_ms += 50
            if state["approved"]:
                return (True, 200, "confirmed_on_device")
            return (False, 403, "Operation denied or timed out on device")
        finally:
            self._confirming = False

    async def _handle_prepare(self, body, writer):
        if self.ota.busy:
            await self._send_json(writer, 409, {"error": "OTA update already in progress"})
            return

        mode = str(body.get("mode", "push") or "push").lower()
        if mode not in ("push", "pull"):
            await self._send_json(writer, 400, {"error": "mode must be 'push' or 'pull'"})
            return

        board_id = body.get("board_id")
        size = int(body.get("size", 0) or 0)
        sha = str(body.get("sha256", "") or "").strip().lower()
        version = str(body.get("version", "") or "")

        ok, code, msg = self.ota.validate_target(board_id=board_id, image_size=size)
        if not ok:
            await self._send_json(writer, code, {"error": msg})
            return

        if mode == "push":
            if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
                await self._send_json(
                    writer, 400, {"error": "sha256 must be a 64-char hex string"}
                )
                return

        auth_ok, auth_code, auth_msg = await self._authorize_request(body, writer)
        if not auth_ok:
            await self._send_json(writer, auth_code, {"error": auth_msg})
            return

        token = random_hex(16)
        info = self.ota.info()
        if mode == "push" and self.ota.is_asymmetric():
            cv = self.shell.cv if self.shell is not None else None
            try:
                staged = self.ota.stage_push(
                    size,
                    sha,
                    token,
                    board_id=board_id,
                    version=version,
                    port=self.bound_port,
                    cv=cv,
                )
            except ValueError as exc:
                await self._send_json(writer, 422, {"error": str(exc)})
                return
            except Exception as exc:
                await self._send_json(writer, 500, {"error": str(exc)})
                return
            await self._send_json(
                writer,
                200,
                {
                    "authorized": True,
                    "mode": "asym_push",
                    "token": token,
                    "slot": "ota_0",
                    "push_port": int(staged.get("port", self.bound_port)),
                    "reboot_wait_ms": 2500,
                    "max_size": int(
                        staged.get("ota_0_size", info["ota"].get("slot_size", 0)) or 0
                    ),
                },
            )
            _create_task(self.ota.schedule_reboot(400, self._reboot_fn))
            return

        self._active_token = {
            "token": token,
            "mode": mode,
            "sha256": sha,
            "size": size,
            "board_id": board_id or hal.board_info().get("board_id", ""),
            "version": version,
            "expires_ms": _ticks_add(_ticks_ms(), _TOKEN_TTL_MS),
        }
        await self._send_json(
            writer,
            200,
            {
                "authorized": True,
                "mode": "asym_pull" if (mode == "pull" and self.ota.is_asymmetric()) else mode,
                "token": token,
                "slot": info["ota"].get("next_slot", "ota_1"),
                "max_size": info["ota"].get("slot_size", 0),
            },
        )

    async def _handle_push(self, reader, writer, headers):
        token = headers.get("x-pylot-token", "")
        tok = self._consume_token(token, "push")
        if tok is None:
            await self._send_json(writer, 401, {"error": "Missing or invalid X-Pylot-Token"})
            return

        try:
            content_len = int(headers.get("content-length", "0"))
        except ValueError:
            content_len = 0
        if content_len <= 0:
            await self._send_json(writer, 400, {"error": "Content-Length required"})
            return
        if tok["size"] > 0 and content_len != tok["size"]:
            await self._send_json(
                writer,
                400,
                {"error": "Content-Length mismatch with prepared size"},
            )
            return

        cv = self.shell.cv if self.shell is not None else None
        try:
            gc.collect()
            self.ota.begin_push(
                content_len,
                tok["sha256"],
                board_id=tok["board_id"],
                version=tok["version"],
                cv=cv,
            )
            rem = content_len
            while rem > 0:
                chunk = await reader.read(min(_PUSH_CHUNK_BYTES, rem))
                if not chunk:
                    raise ValueError("Connection closed before full firmware received")
                self.ota.write_push(chunk, cv=cv)
                rem -= len(chunk)

            computed_sha = self.ota.finish_push(set_boot=True, cv=cv)
            info = self.ota.info()
            await self._send_json(
                writer,
                200,
                {
                    "ok": True,
                    "sha256": computed_sha,
                    "slot": info["ota"].get("next_slot", "ota_1"),
                    "rebooting": True,
                },
            )
            _create_task(self.ota.schedule_reboot(400, self._reboot_fn))
        except ValueError as exc:
            self.ota.abort_push()
            await self._send_json(writer, 422, {"error": str(exc)})
        except Exception as exc:
            self.ota.abort_push()
            await self._send_json(writer, 500, {"error": str(exc)})

    async def _handle_pull(self, body, writer, headers):
        token = headers.get("x-pylot-token", "")
        tok = self._consume_token(token, "pull")
        if tok is None:
            await self._send_json(writer, 401, {"error": "Missing or invalid X-Pylot-Token"})
            return

        cv = self.shell.cv if self.shell is not None else None
        url = str(body.get("url", "") or "").strip()
        sha = str(body.get("sha256", "") or tok.get("sha256", "")).strip() or None
        sig = str(body.get("sig", "") or body.get("ota_sig", "") or "").strip()
        ver = str(body.get("version", "") or tok.get("version", ""))
        force = bool(body.get("force", True))
        pull_mode = "asym_pull" if self.ota.is_asymmetric() else "pull"

        try:
            if url:
                computed = self.ota.pull_url(
                    url,
                    sha256=sha,
                    version=ver,
                    cv=cv,
                    image_size=int(body.get("size", tok.get("size", 0)) or 0),
                    sig=sig,
                )
                res = {
                    "ok": True,
                    "mode": pull_mode,
                    "updated": True,
                    "sha256": computed,
                    "rebooting": True,
                }
            else:
                out = self.ota.update_from_github(force=force, cv=cv)
                res = {
                    "ok": True,
                    "mode": out.get("mode", pull_mode),
                    "updated": out["updated"],
                    "sha256": out.get("sha256", ""),
                    "rebooting": bool(out["updated"]),
                    "release": out.get("release"),
                }
            await self._send_json(writer, 200, res)
            if res.get("rebooting"):
                _create_task(self.ota.schedule_reboot(400, self._reboot_fn))
        except ValueError as exc:
            await self._send_json(writer, 422, {"error": str(exc)})
        except Exception as exc:
            await self._send_json(writer, 500, {"error": str(exc)})

    async def _handle_display_frame(self, query_str, writer):
        if self.shell is None or not getattr(self.shell.cv, "present", False):
            await self._send_json(writer, 404, {"error": "No display available on this board"})
            return

        seq = int(getattr(self.shell.cv, "frame_seq", 0))
        if self.ota.busy:
            await self._send_response(
                writer,
                204,
                b"",
                content_type="text/plain",
                extra_headers="X-Pylot-Frame: {}\r\n".format(seq),
            )
            return

        params = _parse_query(query_str)
        force = params.get("force") in ("1", "true", "yes")
        since_raw = params.get("since", "")
        if since_raw and not force and seq > 0:
            try:
                if int(since_raw) == seq:
                    await self._send_response(
                        writer,
                        204,
                        b"",
                        content_type="text/plain",
                        extra_headers="X-Pylot-Frame: {}\r\n".format(seq),
                    )
                    return
            except ValueError:
                pass

        seq, _w, _h, payload = self.shell.encode_rle_frame()
        await self._send_response(
            writer,
            200,
            payload,
            content_type="text/plain; charset=utf-8",
            extra_headers="X-Pylot-Frame: {}\r\n".format(seq),
        )

    async def _handle_display_key(self, body, writer):
        if self.ota.busy:
            await self._send_json(writer, 409, {"error": "OTA update in progress"})
            return
        if self._confirming or (
            self.shell is not None and getattr(self.shell, "_modal", None) is not None
        ):
            await self._send_json(
                writer,
                403,
                {"error": "Remote keys disabled during on-device confirmation dialog"},
            )
            return
        key = str(body.get("key", "") or "").strip().lower()
        kcode = _REMOTE_KEYS.get(key)
        if kcode is None:
            await self._send_json(writer, 400, {"error": "Unknown key: " + key})
            return
        if self.shell is None or not self.shell.inject_key(kcode):
            await self._send_json(writer, 404, {"error": "No interactive display available"})
            return
        if getattr(self.shell, "app_running", False):
            await _sleep_ms(60)
        else:
            self.shell.render_now()
        seq = int(getattr(self.shell.cv, "frame_seq", 0))
        await self._send_json(writer, 200, {"ok": True, "key": key, "frame": seq})

    async def _handle_tty_exec(self, body, headers, writer):
        cmdline = str(body.get("cmd", "") or "").strip()
        if len(cmdline) > 512:
            await self._send_json(writer, 400, {"error": "Command too long (max 512 chars)"})
            return
        if not cmdline:
            await self._send_json(writer, 200, {"ok": True, "cmd": "", "output": "", "action": None})
            return

        parts = cmdline.split()
        cmd = parts[0].lower()

        if cmd in ("repl", "exit", "quit", "python"):
            await self._send_json(
                writer,
                200,
                {
                    "ok": False,
                    "cmd": cmdline,
                    "output": "Interactive >>> REPL stops the Wi-Fi event loop and requires a USB Serial connection.",
                    "action": "usb_only",
                },
            )
            return

        if cmd in ("screenshot", "snap", "shot") or (
            cmd == "stream" and len(parts) > 1 and parts[1].lower() != "status"
        ):
            await self._send_json(
                writer,
                200,
                {
                    "ok": False,
                    "cmd": cmdline,
                    "output": "Use the Live Display controls on the left for Wi-Fi screenshots and streaming.",
                    "action": "usb_only",
                },
            )
            return

        readonly = _is_readonly_tty_cmd(cmdline)
        if not readonly and not self._verify_dev_token(headers):
            await self._send_json(
                writer,
                401,
                {"error": "Missing or expired dev session token", "auth_required": True},
            )
            return

        if self.ota.busy and (cmd == "splash" or not readonly):
            await self._send_json(writer, 409, {"error": "OTA update in progress"})
            return

        if cmd == "key" and (
            self._confirming
            or (self.shell is not None and getattr(self.shell, "_modal", None) is not None)
        ):
            await self._send_json(
                writer,
                403,
                {"error": "Remote keys disabled during on-device confirmation dialog"},
            )
            return

        if cmd == "apps" and len(parts) >= 3 and parts[1].lower() == "git" and parts[2].lower() == "sync":
            force = len(parts) > 3 and parts[3].lower() in ("force", "1", "true")
            try:
                res = await git_sync.sync_async(force=force, shell=self.shell)
                await self._send_json(
                    writer,
                    200,
                    {"ok": True, "cmd": cmdline, "output": json.dumps(res), "action": None},
                )
            except Exception as exc:
                await self._send_json(
                    writer,
                    200,
                    {
                        "ok": False,
                        "cmd": cmdline,
                        "output": "Git sync failed: {}".format(exc),
                        "action": None,
                    },
                )
            return

        from pylotos.tty import execute_command

        output, action = execute_command(cmdline, self.shell)
        if action == "reboot":
            await self._send_json(
                writer,
                200,
                {
                    "ok": True,
                    "cmd": cmdline,
                    "output": output,
                    "action": "reboot",
                    "rebooting": True,
                },
            )
            _create_task(self.ota.schedule_reboot(400, self._reboot_fn))
            return

        await self._send_json(
            writer,
            200,
            {"ok": True, "cmd": cmdline, "output": output, "action": action},
        )

    def _apps_screen(self):
        if self.shell is not None and hasattr(self.shell, "_screens"):
            return self.shell._screens.get("apps")
        return None

    async def _handle_apps_auth(self, body, writer):
        scope = str(body.get("scope", "LAN App Dev") or "LAN App Dev")
        auth_ok, auth_code, auth_msg = await self._authorize_request(
            body,
            writer,
            action="apps.write",
            target=scope,
            fixed_subject="apps-session",
        )
        if not auth_ok:
            await self._send_json(writer, auth_code, {"error": auth_msg})
            return
        token = self._issue_dev_session()
        await self._send_json(
            writer,
            200,
            {
                "authorized": True,
                "token": token,
                "ttl_sec": _DEV_SESSION_TTL_MS // 1000,
            },
        )

    async def _handle_apps_list(self, writer):
        apps_scr = self._apps_screen()
        active = getattr(apps_scr, "active_app", None)
        inv = app_store.list_apps(
            active_app=active,
            boot_app=cfg.get("boot_app", ""),
            boot_mode=cfg.get("boot_mode", "launcher"),
        )
        st = apps_scr.get_app_state() if apps_scr is not None else {}
        inv["nonce"] = self._issue_nonce()
        inv["auth_mode"] = "key" if cfg.effective_admin_pass() else "confirm"
        inv["running"] = bool(st.get("running", False))
        inv["active_app"] = active
        inv["last_exit"] = st.get("last_exit", "idle")
        inv["last_error"] = st.get("last_error", "")
        inv["heap_delta_kb"] = st.get("heap_delta_kb", 0)
        await self._send_json(writer, 200, inv)

    async def _handle_apps_read(self, query_str, headers, writer):
        if not self._verify_dev_token(headers):
            await self._send_json(writer, 401, {"error": "Missing or expired dev session token"})
            return
        params = _parse_query(query_str)
        try:
            clean_rel, data, digest = app_store.read_file_bytes(params.get("path", ""))
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})
            return
        except OSError as exc:
            await self._send_json(writer, 404, {"error": str(exc)})
            return
        ctype = (
            "application/json; charset=utf-8"
            if clean_rel.endswith(".json")
            else ("text/plain; charset=utf-8" if clean_rel.endswith(".py") else "application/octet-stream")
        )
        await self._send_response(
            writer,
            200,
            data,
            content_type=ctype,
            extra_headers="X-Pylot-SHA256: {}\r\n".format(digest),
        )

    async def _handle_apps_upload(self, reader, writer, query_str, headers):
        if not self._verify_dev_token(headers):
            await self._send_json(writer, 401, {"error": "Missing or expired dev session token"})
            return
        if self.ota.busy:
            await self._send_json(writer, 409, {"error": "OS OTA update in progress"})
            return

        params = _parse_query(query_str)
        raw_path = params.get("path", "")
        try:
            clean_rel, _abs_path = app_store.resolve_apps_path(raw_path)
            app_name = app_store.app_name_from_path(clean_rel)
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})
            return

        try:
            content_len = int(headers.get("content-length", "-1"))
        except ValueError:
            content_len = -1
        if content_len < 0 or content_len > _MAX_APP_UPLOAD_BYTES:
            await self._send_json(writer, 400, {"error": "Invalid Content-Length for /apps file"})
            return

        expected_sha = headers.get("x-pylot-sha256", "").strip().lower()
        if expected_sha and (
            len(expected_sha) != 64 or not all(c in "0123456789abcdef" for c in expected_sha)
        ):
            await self._send_json(writer, 400, {"error": "X-Pylot-SHA256 must be 64-char hex"})
            return

        meta_obj = None
        raw_meta = headers.get("x-pylot-meta", "").strip()
        if raw_meta:
            try:
                parsed_meta = json.loads(raw_meta)
                if isinstance(parsed_meta, dict):
                    meta_obj = parsed_meta
            except Exception:
                await self._send_json(writer, 400, {"error": "Invalid X-Pylot-Meta JSON header"})
                return

        apps_scr = self._apps_screen()
        if (
            apps_scr is not None
            and getattr(self.shell, "app_running", False)
            and apps_scr.active_app == app_name
            and clean_rel.endswith(".py")
        ):
            await self.shell.stop_app()

        file_writer = app_store.AtomicFileWriter()
        try:
            gc.collect()
            file_writer.begin(
                clean_rel,
                expected_sha256=expected_sha or None,
                make_backup=True,
                quota_kb=int(cfg.get("apps_quota_kb", 0) or 0),
            )
            rem = content_len
            while rem > 0:
                chunk = await reader.read(min(_APP_CHUNK_BYTES, rem))
                if not chunk:
                    raise ValueError("Connection closed before full app file received")
                file_writer.write(chunk)
                rem -= len(chunk)
            res = file_writer.finish()
        except ValueError as exc:
            file_writer.abort()
            await self._send_json(writer, 422, {"error": str(exc)})
            return
        except Exception as exc:
            file_writer.abort()
            await self._send_json(writer, 500, {"error": str(exc)})
            return

        if meta_obj is not None:
            app_store.write_app_meta(app_name, meta_obj)

        if params.get("autostart") in ("1", "true", "yes"):
            cfg.update({"boot_app": app_name, "boot_mode": "app"}, save=True)

        started = False
        if params.get("run") in ("1", "true", "yes") and self.shell is not None:
            guard_ms = 5000 if params.get("rollback_guard") in ("1", "true", "yes") else 0
            try:
                await self.shell.start_app_async(app_name, rollback_guard_ms=guard_ms)
                started = True
            except Exception as exc:
                await self._send_json(writer, 500, {"error": "Uploaded but failed to run: " + str(exc)})
                return

        if apps_scr is not None:
            apps_scr.refresh()
            if self.shell.active_name == "apps" and not getattr(self.shell, "app_running", False):
                self.shell.mark_dirty()

        await self._send_json(
            writer,
            200,
            {
                "ok": True,
                "app": app_name,
                "path": res["path"],
                "size": res["size"],
                "sha256": res["sha256"],
                "backed_up": res["backed_up"],
                "started": started,
            },
        )

    async def _handle_apps_json(self, path, body, headers, writer):
        if not self._verify_dev_token(headers):
            await self._send_json(writer, 401, {"error": "Missing or expired dev session token"})
            return

        apps_scr = self._apps_screen()

        if path == "/api/apps/stop":
            stopped = await self.shell.stop_app() if self.shell is not None else False
            await self._send_json(writer, 200, {"ok": True, "stopped": bool(stopped)})
            return

        if path == "/api/apps/autostart":
            raw_app = str(body.get("app", "") or "").strip()
            if not raw_app:
                cfg.update({"boot_app": "", "boot_mode": "launcher"}, save=True)
                if apps_scr is not None:
                    apps_scr.refresh()
                await self._send_json(writer, 200, {"ok": True, "boot_app": "", "boot_mode": "launcher"})
                return
            try:
                app_name = app_store.normalize_app_name(raw_app)
            except ValueError as exc:
                await self._send_json(writer, 400, {"error": str(exc)})
                return
            cfg.update({"boot_app": app_name, "boot_mode": "app"}, save=True)
            if apps_scr is not None:
                apps_scr.refresh()
            await self._send_json(writer, 200, {"ok": True, "boot_app": app_name, "boot_mode": "app"})
            return

        if path == "/api/apps/action":
            if apps_scr is None:
                await self._send_json(writer, 404, {"error": "App runner unavailable"})
                return
            act = str(body.get("action", "") or "").strip()
            if not act:
                await self._send_json(writer, 400, {"error": "action is required"})
                return
            try:
                res = await apps_scr.invoke_app_action(act, body.get("args"))
                await self._send_json(writer, 200, res)
            except KeyError as exc:
                await self._send_json(writer, 404, {"error": str(exc)})
            except OSError as exc:
                await self._send_json(writer, 409, {"error": str(exc)})
            except Exception as exc:
                await self._send_json(writer, 500, {"error": str(exc)})
            return

        if path == "/api/apps/git/config":
            try:
                updated = git_sync.configure(body, save=True)
                await self._send_json(writer, 200, git_sync.status() if updated is not None else {})
            except ValueError as exc:
                await self._send_json(writer, 400, {"error": str(exc)})
            return

        if path == "/api/apps/git/sync":
            try:
                res = await git_sync.sync_async(force=bool(body.get("force", False)), shell=self.shell)
                await self._send_json(writer, 200, res)
            except ValueError as exc:
                await self._send_json(writer, 400, {"error": str(exc)})
            except RuntimeError as exc:
                await self._send_json(writer, 409, {"error": str(exc)})
            except Exception as exc:
                await self._send_json(writer, 500, {"error": str(exc)})
            return

        try:
            app_name = app_store.normalize_app_name(body.get("app", ""))
        except ValueError as exc:
            await self._send_json(writer, 400, {"error": str(exc)})
            return

        if path == "/api/apps/config":
            cfg_patch = body.get("config")
            mode = str(body.get("mode", "merge") or "merge").lower()
            if not isinstance(cfg_patch, dict):
                await self._send_json(writer, 400, {"error": "config must be a JSON object"})
                return
            try:
                merged = app_store.update_app_config(app_name, cfg_patch, mode=mode)
            except ValueError as exc:
                await self._send_json(writer, 400, {"error": str(exc)})
                return
            restarted = False
            if body.get("restart") and self.shell is not None:
                try:
                    await self.shell.start_app_async(app_name)
                    restarted = True
                except OSError:
                    pass
            if apps_scr is not None:
                apps_scr.refresh()
            await self._send_json(
                writer, 200, {"ok": True, "app": app_name, "config": merged, "restarted": restarted}
            )
            return

        if path == "/api/apps/run":
            if body.get("soft_reset"):
                from pylotos.apps.app_runner import schedule_soft_reset_app

                schedule_soft_reset_app(app_name)
                await self._send_json(
                    writer, 200, {"ok": True, "app": app_name, "soft_reset": True, "rebooting": True}
                )
                _create_task(self.ota.schedule_reboot(400, self._reboot_fn))
                return
            if self.shell is None:
                await self._send_json(writer, 404, {"error": "No interactive shell available"})
                return
            guard_ms = int(body.get("rollback_guard_ms", 0) or 0)
            try:
                await self.shell.start_app_async(app_name, rollback_guard_ms=guard_ms)
            except OSError as exc:
                await self._send_json(writer, 404, {"error": str(exc)})
                return
            await self._send_json(writer, 200, {"ok": True, "app": app_name, "running": True})
            return

        if path == "/api/apps/rollback":
            if apps_scr is not None and getattr(self.shell, "app_running", False) and apps_scr.active_app == app_name:
                await self.shell.stop_app()
            try:
                res = app_store.rollback_app(app_name)
            except ValueError as exc:
                await self._send_json(writer, 404, {"error": str(exc)})
                return
            restarted = False
            if body.get("restart") and self.shell is not None:
                await self.shell.start_app_async(app_name)
                restarted = True
            if apps_scr is not None:
                apps_scr.refresh()
            res["restarted"] = restarted
            await self._send_json(writer, 200, res)
            return

        if path == "/api/apps/delete":
            if apps_scr is not None and getattr(self.shell, "app_running", False) and apps_scr.active_app == app_name:
                await self.shell.stop_app()
            deleted = app_store.delete_app(app_name, include_config=bool(body.get("include_config", False)))
            if not deleted:
                await self._send_json(writer, 404, {"error": "App not found: " + app_name})
                return
            if cfg.get("boot_app", "") == app_name:
                cfg.update({"boot_app": "", "boot_mode": "launcher"}, save=True)
            if apps_scr is not None:
                apps_scr.refresh()
                self.shell.mark_dirty()
            await self._send_json(writer, 200, {"ok": True, "deleted": app_name})

    def _web_svc(self):
        if self.shell is not None and hasattr(self.shell, "web_svc"):
            return self.shell.web_svc
        return None

    async def _handle_ui_state(self, query_str, writer):
        wsvc = self._web_svc()
        if wsvc is None:
            await self._send_json(writer, 200, {"rev": 0, "title": "PylotOS", "screens": []})
            return
        if self.shell is not None and getattr(self.shell, "active_ui_app", None) is None and wsvc.get_ui_state()[0] == 0:
            wsvc.publish_system_snapshot()
        rev, raw = wsvc.get_ui_state()
        params = _parse_query(query_str)
        since_raw = params.get("since", "")
        if since_raw and rev > 0:
            try:
                if int(since_raw) == rev:
                    await self._send_response(
                        writer,
                        204,
                        b"",
                        content_type="application/json",
                        extra_headers="X-Pylot-UI-Rev: {}\r\n".format(rev),
                    )
                    return
            except ValueError:
                pass
        await self._send_response(
            writer,
            200,
            raw,
            content_type="application/json; charset=utf-8",
            extra_headers="X-Pylot-UI-Rev: {}\r\n".format(rev),
        )

    async def _handle_ui_event(self, body, writer):
        if self._confirming or (
            self.shell is not None and getattr(self.shell, "_modal", None) is not None
        ):
            await self._send_json(
                writer, 403, {"error": "Remote UI events disabled during on-device confirmation"}
            )
            return
        wsvc = self._web_svc()
        if wsvc is None:
            await self._send_json(writer, 404, {"error": "Web UI service unavailable"})
            return
        ui_app = getattr(self.shell, "active_ui_app", None) if self.shell is not None else None
        if ui_app is not None and hasattr(ui_app, "dispatch_web_event"):
            res = ui_app.dispatch_web_event(body)
            rev = wsvc.get_ui_state()[0]
            await self._send_json(writer, 200, {"ok": True, "rev": rev, "handled": bool(res)})
            return
        wsvc.push_event(body)
        rev = wsvc.get_ui_state()[0]
        await self._send_json(writer, 200, {"ok": True, "rev": rev, "queued": True})

    async def _handle_web_json(self, path, body, headers, writer):
        if not self._verify_dev_token(headers):
            await self._send_json(writer, 401, {"error": "Missing or expired dev session token"})
            return
        wsvc = self._web_svc()
        if wsvc is None:
            await self._send_json(writer, 404, {"error": "Web service unavailable"})
            return

        if path == "/api/web/acme/renew":
            ok = wsvc.renew_now()
            await self._send_json(writer, 200, {"ok": bool(ok), "status": wsvc.status()})
            return

        if path == "/api/web/self_signed":
            cn = str(body.get("domain", "") or "").strip() or None
            ok = wsvc.generate_self_signed(cn)
            await self._send_json(writer, 200, {"ok": bool(ok), "status": wsvc.status()})
            return

        if path == "/api/web/config":
            allowed = (
                "web_ui",
                "web_http_port",
                "web_https",
                "web_https_port",
                "web_redirect_https",
                "web_self_signed",
                "acme_enabled",
                "acme_staging",
                "acme_domain",
                "acme_email",
                "acme_challenge",
                "acme_dns_provider",
                "acme_dns_token",
                "acme_dns_zone_id",
                "acme_dns_webhook",
            )
            patch = {}
            for k in allowed:
                if k in body and body[k] is not None:
                    patch[k] = body[k]
            if body.get("clear_dns_token"):
                patch["acme_dns_token"] = ""
            if "acme_challenge" in patch and str(patch["acme_challenge"]).lower() not in ("dns-01", "http-01"):
                await self._send_json(writer, 400, {"error": "acme_challenge must be dns-01 or http-01"})
                return
            if "acme_dns_provider" in patch and str(patch["acme_dns_provider"]).lower() not in (
                "", "duckdns", "cloudflare", "webhook"
            ):
                await self._send_json(
                    writer, 400, {"error": "acme_dns_provider must be duckdns, cloudflare, or webhook"}
                )
                return
            if patch:
                cfg.update(patch, save=True)
            if cfg.get("web_ui", True):
                wsvc.start()
            else:
                wsvc.stop()
            await self._send_json(writer, 200, {"ok": True, "status": wsvc.status()})
            return

    def _admin_ctrl(self):
        if self.shell is not None and hasattr(self.shell, "admin"):
            return self.shell.admin
        return AdminController(self.shell)

    async def _handle_admin_state(self, query_str, writer):
        params = _parse_query(query_str)
        inc_logs = params.get("logs") in ("1", "true", "yes")
        snap = self._admin_ctrl().get_full_snapshot(include_logs=inc_logs)
        snap["nonce"] = self._issue_nonce()
        await self._send_json(writer, 200, snap)

    async def _handle_admin_auth(self, body, writer):
        scope = str(body.get("scope", "Device Admin") or "Device Admin")
        auth_ok, auth_code, auth_msg = await self._authorize_request(
            body,
            writer,
            action="admin.config",
            target=scope,
            fixed_subject="admin-session",
        )
        if not auth_ok:
            await self._send_json(writer, auth_code, {"error": auth_msg})
            return
        token = self._issue_dev_session()
        await self._send_json(
            writer,
            200,
            {
                "authorized": True,
                "token": token,
                "ttl_sec": _DEV_SESSION_TTL_MS // 1000,
            },
        )

    async def _handle_admin_json(self, path, body, headers, writer):
        if not self._verify_dev_token(headers):
            await self._send_json(writer, 401, {"error": "Missing or expired admin session token"})
            return
        ctrl = self._admin_ctrl()
        if path == "/api/admin/config":
            dec, rsn = policy_evaluate("admin.config", source="lan")
            if dec == DENY:
                await self._send_json(writer, 403, {"error": rsn})
                return
            try:
                res = ctrl.apply_patch(body)
                await self._send_json(writer, 200, res)
            except ValueError as exc:
                await self._send_json(writer, 400, {"error": str(exc)})
            except Exception as exc:
                await self._send_json(writer, 500, {"error": str(exc)})
            return
        if path == "/api/admin/action":
            act = str(body.get("action", "") or "").strip()
            if not act:
                await self._send_json(writer, 400, {"error": "action is required"})
                return
            dec, rsn = policy_evaluate("admin.action", target=act, source="lan")
            if dec == DENY:
                await self._send_json(writer, 403, {"error": rsn})
                return
            try:
                res = ctrl.run_action(act, body.get("args"))
                await self._send_json(writer, 200, res)
                if res.get("rebooting"):
                    _create_task(self.ota.schedule_reboot(400, self._reboot_fn))
            except ValueError as exc:
                await self._send_json(writer, 400, {"error": str(exc)})
            except Exception as exc:
                await self._send_json(writer, 500, {"error": str(exc)})
            return

    async def _handle_diag_coredump(self, query_str, headers, writer):
        dec, rsn = policy_evaluate("diag.coredump", source="lan")
        if dec == DENY:
            await self._send_json(writer, 403, {"error": rsn})
            return
        cd = (
            hal.coredump_info()
            if hasattr(hal, "coredump_info")
            else {"enabled": False, "present": False, "size": 0}
        )
        params = _parse_query(query_str)
        raw_mode = params.get("raw") in ("1", "true", "yes")
        if not raw_mode:
            out = dict(cd)
            out["crash_code"] = format_crash_qr_payload(cd)
            await self._send_json(writer, 200, out)
            return

        if not self._verify_dev_token(headers):
            await self._send_json(
                writer, 401, {"error": "Missing or expired dev session token"}
            )
            return
        if not cd.get("present") or not hasattr(hal, "coredump_read"):
            await self._send_json(writer, 404, {"error": "No Flash ELF core dump present"})
            return
        total = int(cd.get("size", 0) or 0)
        if total <= 0:
            await self._send_json(writer, 404, {"error": "Core dump image is empty"})
            return

        hdr = (
            "HTTP/1.1 200 OK\r\n"
            "{}"
            'Content-Disposition: attachment; filename="pylotos-coredump.elf"\r\n'
            "Content-Type: application/octet-stream\r\n"
            "Content-Length: {}\r\n\r\n"
        ).format(_CORS_HEADERS, total)
        writer.write(hdr.encode("utf-8"))
        await writer.drain()
        off = 0
        while off < total:
            chunk = hal.coredump_read(off, min(2048, total - off))
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
            off += len(chunk)

    async def _handle_diag_coredump_erase(self, headers, writer):
        dec, rsn = policy_evaluate("diag.coredump_erase", source="lan")
        if dec == DENY:
            await self._send_json(writer, 403, {"error": rsn})
            return
        if not self._verify_dev_token(headers):
            await self._send_json(
                writer, 401, {"error": "Missing or expired dev session token"}
            )
            return
        ok = bool(hal.coredump_erase()) if hasattr(hal, "coredump_erase") else False
        await self._send_json(writer, 200, {"ok": ok, "erased": ok})

    async def _handle_client(self, reader, writer):
        try:
            method, path, query_str, headers = await self._read_headers(reader)
            if not method or not path:
                return

            if self.shell is not None and hasattr(self.shell, "wake_radio"):
                try:
                    self.shell.wake_radio()
                except Exception:
                    pass

            if method == "OPTIONS":
                await self._send_response(writer, 204, b"", content_type="text/plain")
                return

            if method == "GET" and path == "/":
                info = self.ota.info()
                await self._send_json(
                    writer,
                    200,
                    {
                        "service": "pylotos-ota",
                        "board_id": info["board_id"],
                        "version": info["version"],
                        "status": "ready",
                    },
                )
                return

            if method == "GET" and path == "/api/ota/info":
                payload = self.ota.info()
                apps_scr = self._apps_screen()
                if "apps_summary" in payload and apps_scr is not None:
                    payload["apps_summary"]["running"] = apps_scr.active_app
                payload["auth_mode"] = "key" if cfg.effective_admin_pass() else "confirm"
                payload["admin_enabled"] = bool(cfg.get("admin_enabled", True))
                payload["admin_http_port"] = int(cfg.get("admin_http_port", 8080) or 8080)
                payload["admin_https"] = bool(cfg.get("admin_https", False))
                payload["admin_https_port"] = int(cfg.get("admin_https_port", 8443) or 8443)
                payload["ssh_enabled"] = bool(cfg.get("ssh_enabled", False))
                payload["ssh_port"] = int(cfg.get("ssh_port", 22) or 22)
                payload["ip_mode"] = cfg.get("ip_mode", "dhcp")
                payload["nonce"] = self._issue_nonce()
                await self._send_json(writer, 200, payload)
                return

            if method == "GET" and path == "/api/admin/state":
                await self._handle_admin_state(query_str, writer)
                return

            if method == "GET" and path == "/api/diag/coredump":
                await self._handle_diag_coredump(query_str, headers, writer)
                return

            if method == "GET" and path == "/api/display/frame":
                await self._handle_display_frame(query_str, writer)
                return

            if method == "GET" and path == "/api/ui/state":
                await self._handle_ui_state(query_str, writer)
                return

            if method == "GET" and path == "/api/web/status":
                wsvc = self._web_svc()
                await self._send_json(writer, 200, wsvc.status() if wsvc is not None else {"enabled": False})
                return

            if method == "GET" and path == "/api/apps/list":
                await self._handle_apps_list(writer)
                return

            if method == "GET" and path == "/api/apps/read":
                await self._handle_apps_read(query_str, headers, writer)
                return

            if method == "GET" and path == "/api/apps/logs":
                if not self._verify_dev_token(headers):
                    await self._send_json(
                        writer, 401, {"error": "Missing or expired dev session token"}
                    )
                    return
                since = int(_parse_query(query_str).get("since", "0") or 0)
                out = app_store.log_buf.read_since(since)
                apps_scr = self._apps_screen()
                st = apps_scr.get_app_state() if apps_scr is not None else {}
                out["running"] = bool(st.get("running", False))
                out["active_app"] = st.get("active_app")
                out["last_exit"] = st.get("last_exit", "idle")
                out["last_error"] = st.get("last_error", "")
                out["heap_delta_kb"] = st.get("heap_delta_kb", 0)
                await self._send_json(writer, 200, out)
                return

            if method == "GET" and path == "/api/apps/state":
                if not self._verify_dev_token(headers):
                    await self._send_json(
                        writer, 401, {"error": "Missing or expired dev session token"}
                    )
                    return
                apps_scr = self._apps_screen()
                st = apps_scr.get_app_state() if apps_scr is not None else {"running": False}
                await self._send_json(writer, 200, st)
                return

            if method == "GET" and path == "/api/apps/git/status":
                await self._send_json(writer, 200, git_sync.status())
                return

            if method == "GET" and path == "/api/services/list":
                from pylotos.services import services

                await self._send_json(writer, 200, services.status())
                return

            if method == "POST" and path == "/api/apps/upload":
                await self._handle_apps_upload(reader, writer, query_str, headers)
                return

            if method == "POST" and path == "/api/ota/identify":
                if self.shell is not None and hasattr(self.shell, "show_identify"):
                    self.shell.show_identify(3500)
                if hasattr(hal, "beep"):
                    try:
                        hal.beep(1046, 260, 90)
                        await _sleep_ms(60)
                        hal.beep(1318, 260, 90)
                        await _sleep_ms(60)
                        hal.beep(1568, 460, 90)
                    except Exception:
                        pass
                await self._send_json(writer, 200, {"ok": True})
                return

            if method == "POST" and path == "/api/ota/push":
                await self._handle_push(reader, writer, headers)
                return

            if method == "POST" and path in (
                "/api/ota/prepare",
                "/api/ota/pull",
                "/api/display/key",
                "/api/ui/event",
                "/api/web/config",
                "/api/web/acme/renew",
                "/api/web/self_signed",
                "/api/admin/auth",
                "/api/admin/config",
                "/api/admin/action",
                "/api/diag/coredump/erase",
                "/api/apps/auth",
                "/api/apps/config",
                "/api/apps/run",
                "/api/apps/stop",
                "/api/apps/rollback",
                "/api/apps/autostart",
                "/api/apps/delete",
                "/api/apps/action",
                "/api/apps/git/config",
                "/api/apps/git/sync",
                "/api/services/start",
                "/api/services/stop",
                "/api/store/install",
                "/api/tty/exec",
            ):
                clen = int(headers.get("content-length", "0") or 0)
                if clen > 32768:
                    await self._send_json(writer, 413, {"error": "JSON body too large"})
                    return
                raw = await self._read_exact_bytes(reader, clen) if clen > 0 else b"{}"
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    await self._send_json(writer, 400, {"error": "Invalid JSON body"})
                    return
                if not isinstance(body, dict):
                    await self._send_json(writer, 400, {"error": "JSON object expected"})
                    return
                if path == "/api/ota/prepare":
                    await self._handle_prepare(body, writer)
                elif path == "/api/ota/pull":
                    await self._handle_pull(body, writer, headers)
                elif path == "/api/display/key":
                    await self._handle_display_key(body, writer)
                elif path == "/api/ui/event":
                    await self._handle_ui_event(body, writer)
                elif path.startswith("/api/web/"):
                    await self._handle_web_json(path, body, headers, writer)
                elif path == "/api/admin/auth":
                    await self._handle_admin_auth(body, writer)
                elif path.startswith("/api/admin/"):
                    await self._handle_admin_json(path, body, headers, writer)
                elif path == "/api/diag/coredump/erase":
                    await self._handle_diag_coredump_erase(headers, writer)
                elif path == "/api/apps/auth":
                    await self._handle_apps_auth(body, writer)
                elif path.startswith("/api/services/"):
                    if not self._verify_dev_token(headers):
                        await self._send_json(writer, 401, {"error": "Missing or expired dev session token"})
                        return
                    from pylotos.services import services

                    sname = str(body.get("service", body.get("name", "")) or "").strip()
                    try:
                        if path == "/api/services/start":
                            ok = await services.start(sname)
                        else:
                            ok = await services.stop(sname)
                        await self._send_json(writer, 200, {"ok": bool(ok), "status": services.status(sname)})
                    except (OSError, ValueError) as exc:
                        await self._send_json(writer, 404, {"error": str(exc)})
                elif path == "/api/store/install":
                    if not self._verify_dev_token(headers):
                        await self._send_json(writer, 401, {"error": "Missing or expired dev session token"})
                        return
                    dec, rsn = policy_evaluate("apps.install", source="lan")
                    if dec == DENY:
                        await self._send_json(writer, 403, {"error": rsn})
                        return
                    try:
                        qkb = int(cfg.get("apps_quota_kb", 0) or 0)
                        if isinstance(body.get("bundle"), dict):
                            res = app_store.install_pylot_app_bundle(
                                json.dumps(body["bundle"]),
                                expected_sha256=body.get("sha256"),
                                quota_kb=qkb,
                            )
                        else:
                            res = app_store.install_from_catalog(
                                str(body.get("app_id", "") or ""),
                                body.get("catalog") or {},
                                quota_kb=qkb,
                            )
                        apps_scr = self._apps_screen()
                        if apps_scr is not None:
                            apps_scr.refresh()
                        await self._send_json(writer, 200, res)
                    except ValueError as exc:
                        await self._send_json(writer, 422, {"error": str(exc)})
                elif path == "/api/tty/exec":
                    await self._handle_tty_exec(body, headers, writer)
                else:
                    await self._handle_apps_json(path, body, headers, writer)
                return

            await self._send_json(writer, 404, {"error": "Not found: " + path})
        except Exception as exc:
            try:
                await self._send_json(writer, 500, {"error": str(exc)})
            except Exception:
                pass
        finally:
            try:
                await _sleep_ms(15)
                writer.close()
                if hasattr(writer, "wait_closed"):
                    await writer.wait_closed()
            except Exception:
                pass
