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

import gc

import hal

from pylotos import app_store
from pylotos._compat import (
    TIMEOUT_ERR,
    asleep_ms,
    asyncio,
    create_task,
    json,
    ticks_add,
    ticks_diff,
    ticks_ms,
)
from pylotos.admin import _WEB_KEYS, AdminController
from pylotos.config import cfg
from pylotos.ota import (
    ModuleDriftError,
    constant_time_eq,
    is_sha256_hex,
    ota_mgr,
    random_hex,
    sha256_hex,
)
from pylotos.policy import DENY
from pylotos.policy import evaluate as policy_evaluate
from pylotos.post import format_crash_qr_payload
from pylotos.tty import _REMOTE_KEYS

try:
    from pylotos.git_sync import git_sync
except ImportError:
    git_sync = None

DEFAULT_LAN_OTA_PORT = 8266
_NONCE_TTL_MS = 60000
_TOKEN_TTL_MS = 120000
_DEV_SESSION_TTL_MS = 1800000
_MAX_NONCES = 8
_MAX_DEV_SESSIONS = 4
_MAX_HEADER_BYTES = 8192
_HEADER_READ_TIMEOUT_S = 5.0
_PUSH_CHUNK_BYTES = 4096
_APP_CHUNK_BYTES = 2048
_MAX_APP_UPLOAD_BYTES = 524288
_ERR_AUTH = "Missing or expired dev session token"

_STATUS_TEXT = {}
for _se in (
    "200:OK|204:No Content|400:Bad Request|401:Unauthorized|403:Forbidden"
    "|404:Not Found|405:Method Not Allowed|409:Conflict|413:Payload Too Large"
    "|422:Unprocessable Entity|500:Internal Server Error"
).split("|"):
    _sc, _sm = _se.split(":")
    _STATUS_TEXT[int(_sc)] = _sm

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

_RO_ANY = tuple("help ? status mem info selftest post config beep splash imu".split())
_RO_SUBS = {}
for _re in (
    "time:status,json rtc:status,json date:status,json sd:status,json,ls "
    "mdns:status,json coredump:status,json pm:status,json improv:status "
    "stream:status web:status i2c:0,1,grove,info,json wifi:status,scan "
    "ota:status,check svc:list,status,json events:stats,topics theme: store:quota icd:hw,state"
).split():
    _rk, _rv = _re.split(":")
    _RO_SUBS[_rk] = tuple(_rv.split(",")) if _rv else ()

_POST_APPS_JSON = []
for _s in "config run stop rollback autostart delete action git/config git/sync".split():
    _POST_APPS_JSON.append("/api/apps/" + _s)
_POST_APPS_JSON = tuple(_POST_APPS_JSON)
_POST_WEB_JSON = ("/api/web/config", "/api/web/acme/renew", "/api/web/self_signed")
_POST_ADMIN_JSON = ("/api/admin/config", "/api/admin/action")
_POST_JSON_EXTRA = []
for _s in (
    "ota/prepare ota/pull display/key ui/event admin/auth diag/coredump/erase "
    "apps/auth services/start services/stop store/install tty/exec "
    "icd/gpio icd/i2c icd/cmd"
).split():
    _POST_JSON_EXTRA.append("/api/" + _s)
_POST_JSON_EXTRA = tuple(_POST_JSON_EXTRA)


def _gs(d, k, df=""):
    return str(d.get(k, df) or df).strip()


def _url_decode(val):
    raw = str(val or "").replace("+", " ")
    if "%" not in raw:
        return raw
    out = bytearray()
    i, n = 0, len(raw)
    while i < n:
        ch = raw[i]
        if ch == "%" and i + 2 < n:
            try:
                out.append(int(raw[i + 1 : i + 3], 16))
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


