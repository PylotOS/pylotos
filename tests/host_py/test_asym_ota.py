"""Host C, Python, and JS unit tests for Unified Asymmetric Recovery-OTA (`asym-v1`)."""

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
from build import parse_partition_table, verify_full_bin_slots
from gen_manifest import generate_manifest, write_checksums

REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_app_image(size: int = 4096) -> bytes:
    buf = bytearray(size)
    buf[0] = 0xE9
    struct.pack_into("<I", buf, 32, 0xABCD5432)
    for i in range(64, size):
        buf[i] = (i * 31 + 7) & 0xFF
    return bytes(buf)


def test_c_pylot_ota_nvs_header_with_gcc(tmp_path: Path) -> None:
    """Compile and execute a strict C11 unit test harness against `pylot_ota_nvs.h`."""
    gcc = shutil.which("gcc")
    if not gcc:
        pytest.skip("gcc not installed")

    c_src = tmp_path / "test_ota_nvs.c"
    c_bin = tmp_path / "test_ota_nvs"
    c_src.write_text(
        r"""
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "pylot_ota_nvs.h"

int main(void) {
    /* 1. State names */
    assert(strcmp(pylot_ota_state_name(PYLOT_OTA_IDLE), "idle") == 0);
    assert(strcmp(pylot_ota_state_name(PYLOT_OTA_PULL_PENDING), "pull_pending") == 0);
    assert(strcmp(pylot_ota_state_name(PYLOT_OTA_PUSH_PENDING), "push_pending") == 0);
    assert(strcmp(pylot_ota_state_name(PYLOT_OTA_VERIFYING), "verifying") == 0);
    assert(strcmp(pylot_ota_state_name(PYLOT_OTA_FALLBACK_LKG), "fallback_lkg") == 0);
    assert(strcmp(pylot_ota_state_name(PYLOT_OTA_RECOVERY_FATAL), "recovery_fatal") == 0);

    /* 2. SHA-256 hex validation & constant-time compare */
    char norm[65];
    assert(pylot_ota_normalize_sha256_hex(
        "ABCDEF0123456789abcdef0123456789ABCDEF0123456789abcdef0123456789", norm));
    assert(pylot_ota_const_time_eq(
        norm, "abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789"));
    assert(!pylot_ota_normalize_sha256_hex("short", norm));
    assert(!pylot_ota_normalize_sha256_hex(
        "zzzzzz0123456789abcdef0123456789abcdef0123456789abcdef0123456789", norm));
    assert(!pylot_ota_const_time_eq("abc", "abd"));
    assert(!pylot_ota_const_time_eq("", ""));

    /* 3. ESP-IDF app header validation (0xE9 + 0xABCD5432) */
    uint8_t img[64] = {0};
    img[0] = 0xE9;
    img[32] = 0x32;
    img[33] = 0x54;
    img[34] = 0xCD;
    img[35] = 0xAB;
    assert(pylot_ota_validate_app_header(img, sizeof(img)));
    img[32] = 0x00;
    assert(!pylot_ota_validate_app_header(img, sizeof(img)));
    assert(!pylot_ota_validate_app_header(img, 16));

    /* 4. Zero-alloc JSON string extractor (including escaped quotes & spoof guard) */
    const char *cfg_json =
        "{\"ver\":1,\"note\":\"\\\"wifi_ssid\\\":\\\"spoof\\\"\",\"wifi_ssid\":\"PylotLab\","
        "\"wifi_pass\":\"s3cr\\\"et\\\\1\",\"ip_mode\":\"static\",\"ip_addr\":\"10.0.0.42\"}";
    char out[65];
    assert(pylot_ota_json_extract_str(cfg_json, "wifi_ssid", out, sizeof(out)));
    assert(strcmp(out, "PylotLab") == 0);
    assert(pylot_ota_json_extract_str(cfg_json, "wifi_pass", out, sizeof(out)));
    assert(strcmp(out, "s3cr\"et\\1") == 0);
    assert(pylot_ota_json_extract_str(cfg_json, "ip_mode", out, sizeof(out)));
    assert(strcmp(out, "static") == 0);
    assert(!pylot_ota_json_extract_str(cfg_json, "missing_key", out, sizeof(out)));

    /* 5. Strict dotted-quad IPv4 parser */
    uint8_t ip4[4] = {0};
    assert(pylot_ota_parse_ipv4("192.168.10.254", ip4));
    assert(ip4[0] == 192 && ip4[1] == 168 && ip4[2] == 10 && ip4[3] == 254);
    assert(!pylot_ota_parse_ipv4("256.1.1.1", ip4));
    assert(!pylot_ota_parse_ipv4("10.0.0", ip4));
    assert(!pylot_ota_parse_ipv4("10.0.0.1.2", ip4));

    puts("pylot_ota_nvs_ok");
    return 0;
}
""",
        encoding="utf-8",
    )

    inc_dir = REPO_ROOT / "cmodules" / "sys_ota" / "include"
    subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{inc_dir}", str(c_src), "-o", str(c_bin)],
        check=True,
    )
    res = subprocess.run([str(c_bin)], check=True, capture_output=True, text=True)
    assert "pylot_ota_nvs_ok" in res.stdout


