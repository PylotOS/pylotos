"""Host unit & async integration tests for Dual-OTA (`pylotos.ota`, `pylotos.lan_ota`, `ota_lan.js`)."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import shutil
import struct
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_valid_ota_image(payload_size: int = 4096) -> bytes:
    """Build a synthetic ESP-IDF `*-ota.bin` payload (`0xE9` + `0xABCD5432`)."""
    buf = bytearray(payload_size)
    buf[0] = 0xE9
    struct.pack_into("<I", buf, 32, 0xABCD5432)
    for i in range(64, payload_size):
        buf[i] = (i * 17 + 3) & 0xFF
    return bytes(buf)


def _install_ota_mocks(
    board_id: str = "m5stack_cardputer_adv",
    chip: str = "esp32s3",
    slot_size: int = 0x300000,
    ota_key: str = "",
):
    """Install stateful `hal`, `sys_ota`, and `framebuf` mocks for OTA tests."""
    nvs_store: dict[tuple[str, str], str] = {}
    if ota_key:
        nvs_store[("pylotos", "cfg")] = json.dumps({"ver": 1, "ota_key": ota_key})

    ota_state: dict[str, object] = {
        "active": False,
        "expected_size": 0,
        "expected_sha": None,
        "buf": bytearray(),
        "flashed": [],
        "pulled": [],
        "reboots": 0,
    }
    beeps: list[tuple[int, int, int]] = []

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "audio", "wifi"]
    hal_mod.board_info = lambda: {
        "board_id": board_id,
        "board_name": "M5Stack Cardputer ADV",
        "chip": chip,
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps
    hal_mod.describe = lambda: {
        "kernel_version": "0.1.0-test",
        "api_version": 2,
        "board_id": board_id,
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": chip,
        "caps": list(caps),
        "memory": {"heap_free_bytes": 196608, "psram_bytes": 0},
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }
    hal_mod.display_info = lambda: {
        "present": True,
        "controller": "ST7789V2",
        "width": 240,
        "height": 135,
    }
    hal_mod.display_blit = lambda *_a: None
    hal_mod.display_stream = lambda _e=None: False
    hal_mod.power_status = lambda: {"pmic": "NONE", "present": False}
    hal_mod.buf_hash = lambda buf, off=0, length=None: sum(
        memoryview(buf)[off : off + (length or len(buf) - off)]
    )
    hal_mod.beep = lambda f=880, ms=45, v=40: beeps.append((f, ms, v))
    hal_mod.nvs_get_str = lambda ns, k: nvs_store.get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (nvs_store.__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (nvs_store.pop((ns, k), None) is not None)

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "running_slot": "ota_0",
        "boot_slot": "ota_0",
        "next_slot": "ota_1",
        "state": "valid",
        "rollback_pending": False,
        "slot_size": slot_size,
    }
    ota_mod.confirm_boot = lambda: True

    def _begin(size=0, sha256=None):
        if size > slot_size:
            raise ValueError("image exceeds OTA slot size")
        ota_state["active"] = True
        ota_state["expected_size"] = size
        ota_state["expected_sha"] = sha256.lower() if sha256 else None
        ota_state["buf"] = bytearray()
        return {"slot": "ota_1", "slot_size": slot_size}

    def _write(chunk):
        if not ota_state["active"]:
            raise OSError("no active OTA session")
        buf = ota_state["buf"]
        assert isinstance(buf, bytearray)
        buf.extend(chunk)
        if len(buf) >= 1 and buf[0] != 0xE9:
            raise ValueError("invalid ESP image magic (expected 0xE9)")
        if len(buf) >= 36:
            app_magic = struct.unpack_from("<I", buf, 32)[0]
            if app_magic != 0xABCD5432:
                raise ValueError(
                    "not an ESP-IDF OTA app image (expected *-ota.bin, got bootloader/full.bin)"
                )
        return len(buf)

    def _finish(set_boot=True):
        if not ota_state["active"]:
            raise OSError("no active OTA session")
        buf = bytes(ota_state["buf"])
        ota_state["active"] = False
        digest = hashlib.sha256(buf).hexdigest()
        exp = ota_state["expected_sha"]
        if exp and digest != exp:
            raise ValueError("OTA SHA-256 verification failed")
        ota_state["flashed"].append((buf, bool(set_boot), digest))
        return digest

    def _abort():
        ota_state["active"] = False
        ota_state["buf"] = bytearray()

    def _flash_url(url, sha256=None, progress_cb=None):
        if not str(url).startswith("https://"):
            raise ValueError("OTA pull URL must use https://")
        if callable(progress_cb):
            progress_cb(2048, 4096)
            progress_cb(4096, 4096)
        fake_sha = sha256 or ("a" * 64)
        ota_state["pulled"].append((url, fake_sha))
        return fake_sha

    ota_mod.begin = _begin
    ota_mod.write = _write
    ota_mod.finish = _finish
    ota_mod.abort = _abort
    ota_mod.flash_url = _flash_url

    fb_mod = types.ModuleType("framebuf")
    fb_mod.RGB565 = 1

    class DummyFB:
        def __init__(self, buf, w, h, _fmt):
            self.buf = buf
            self.w = w
            self.h = h

        def fill(self, _c):
            px = struct.pack("<H", int(_c) & 0xFFFF)
            self.buf[:] = px * (len(self.buf) // 2)

        def fill_rect(self, x, y, w, h, c):
            px = struct.pack("<H", int(c) & 0xFFFF)
            x0, y0 = max(0, int(x)), max(0, int(y))
            x1, y1 = min(self.w, int(x + w)), min(self.h, int(y + h))
            if x1 > x0 and y1 > y0:
                row = px * (x1 - x0)
                for py in range(y0, y1):
                    off = (py * self.w + x0) * 2
                    self.buf[off : off + len(row)] = row

        def rect(self, *_a):
            pass

        def hline(self, *_a):
            pass

        def vline(self, *_a):
            pass

        def text(self, *_a):
            pass

    fb_mod.FrameBuffer = DummyFB

    sys.modules["hal"] = hal_mod
    sys.modules["sys_ota"] = ota_mod
    sys.modules["framebuf"] = fb_mod
    for mod_name in [m for m in list(sys.modules) if m == "pylotos" or m.startswith("pylotos.")]:
        sys.modules.pop(mod_name, None)

    return {"ota": ota_state, "beeps": beeps, "nvs": nvs_store}


async def _http_call(
    port: int,
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    chunk_size: int = 0,
):
    """Minimal raw HTTP/1.1 test client over loopback TCP."""
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    hdrs = {"Host": f"127.0.0.1:{port}", "Connection": "close"}
    if body:
        hdrs["Content-Length"] = str(len(body))
    if headers:
        hdrs.update(headers)
    req_head = f"{method} {path} HTTP/1.1\r\n" + "".join(
        f"{k}: {v}\r\n" for k, v in hdrs.items()
    ) + "\r\n"
    writer.write(req_head.encode("ascii"))
    if body:
        if chunk_size > 0:
            for off in range(0, len(body), chunk_size):
                writer.write(body[off : off + chunk_size])
                await writer.drain()
        else:
            writer.write(body)
    await writer.drain()

    status_line = (await reader.readline()).decode("latin-1").strip()
    status = int(status_line.split()[1])
    resp_headers: dict[str, str] = {}
    while True:
        line = await reader.readline()
        if not line or line in (b"\r\n", b"\n"):
            break
        k, v = line.decode("latin-1").split(":", 1)
        resp_headers[k.strip().lower()] = v.strip()
    clen = int(resp_headers.get("content-length", "0"))
    resp_body = await reader.readexactly(clen) if clen > 0 else await reader.read()
    writer.close()
    await writer.wait_closed()
    return status, resp_headers, resp_body


def test_ota_header_validation_and_manifest_selection() -> None:
    """Verify `pylotos.ota` header validation, SemVer matching, and slot checks."""
    _install_ota_mocks(board_id="m5stack_cardputer_adv", chip="esp32s3", slot_size=0x300000)
    ota = importlib.import_module("pylotos.ota")

    valid_img = _make_valid_ota_image(4096)
    ok, _ = ota.validate_app_header(valid_img)
    assert ok is True

    # Full flash image (bootloader at 0x0, no app desc magic at offset 32) must fail
    full_img = bytearray(4096)
    full_img[0] = 0xE9
    ok_full, reason = ota.validate_app_header(full_img)
    assert ok_full is False
    assert "full.bin" in reason

    manifest = {
        "schema_version": 1,
        "release_version": "0.2.0",
        "channel": "stable",
        "boards": {
            "m5stack_cardputer_adv": {
                "chip": "esp32s3",
                "min_kernel_version": "0.1.0",
                "ota_bin": "pylotos-m5stack_cardputer_adv-0.2.0-ota.bin",
                "ota_size": 1_800_000,
                "ota_sha256": "c" * 64,
            }
        },
    }
    rel = ota.select_release_from_manifest(manifest, current_version="0.1.0-test")
    assert rel["update_available"] is True
    assert rel["release_version"] == "0.2.0"
    assert rel["url"].endswith("/v0.2.0/pylotos-m5stack_cardputer_adv-0.2.0-ota.bin")

    # Oversized binary rejected
    manifest["boards"]["m5stack_cardputer_adv"]["ota_size"] = 0x400000
    with pytest.raises(ValueError, match="exceeds slot size"):
        ota.select_release_from_manifest(manifest, current_version="0.1.0")


def test_lan_ota_server_key_auth_push_and_pull() -> None:
    """Test CORS/PNA, challenge-response key auth, chunked Push OTA, and Pull OTA."""
    state = _install_ota_mocks(ota_key="HangarSecret!26")
    ota_mod = importlib.import_module("pylotos.ota")
    lan_mod = importlib.import_module("pylotos.lan_ota")

    async def _scenario() -> None:
        reboots: list[bool] = []
        srv = lan_mod.LanOtaServer(
            shell=None,
            port=0,
            ota_manager=ota_mod.ota_mgr,
            reboot_fn=lambda: reboots.append(True),
        )
        await srv.start(host="127.0.0.1", port=0)
        try:
            # 1. OPTIONS CORS + Chromium Private Network Access preflight
            st, hdrs, _ = await _http_call(srv.bound_port, "OPTIONS", "/api/ota/info")
            assert st == 204
            assert hdrs.get("access-control-allow-origin") == "*"
            assert hdrs.get("access-control-allow-private-network") == "true"

            # 2. Identify device beeps (prominent 3-tone chime)
            st, _, raw = await _http_call(srv.bound_port, "POST", "/api/ota/identify")
            assert st == 200 and json.loads(raw)["ok"] is True
            assert len(state["beeps"]) == 3
            assert sum(ms for _f, ms, _v in state["beeps"]) >= 900

            # 3. Get /api/ota/info + nonce
            st, _, raw = await _http_call(srv.bound_port, "GET", "/api/ota/info")
            assert st == 200
            info = json.loads(raw)
            assert info["auth_mode"] == "key"
            assert info["board_id"] == "m5stack_cardputer_adv"
            assert info["display"]["present"] is True
            nonce = info["nonce"]

            fw = _make_valid_ota_image(8192)
            sha = hashlib.sha256(fw).hexdigest()

            # 4. Wrong key fails (401) and consumes nonce
            bad_digest = hashlib.sha256(f"{nonce}:WrongKey:{sha}".encode()).hexdigest()
            st, _, _ = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/prepare",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "board_id": "m5stack_cardputer_adv",
                        "size": len(fw),
                        "sha256": sha,
                        "nonce": nonce,
                        "auth_digest": bad_digest,
                    }
                ).encode(),
            )
            assert st == 401

            # 5. Replaying consumed nonce fails even with the right key
            good_old = hashlib.sha256(f"{nonce}:HangarSecret!26:{sha}".encode()).hexdigest()
            st, _, _ = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/prepare",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "board_id": "m5stack_cardputer_adv",
                        "size": len(fw),
                        "sha256": sha,
                        "nonce": nonce,
                        "auth_digest": good_old,
                    }
                ).encode(),
            )
            assert st == 401

            # 6. Board mismatch (409) and oversize (413)
            st, _, _ = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/prepare",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "board_id": "m5stack_core2",
                        "size": len(fw),
                        "sha256": sha,
                    }
                ).encode(),
            )
            assert st == 409

            st, _, _ = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/prepare",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "board_id": "m5stack_cardputer_adv",
                        "size": 0x500000,
                        "sha256": sha,
                    }
                ).encode(),
            )
            assert st == 413

            # 7. Fresh nonce + valid digest -> authorized token -> chunked push OTA
            _, _, raw = await _http_call(srv.bound_port, "GET", "/api/ota/info")
            nonce2 = json.loads(raw)["nonce"]
            digest2 = hashlib.sha256(f"{nonce2}:HangarSecret!26:{sha}".encode()).hexdigest()
            st, _, raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/prepare",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "board_id": "m5stack_cardputer_adv",
                        "size": len(fw),
                        "sha256": sha,
                        "version": "0.2.0",
                        "nonce": nonce2,
                        "auth_digest": digest2,
                    }
                ).encode(),
            )
            assert st == 200
            token = json.loads(raw)["token"]

            st, _, raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/push",
                headers={"X-Pylot-Token": token},
                body=fw,
                chunk_size=1024,
            )
            assert st == 200
            push_res = json.loads(raw)
            assert push_res["ok"] is True
            assert push_res["sha256"] == sha
            assert len(state["ota"]["flashed"]) == 1
            assert state["ota"]["flashed"][0][0] == fw
            await asyncio.sleep(0.5)
            assert len(reboots) == 1

            # 8. Reject accidental *-full.bin over /api/ota/push (422)
            bad_fw = bytearray(4096)
            bad_fw[0] = 0xE9
            bad_sha = hashlib.sha256(bad_fw).hexdigest()
            _, _, raw = await _http_call(srv.bound_port, "GET", "/api/ota/info")
            nonce3 = json.loads(raw)["nonce"]
            dig3 = hashlib.sha256(f"{nonce3}:HangarSecret!26:{bad_sha}".encode()).hexdigest()
            _, _, raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/prepare",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "board_id": "m5stack_cardputer_adv",
                        "size": len(bad_fw),
                        "sha256": bad_sha,
                        "nonce": nonce3,
                        "auth_digest": dig3,
                    }
                ).encode(),
            )
            tok3 = json.loads(raw)["token"]
            st, _, raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/push",
                headers={"X-Pylot-Token": tok3},
                body=bytes(bad_fw),
            )
            assert st == 422
            assert "ota.bin" in json.loads(raw)["error"]

            # 9. Authorized Pull OTA (/api/ota/pull)
            pull_url = "https://github.com/PylotOS/pylotos/releases/download/v0.2.0/fw-ota.bin"
            _, _, raw = await _http_call(srv.bound_port, "GET", "/api/ota/info")
            nonce4 = json.loads(raw)["nonce"]
            dig4 = hashlib.sha256(f"{nonce4}:HangarSecret!26:{sha}".encode()).hexdigest()
            st, _, raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/prepare",
                headers={"Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "mode": "pull",
                        "board_id": "m5stack_cardputer_adv",
                        "url": pull_url,
                        "sha256": sha,
                        "nonce": nonce4,
                        "auth_digest": dig4,
                    }
                ).encode(),
            )
            assert st == 200
            tok4 = json.loads(raw)["token"]
            st, _, raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/ota/pull",
                headers={"Content-Type": "application/json", "X-Pylot-Token": tok4},
                body=json.dumps({"url": pull_url, "sha256": sha, "version": "0.2.0"}).encode(),
            )
            assert st == 200
            assert json.loads(raw)["ok"] is True
            assert state["ota"]["pulled"] == [(pull_url, sha)]
        finally:
            await srv.stop()

    asyncio.run(_scenario())


def test_lan_ota_confirm_dialog_when_no_key() -> None:
    """Without `ota_key`, `/api/ota/prepare` must wait for on-device ConfirmDialog."""
    _install_ota_mocks(ota_key="")
    os_mod = importlib.import_module("pylotos.os")
    ota_mod = importlib.import_module("pylotos.ota")
    lan_mod = importlib.import_module("pylotos.lan_ota")
    theme = importlib.import_module("pylotos.ui.theme")

    async def _scenario() -> None:
        shell = os_mod.PylotOSShell()
        srv = lan_mod.LanOtaServer(shell=shell, port=0, ota_manager=ota_mod.ota_mgr)
        await srv.start(host="127.0.0.1", port=0)
        try:
            fw = _make_valid_ota_image(4096)
            sha = hashlib.sha256(fw).hexdigest()

            # Approval via Enter
            task_allow = asyncio.create_task(
                _http_call(
                    srv.bound_port,
                    "POST",
                    "/api/ota/prepare",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps(
                        {
                            "board_id": "m5stack_cardputer_adv",
                            "size": len(fw),
                            "sha256": sha,
                            "version": "0.2.0",
                        }
                    ).encode(),
                )
            )
            for _ in range(40):
                if shell._modal is not None:
                    break
                await asyncio.sleep(0.01)
            assert shell._modal is not None
            shell.inject_key(theme.KEY_ENTER)
            st, _, raw = await task_allow
            assert st == 200
            assert json.loads(raw)["authorized"] is True

            # Denial via Esc
            task_deny = asyncio.create_task(
                _http_call(
                    srv.bound_port,
                    "POST",
                    "/api/ota/prepare",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps(
                        {
                            "board_id": "m5stack_cardputer_adv",
                            "size": len(fw),
                            "sha256": sha,
                        }
                    ).encode(),
                )
            )
            for _ in range(40):
                if shell._modal is not None:
                    break
                await asyncio.sleep(0.01)
            assert shell._modal is not None
            shell.inject_key(theme.KEY_ESC)
            st2, _, _ = await task_deny
            assert st2 == 403
        finally:
            await srv.stop()

    asyncio.run(_scenario())


def test_ota_overlay_blocks_menu_flicker_and_preserves_apps(tmp_path: Path) -> None:
    """Verify OTA overlay suppresses menu redraws, identify renders, and /app + /apps stay intact."""
    _install_ota_mocks()
    os_mod = importlib.import_module("pylotos.os")
    ota_mod = importlib.import_module("pylotos.ota")

    app_dir = tmp_path / "app"
    apps_dir = tmp_path / "apps"
    app_dir.mkdir()
    apps_dir.mkdir()
    (app_dir / "user_cfg.json").write_text('{"keep":true}', encoding="utf-8")
    (apps_dir / "my_app.py").write_text("print('hi')\n", encoding="utf-8")

    shell = os_mod.PylotOSShell()
    menu_draws: list[str] = []
    ota_draws: list[str] = []

    orig_menu_draw = shell._screens["launcher"].draw
    shell._screens["launcher"].draw = lambda cv: (menu_draws.append("menu"), orig_menu_draw(cv))
    orig_ota_render = ota_mod.ota_mgr.render_overlay
    ota_mod.ota_mgr.render_overlay = lambda cv: (ota_draws.append("ota"), orig_ota_render(cv))

    # Idle: draws launcher menu
    shell._draw_active(shell.cv)
    assert menu_draws == ["menu"]
    assert ota_draws == []

    # Busy OTA push: draws ONLY OTA overlay, never underlying menu
    fw = _make_valid_ota_image(4096)
    sha = hashlib.sha256(fw).hexdigest()
    ota_mod.ota_mgr.begin_push(len(fw), sha, board_id="m5stack_cardputer_adv", version="0.2.0", cv=shell.cv)
    menu_draws.clear()
    ota_draws.clear()
    shell._draw_active(shell.cv)
    assert menu_draws == []
    assert ota_draws == ["ota"]

    # During rebooting stage after finish_push, menu still cannot overwrite OTA screen
    ota_mod.ota_mgr.write_push(fw, cv=shell.cv)
    ota_mod.ota_mgr.finish_push(set_boot=True, cv=shell.cv)
    menu_draws.clear()
    ota_draws.clear()
    shell._draw_active(shell.cv)
    assert menu_draws == []
    assert ota_draws == ["ota"]

    # User files in /app and /apps remain untouched
    assert (app_dir / "user_cfg.json").read_text(encoding="utf-8") == '{"keep":true}'
    assert (apps_dir / "my_app.py").read_text(encoding="utf-8") == "print('hi')\n"

    # Identify overlay renders when OTA is idle
    ota_mod.ota_mgr.stage = "idle"
    shell.show_identify(2500)
    menu_draws.clear()
    shell._draw_active(shell.cv)
    assert menu_draws == []


def test_micropython_no_unsupported_encodings() -> None:
    """Ensure MicroPython kernel OTA files do not use unsupported `'latin-1'` codec."""
    for rel in ("kernel/pylotos/lan_ota.py", "kernel/pylotos/ota.py"):
        content = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "latin-1" not in content


def test_lan_wlan_display_stream_and_remote_keys() -> None:
    """Verify WLAN `/api/display/frame` RLE-565 stream, 204 ETag caching, and `/api/display/key`."""
    _install_ota_mocks(ota_key="HangarSecret!26")
    os_mod = importlib.import_module("pylotos.os")
    ota_mod = importlib.import_module("pylotos.ota")
    lan_mod = importlib.import_module("pylotos.lan_ota")

    async def _scenario() -> tuple[int, bytes]:
        shell = os_mod.PylotOSShell()
        shell.render_now()
        srv = lan_mod.LanOtaServer(shell=shell, port=0, ota_manager=ota_mod.ota_mgr)
        await srv.start(host="127.0.0.1", port=0)
        try:
            # 1. Full RLE-565 + @@PYFB:S frame over HTTP
            st, hdrs, raw = await _http_call(srv.bound_port, "GET", "/api/display/frame")
            assert st == 200
            assert "x-pylot-frame" in hdrs
            assert "x-pylot-frame" in hdrs.get("access-control-expose-headers", "").lower()
            seq1 = int(hdrs["x-pylot-frame"])
            assert seq1 >= 1
            text = raw.decode("utf-8")
            assert "@@PYFB:R,240,135,0,0,240,16," in text
            assert "@@PYFB:S,240,135" in text

            # 2. Unchanged ?since=<seq1> returns 204 No Content
            st204, hdrs204, raw204 = await _http_call(
                srv.bound_port, "GET", f"/api/display/frame?since={seq1}"
            )
            assert st204 == 204
            assert raw204 == b""
            assert int(hdrs204["x-pylot-frame"]) == seq1

            # 3. ?force=1 still returns full frame
            st_force, _, raw_force = await _http_call(
                srv.bound_port, "GET", f"/api/display/frame?since={seq1}&force=1"
            )
            assert st_force == 200 and b"@@PYFB:S,240,135" in raw_force

            # 4. Invalid key returns 400
            st_bad, _, _ = await _http_call(
                srv.bound_port,
                "POST",
                "/api/display/key",
                headers={"Content-Type": "application/json"},
                body=json.dumps({"key": "poweroff"}).encode(),
            )
            assert st_bad == 400

            # 5. Remote navigation key advances frame_seq
            st_key, _, raw_key = await _http_call(
                srv.bound_port,
                "POST",
                "/api/display/key",
                headers={"Content-Type": "application/json"},
                body=json.dumps({"key": "down"}).encode(),
            )
            assert st_key == 200
            kdata = json.loads(raw_key)
            assert kdata["ok"] is True
            assert kdata["frame"] > seq1

            # 6. Modal confirmation blocks remote keys (403 security guard)
            shell.request_confirmation("ota.flash", target="0.2.0", source="10.0.0.5")
            st_blk, _, _ = await _http_call(
                srv.bound_port,
                "POST",
                "/api/display/key",
                headers={"Content-Type": "application/json"},
                body=json.dumps({"key": "enter"}).encode(),
            )
            assert st_blk == 403
            return seq1, raw
        finally:
            await srv.stop()

    _seq, frame_bytes = asyncio.run(_scenario())

    node = shutil.which("node")
    if node:
        fb_js = (REPO_ROOT / "website" / "fb_stream.js").as_posix()
        script = f"""
