#!/usr/bin/env python3
"""Native host LAN/VPN Push OTA client (`tools/ota_push.py`) for PylotOS `asym-v1`.

Designed to run directly on the developer's native OS (e.g. Windows Python) so
mDNS (`*.local`) resolution and LAN/VPN routes to installed/remote devices work
seamlessly even when firmware compilation happened inside WSL2 or Docker.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import struct
import time
import urllib.error
import urllib.request
from pathlib import Path

ESP_IMAGE_MAGIC = 0xE9
ESP_APP_DESC_MAGIC = 0xABCD5432
FW_META_MARKER = b"@@PYLOT_FW_META_V1:"


def extract_ota_metadata(ota_bin: Path) -> dict:
    """Validate an ESP-IDF `*-ota.bin` header and extract size, SHA-256, and embedded metadata."""
    data = ota_bin.read_bytes()
    if len(data) < 36:
        raise ValueError(f"{ota_bin.name}: image shorter than 36 bytes")
    if data[0] != ESP_IMAGE_MAGIC:
        raise ValueError(f"{ota_bin.name}: expected ESP image magic 0xE9, got 0x{data[0]:02X}")
    app_magic = struct.unpack_from("<I", data, 32)[0]
    if app_magic != ESP_APP_DESC_MAGIC:
        raise ValueError(
            f"{ota_bin.name}: expected app desc magic 0x{ESP_APP_DESC_MAGIC:08X}, "
            f"got 0x{app_magic:08X} (pass *-ota.bin, not *-full.bin)"
        )

    meta: dict = {}
    idx = data.find(FW_META_MARKER)
    if idx >= 0:
        start = idx + len(FW_META_MARKER)
        window = data[start : start + 2048]
        for sep in (b"\n", b"\x00"):
            pos = window.find(sep)
            if pos >= 0:
                window = window[:pos]
        try:
            parsed = json.loads(window.decode("utf-8", "ignore").strip())
            if isinstance(parsed, dict):
                meta = parsed
        except Exception:
            pass

    return {
        "path": ota_bin,
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "board_id": str(meta.get("board_id", "") or ""),
        "version": str(meta.get("version", "") or ""),
        "modules": list(meta["modules"]) if isinstance(meta.get("modules"), list) else None,
        "bytes": data,
    }


def compute_auth_digest(nonce: str, ota_key: str, sha256_hex: str) -> str:
    """Compute SHA-256 challenge-response digest matching `lan_ota.py` and `recovery_main.c`."""
    preimage = f"{nonce}:{ota_key}:{sha256_hex.lower()}".encode()
    return hashlib.sha256(preimage).hexdigest()


def _http_json(
    host: str,
    port: int,
    method: str,
    path: str,
    payload: dict | None = None,
    timeout: float = 8.0,
) -> tuple[int, dict]:
    url = f"http://{host}:{port}{path}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"error": raw.strip() or str(exc)}
        return exc.code, parsed


def _stream_ota_push(
    host: str,
    port: int,
    token: str,
    fw_bytes: bytes,
    timeout: float = 120.0,
    progress_cb=None,
) -> tuple[int, dict]:
    """Stream raw `*-ota.bin` to `/api/ota/push` in 16 KiB chunks with progress feedback."""
    total = len(fw_bytes)
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        conn.putrequest("POST", "/api/ota/push")
        conn.putheader("Host", f"{host}:{port}")
        conn.putheader("Content-Type", "application/octet-stream")
        conn.putheader("Content-Length", str(total))
        conn.putheader("X-Pylot-Token", token)
        conn.putheader("Connection", "close")
        conn.endheaders()

        chunk_sz = 16384
        sent = 0
        last_pct = -1
        while sent < total:
            end = min(total, sent + chunk_sz)
            conn.send(fw_bytes[sent:end])
            sent = end
            pct = (sent * 100) // total
            if pct != last_pct and (pct % 10 == 0 or sent == total):
                last_pct = pct
                if progress_cb is not None:
                    progress_cb(sent, total, pct)
                else:
                    print(f"[ota-push] Uploaded {sent:,} / {total:,} B ({pct}%)", flush=True)

        resp = conn.getresponse()
        body_raw = resp.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(body_raw) if body_raw.strip() else {}
        except Exception:
            parsed = {"raw": body_raw.strip()}
        return resp.status, parsed
    finally:
        conn.close()


def push_firmware(
    *,
    host: str,
    ota_bin: Path,
    port: int = 8266,
    ota_key: str = "",
    timeout_s: float = 120.0,
    skip_board_check: bool = False,
    force_module_change: bool = False,
) -> dict:
    """Execute full `asym-v1` LAN Push OTA cycle against a live PylotOS device."""
    fw = extract_ota_metadata(ota_bin)
    print(
        f"[ota-push] Firmware: {ota_bin.name} ({fw['size']:,} B, "
        f"board={fw['board_id'] or '?'}, ver={fw['version'] or '?'}, sha256={fw['sha256'][:16]}...)"
    )

    code, info = _http_json(host, port, "GET", "/api/ota/info", timeout=8.0)
    if code != 200:
        raise RuntimeError(f"Device GET /api/ota/info returned HTTP {code}: {info}")

    dev_board = str(info.get("board_id", "") or "")
    if not skip_board_check and dev_board and fw["board_id"] and dev_board != fw["board_id"]:
        raise RuntimeError(
            f"Board mismatch: device is {dev_board!r}, firmware is built for {fw['board_id']!r}"
        )

    ota_obj = info.get("ota") if isinstance(info.get("ota"), dict) else {}
    slot_size = int(
        ota_obj.get("ota_0_size")
        or ota_obj.get("slot_size")
        or info.get("ota_0_size")
        or 0
    )
    if slot_size > 0 and fw["size"] > slot_size:
        raise RuntimeError(
            f"Firmware size ({fw['size']:,} B) exceeds device ota_0 limit ({slot_size:,} B)"
        )

    in_rescue = bool(info.get("recovery_mode")) or info.get("stage") == "recovery_rescue"
    nonce = str(info.get("nonce", "") or "")
    auth_mode = str(info.get("auth_mode", "") or "")

    if in_rescue and not nonce:
        ccode, cinfo = _http_json(host, port, "GET", "/api/ota/challenge", timeout=6.0)
        if ccode != 200:
            raise RuntimeError(f"Rescue challenge failed (HTTP {ccode}): {cinfo}")
        nonce = str(cinfo.get("nonce", "") or "")
        auth_mode = str(cinfo.get("auth_mode", auth_mode) or "")

    prep_body: dict[str, object] = {
        "mode": "push",
        "sha256": fw["sha256"],
        "size": fw["size"],
    }
    if fw["board_id"]:
        prep_body["board_id"] = fw["board_id"]
    if fw["version"]:
        prep_body["version"] = fw["version"]
    if fw["modules"] is not None:
        prep_body["target_modules"] = fw["modules"]
    if force_module_change:
        prep_body["force_module_change"] = True

    if auth_mode == "key":
        if not ota_key:
            raise RuntimeError("Device requires --ota-key (admin_pass / ota_key challenge auth)")
        if not nonce:
            raise RuntimeError("Device did not return a challenge nonce")
        prep_body["nonce"] = nonce
        prep_body["auth_digest"] = compute_auth_digest(nonce, ota_key, fw["sha256"])

    print(f"[ota-push] Staging Push OTA on {host}:{port} (auth={auth_mode or 'open'})...")
    pcode, prep = _http_json(host, port, "POST", "/api/ota/prepare", payload=prep_body, timeout=35.0)
    if pcode != 200 or not prep.get("authorized"):
        raise RuntimeError(f"POST /api/ota/prepare failed (HTTP {pcode}): {prep}")

    token = str(prep.get("token", "") or "")
    push_port = int(prep.get("push_port", port) or port)
    reboot_wait_ms = int(prep.get("reboot_wait_ms", 2500) or 0)
    if not token:
        raise RuntimeError(f"Prepare response missing token: {prep}")

    if not in_rescue and prep.get("mode") == "asym_push":
        print(f"[ota-push] Waiting for device to boot into Recovery (`ota_1`) on :{push_port}...")
        time.sleep(max(1.5, reboot_wait_ms / 1000.0))
        deadline = time.time() + min(45.0, timeout_s)
        recovery_ready = False
        while time.time() < deadline:
            try:
                scode, st = _http_json(host, push_port, "GET", "/api/ota/status", timeout=2.5)
                if scode == 200 and st.get("running_slot") == "ota_1":
                    recovery_ready = True
                    break
            except (TimeoutError, OSError, urllib.error.URLError):
                pass
            time.sleep(0.5)
        if not recovery_ready:
            raise RuntimeError(f"Timed out waiting for Recovery (ota_1) on {host}:{push_port}")

    print(f"[ota-push] Streaming {fw['size']:,} B to {host}:{push_port}/api/ota/push...")
    up_code, up_resp = _stream_ota_push(
        host, push_port, token, fw["bytes"], timeout=timeout_s
    )
    if up_code != 200:
        raise RuntimeError(f"POST /api/ota/push failed (HTTP {up_code}): {up_resp}")

    print("[ota-push] Firmware verified on device; waiting for reboot into ota_0...")
    time.sleep(3.0)
    deadline = time.time() + min(60.0, timeout_s)
    final_info: dict | None = None
    while time.time() < deadline:
        try:
            icode, post_info = _http_json(host, port, "GET", "/api/ota/info", timeout=3.0)
            p_ota = post_info.get("ota") if isinstance(post_info.get("ota"), dict) else {}
            if icode == 200 and (
                p_ota.get("running_slot") == "ota_0" or post_info.get("stage") == "idle"
            ):
                final_info = post_info
                break
        except (TimeoutError, OSError, urllib.error.URLError):
            pass
        time.sleep(0.75)

    if final_info is None:
        return {"ok": True, "pushed": True, "reverified": False, "push_response": up_resp}

    p_ota = final_info.get("ota") if isinstance(final_info.get("ota"), dict) else {}
    print(
        f"[ota-push] SUCCESS: version={final_info.get('version')} "
        f"channel={final_info.get('ota_channel')} slot={p_ota.get('running_slot')} "
        f"lkg_url={p_ota.get('lkg_url') or '(preserved)'}"
    )
    return {
        "ok": True,
        "pushed": True,
        "reverified": True,
        "info": final_info,
        "push_response": up_resp,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Push a locally built `*-ota.bin` over LAN/VPN (:8266).")
    ap.add_argument("--host", required=True, help="Device IP or mDNS hostname (e.g. 10.181.47.65)")
    ap.add_argument("--bin", type=Path, required=True, help="Path to `pylotos-<board>-*-ota.bin`")
    ap.add_argument("--port", type=int, default=8266, help="LAN OTA API port (default: 8266)")
    ap.add_argument("--ota-key", default="", help="Device Admin password / ota_key (if enabled)")
    ap.add_argument("--timeout", type=float, default=120.0, help="Overall timeout in seconds")
    ap.add_argument("--skip-board-check", action="store_true", help="Allow pushing across mismatched board_id")
    ap.add_argument("--force-module-change", action="store_true", help="Allow module drift")
    args = ap.parse_args(argv)

    push_firmware(
        host=args.host,
        ota_bin=args.bin,
        port=args.port,
        ota_key=args.ota_key,
        timeout_s=args.timeout,
        skip_board_check=args.skip_board_check,
        force_module_change=args.force_module_change,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