@pytest.mark.parametrize(
    "csv_name,flash_offset",
    [
        ("partitions_4MiB_asym_ota.csv", 0x0),
        ("partitions_4MiB_asym_ota.csv", 0x1000),
        ("partitions_8MiB_asym_ota.csv", 0x0),
        ("partitions_16MiB_asym_ota.csv", 0x1000),
    ],
)
def test_verify_full_bin_slots_all_flash_sizes(
    tmp_path: Path, csv_name: str, flash_offset: int
) -> None:
    """Verify `tools/build.py` dynamic CSV slot validation catches missing Recovery or App magic."""
    parts = parse_partition_table(REPO_ROOT / "partitions" / csv_name)
    ota0_off = int(parts["ota_0"]["offset"])
    ota1_off = int(parts["ota_1"]["offset"])

    app_hdr = _make_app_image(64)
    rec_hdr = _make_app_image(64)
    full_size = (ota1_off - flash_offset) + 128
    buf = bytearray(b"\xff" * full_size)
    buf[ota0_off - flash_offset : ota0_off - flash_offset + 64] = app_hdr
    buf[ota1_off - flash_offset : ota1_off - flash_offset + 64] = rec_hdr

    full_path = tmp_path / "test-full.bin"
    full_path.write_bytes(bytes(buf))
    verify_full_bin_slots(full_path, flash_offset, ota0_off, ota1_off)

    # Corrupt `ota_1` magic -> must raise ValueError
    buf[ota1_off - flash_offset] = 0x00
    full_path.write_bytes(bytes(buf))
    with pytest.raises(ValueError, match="ota_1"):
        verify_full_bin_slots(full_path, flash_offset, ota0_off, ota1_off)


def test_asym_manifest_and_recovery_checksums(tmp_path: Path) -> None:
    """Verify `gen_manifest.py` emits `ota_schema: asym-v1`, `min_ota0_size`, and 4-SoC recovery."""
    bdir = tmp_path / "m5stack_cardputer_adv"
    bdir.mkdir()
    (bdir / "artifact.json").write_text(
        json.dumps(
            {
                "board_id": "m5stack_cardputer_adv",
                "chip": "esp32s3",
                "version": "0.2.0",
                "ota_schema": "asym-v1",
                "min_kernel_version": "0.2.0",
                "min_ota0_size": 0x320000,
                "ota_bin": "pylotos-m5stack_cardputer_adv-0.2.0-ota.bin",
                "ota_size": 1950000,
                "ota_sha256": "1" * 64,
                "full_bin": "pylotos-m5stack_cardputer_adv-0.2.0-full.bin",
                "full_size": 2800000,
                "full_sha256": "2" * 64,
            }
        ),
        encoding="utf-8",
    )
    rdir = tmp_path / "recovery"
    rdir.mkdir()
    for idx, chip in enumerate(("esp32", "esp32s3", "esp32c3", "esp32c6"), start=3):
        (rdir / f"recovery-{chip}.json").write_text(
            json.dumps(
                {
                    "chip": chip,
                    "version": "0.2.0",
                    "bin": f"recovery-{chip}.bin",
                    "size": 520000 + idx * 1000,
                    "sha256": str(idx) * 64,
                }
            ),
            encoding="utf-8",
        )

    manifest = generate_manifest(tmp_path, "v0.2.0", channel="stable")
    assert manifest["ota_schema"] == "asym-v1"
    assert manifest["boards"]["m5stack_cardputer_adv"]["min_ota0_size"] == 0x320000
    assert set(manifest["recovery"].keys()) == {"esp32", "esp32s3", "esp32c3", "esp32c6"}

    sums = tmp_path / "SHA256SUMS.txt"
    write_checksums(manifest, sums)
    text = sums.read_text(encoding="utf-8")
    assert "recovery-esp32s3.bin" in text
    assert "pylotos-m5stack_cardputer_adv-0.2.0-ota.bin" in text


