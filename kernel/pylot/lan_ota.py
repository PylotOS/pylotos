"""Cooperative LAN HTTP OTA server for PylotOS (`pylot.lan_ota`).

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

from pylot.config import cfg
from pylot.ota import constant_time_eq, ota_mgr, random_hex, sha256_hex
from pylot.ui import theme

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
_ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)
_ticks_add = getattr(time, "ticks_add", lambda a, b: a + b)

DEFAULT_LAN_OTA_PORT = 8266
_NONCE_TTL_MS = 60000
_TOKEN_TTL_MS = 120000
_MAX_NONCES = 8
_MAX_HEADER_BYTES = 8192
_PUSH_CHUNK_BYTES = 4096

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
    "X-Pylot-Board, X-Pylot-Version, X-Pylot-Auth, X-Pylot-Nonce\r\n"
    "Access-Control-Expose-Headers: X-Pylot-Frame\r\n"
    "Access-Control-Allow-Private-Network: true\r\n"
    "Access-Control-Max-Age: 600\r\n"
    "Cache-Control: no-store\r\n"
    "Connection: close\r\n"
)


def _parse_query(qs):
    params = {}
    if not qs:
        return params
    for pair in str(qs).split("&"):
        if not pair:
            continue
        if "=" in pair:
            k, v = pair.split("=", 1)
            params[k] = v
        else:
            params[pair] = ""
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
        while True:
            line = await reader.readline()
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

    async def _authorize_request(self, body, writer):
        """Validate OTA key challenge-response OR request on-device ConfirmDialog."""
        ota_key = cfg.get("ota_key", "")
        if ota_key:
            nonce = str(body.get("nonce", "") or "")
            digest = str(body.get("auth_digest", "") or "").lower()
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
        ver = str(body.get("version", "") or "LAN OTA")
        peer = self._peer_label(writer)
        try:
            self.shell.request_confirmation(
                "ota.flash",
                target=ver,
                source=peer,
                timeout_ms=30000,
                on_result=lambda ok: state.__setitem__("approved", bool(ok)),
            )
            waited_ms = 0
            while state["approved"] is None and waited_ms < 31000:
                await _sleep_ms(50)
                waited_ms += 50
            if state["approved"]:
                return (True, 200, "confirmed_on_device")
            return (False, 403, "OTA update denied or timed out on device")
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
        self._active_token = {
            "token": token,
            "mode": mode,
            "sha256": sha,
            "size": size,
            "board_id": board_id or hal.board_info().get("board_id", ""),
            "version": version,
            "expires_ms": _ticks_add(_ticks_ms(), _TOKEN_TTL_MS),
        }
        info = self.ota.info()
        await self._send_json(
            writer,
            200,
            {
                "authorized": True,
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
        ver = str(body.get("version", "") or tok.get("version", ""))
        force = bool(body.get("force", True))

        try:
            if url:
                computed = self.ota.pull_url(url, sha256=sha, version=ver, cv=cv)
                res = {"ok": True, "updated": True, "sha256": computed, "rebooting": True}
            else:
                out = self.ota.update_from_github(force=force, cv=cv)
                res = {
                    "ok": True,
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

    async def _handle_client(self, reader, writer):
        try:
            method, path, query_str, headers = await self._read_headers(reader)
            if not method or not path:
                return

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
                payload["nonce"] = self._issue_nonce()
                await self._send_json(writer, 200, payload)
                return

            if method == "GET" and path == "/api/display/frame":
                await self._handle_display_frame(query_str, writer)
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
            ):
                clen = int(headers.get("content-length", "0") or 0)
                if clen > 16384:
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
                else:
                    await self._handle_display_key(body, writer)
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