const fb = require({json.dumps(fb_js)});
const lines = {json.dumps(frame_bytes.decode("utf-8"))}.split(/\\r?\\n/).filter(Boolean);
let rects = 0;
let snaps = 0;
for (const l of lines) {{
  const pkt = fb.parsePacketLine(l);
  if (!pkt) throw new Error("Failed to parse packet line: " + l);
  if (pkt.type === "R") {{
    if (pkt.rgba.length !== pkt.w * pkt.h * 4) throw new Error("RGBA length mismatch");
    rects++;
  }} else if (pkt.type === "S") {{
    if (pkt.scrW !== 240 || pkt.scrH !== 135) throw new Error("Wrong snap dims");
    snaps++;
  }}
}}
if (rects !== 9 || snaps !== 1) throw new Error("Expected 9 bands + 1 snap, got " + rects + "/" + snaps);
console.log("FB_WLAN_OK");
"""
        proc = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
        assert "FB_WLAN_OK" in proc.stdout


def test_wlan_live_stream_during_async_app(tmp_path: Path) -> None:
    """Verify WLAN `/api/display/frame` and `/api/display/key` work while an async app runs."""
    _install_ota_mocks(ota_key="")
    os_mod = importlib.import_module("pylotos.os")
    ota_mod = importlib.import_module("pylotos.ota")
    lan_mod = importlib.import_module("pylotos.lan_ota")

    app_file = tmp_path / "hello_test.py"
    app_file.write_text(
        """