def _install_asym_mocks(
    ota_key: str = "fleet-secret",
    rollback_pending: bool = True,
    heap_free: int = 196608,
    boot_fails_start: int = 0,
):
    nvs_store: dict[tuple[str, str], str] = {
        ("pylotos", "cfg"): json.dumps(
            {
                "ver": 1,
                "wifi_ssid": "LabWiFi",
                "wifi_pass": "secret123",
                "ota_key": ota_key,
                "admin_pass": ota_key,
            }
        )
    }
    state: dict[str, object] = {
        "confirmed": 0,
        "staged_push": [],
        "staged_pull": [],
        "recovery_updates": [],
        "boot_fails": boot_fails_start,
        "boot_fail_cleared": 0,
        "rollback_pending": rollback_pending,
        "ota_state": "verifying" if rollback_pending else "idle",
        "reboots": 0,
    }

    hal_mod = types.ModuleType("hal")
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.2.0",
        "caps": ["display", "keyboard", "wifi"],
    }
    hal_mod.has_cap = lambda c: c in ("display", "keyboard", "wifi")
    hal_mod.describe = lambda: {
        "kernel_version": "0.2.0",
        "api_version": 3,
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": ["display", "keyboard", "wifi"],
        "memory": {"heap_free_bytes": heap_free, "psram_bytes": 0},
        "ota": {
            "running_slot": "ota_0",
            "rollback_pending": bool(state["rollback_pending"]),
            "ota_schema": "asym-v1",
        },
    }
    hal_mod.display_info = lambda: {
        "present": True,
        "controller": "ST7789V2",
        "width": 240,
        "height": 135,
    }
    hal_mod.display_blit = lambda *_a: None
    hal_mod.display_backlight = lambda *_a: None
    hal_mod.boot_btn_pressed = lambda: False
    hal_mod.input_poll = lambda: None
    hal_mod.power_status = lambda: {"pmic": "ADC", "present": False}
    hal_mod.i2c_scan = lambda _p=0: [0x18, 0x34, 0x68]
    hal_mod.bus_info = lambda: {"i2c": [], "grove": {"present": False}}
    hal_mod.buf_hash = lambda buf, off=0, length=None: sum(
        memoryview(buf)[off : off + (length or len(buf) - off)]
    )
    hal_mod.beep = lambda *_a: None
    hal_mod.nvs_get_str = lambda ns, k: nvs_store.get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (nvs_store.__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (nvs_store.pop((ns, k), None) is not None)

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "running_slot": "ota_0",
        "boot_slot": "ota_0",
        "next_slot": "ota_0",
        "state": "pending_verify" if state["rollback_pending"] else "valid",
        "rollback_pending": bool(state["rollback_pending"]),
        "slot_size": 0x320000,
        "ota_schema": "asym-v1",
        "ota_state": state["ota_state"],
        "ota_0_size": 0x320000,
        "ota_1_size": 0xC0000,
        "recovery_present": True,
        "boot_fails": state["boot_fails"],
        "last_err": 0,
        "lkg_url": "",
    }

    def _confirm():
        state["confirmed"] = int(state["confirmed"]) + 1
        state["rollback_pending"] = False
        state["ota_state"] = "idle"
        return True

    def _boot_fail_inc():
        state["boot_fails"] = int(state["boot_fails"]) + 1
        return state["boot_fails"]

    def _boot_fail_clear():
        state["boot_fails"] = 0
        state["boot_fail_cleared"] = int(state["boot_fail_cleared"]) + 1

    def _stage_push(sha, tok, size=0, port=8266, reboot=False):
        state["staged_push"].append((sha, tok, size, port, reboot))
        return {"staged": True, "mode": "asym_push", "port": port, "ota_0_size": 0x320000}

    def _stage_pull(url, sha, size=0, reboot=False):
        state["staged_pull"].append((url, sha, size, reboot))
        return {"staged": True, "mode": "asym_pull", "target_slot": "ota_0", "ota_0_size": 0x320000}

    def _update_recovery(url, sha):
        state["recovery_updates"].append((url, sha))
        return sha.lower()

    ota_mod.confirm_boot = _confirm
    ota_mod.boot_fail_inc = _boot_fail_inc
    ota_mod.boot_fail_clear = _boot_fail_clear
    ota_mod.stage_push = _stage_push
    ota_mod.stage_pull = _stage_pull
    ota_mod.update_recovery = _update_recovery

    fb_mod = types.ModuleType("framebuf")
    fb_mod.RGB565 = 1

    class DummyFB:
        def __init__(self, buf, w, h, _fmt):
            self.buf, self.w, self.h = buf, w, h

        def fill(self, *_a):
            pass

        def fill_rect(self, *_a):
            pass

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
    for m in [k for k in list(sys.modules) if k == "pylotos" or k.startswith("pylotos.")]:
        sys.modules.pop(m, None)
    return state