def _is_readonly_tty_cmd(cmdline):
    """Return True if a `pylot>` CLI command is safe without dev-session auth."""
    parts = (cmdline or "").strip().split()
    if not parts:
        return True
    cmd = parts[0].lower()
    if cmd in _RO_ANY:
        return True
    if cmd in _RO_SUBS:
        return len(parts) == 1 or parts[1].lower() in _RO_SUBS[cmd]
    if cmd == "apps":
        if len(parts) == 1:
            return True
        sub = parts[1].lower()
        return (
            sub in ("list", "ls", "logs")
            or (sub == "config" and len(parts) == 3)
            or (sub == "git" and (len(parts) == 2 or parts[2].lower() == "status"))
        )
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
        self.bound_port = bind_port
        if sockets:
            try:
                self.bound_port = int(sockets[0].getsockname()[1])
            except Exception:
                pass
        return True

    async def stop(self):
        """Stop the LAN OTA server and clear pending nonces/tokens."""
        if self._server is None:
            return
        srv, self._server, self._active_token = self._server, None, None
        self._nonces.clear()
        self._dev_sessions.clear()
        try:
            srv.close()
            if hasattr(srv, "wait_closed"):
                await srv.wait_closed()
        except Exception:
            pass

    def _prune_map(self, store, now, max_items=0):
        for k in list(store):
            if ticks_diff(store[k], now) <= 0:
                store.pop(k, None)
        if max_items > 0:
            while len(store) >= max_items:
                store.pop(next(iter(store)), None)

    def _issue_nonce(self):
        now = ticks_ms()
        self._prune_map(self._nonces, now, _MAX_NONCES)
        nonce = random_hex(16)
        self._nonces[nonce] = ticks_add(now, _NONCE_TTL_MS)
        return nonce

    def _consume_nonce(self, nonce):
        return bool(nonce and nonce in self._nonces and ticks_diff(self._nonces.pop(nonce, 0), ticks_ms()) > 0)

    def _consume_token(self, token, expected_mode):
        tok = self._active_token
        if not tok or not token or not constant_time_eq(token, tok.get("token", "")):
            return None
        self._active_token = None
        if tok.get("mode") != expected_mode or ticks_diff(tok.get("expires_ms", 0), ticks_ms()) <= 0:
            return None
        return tok

    async def _send_response(self, writer, status, body=b"", content_type="application/json", extra_headers=""):
        if isinstance(body, str):
            body = body.encode("utf-8")
        hdr = (
            "HTTP/1.1 {} {}\r\n"
            "{}{}"
            "Content-Type: {}\r\n"
            "Content-Length: {}\r\n\r\n"
        ).format(status, _STATUS_TEXT.get(status, "OK"), _CORS_HEADERS, extra_headers, content_type, len(body))
        writer.write(hdr.encode("utf-8") + body)
        await writer.drain()

    async def _send_json(self, writer, status, payload):
        await self._send_response(
            writer, status, json.dumps({"error": payload} if isinstance(payload, str) else payload)
        )

    def _schedule_reboot(self):
        create_task(self.ota.schedule_reboot(400, self._reboot_fn))

    def _is_confirm_locked(self):
        return self._confirming or (self.shell is not None and getattr(self.shell, "_modal", None) is not None)

    async def _read_headers(self, reader):
        raw_lines, total, wait_for = [], 0, getattr(asyncio, "wait_for", None)
        while True:
            try:
                line = await (wait_for(reader.readline(), _HEADER_READ_TIMEOUT_S) if wait_for is not None else reader.readline())
            except TIMEOUT_ERR:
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
        path, query_str = parts[1].split("?", 1) if "?" in parts[1] else (parts[1], "")
        headers = {}
        for hline in raw_lines[1:]:
            if ":" in hline:
                k, v = hline.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        return parts[0].upper(), path, query_str, headers

    async def _read_exact_bytes(self, reader, length):
        chunks, rem = bytearray(), int(length)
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
        now = ticks_ms()
        self._prune_map(self._dev_sessions, now, _MAX_DEV_SESSIONS)
        token = random_hex(16)
        self._dev_sessions[token] = ticks_add(now, _DEV_SESSION_TTL_MS)
        return token

    def _verify_dev_token(self, headers):
        tok = headers.get("x-pylot-token", "")
        if not tok:
            return False
        now = ticks_ms()
        self._prune_map(self._dev_sessions, now)
        for k in list(self._dev_sessions):
            if constant_time_eq(tok, k):
                self._dev_sessions[k] = ticks_add(now, _DEV_SESSION_TTL_MS)
                return True
        return False

    async def _authorize_request(self, body, writer, action="ota.flash", target=None, fixed_subject=None):
        """Validate policy gate plus unified Admin Password / OTA key challenge-response OR ConfirmDialog."""
        decision, reason = policy_evaluate(action, target=target, source="lan")
        if decision == DENY:
            return (False, 403, reason)
        ota_key = cfg.effective_admin_pass()
        if ota_key:
            nonce, digest = _gs(body, "nonce"), _gs(body, "auth_digest").lower()
            subject = fixed_subject if fixed_subject is not None else (_gs(body, "sha256").lower() or _gs(body, "url"))
            bad_msg = (
                "Invalid or expired challenge nonce"
                if not self._consume_nonce(nonce)
                else (None if constant_time_eq(digest, sha256_hex("{}:{}:{}".format(nonce, ota_key, subject))) else "Invalid OTA key signature")
            )
            if bad_msg is not None:
                self._fail_count += 1
                if self._fail_count >= 3:
                    await asleep_ms(1500)
                return (False, 401, bad_msg)
            self._fail_count = 0
            return (True, 200, "authorized_by_key")

        # No OTA key set -> require explicit physical confirmation on display UI
        import pylotos

        has_display_ui = pylotos.has_module("display_ui")
        cv_obj = getattr(self.shell, "cv", None) if self.shell is not None else None
        has_panel = True if cv_obj is None else bool(getattr(cv_obj, "present", False))
        if not has_display_ui or not has_panel:
            return (
                False,
                403,
                "No ota_key/admin_pass configured and no display UI available for confirmation; "
                "set ota_key via USB TTY or NVS",
            )
        if self.shell is None or not hasattr(self.shell, "request_confirmation"):
            return (False, 403, "No ota_key configured and no interactive shell available")
        if self._confirming:
            return (False, 409, "Confirmation dialog already pending on device")

        self._confirming = True
        state = {"approved": None}
        dlg_target = target if target is not None else (_gs(body, "version") or "LAN OTA")
        try:
            def _on_confirm(ok):
                state["approved"] = bool(ok)

            self.shell.request_confirmation(
                action, target=dlg_target, source=self._peer_label(writer), timeout_ms=30000, on_result=_on_confirm
            )
            waited_ms = 0
            while state["approved"] is None and waited_ms < 31000:
                await asleep_ms(50)
                waited_ms += 50
            return (True, 200, "confirmed_on_device") if state["approved"] else (False, 403, "Operation denied or timed out on device")
        finally:
            self._confirming = False

    async def _handle_prepare(self, body, writer):
        if self.ota.busy:
            return (409, "OTA update already in progress")
        mode = _gs(body, "mode", "push").lower()
        if mode not in ("push", "pull"):
            return (400, "mode must be 'push' or 'pull'")
        board_id, size, sha, version = body.get("board_id"), int(body.get("size", 0) or 0), _gs(body, "sha256").lower(), _gs(body, "version")
        target_modules = body.get("target_modules")
        force_module_change = bool(body.get("force_module_change", False))

        ok, code, msg = self.ota.validate_target(board_id=board_id, image_size=size)
        if not ok:
            return (code, msg)

        if isinstance(target_modules, list) and hasattr(self.ota, "check_module_drift"):
            drift_ok, diff = self.ota.check_module_drift(
                target_modules, force_module_change=force_module_change
            )
            if not drift_ok:
                return (
                    409,
                    {
                        "error": "OTA target drops active firmware modules: {}".format(
                            ", ".join(diff["missing_modules"])
                        ),
                        "code": "module_drift",
                        "missing_modules": diff["missing_modules"],
                        "added_modules": diff["added_modules"],
                        "affected_apps": diff["affected_apps"],
                    },
                )

        if mode == "push" and not is_sha256_hex(sha):
            return (400, "sha256 must be a 64-char hex string")

        auth_ok, auth_code, auth_msg = await self._authorize_request(body, writer)
        if not auth_ok:
            return (auth_code, auth_msg)

        token, info = random_hex(16), self.ota.info()
        if mode == "push" and self.ota.is_asymmetric():
            cv = self.shell.cv if self.shell is not None else None
            try:
                staged = self.ota.stage_push(size, sha, token, board_id=board_id, version=version, port=self.bound_port, cv=cv)
            except ValueError as exc:
                return (422, str(exc))
            except Exception as exc:
                return (500, str(exc))
            self._schedule_reboot()
            return (200, {
                "authorized": True, "mode": "asym_push", "token": token, "slot": "ota_0",
                "push_port": int(staged.get("port", self.bound_port)), "reboot_wait_ms": 2500,
                "max_size": int(staged.get("ota_0_size", info["ota"].get("slot_size", 0)) or 0),
            })

        self._active_token = {
            "token": token, "mode": mode, "sha256": sha, "size": size,
            "board_id": board_id or hal.board_info().get("board_id", ""), "version": version,
            "expires_ms": ticks_add(ticks_ms(), _TOKEN_TTL_MS),
        }
        return (200, {
            "authorized": True, "mode": "asym_pull" if (mode == "pull" and self.ota.is_asymmetric()) else mode,
            "token": token, "slot": info["ota"].get("next_slot", "ota_1"), "max_size": info["ota"].get("slot_size", 0),
        })

    async def _handle_push(self, reader, headers):
        tok = self._consume_token(headers.get("x-pylot-token", ""), "push")
        if tok is None:
            return (401, "Missing or invalid X-Pylot-Token")
        try:
            content_len = int(headers.get("content-length", "0"))
        except ValueError:
            content_len = 0
        if content_len <= 0:
            return (400, "Content-Length required")
        if tok["size"] > 0 and content_len != tok["size"]:
            return (400, "Content-Length mismatch with prepared size")

        cv = self.shell.cv if self.shell is not None else None
        try:
            gc.collect()
            self.ota.begin_push(content_len, tok["sha256"], board_id=tok["board_id"], version=tok["version"], cv=cv)
            rem = content_len
            while rem > 0:
                chunk = await reader.read(min(_PUSH_CHUNK_BYTES, rem))
                if not chunk:
                    raise ValueError("Connection closed before full firmware received")
                self.ota.write_push(chunk, cv=cv)
                rem -= len(chunk)
            computed_sha = self.ota.finish_push(set_boot=True, cv=cv)
            self._schedule_reboot()
            return (200, {"ok": True, "sha256": computed_sha, "slot": self.ota.info()["ota"].get("next_slot", "ota_1"), "rebooting": True})
        except ValueError as exc:
            self.ota.abort_push()
            return (422, str(exc))
        except Exception as exc:
            self.ota.abort_push()
            return (500, str(exc))

    def _handle_pull(self, body, headers):
        tok = self._consume_token(headers.get("x-pylot-token", ""), "pull")
        if tok is None:
            return (401, "Missing or invalid X-Pylot-Token")
        cv, url = self.shell.cv if self.shell is not None else None, _gs(body, "url")
        sha = (_gs(body, "sha256") or tok.get("sha256", "")).strip() or None
        sig = _gs(body, "sig") or _gs(body, "ota_sig")
        ver = _gs(body, "version") or tok.get("version", "")
        force_module_change = bool(body.get("force_module_change", False))
        pull_mode = "asym_pull" if self.ota.is_asymmetric() else "pull"
        try:
            if url:
                computed = self.ota.pull_url(url, sha256=sha, version=ver, cv=cv, image_size=int(body.get("size", tok.get("size", 0)) or 0), sig=sig)
                res = {"ok": True, "mode": pull_mode, "updated": True, "sha256": computed, "rebooting": True}
            else:
                out = self.ota.update_from_github(
                    force=bool(body.get("force", True)),
                    cv=cv,
                    force_module_change=force_module_change,
                )
                res = {"ok": True, "mode": out.get("mode", pull_mode), "updated": out["updated"], "sha256": out.get("sha256", ""),
                       "rebooting": bool(out["updated"]), "release": out.get("release")}
            if res.get("rebooting"):
                self._schedule_reboot()
            return (200, res)
        except ModuleDriftError as exc:
            return (409, exc.to_dict())
        except ValueError as exc:
            return (422, str(exc))
        except Exception as exc:
            return (500, str(exc))

    async def _handle_display_frame(self, query_str, writer):
        if self.shell is None or not getattr(self.shell.cv, "present", False):
            return (404, "No display available on this board")
        seq, params, unchanged = int(getattr(self.shell.cv, "frame_seq", 0)), _parse_query(query_str), False
        if not self.ota.busy and params.get("since") and params.get("force") not in ("1", "true", "yes") and seq > 0:
            try:
                unchanged = int(params["since"]) == seq
            except ValueError:
                pass
        if self.ota.busy or unchanged:
            await self._send_response(writer, 204, b"", content_type="text/plain", extra_headers="X-Pylot-Frame: {}\r\n".format(seq))
            return None
        seq, _w, _h, payload = self.shell.encode_rle_frame()
        await self._send_response(writer, 200, payload, content_type="text/plain; charset=utf-8", extra_headers="X-Pylot-Frame: {}\r\n".format(seq))
        return None

    async def _handle_display_key(self, body):
        if self.ota.busy:
            return (409, "OTA update in progress")
        if self._is_confirm_locked():
            return (403, "Remote keys disabled during on-device confirmation dialog")
        key = _gs(body, "key").lower()
        kcode = _REMOTE_KEYS.get(key)
        if kcode is None:
            return (400, "Unknown key: " + key)
        if self.shell is None or not self.shell.inject_key(kcode):
            return (404, "No interactive display available")
        if getattr(self.shell, "app_running", False):
            await asleep_ms(60)
        else:
            self.shell.render_now()
        return (200, {"ok": True, "key": key, "frame": int(getattr(self.shell.cv, "frame_seq", 0))})

    async def _handle_tty_exec(self, body, headers):
        cmdline = _gs(body, "cmd")
        if len(cmdline) > 512:
            return (400, "Command too long (max 512 chars)")
        if not cmdline:
            return (200, {"ok": True, "cmd": "", "output": "", "action": None})

        parts = cmdline.split()
        cmd = parts[0].lower()
        if cmd in ("repl", "exit", "quit", "python"):
            return (200, {"ok": False, "cmd": cmdline, "action": "usb_only",
                          "output": "Interactive >>> REPL stops the Wi-Fi event loop and requires a USB Serial connection."})
        if cmd in ("screenshot", "snap", "shot") or (cmd == "stream" and len(parts) > 1 and parts[1].lower() != "status"):
            return (200, {"ok": False, "cmd": cmdline, "action": "usb_only",
                          "output": "Use the Live Display controls on the left for Wi-Fi screenshots and streaming."})

        readonly = _is_readonly_tty_cmd(cmdline)
        if not readonly and not self._verify_dev_token(headers):
            return (401, {"error": _ERR_AUTH, "auth_required": True})
        if self.ota.busy and (cmd == "splash" or not readonly):
            return (409, "OTA update in progress")
        if cmd == "key" and self._is_confirm_locked():
            return (403, "Remote keys disabled during on-device confirmation dialog")

        if cmd == "apps" and len(parts) >= 3 and parts[1].lower() == "git" and parts[2].lower() == "sync":
            if git_sync is None:
                return (200, {"ok": False, "cmd": cmdline, "output": "git_sync module not compiled", "action": None})
            try:
                res = await git_sync.sync_async(force=len(parts) > 3 and parts[3].lower() in ("force", "1", "true"), shell=self.shell)
                return (200, {"ok": True, "cmd": cmdline, "output": json.dumps(res), "action": None})
            except Exception as exc:
                return (200, {"ok": False, "cmd": cmdline, "output": "Git sync failed: {}".format(exc), "action": None})

        from pylotos.tty import execute_command

        output, action = execute_command(cmdline, self.shell)
        resp = {"ok": True, "cmd": cmdline, "output": output, "action": action}
        if action == "reboot":
            resp["rebooting"] = True
            self._schedule_reboot()
        return (200, resp)

    def _apps_screen(self):
        return self.shell._screens.get("apps") if (self.shell is not None and hasattr(self.shell, "_screens")) else None

    def _attach_app_state(self, out, apps_scr):
        st = apps_scr.get_app_state() if apps_scr is not None else {}
        out["running"], out["active_app"] = bool(st.get("running")), st.get("active_app")
        out["last_exit"], out["last_error"], out["heap_delta_kb"] = st.get("last_exit", "idle"), st.get("last_error", ""), st.get("heap_delta_kb", 0)

    async def _stop_if_active(self, apps_scr, app_name):
        if apps_scr is not None and getattr(self.shell, "app_running", False) and apps_scr.active_app == app_name:
            await self.shell.stop_app()

    async def _handle_session_auth(self, body, writer, action, def_scope, subject):
        auth_ok, auth_code, auth_msg = await self._authorize_request(
            body, writer, action=action, target=_gs(body, "scope", def_scope), fixed_subject=subject
        )
        if not auth_ok:
            return (auth_code, auth_msg)
        return (200, {"authorized": True, "token": self._issue_dev_session(), "ttl_sec": _DEV_SESSION_TTL_MS // 1000})

    def _handle_apps_list(self):
        apps_scr = self._apps_screen()
        inv = app_store.list_apps(active_app=getattr(apps_scr, "active_app", None), boot_app=cfg.get("boot_app", ""), boot_mode=cfg.get("boot_mode", "launcher"))
        inv["nonce"], inv["auth_mode"] = self._issue_nonce(), ("key" if cfg.effective_admin_pass() else "confirm")
        self._attach_app_state(inv, apps_scr)
        return (200, inv)

    async def _handle_apps_read(self, query_str, writer):
        try:
            clean_rel, data, digest = app_store.read_file_bytes(_parse_query(query_str).get("path", ""))
        except ValueError as exc:
            return (400, str(exc))
        except OSError as exc:
            return (404, str(exc))
        ctype = "application/json; charset=utf-8" if clean_rel.endswith(".json") else ("text/plain; charset=utf-8" if clean_rel.endswith(".py") else "application/octet-stream")
        await self._send_response(writer, 200, data, content_type=ctype, extra_headers="X-Pylot-SHA256: {}\r\n".format(digest))
        return None

    async def _handle_apps_upload(self, reader, query_str, headers):
        if self.ota.busy:
            return (409, "OS OTA update in progress")
        params = _parse_query(query_str)
        try:
            clean_rel, _abs_path = app_store.resolve_apps_path(params.get("path", ""))
            app_name = app_store.app_name_from_path(clean_rel)
        except ValueError as exc:
            return (400, str(exc))
        try:
            content_len = int(headers.get("content-length", "-1"))
        except ValueError:
            content_len = -1
        if content_len < 0 or content_len > _MAX_APP_UPLOAD_BYTES:
            return (400, "Invalid Content-Length for /apps file")

        expected_sha = _gs(headers, "x-pylot-sha256").lower()
        if expected_sha and not is_sha256_hex(expected_sha):
            return (400, "X-Pylot-SHA256 must be 64-char hex")

        meta_obj, raw_meta = None, _gs(headers, "x-pylot-meta")
        if raw_meta:
            try:
                parsed_meta = json.loads(raw_meta)
                if isinstance(parsed_meta, dict):
                    meta_obj = parsed_meta
            except Exception:
                return (400, "Invalid X-Pylot-Meta JSON header")

        apps_scr = self._apps_screen()
        if clean_rel.endswith(".py"):
            await self._stop_if_active(apps_scr, app_name)

        file_writer = app_store.AtomicFileWriter()
        try:
            gc.collect()
            file_writer.begin(clean_rel, expected_sha256=expected_sha or None, make_backup=True, quota_kb=int(cfg.get("apps_quota_kb", 0) or 0))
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
            return (422, str(exc))
        except Exception as exc:
            file_writer.abort()
            return (500, str(exc))

        if meta_obj is not None:
            app_store.write_app_meta(app_name, meta_obj)
        if params.get("autostart") in ("1", "true", "yes"):
            cfg.update({"boot_app": app_name, "boot_mode": "app"}, save=True)

        started = False
        if params.get("run") in ("1", "true", "yes") and self.shell is not None:
            try:
                await self.shell.start_app_async(
                    app_name,
                    rollback_guard_ms=5000 if params.get("rollback_guard") in ("1", "true", "yes") else 0,
                    debug=params.get("debug") in ("1", "true", "yes"),
                    stop_on_entry=params.get("stop_on_entry") in ("1", "true", "yes"),
                )
                started = True
            except Exception as exc:
                return (500, "Uploaded but failed to run: " + str(exc))

        if apps_scr is not None:
            apps_scr.refresh()
            if self.shell.active_name == "apps" and not getattr(self.shell, "app_running", False):
                self.shell.mark_dirty()

        return (200, {"ok": True, "app": app_name, "path": res["path"], "size": res["size"],
                      "sha256": res["sha256"], "backed_up": res["backed_up"], "started": started})

    async def _handle_apps_json(self, path, body):
        apps_scr = self._apps_screen()

        if path == "/api/apps/stop":
            return (200, {"ok": True, "stopped": bool(await self.shell.stop_app()) if self.shell is not None else False})

        if path == "/api/apps/autostart":
            raw_app = _gs(body, "app")
            if raw_app:
                try:
                    app_name, bmode = app_store.normalize_app_name(raw_app), "app"
                except ValueError as exc:
                    return (400, str(exc))
            else:
                app_name, bmode = "", "launcher"
            cfg.update({"boot_app": app_name, "boot_mode": bmode}, save=True)
            if apps_scr is not None:
                apps_scr.refresh()
            return (200, {"ok": True, "boot_app": app_name, "boot_mode": bmode})

        if path == "/api/apps/action":
            if apps_scr is None:
                return (404, "App runner unavailable")
            act = _gs(body, "action")
            if not act:
                return (400, "action is required")
            try:
                return (200, await apps_scr.invoke_app_action(act, body.get("args")))
            except KeyError as exc:
                return (404, str(exc))
            except OSError as exc:
                return (409, str(exc))
            except Exception as exc:
                return (500, str(exc))

        if path == "/api/apps/git/config":
            if git_sync is None:
                await self._send_json(writer, 404, {"error": "git_sync module not compiled in firmware"})
                return
            try:
                return (200, git_sync.status() if git_sync.configure(body, save=True) is not None else {})
            except ValueError as exc:
                return (400, str(exc))

        if path == "/api/apps/git/sync":
            if git_sync is None:
                await self._send_json(writer, 404, {"error": "git_sync module not compiled in firmware"})
                return
            try:
                return (200, await git_sync.sync_async(force=bool(body.get("force", False)), shell=self.shell))
            except ValueError as exc:
                return (400, str(exc))
            except RuntimeError as exc:
                return (409, str(exc))
            except Exception as exc:
                return (500, str(exc))

        try:
            app_name = app_store.normalize_app_name(body.get("app", ""))
        except ValueError as exc:
            return (400, str(exc))

        if path == "/api/apps/config":
            cfg_patch = body.get("config")
            if not isinstance(cfg_patch, dict):
                return (400, "config must be a JSON object")
            try:
                merged = app_store.update_app_config(app_name, cfg_patch, mode=_gs(body, "mode", "merge").lower())
            except ValueError as exc:
                return (400, str(exc))
            restarted = False
            if body.get("restart") and self.shell is not None:
                try:
                    await self.shell.start_app_async(app_name)
                    restarted = True
                except OSError:
                    pass
            if apps_scr is not None:
                apps_scr.refresh()
            return (200, {"ok": True, "app": app_name, "config": merged, "restarted": restarted})

        if path == "/api/apps/run":
            if body.get("soft_reset"):
                from pylotos.apps.app_runner import schedule_soft_reset_app

                schedule_soft_reset_app(app_name)
                self._schedule_reboot()
                return (200, {"ok": True, "app": app_name, "soft_reset": True, "rebooting": True})
            if self.shell is None:
                return (404, "No interactive shell available")
            try:
                await self.shell.start_app_async(
                    app_name,
                    rollback_guard_ms=int(body.get("rollback_guard_ms", 0) or 0),
                    debug=bool(body.get("debug", False)),
                    stop_on_entry=bool(body.get("stop_on_entry", False)),
                )
            except OSError as exc:
                return (404, str(exc))
            return (200, {"ok": True, "app": app_name, "running": True, "debug": bool(body.get("debug", False))})

        if path == "/api/apps/rollback":
            await self._stop_if_active(apps_scr, app_name)
            try:
                res = app_store.rollback_app(app_name)
            except ValueError as exc:
                return (404, str(exc))
            restarted = False
            if body.get("restart") and self.shell is not None:
                await self.shell.start_app_async(app_name)
                restarted = True
            if apps_scr is not None:
                apps_scr.refresh()
            res["restarted"] = restarted
            return (200, res)

        await self._stop_if_active(apps_scr, app_name)
        if not app_store.delete_app(app_name, include_config=bool(body.get("include_config", False))):
            return (404, "App not found: " + app_name)
        if cfg.get("boot_app", "") == app_name:
            cfg.update({"boot_app": "", "boot_mode": "launcher"}, save=True)
        if apps_scr is not None:
            apps_scr.refresh()
            self.shell.mark_dirty()
        return (200, {"ok": True, "deleted": app_name})

    def _web_svc(self):
        return getattr(self.shell, "web_svc", None) if self.shell is not None else None

    async def _handle_ui_state(self, query_str, writer):
        wsvc = self._web_svc()
        if wsvc is None:
            return (200, {"rev": 0, "title": "PylotOS", "screens": []})
        if self.shell is not None and getattr(self.shell, "active_ui_app", None) is None and wsvc.get_ui_state()[0] == 0:
            wsvc.publish_system_snapshot()
        rev, raw = wsvc.get_ui_state()
        since_raw = _parse_query(query_str).get("since", "")
        if since_raw and rev > 0:
            try:
                if int(since_raw) == rev:
                    await self._send_response(writer, 204, b"", content_type="application/json", extra_headers="X-Pylot-UI-Rev: {}\r\n".format(rev))
                    return None
            except ValueError:
                pass
        await self._send_response(writer, 200, raw, content_type="application/json; charset=utf-8", extra_headers="X-Pylot-UI-Rev: {}\r\n".format(rev))
        return None

    def _handle_ui_event(self, body):
        if self._is_confirm_locked():
            return (403, "Remote UI events disabled during on-device confirmation")
        wsvc = self._web_svc()
        if wsvc is None:
            return (404, "Web UI service unavailable")
        ui_app = getattr(self.shell, "active_ui_app", None) if self.shell is not None else None
        if ui_app is not None and hasattr(ui_app, "dispatch_web_event"):
            handled = bool(ui_app.dispatch_web_event(body))
            return (200, {"ok": True, "rev": wsvc.get_ui_state()[0], "handled": handled})
        wsvc.push_event(body)
        return (200, {"ok": True, "rev": wsvc.get_ui_state()[0], "queued": True})

    def _handle_web_json(self, path, body):
        wsvc = self._web_svc()
        if wsvc is None:
            return (404, "Web service unavailable")
        if path == "/api/web/acme/renew":
            return (200, {"ok": bool(wsvc.renew_now()), "status": wsvc.status()})
        if path == "/api/web/self_signed":
            return (200, {"ok": bool(wsvc.generate_self_signed(_gs(body, "domain") or None)), "status": wsvc.status()})
        patch = {}
        for k in _WEB_KEYS:
            if k in body and body[k] is not None:
                patch[k] = body[k]
        if body.get("clear_dns_token"):
            patch["acme_dns_token"] = ""
        if "acme_challenge" in patch and str(patch["acme_challenge"]).lower() not in ("dns-01", "http-01"):
            return (400, "acme_challenge must be dns-01 or http-01")
        if "acme_dns_provider" in patch and str(patch["acme_dns_provider"]).lower() not in ("", "duckdns", "cloudflare", "webhook"):
            return (400, "acme_dns_provider must be duckdns, cloudflare, or webhook")
        if patch:
            cfg.update(patch, save=True)
        wsvc.start() if cfg.get("web_ui", True) else wsvc.stop()
        return (200, {"ok": True, "status": wsvc.status()})

    def _admin_ctrl(self):
        return getattr(self.shell, "admin", None) or AdminController(self.shell)

    def _handle_admin_json(self, path, body, headers):
        if not self._verify_dev_token(headers):
            return (401, "Missing or expired admin session token")
        ctrl = self._admin_ctrl()
        if path == "/api/admin/config":
            dec, rsn = policy_evaluate("admin.config", source="lan")
            if dec == DENY:
                return (403, rsn)
            try:
                return (200, ctrl.apply_patch(body))
            except ValueError as exc:
                return (400, str(exc))
            except Exception as exc:
                return (500, str(exc))
        act = _gs(body, "action")
        if not act:
            return (400, "action is required")
        dec, rsn = policy_evaluate("admin.action", target=act, source="lan")
        if dec == DENY:
            return (403, rsn)
        try:
            res = ctrl.run_action(act, body.get("args"))
            if res.get("rebooting"):
                self._schedule_reboot()
            return (200, res)
        except ValueError as exc:
            return (400, str(exc))
        except Exception as exc:
            return (500, str(exc))

    async def _handle_diag_coredump(self, query_str, headers, writer):
        dec, rsn = policy_evaluate("diag.coredump", source="lan")
        if dec == DENY:
            return (403, rsn)
        cd = hal.coredump_info() if hasattr(hal, "coredump_info") else {"enabled": False, "present": False, "size": 0}
        if _parse_query(query_str).get("raw") not in ("1", "true", "yes"):
            out = dict(cd)
            out["crash_code"] = format_crash_qr_payload(cd)
            return (200, out)
        if not self._verify_dev_token(headers):
            return (401, _ERR_AUTH)
        if not cd.get("present") or not hasattr(hal, "coredump_read"):
            return (404, "No Flash ELF core dump present")
        total = int(cd.get("size", 0) or 0)
        if total <= 0:
            return (404, "Core dump image is empty")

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
        return None

    async def _dispatch(self, method, path, query_str, headers, reader, writer):
        if method == "OPTIONS":
            await self._send_response(writer, 204, b"", content_type="text/plain")
            return None

        if method == "GET":
            if path == "/":
                info = self.ota.info()
                return (200, {"service": "pylotos-ota", "board_id": info["board_id"], "version": info["version"], "status": "ready"})
            if path == "/api/ota/info":
                payload, apps_scr = self.ota.info(), self._apps_screen()
                if "apps_summary" in payload and apps_scr is not None:
                    payload["apps_summary"]["running"] = apps_scr.active_app
                payload.update({
                    "auth_mode": "key" if cfg.effective_admin_pass() else "confirm",
                    "admin_enabled": bool(cfg.get("admin_enabled", True)),
                    "admin_http_port": int(cfg.get("admin_http_port", 8080) or 8080),
                    "admin_https": bool(cfg.get("admin_https", False)),
                    "admin_https_port": int(cfg.get("admin_https_port", 8443) or 8443),
                    "ssh_enabled": bool(cfg.get("ssh_enabled", False)),
                    "ssh_port": int(cfg.get("ssh_port", 22) or 22),
                    "ip_mode": cfg.get("ip_mode", "dhcp"),
                    "nonce": self._issue_nonce(),
                })
                return (200, payload)
            if path == "/api/admin/state":
                snap = self._admin_ctrl().get_full_snapshot(include_logs=_parse_query(query_str).get("logs") in ("1", "true", "yes"))
                snap["nonce"] = self._issue_nonce()
                return (200, snap)
            if path == "/api/diag/coredump":
                return await self._handle_diag_coredump(query_str, headers, writer)
            if path == "/api/display/frame":
                return await self._handle_display_frame(query_str, writer)
            if path == "/api/ui/state":
                return await self._handle_ui_state(query_str, writer)
            if path == "/api/web/status":
                wsvc = self._web_svc()
                return (200, wsvc.status() if wsvc is not None else {"enabled": False})
            if path == "/api/apps/list":
                return self._handle_apps_list()
            if path == "/api/apps/git/status":
                return (200, git_sync.status() if git_sync is not None else {"enabled": False, "compiled": False})
            if path == "/api/services/list":
                from pylotos.services import services

                return (200, services.status())
            if path in ("/api/icd/hw", "/api/icd/state"):
                try:
                    from pylotos import icd as icd_mod
                except ImportError:
                    return (404, "icd module not compiled in firmware")
                if path == "/api/icd/hw":
                    dec, rsn = policy_evaluate("diag.hw", source="lan")
                    if dec == DENY:
                        return (403, rsn)
                    return (200, icd_mod.hw_snapshot())
                since = int(_parse_query(query_str).get("since", "0") or 0)
                return (200, icd_mod.icd.get_state(since=since))
            if path in ("/api/apps/read", "/api/apps/logs", "/api/apps/state"):
                if not self._verify_dev_token(headers):
                    return (401, _ERR_AUTH)
                if path == "/api/apps/read":
                    return await self._handle_apps_read(query_str, writer)
                if path == "/api/apps/logs":
                    out = app_store.log_buf.read_since(int(_parse_query(query_str).get("since", "0") or 0))
                    self._attach_app_state(out, self._apps_screen())
                    return (200, out)
                apps_scr = self._apps_screen()
                return (200, apps_scr.get_app_state() if apps_scr is not None else {"running": False})
            return (404, "Not found: " + path)

        if method == "POST":
            if path == "/api/apps/upload":
                return (401, _ERR_AUTH) if not self._verify_dev_token(headers) else await self._handle_apps_upload(reader, query_str, headers)
            if path == "/api/ota/push":
                return await self._handle_push(reader, headers)
            if path == "/api/ota/identify":
                if self.shell is not None and hasattr(self.shell, "show_identify"):
                    self.shell.show_identify(3500)
                if hasattr(hal, "beep"):
                    try:
                        for hz, dur in ((1046, 260), (1318, 260), (1568, 460)):
                            hal.beep(hz, dur, 90)
                            if hz != 1568:
                                await asleep_ms(60)
                    except Exception:
                        pass
                return (200, {"ok": True})

            if path not in _POST_APPS_JSON and path not in _POST_WEB_JSON and path not in _POST_ADMIN_JSON and path not in _POST_JSON_EXTRA:
                return (404, "Not found: " + path)

            clen = int(headers.get("content-length", "0") or 0)
            if clen > 32768:
                return (413, "JSON body too large")
            raw = await self._read_exact_bytes(reader, clen) if clen > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                return (400, "Invalid JSON body")
            if not isinstance(body, dict):
                return (400, "JSON object expected")

            if path == "/api/ota/prepare":
                return await self._handle_prepare(body, writer)
            if path == "/api/ota/pull":
                return self._handle_pull(body, headers)
            if path == "/api/display/key":
                return await self._handle_display_key(body)
            if path == "/api/ui/event":
                return self._handle_ui_event(body)
            if path == "/api/admin/auth":
                return await self._handle_session_auth(body, writer, "admin.config", "Device Admin", "admin-session")
            if path in _POST_ADMIN_JSON:
                return self._handle_admin_json(path, body, headers)
            if path == "/api/diag/coredump/erase":
                dec, rsn = policy_evaluate("diag.coredump_erase", source="lan")
                if dec == DENY:
                    return (403, rsn)
                if not self._verify_dev_token(headers):
                    return (401, _ERR_AUTH)
                ok = bool(hal.coredump_erase()) if hasattr(hal, "coredump_erase") else False
                return (200, {"ok": ok, "erased": ok})
            if path == "/api/apps/auth":
                return await self._handle_session_auth(body, writer, "apps.write", "LAN App Dev", "apps-session")
            if path == "/api/tty/exec":
                return await self._handle_tty_exec(body, headers)

            if not self._verify_dev_token(headers):
                return (401, _ERR_AUTH)
            if path in ("/api/icd/gpio", "/api/icd/i2c", "/api/icd/cmd"):
                try:
                    from pylotos import icd as icd_mod
                except ImportError:
                    return (404, "icd module not compiled in firmware")
                pol_act = "icd.control" if path in ("/api/icd/gpio", "/api/icd/i2c") else "icd.debug"
                dec, rsn = policy_evaluate(pol_act, source="lan")
                if dec == DENY:
                    return (403, rsn)
                try:
                    if path == "/api/icd/gpio":
                        return (
                            200,
                            icd_mod.gpio_control(
                                body.get("action", "write"),
                                body.get("pin", 0),
                                mode=body.get("mode", "in"),
                                pull=body.get("pull", "none"),
                                level=body.get("level", 0),
                            ),
                        )
                    if path == "/api/icd/i2c":
                        return (
                            200,
                            icd_mod.i2c_inspect(
                                body.get("action", "scan"),
                                port=body.get("port", 0),
                                addr=body.get("addr", 0),
                                reg=body.get("reg", 0),
                                length=body.get("length", 16),
                                data=body.get("data"),
                                addrsize=body.get("addrsize", 8),
                            ),
                        )
                    return (200, icd_mod.icd.dispatch_command(body))
                except PermissionError as exc:
                    return (403, str(exc))
                except ValueError as exc:
                    return (400, str(exc))
                except OSError as exc:
                    return (500, str(exc))
            if path in _POST_WEB_JSON:
                return self._handle_web_json(path, body)
            if path in ("/api/services/start", "/api/services/stop"):
                from pylotos.services import services

                sname = _gs(body, "service") or _gs(body, "name")
                try:
                    ok = await (services.start(sname) if path == "/api/services/start" else services.stop(sname))
                    return (200, {"ok": bool(ok), "status": services.status(sname)})
                except (OSError, ValueError) as exc:
                    return (404, str(exc))
            if path == "/api/store/install":
                dec, rsn = policy_evaluate("apps.install", source="lan")
                if dec == DENY:
                    return (403, rsn)
                try:
                    qkb = int(cfg.get("apps_quota_kb", 0) or 0)
                    res = (
                        app_store.install_pylot_app_bundle(json.dumps(body["bundle"]), expected_sha256=body.get("sha256"), quota_kb=qkb)
                        if isinstance(body.get("bundle"), dict)
                        else app_store.install_from_catalog(_gs(body, "app_id"), body.get("catalog") or {}, quota_kb=qkb)
                    )
                    apps_scr = self._apps_screen()
                    if apps_scr is not None:
                        apps_scr.refresh()
                    return (200, res)
                except ValueError as exc:
                    return (422, str(exc))
            return await self._handle_apps_json(path, body)

        return (404, "Not found: " + path)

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
            res = await self._dispatch(method, path, query_str, headers, reader, writer)
            if res is not None:
                await self._send_json(writer, res[0], res[1])
        except Exception as exc:
            try:
                await self._send_json(writer, 500, str(exc))
            except Exception:
                pass
        finally:
            try:
                await asleep_ms(15)
                writer.close()
                if hasattr(writer, "wait_closed"):
                    await writer.wait_closed()
            except Exception:
                pass
