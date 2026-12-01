"""Stdlib HTTP/HTTPS client for PylotOS LAN API (`:8266` / `:8443`)."""

from __future__ import annotations

import hashlib
import json
import ssl
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .frame_decoder import DecodedFrame, decode_pyfb_to_png


class PylotClientError(RuntimeError):
    """Raised when a PylotOS LAN device request fails or returns an HTTP error."""

    def __init__(self, message: str, status: int = 0, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


def compute_challenge_digest(nonce: str, key: str, subject: str) -> str:
    """Compute PylotOS challenge-response digest `sha256('{nonce}:{key}:{subject}')`."""
    raw = f"{nonce}:{key}:{subject}".encode()
    return hashlib.sha256(raw).hexdigest()


class PylotDeviceClient:
    """Typed client talking to a PylotOS board over its `:8266` (or `:8443`) LAN API."""

    def __init__(
        self,
        host: str,
        port: int = 8266,
        ota_key: str = "",
        scheme: str = "http",
        timeout: float = 10.0,
        verify_tls: bool = False,
    ) -> None:
        self.host = str(host).strip()
        if not self.host:
            raise ValueError("host must be non-empty")
        self.port = int(port)
        self.ota_key = str(ota_key or "")
        self.scheme = str(scheme or "http").lower()
        self.timeout = float(timeout)
        self.verify_tls = bool(verify_tls)
        self._dev_token: str = ""
        self._ssl_ctx: ssl.SSLContext | None = None
        if self.scheme == "https" and not self.verify_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            self._ssl_ctx = ctx

    @property
    def base_url(self) -> str:
        return f"{self.scheme}://{self.host}:{self.port}"

    def _request_raw(
        self,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        url = self.base_url + path
        req_headers = {"User-Agent": "pylotos-mcp-bridge/0.1"}
        if headers:
            req_headers.update(headers)
        req = Request(url, data=body, headers=req_headers, method=method)
        try:
            with urlopen(req, timeout=timeout or self.timeout, context=self._ssl_ctx) as resp:
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                return int(resp.status), resp_headers, resp.read()
        except HTTPError as exc:
            err_body = exc.read()
            try:
                parsed = json.loads(err_body.decode("utf-8", "replace"))
                msg = parsed.get("error", str(exc)) if isinstance(parsed, dict) else str(exc)
            except Exception:
                parsed = err_body.decode("utf-8", "replace")
                msg = str(exc)
            raise PylotClientError(f"HTTP {exc.code} on {method} {path}: {msg}", exc.code, parsed) from exc
        except (URLError, OSError) as exc:
            raise PylotClientError(f"Connection failed for {method} {url}: {exc}") from exc

    def _request_json(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        req_headers = {"Accept": "application/json"}
        if headers:
            req_headers.update(headers)
        raw_body: bytes | None = None
        if payload is not None:
            raw_body = json.dumps(payload).encode("utf-8")
            req_headers["Content-Type"] = "application/json"
        _status, _hdrs, data = self._request_raw(
            method, path, body=raw_body, headers=req_headers, timeout=timeout
        )
        if not data:
            return {}
        out = json.loads(data.decode("utf-8"))
        return out if isinstance(out, dict) else {"data": out}

    def info(self) -> dict[str, Any]:
        """Fetch board, memory, hardware capabilities, OTA state, and challenge nonce."""
        return self._request_json("GET", "/api/ota/info")

    def admin_state(self) -> dict[str, Any]:
        """Fetch device Control Center state snapshot."""
        return self._request_json("GET", "/api/admin/state")

    def list_apps(self) -> dict[str, Any]:
        """Fetch installed `/apps` inventory, runtime status, and a fresh nonce."""
        return self._request_json("GET", "/api/apps/list")

    def ensure_dev_session(self, force_refresh: bool = False) -> str:
        """Obtain (or reuse) a dev-session `X-Pylot-Token` via challenge-response auth."""
        if self._dev_token and not force_refresh:
            return self._dev_token

        listing = self.list_apps()
        nonce = str(listing.get("nonce", "") or "")
        body: dict[str, Any] = {"scope": "PylotOS MCP Bridge"}
        if self.ota_key:
            body["nonce"] = nonce
            body["auth_digest"] = compute_challenge_digest(nonce, self.ota_key, "apps-session")

        # Confirm-dialog mode on device may wait up to 30s for user button press.
        auth_timeout = self.timeout if self.ota_key else max(self.timeout, 35.0)
        resp = self._request_json("POST", "/api/apps/auth", payload=body, timeout=auth_timeout)
        token = str(resp.get("token", "") or "")
        if not token:
            raise PylotClientError("Device did not return a dev session token", payload=resp)
        self._dev_token = token
        return token

    def _authed_call(self, fn):
        token = self.ensure_dev_session(force_refresh=False)
        try:
            return fn(token)
        except PylotClientError as exc:
            if exc.status == 401:
                token = self.ensure_dev_session(force_refresh=True)
                return fn(token)
            raise

    def read_app_file(self, path: str) -> dict[str, Any]:
        """Read a file under `/apps/` and return its decoded text and SHA-256."""
        qs = urlencode({"path": path})

        def _do(tok: str) -> dict[str, Any]:
            _st, hdrs, data = self._request_raw(
                "GET", f"/api/apps/read?{qs}", headers={"X-Pylot-Token": tok}
            )
            return {
                "path": path,
                "size": len(data),
                "sha256": hdrs.get("x-pylot-sha256", hashlib.sha256(data).hexdigest()),
                "content": data.decode("utf-8", "replace"),
            }

        return self._authed_call(_do)

    def deploy_app(
        self,
        path: str,
        content: str | bytes,
        *,
        run: bool = False,
        autostart: bool = False,
        rollback_guard: bool = True,
        meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically upload a file into `/apps/` with SHA-256 integrity verification."""
        raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
        digest = hashlib.sha256(raw).hexdigest()
        params: dict[str, str] = {"path": path}
        if run:
            params["run"] = "1"
        if autostart:
            params["autostart"] = "1"
        if rollback_guard:
            params["rollback_guard"] = "1"
        qs = urlencode(params)

        def _do(tok: str) -> dict[str, Any]:
            hdrs = {
                "X-Pylot-Token": tok,
                "X-Pylot-SHA256": digest,
                "Content-Type": "application/octet-stream",
            }
            if meta is not None:
                hdrs["X-Pylot-Meta"] = json.dumps(meta, separators=(",", ":"))
            _st, _rh, body = self._request_raw(
                "POST", f"/api/apps/upload?{qs}", body=raw, headers=hdrs
            )
            return json.loads(body.decode("utf-8"))

        return self._authed_call(_do)

    def run_app(self, app: str, *, rollback_guard: bool = True) -> dict[str, Any]:
        """Launch an installed app by name or relative path."""
        payload = {"app": app, "rollback_guard": bool(rollback_guard)}
        return self._authed_call(
            lambda tok: self._request_json(
                "POST", "/api/apps/run", payload=payload, headers={"X-Pylot-Token": tok}
            )
        )

    def stop_app(self) -> dict[str, Any]:
        """Request cooperative shutdown of the currently running app."""
        return self._authed_call(
            lambda tok: self._request_json(
                "POST", "/api/apps/stop", payload={}, headers={"X-Pylot-Token": tok}
            )
        )

    def delete_app(self, app: str) -> dict[str, Any]:
        """Delete an app (single file or package directory) under `/apps/`."""
        return self._authed_call(
            lambda tok: self._request_json(
                "POST", "/api/apps/delete", payload={"app": app}, headers={"X-Pylot-Token": tok}
            )
        )

    def read_logs(self, since: int = 0) -> dict[str, Any]:
        """Read buffered stdout/error app logs since sequence number `since`."""
        return self._authed_call(
            lambda tok: self._request_json(
                "GET", f"/api/apps/logs?since={int(since)}", headers={"X-Pylot-Token": tok}
            )
        )

    def app_state(self) -> dict[str, Any]:
        """Return runtime status of the App Runner."""
        return self._authed_call(
            lambda tok: self._request_json(
                "GET", "/api/apps/state", headers={"X-Pylot-Token": tok}
            )
        )

    def run_tty(self, cmd: str) -> dict[str, Any]:
        """Execute a `pylot>` CLI command via `/api/tty/exec` (auto-authenticating when required)."""
        hdrs: dict[str, str] = {}
        if self._dev_token:
            hdrs["X-Pylot-Token"] = self._dev_token
        try:
            return self._request_json("POST", "/api/tty/exec", payload={"cmd": cmd}, headers=hdrs)
        except PylotClientError as exc:
            if exc.status == 401:
                tok = self.ensure_dev_session(force_refresh=True)
                return self._request_json(
                    "POST", "/api/tty/exec", payload={"cmd": cmd}, headers={"X-Pylot-Token": tok}
                )
            raise

    def capture_screenshot(self, force: bool = True) -> tuple[DecodedFrame, int]:
        """Capture the live physical display frame and decode it to PNG."""
        qs = "force=1" if force else ""
        path = f"/api/display/frame?{qs}" if qs else "/api/display/frame"
        status, hdrs, data = self._request_raw("GET", path)
        seq = int(hdrs.get("x-pylot-frame", "0") or 0)
        if status == 204 or not data:
            raise PylotClientError("Display frame unavailable (OTA busy or unchanged)", status=status)
        return decode_pyfb_to_png(data), seq

    def send_key(self, key: str) -> dict[str, Any]:
        """Inject a remote navigation key (`up`, `down`, `left`, `right`, `enter`, `esc`, `home`, `tab`)."""
        return self._request_json("POST", "/api/display/key", payload={"key": key})

    def ui_state(self) -> dict[str, Any]:
        """Fetch declarative `pylotos.ui` JSON state tree."""
        return self._request_json("GET", "/api/ui/state")

    def ui_event(self, widget_id: str, event_type: str = "click", value: Any = None) -> dict[str, Any]:
        """Dispatch a declarative `pylotos.ui` widget event."""
        payload: dict[str, Any] = {"id": widget_id, "type": event_type}
        if value is not None:
            payload["value"] = value
        return self._request_json("POST", "/api/ui/event", payload=payload)

    def coredump_info(self) -> dict[str, Any]:
        """Fetch Flash ELF Core Dump summary and crash QR payload."""
        return self._request_json("GET", "/api/diag/coredump")

    def coredump_erase(self) -> dict[str, Any]:
        """Erase the Flash ELF Core Dump partition."""
        return self._authed_call(
            lambda tok: self._request_json(
                "POST", "/api/diag/coredump/erase", payload={}, headers={"X-Pylot-Token": tok}
            )
        )

    def identify(self) -> dict[str, Any]:
        """Trigger visual banner + audible beep to physically locate the board."""
        return self._request_json("POST", "/api/ota/identify", payload={})

    def trigger_ota_pull(
        self,
        *,
        url: str = "",
        sha256: str = "",
        size: int = 0,
        sig: str = "",
        version: str = "",
        force: bool = True,
        confirm: bool = False,
    ) -> dict[str, Any]:
        """Inspect or trigger an asymmetric Pull OTA update (dry-run unless `confirm=True`)."""
        info = self.info()
        if not confirm:
            return {
                "dry_run": True,
                "message": "Pass confirm=True to authorize and execute the OTA pull on this device.",
                "board_id": info.get("board_id"),
                "current_version": info.get("version"),
                "ota": info.get("ota"),
                "requested": {
                    "url": url or "(GitHub latest release manifest)",
                    "sha256": sha256,
                    "size": size,
                    "version": version,
                    "force": force,
                },
            }

        nonce = str(info.get("nonce", "") or "")
        prep_body: dict[str, Any] = {
            "mode": "pull",
            "board_id": info.get("board_id", ""),
            "size": int(size or 0),
            "sha256": sha256.strip().lower(),
            "url": url.strip(),
            "version": version.strip(),
        }
        if self.ota_key:
            subject = prep_body["sha256"] or prep_body["url"]
            prep_body["nonce"] = nonce
            prep_body["auth_digest"] = compute_challenge_digest(nonce, self.ota_key, subject)

        prep_timeout = self.timeout if self.ota_key else max(self.timeout, 35.0)
        prep = self._request_json("POST", "/api/ota/prepare", payload=prep_body, timeout=prep_timeout)
        tok = str(prep.get("token", "") or "")
        if not tok:
            raise PylotClientError("OTA prepare did not return an authorization token", payload=prep)

        pull_body: dict[str, Any] = {
            "url": url.strip(),
            "sha256": sha256.strip().lower(),
            "sig": sig.strip().lower(),
            "size": int(size or 0),
            "version": version.strip(),
            "force": bool(force),
        }
        result = self._request_json(
            "POST",
            "/api/ota/pull",
            payload=pull_body,
            headers={"X-Pylot-Token": tok},
            timeout=max(self.timeout, 30.0),
        )
        return {"prepare": prep, "pull": result}


def sanitize_uri_host(host: str) -> str:
    """Percent-encode a host for safe embedding in `pylotos://device/{host}/...` URIs."""
    return quote(str(host).strip(), safe=".-:[]")