def test_health_gated_boot_confirm_and_safe_mode() -> None:
    """Confirm POST Stage 1 does NOT confirm early, unhealthy boots don't confirm, and Safe Mode guards boot_app."""
    # 1. Low heap (< 32 KB) -> POST health_ok=False -> safe_boot_check refuses to confirm
    st_bad = _install_asym_mocks(rollback_pending=True, heap_free=8192)
    pylotos = importlib.import_module("pylotos")
    post = importlib.import_module("pylotos.post")
    rep_bad = post.run_checks(trigger_wifi=False)
    assert rep_bad["health_ok"] is False
    assert st_bad["confirmed"] == 0
    assert pylotos.safe_boot_check(health_ok=rep_bad["health_ok"]) is False
    assert st_bad["confirmed"] == 0

    # 2. Healthy boot -> POST still does NOT confirm in Stage 1; explicit health-gated confirm succeeds
    st_ok = _install_asym_mocks(rollback_pending=True, heap_free=196608, boot_fails_start=2)
    pylotos = importlib.import_module("pylotos")
    post = importlib.import_module("pylotos.post")
    os_mod = importlib.import_module("pylotos.os")
    rep_ok = post.run_checks(trigger_wifi=False)
    assert rep_ok["health_ok"] is True
    assert st_ok["confirmed"] == 0  # Deferred until after POST + shell first tick!

    # Run 1 tick of PylotOSShell.run_async() with boot_fails_start=2 -> increments to 3 -> Safe Mode!
    shell = os_mod.PylotOSShell()
    shell._post_health_ok = rep_ok["health_ok"]
    started_apps: list[str] = []

    async def _fake_start_app(name, rollback_guard_ms=0):
        started_apps.append(name)

    shell.start_app_async = _fake_start_app  # type: ignore[method-assign]
    os_mod.cfg.set("boot_mode", "app")
    os_mod.cfg.set("boot_app", "broken_loop.py")

    orig_poll = shell.tty.poll_once

    def _stop_after_first_tick():
        shell.running = False
        return orig_poll()

    shell.tty.poll_once = _stop_after_first_tick  # type: ignore[method-assign]
    asyncio.run(shell.run_async())

    assert shell.safe_mode is True
    assert started_apps == []  # Safe Mode blocked broken_loop.py!
    assert st_ok["confirmed"] == 1  # Health-gated boot confirmation ran after first frame!