import asyncio
from pylotos.ui import theme

async def run(cv):
    cv.render(lambda c: c.fill(theme.GOLD))
    for _ in range(100):
        evt = shell.poll_input()
        if evt and evt[0] == theme.EVT_KEY_DOWN:
            break
        await asyncio.sleep(0.01)
""",
        encoding="utf-8",
    )

    async def _scenario() -> None:
        shell = os_mod.PylotOSShell()
        shell.open_screen("apps")
        shell.render_now()
        menu_seq = shell.cv.frame_seq

        # Capture baseline menu frame
        srv = lan_mod.LanOtaServer(shell=shell, port=0, ota_manager=ota_mod.ota_mgr)
        await srv.start(host="127.0.0.1", port=0)
        try:
            _, _, menu_raw = await _http_call(srv.bound_port, "GET", "/api/display/frame")

            # Launch cooperative async app
            app_task = asyncio.create_task(
                shell._screens["apps"]._exec_script_async(str(app_file), shell.cv)
            )
            for _ in range(30):
                if shell.app_running and shell.cv.frame_seq > menu_seq:
                    break
                await asyncio.sleep(0.01)

            assert shell.app_running is True
            assert shell.cv.frame_seq > menu_seq

            # WLAN stream serves the app's rendered frame (different from menu frame)
            st_app, hdrs_app, app_raw = await _http_call(
                srv.bound_port, "GET", "/api/display/frame"
            )
            assert st_app == 200
            assert int(hdrs_app["x-pylot-frame"]) == shell.cv.frame_seq
            assert app_raw != menu_raw
            assert b"S,240,135" in app_raw
            assert b"@@PYFB:R,240,135,0,0,240,16," in app_raw

            # Pressing key over WLAN wakes and cleanly exits the running app
            st_k, _, k_raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/display/key",
                headers={"Content-Type": "application/json"},
                body=json.dumps({"key": "esc"}).encode(),
            )
            assert st_k == 200 and json.loads(k_raw)["ok"] is True
            await asyncio.wait_for(app_task, timeout=2.0)
            assert shell.app_running is False

            # Restored frame returns cleanly to Apps menu
            st_back, _, back_raw = await _http_call(
                srv.bound_port, "GET", "/api/display/frame"
            )
            assert st_back == 200
            assert back_raw == menu_raw
        finally:
            await srv.stop()

    asyncio.run(_scenario())


def test_js_ota_lan_helpers_match_python() -> None:
    """Verify `website/ota_lan.js` pure-JS SHA-256, auth digest, and header check."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed")

    valid_img = _make_valid_ota_image(4096)
    expected_sha = hashlib.sha256(valid_img).hexdigest()
    expected_auth = hashlib.sha256(
        f"nonce123:FleetKey:{expected_sha}".encode()
    ).hexdigest()

    ota_js = (REPO_ROOT / "website" / "ota_lan.js").as_posix()
    script = f"""
const ota = require({json.dumps(ota_js)});
(async () => {{
  const buf = new Uint8Array(Buffer.from({json.dumps(valid_img.hex())}, "hex"));
  const syncSha = ota.sha256HexSync(buf);
  if (syncSha !== {json.dumps(expected_sha)}) {{
    throw new Error("sha256HexSync mismatch: " + syncSha);
  }}
  const auth = await ota.computeAuthDigest("nonce123", "FleetKey", syncSha);
  if (auth !== {json.dumps(expected_auth)}) {{
    throw new Error("computeAuthDigest mismatch: " + auth);
  }}
  const ok = ota.validateOtaAppImage(buf);
  if (!ok.ok) throw new Error("Expected valid OTA app image");

  const full = new Uint8Array(4096);
  full[0] = 0xE9;
  const bad = ota.validateOtaAppImage(full);
  if (bad.ok) throw new Error("Expected full.bin header rejection");

  const board = ota.inferBoardFromFilename(
    "pylotos-m5stack_cardputer_adv-0.2.0-ota.bin",
    ["m5stack_cardputer", "m5stack_cardputer_adv"]
  );
  if (board !== "m5stack_cardputer_adv") throw new Error("Wrong board match: " + board);
  if (ota.normalizeSubnetPrefix("10.189.20.65") !== "10.189.20") {{
    throw new Error("Expected 10.189.20 from full IP");
  }}
  if (ota.normalizeSubnetPrefix("192.168.1.0/24") !== "192.168.1") {{
    throw new Error("Expected 192.168.1 from CIDR");
  }}
  if (ota.extractPrivateSubnetFromSdp("a=candidate:1 1 udp 2122260223 10.189.20.195 54321 typ host") !== "10.189.20") {{
    throw new Error("Expected 10.189.20 from SDP ICE candidate");
  }}
  if (ota.extractPrivateSubnetFromSdp("a=candidate:1 1 udp 2122260223 8.8.8.8 54321 typ srflx") !== "") {{
    throw new Error("Should ignore public IPv4 in SDP");
  }}
  if (typeof ota.fetchDisplayFrame !== "function" || typeof ota.sendDisplayKey !== "function") {{
    throw new Error("Missing WLAN display stream helpers on PylotOTA");
  }}
  if (typeof ota.execTtyCommand !== "function" || typeof ota.clearTtySession !== "function") {{
    throw new Error("Missing Wi-Fi TTY helpers on PylotOTA");
  }}
  console.log("OTA_JS_OK");
}})().catch((err) => {{ console.error(err); process.exit(1); }});
"""
    proc = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
    assert "OTA_JS_OK" in proc.stdout