def test_asym_push_pull_admin_stage_and_recovery_update() -> None:
    """Verify hybrid asym_push, asym_pull, Core 0 /api/admin/ota/stage, and update_recovery."""
    st = _install_asym_mocks(ota_key="fleet-key", rollback_pending=False)
    ota = importlib.import_module("pylotos.ota")
    lan_ota = importlib.import_module("pylotos.lan_ota")

    img = _make_app_image(4096)
    img_sha = hashlib.sha256(img).hexdigest()

    # Recovery self-update (ota_1 only, no reboot)
    got_rec = ota.ota_mgr.update_recovery(
        "https://github.com/PylotOS/pylotos/releases/download/v0.2.0/recovery-esp32s3.bin",
        "a" * 64,
    )
    assert got_rec == "a" * 64
    assert len(st["recovery_updates"]) == 1

    async def _scenario():
        reboots: list[int] = []
        srv = lan_ota.LanOtaServer(port=0, reboot_fn=lambda: reboots.append(1))
        await srv.start("127.0.0.1", 0)
        port = srv.bound_port
        try:
            async def _req(method: str, path: str, hdrs=None, body: bytes = b""):
                r, w = await asyncio.open_connection("127.0.0.1", port)
                all_hdrs = {"Host": f"127.0.0.1:{port}", "Connection": "close"}
                if body:
                    all_hdrs["Content-Length"] = str(len(body))
                if hdrs:
                    all_hdrs.update(hdrs)
                head = f"{method} {path} HTTP/1.1\r\n" + "".join(
                    f"{k}: {v}\r\n" for k, v in all_hdrs.items()
                ) + "\r\n"
                w.write(head.encode() + body)
                await w.drain()
                st_line = (await r.readline()).decode().strip()
                code = int(st_line.split()[1])
                rh: dict[str, str] = {}
                while True:
                    ln = await r.readline()
                    if not ln or ln in (b"\r\n", b"\n"):
                        break
                    k, v = ln.decode().split(":", 1)
                    rh[k.strip().lower()] = v.strip()
                clen = int(rh.get("content-length", "0"))
                rb = await r.readexactly(clen) if clen > 0 else await r.read()
                w.close()
                await w.wait_closed()
                return code, json.loads(rb.decode())

            # 1. GET /api/ota/info -> nonce + asym-v1 metadata
            code, info = await _req("GET", "/api/ota/info")
            assert code == 200
            assert info["ota"]["ota_schema"] == "asym-v1"
            nonce = info["nonce"]

            # 2. POST /api/ota/prepare (mode=push) -> stages Recovery asym_push & reboots
            dig = ota.sha256_hex(f"{nonce}:fleet-key:{img_sha}")
            code, prep = await _req(
                "POST",
                "/api/ota/prepare",
                {"Content-Type": "application/json"},
                json.dumps(
                    {
                        "mode": "push",
                        "board_id": "m5stack_cardputer_adv",
                        "size": len(img),
                        "sha256": img_sha,
                        "nonce": nonce,
                        "auth_digest": dig,
                    }
                ).encode(),
            )
            assert code == 200
            assert prep["authorized"] is True
            assert prep["mode"] == "asym_push"
            assert prep["push_port"] == port
            assert len(st["staged_push"]) == 1

            # 3. Reset busy and test asym_pull staging
            ota.ota_mgr.busy = False
            ota.ota_mgr.stage = "idle"
            _, info2 = await _req("GET", "/api/ota/info")
            n2 = info2["nonce"]
            url = "https://github.com/PylotOS/pylotos/releases/download/v0.2.0/app-ota.bin"
            dig2 = ota.sha256_hex(f"{n2}:fleet-key:{img_sha}")
            code, prep2 = await _req(
                "POST",
                "/api/ota/prepare",
                {"Content-Type": "application/json"},
                json.dumps(
                    {
                        "mode": "pull",
                        "board_id": "m5stack_cardputer_adv",
                        "size": len(img),
                        "sha256": img_sha,
                        "url": url,
                        "nonce": n2,
                        "auth_digest": dig2,
                    }
                ).encode(),
            )
            assert code == 200
            assert prep2["mode"] == "asym_pull"

            code, pull_res = await _req(
                "POST",
                "/api/ota/pull",
                {"Content-Type": "application/json", "X-Pylot-Token": prep2["token"]},
                json.dumps({"url": url, "sha256": img_sha, "size": len(img)}).encode(),
            )
            assert code == 200
            assert pull_res["mode"] == "asym_pull"
            assert pull_res["rebooting"] is True
            assert len(st["staged_pull"]) == 1
        finally:
            await srv.stop()

    asyncio.run(_scenario())


def test_ota_lan_js_asym_push_flow_in_node() -> None:
    """Verify `website/ota_lan.js` exports `waitForRecoveryReady` and handles `asym_push`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed")

    js_path = REPO_ROOT / "website" / "ota_lan.js"
    script = f"""
const ota = require({json.dumps(str(js_path))});
if (typeof ota.waitForRecoveryReady !== "function") {{
  throw new Error("waitForRecoveryReady missing");
}}
const img = new Uint8Array(4096);
img[0] = 0xE9;
new DataView(img.buffer).setUint32(32, 0xABCD5432, true);
const val = ota.validateOtaAppImage(img);
if (!val.ok) throw new Error("valid image rejected: " + val.error);
console.log("js_asym_ok");
"""
    res = subprocess.run([node, "-e", script], check=True, capture_output=True, text=True)
    assert "js_asym_ok" in res.stdout


def test_recovery_main_task_stack_safety() -> None:
    """Guard against main_task 3.5 KiB stack overflow in `ota_1` Recovery under `-Os`."""
    sdkcfg = (REPO_ROOT / "recovery" / "sdkconfig.defaults").read_text(encoding="utf-8")
    assert "CONFIG_ESP_MAIN_TASK_STACK_SIZE=8192" in sdkcfg

    rec_c = (REPO_ROOT / "recovery" / "main" / "recovery_main.c").read_text(encoding="utf-8")
    assert "static recovery_cfg_t rc;" in rec_c
    assert "char pbody[1537];" not in rec_c
    assert "static __attribute__((noinline)) push_result_t run_push_receiver(" in rec_c
    assert "static __attribute__((noinline)) esp_err_t run_pull_ota(" in rec_c
    assert "static __attribute__((noinline)) bool connect_wifi(" in rec_c