def test_wifi_tty_exec_readonly_and_auth(tmp_path: Path) -> None:
    """Verify `POST /api/tty/exec` read-only access, USB-only guards, dev auth, and reboot."""
    _install_ota_mocks(ota_key="FleetSecret!99")
    app_store_mod = importlib.import_module("pylotos.app_store")
    app_store_mod.APPS_ROOT = str(tmp_path / "apps")
    ota_mod = importlib.import_module("pylotos.ota")
    lan_mod = importlib.import_module("pylotos.lan_ota")

    async def _scenario() -> None:
        reboots: list[bool] = []
        srv = lan_mod.LanOtaServer(
            shell=None,
            port=0,
            ota_manager=ota_mod.ota_mgr,
            reboot_fn=lambda: reboots.append(True),
        )
        await srv.start(host="127.0.0.1", port=0)
        try:
            # 1. Read-only commands succeed without X-Pylot-Token and keep ota_key masked
            for cmd, needle in (
                ("help", "PylotOS USB TTY Commands"),
                ("status", "M5Stack Cardputer ADV"),
                ("config", '"ota_key": "********"'),
                ("apps list", "/apps"),
                ("ota status", "running_slot"),
            ):
                st, _, raw = await _http_call(
                    srv.bound_port,
                    "POST",
                    "/api/tty/exec",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"cmd": cmd}).encode(),
                )
                assert st == 200, f"{cmd} returned {st}: {raw!r}"
                payload = json.loads(raw)
                assert payload["ok"] is True
                assert needle in payload["output"]
                assert "FleetSecret!99" not in payload["output"]

            # 2. USB-only commands return clear usb_only action without dropping server
            for cmd in ("repl", "screenshot", "stream on"):
                st, _, raw = await _http_call(
                    srv.bound_port,
                    "POST",
                    "/api/tty/exec",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"cmd": cmd}).encode(),
                )
                assert st == 200
                payload = json.loads(raw)
                assert payload["ok"] is False
                assert payload["action"] == "usb_only"

            # 3. Mutating commands require dev session token (401 + auth_required)
            for cmd in ("set brightness 70", "apps autostart off", "reboot"):
                st, _, raw = await _http_call(
                    srv.bound_port,
                    "POST",
                    "/api/tty/exec",
                    headers={"Content-Type": "application/json"},
                    body=json.dumps({"cmd": cmd}).encode(),
                )
                assert st == 401
                assert json.loads(raw)["auth_required"] is True

            # 4. Acquire 30-min Dev Session token via /api/apps/auth challenge-response
            _, _, info_raw = await _http_call(srv.bound_port, "GET", "/api/ota/info")
            nonce = json.loads(info_raw)["nonce"]
            digest = hashlib.sha256(
                f"{nonce}:FleetSecret!99:apps-session".encode()
            ).hexdigest()
            st_a, _, auth_raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/apps/auth",
                headers={"Content-Type": "application/json"},
                body=json.dumps({"nonce": nonce, "auth_digest": digest}).encode(),
            )
            assert st_a == 200
            token = json.loads(auth_raw)["token"]

            # 5. Authenticated mutating command (`set brightness 70`) succeeds
            st_s, _, set_raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/tty/exec",
                headers={
                    "Content-Type": "application/json",
                    "X-Pylot-Token": token,
                },
                body=json.dumps({"cmd": "set brightness 70"}).encode(),
            )
            assert st_s == 200
            assert "brightness = 70" in json.loads(set_raw)["output"]

            # 6. `key` blocked while confirmation dialog active
            srv._confirming = True
            st_k, _, _ = await _http_call(
                srv.bound_port,
                "POST",
                "/api/tty/exec",
                headers={
                    "Content-Type": "application/json",
                    "X-Pylot-Token": token,
                },
                body=json.dumps({"cmd": "key enter"}).encode(),
            )
            assert st_k == 403
            srv._confirming = False

            # 7. Authenticated `reboot` returns 200 + schedules reboot_fn
            st_r, _, reb_raw = await _http_call(
                srv.bound_port,
                "POST",
                "/api/tty/exec",
                headers={
                    "Content-Type": "application/json",
                    "X-Pylot-Token": token,
                },
                body=json.dumps({"cmd": "reboot"}).encode(),
            )
            assert st_r == 200
            reb_payload = json.loads(reb_raw)
            assert reb_payload["ok"] is True
            assert reb_payload["action"] == "reboot"
            assert reb_payload["rebooting"] is True
            await asyncio.sleep(0.5)
            assert len(reboots) == 1
        finally:
            await srv.stop()

    asyncio.run(_scenario())
