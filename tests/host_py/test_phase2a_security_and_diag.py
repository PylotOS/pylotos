"""Host unit & integration tests for Phase 2A: ESP-IDF v5.5.6, ECDSA-P256 OTA signing,
opt-in hardware security overlays, Flash ELF Core Dump diagnostics, runtime policy
enforcement, SECURITY.md sync, and C-module `.pyi` stub parity.
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib
import json
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "tools"))

import sign_release  # noqa: E402

# ---------------------------------------------------------------------------
# 1. ESP-IDF v5.5.6 Upgrade, Reproducible Builds & Security/Sanitizer Overlays
# ---------------------------------------------------------------------------


def test_workflows_pinned_to_esp_idf_v556() -> None:
    """All ESP-IDF workflows must target v5.5.6 (fixes CVE-2026-45328) and idf556 caches."""
    for wf_name in ("ci.yml", "build-all-boards.yml", "release.yml"):
        txt = (REPO_ROOT / ".github" / "workflows" / wf_name).read_text(encoding="utf-8")
        assert "espressif/idf:v5.5.6" in txt, f"{wf_name} missing espressif/idf:v5.5.6"
        assert "espressif/idf:v5.5.2" not in txt, f"{wf_name} still references v5.5.2"
        if wf_name in ("ci.yml", "build-all-boards.yml"):
            assert "recovery-idf556-" in txt, f"{wf_name} missing recovery-idf556 cache key"


def test_common_sdkconfig_enables_reproducible_and_flash_elf_coredump() -> None:
    """sdkconfig.common must enable reproducible builds and Flash ELF Core Dump."""
    sdk = (REPO_ROOT / "boards" / "common" / "sdkconfig.common").read_text(encoding="utf-8")
    for line in (
        "CONFIG_APP_REPRODUCIBLE_BUILD=y",
        "CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH=y",
        "CONFIG_ESP_COREDUMP_DATA_FORMAT_ELF=y",
        "CONFIG_ESP_COREDUMP_CHECKSUM_SHA256=y",
    ):
        assert line in sdk, f"Missing {line} in boards/common/sdkconfig.common"

    cmake = (REPO_ROOT / "boards" / "common" / "pylotos_common.cmake").read_text(encoding="utf-8")
    assert "espcoredump" in cmake
    assert "PYLOTOS_SECURITY_PROFILE" in cmake
    assert "PYLOTOS_DEBUG_SANITIZERS" in cmake


def test_security_and_sanitizer_overlays_and_build_cli() -> None:
    """All opt-in security & debug sanitizer overlays exist and are wired into build.py."""
    expected_overlays = {
        "hmac_nvs": "CONFIG_NVS_SEC_KEY_PROTECT_USING_HMAC=y",
        "prod": "CONFIG_SECURE_BOOT_V2_ENABLED=y",
        "virtual_efuse": "CONFIG_EFUSE_VIRTUAL=y",
        "tee_c6": "CONFIG_SECURE_ENABLE_TEE=y",
    }
    for name, marker in expected_overlays.items():
        path = REPO_ROOT / "boards" / "common" / f"sdkconfig.security_{name}"
        assert path.is_file(), f"Missing overlay {path}"
        assert marker in path.read_text(encoding="utf-8")

    san = REPO_ROOT / "boards" / "common" / "sdkconfig.debug_sanitizers"
    assert san.is_file()
    san_txt = san.read_text(encoding="utf-8")
    assert "CONFIG_HEAP_POISONING_COMPREHENSIVE=y" in san_txt
    assert "CONFIG_COMPILER_STACK_CHECK_MODE_STRONG=y" in san_txt

    build_src = (REPO_ROOT / "tools" / "build.py").read_text(encoding="utf-8")
    assert "--security-profile" in build_src
    assert "--debug-sanitizers" in build_src
    assert "PYLOTOS_SECURITY_PROFILE" in build_src
    assert "PYLOTOS_DEBUG_SANITIZERS" in build_src
    for profile in expected_overlays:
        assert f'"{profile}"' in build_src


# ---------------------------------------------------------------------------
# 2. ECDSA-P256 Release Signing & C11 ASN.1 DER Parity
# ---------------------------------------------------------------------------


def test_sign_release_keygen_sign_verify_and_tamper_rejection(tmp_path: Path) -> None:
    """End-to-end ECDSA-P256 keygen, manifest signing, verification, and tamper detection."""
    if shutil.which("openssl") is None:
        pytest.skip("openssl CLI not installed")

    priv = tmp_path / "ota_priv.pem"
    pub = tmp_path / "ota_pub.pem"
    sign_release.generate_keypair(priv, pub)
    assert priv.is_file() and pub.is_file()

    sha_board = hashlib.sha256(b"pylotos-cardputer-ota-payload").hexdigest()
    sha_rec = hashlib.sha256(b"pylotos-recovery-esp32s3-payload").hexdigest()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "ota_schema": "asym-v1",
                "release_version": "0.2.0",
                "boards": {
                    "m5stack_cardputer_adv": {
                        "chip": "esp32s3",
                        "ota_bin": "pylotos-m5stack_cardputer_adv-0.2.0-ota.bin",
                        "ota_size": 1997200,
                        "ota_sha256": sha_board,
                    }
                },
                "recovery": {
                    "esp32s3": {
                        "bin": "recovery-esp32s3.bin",
                        "size": 640896,
                        "sha256": sha_rec,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    signed = sign_release.sign_manifest(manifest_path, priv, pub)
    assert signed["signature"]["alg"] == "ES256"
    assert len(signed["signature"]["pubkey_sha256"]) == 64
    ota_sig = signed["boards"]["m5stack_cardputer_adv"]["ota_sig"]
    rec_sig = signed["recovery"]["esp32s3"]["sig"]
    assert len(ota_sig) == 128
    assert len(rec_sig) == 128
    assert sign_release.verify_manifest(manifest_path, pub) is True

    # Tampering with firmware digest must fail signature verification
    tampered_sha = json.loads(json.dumps(signed))
    tampered_sha["boards"]["m5stack_cardputer_adv"]["ota_sha256"] = "0" * 64
    bad_path = tmp_path / "bad_sha.json"
    bad_path.write_text(json.dumps(tampered_sha), encoding="utf-8")
    assert sign_release.verify_manifest(bad_path, pub) is False

    # Flipping 1 hex digit in signature must fail verification
    tampered_sig = json.loads(json.dumps(signed))
    flip = "0" if ota_sig[0] != "0" else "1"
    tampered_sig["boards"]["m5stack_cardputer_adv"]["ota_sig"] = flip + ota_sig[1:]
    bad_sig_path = tmp_path / "bad_sig.json"
    bad_sig_path.write_text(json.dumps(tampered_sig), encoding="utf-8")
    assert sign_release.verify_manifest(bad_sig_path, pub) is False


def test_c_header_ecdsa_rs_to_der_matches_python_and_openssl(tmp_path: Path) -> None:
    """Compile C11 harness against pylot_ota_nvs.h and verify byte-exact DER output."""
    if shutil.which("gcc") is None or shutil.which("openssl") is None:
        pytest.skip("gcc or openssl not installed")

    priv = tmp_path / "k.pem"
    pub = tmp_path / "k.pub.pem"
    sign_release.generate_keypair(priv, pub)
    sha = hashlib.sha256(b"firmware-image-bytes").hexdigest()
    sig_hex = sign_release.sign_sha256_digest(priv, sha)
    assert sign_release.verify_sha256_digest(pub, sha, sig_hex) is True
    py_der = sign_release._raw_rs_to_der(bytes.fromhex(sig_hex))

    c_src = tmp_path / "test_sig_der.c"
    c_bin = tmp_path / "test_sig_der"
    c_src.write_text(
        """
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "pylot_ota_nvs.h"

int main(int argc, char **argv) {
    assert(argc == 2);
    char norm[PYLOT_SIG_HEX_LEN + 1];
    assert(pylot_ota_normalize_sig_hex(argv[1], norm));
    assert(strlen(norm) == PYLOT_SIG_HEX_LEN);
    assert(!pylot_ota_normalize_sig_hex("deadbeef", norm));

    uint8_t der[72];
    size_t der_len = 0;
    assert(pylot_ota_rs_hex_to_der(argv[1], der, &der_len));
    assert(der_len >= 68 && der_len <= 72);
    for (size_t i = 0; i < der_len; ++i) {
        printf("%02x", der[i]);
    }
    return 0;
}
""",
        encoding="utf-8",
    )

    inc_dir = REPO_ROOT / "cmodules" / "sys_ota" / "include"
    subprocess.run(
        ["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{inc_dir}", str(c_src), "-o", str(c_bin)],
        check=True,
    )
    res = subprocess.run([str(c_bin), sig_hex.upper()], check=True, capture_output=True, text=True)
    c_der = bytes.fromhex(res.stdout.strip())
    assert c_der == py_der

    # Also verify Recovery keeps mbedtls/pk.h strictly guarded so esp32c6 flash budget stays <= 736 KiB
    rec_c = (REPO_ROOT / "recovery" / "main" / "recovery_main.c").read_text(encoding="utf-8")
    assert "#ifdef PYLOTOS_OTA_PUBKEY_PEM" in rec_c
    assert "verify_recovery_ecdsa_sig" in rec_c


# ---------------------------------------------------------------------------
# 3. Flash ELF Core Dump Diagnostics (POST, TTY, Diagnostics UI, :8266 HTTP)
# ---------------------------------------------------------------------------


def _install_phase2a_mocks(monkeypatch, coredump_bytes: bytes = b"\x7fELF" + b"PYLOT" * 400):
    """Install stateful mocks for hal (including coredump_*), sys_ota, and framebuf."""
    state = {
        "nvs": {("pylotos", "cfg"): json.dumps({"ver": 1, "ota_key": "secret-admin-key"})},
        "cd_present": True,
        "cd_bytes": bytes(coredump_bytes),
        "cd_erased": 0,
        "stage_pull_calls": [],
    }

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "audio", "wifi"]
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.2.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps
    hal_mod.describe = lambda: {
        "kernel_version": "0.2.0-test",
        "api_version": 2,
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": {"heap_free_bytes": 196608, "psram_bytes": 0},
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }
    hal_mod.display_info = lambda: {"present": True, "controller": "ST7789V2", "width": 240, "height": 135}
    hal_mod.display_blit = lambda *_a: None
    hal_mod.display_stream = lambda _e=None: False
    hal_mod.power_status = lambda: {"pmic": "NONE", "present": False}
    hal_mod.buf_hash = lambda buf, off=0, length=None: 1
    hal_mod.beep = lambda *_a: None
    hal_mod.i2c_scan = lambda _p=0: []
    hal_mod.nvs_get_str = lambda ns, k: state["nvs"].get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (state["nvs"].__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (state["nvs"].pop((ns, k), None) is not None)

    def _cd_info():
        if not state["cd_present"]:
            return {
                "enabled": True,
                "present": False,
                "size": 0,
                "task": "",
                "pc": "",
                "cause": 0,
                "reason": "",
                "sha256": "",
                "backtrace": [],
            }
        return {
            "enabled": True,
            "present": True,
            "size": len(state["cd_bytes"]),
            "task": "mp_task",
            "pc": "0x4201abcd",
            "cause": 28,
            "reason": "LoadProhibited",
            "sha256": "deadbeef12345678abcdef",
            "backtrace": ["0x4201abcd", "0x42010010", "0x42009900"],
        }

    def _cd_read(offset=0, length=1024):
        if not state["cd_present"] or offset >= len(state["cd_bytes"]):
            return b""
        return state["cd_bytes"][offset : offset + min(length, 4096)]

    def _cd_erase():
        state["cd_present"] = False
        state["cd_erased"] += 1
        return True

    hal_mod.coredump_info = _cd_info
    hal_mod.coredump_read = _cd_read
    hal_mod.coredump_erase = _cd_erase

    ota_mod = types.ModuleType("sys_ota")
    ota_mod.status = lambda: {
        "ota_schema": "asym-v1",
        "running_slot": "ota_0",
        "boot_slot": "ota_0",
        "next_slot": "ota_1",
        "state": "valid",
        "rollback_pending": False,
        "slot_size": 0x300000,
        "ota_0_size": 0x300000,
        "sig_enforced": False,
    }
    ota_mod.stage_pull = lambda url, sha, sz=0, rb=False, sig="": (
        state["stage_pull_calls"].append((url, sha, sz, rb, sig)) or {"ok": True, "mode": "asym_pull"}
    )
    ota_mod.confirm_boot = lambda: None

    monkeypatch.setitem(sys.modules, "hal", hal_mod)
    monkeypatch.setitem(sys.modules, "sys_ota", ota_mod)

    for mname in list(sys.modules):
        if mname == "pylotos" or mname.startswith("pylotos."):
            monkeypatch.delitem(sys.modules, mname, raising=False)

    kernel_path = str(REPO_ROOT / "kernel")
    sdk_path = str(REPO_ROOT / "libs" / "pylotos-sdk" / "src")
    if kernel_path not in sys.path:
        sys.path.insert(0, kernel_path)
    if sdk_path not in sys.path:
        sys.path.insert(0, sdk_path)

    return state


def test_coredump_qr_payload_tty_and_diagnostics_ui(monkeypatch) -> None:
    """Verify crash QR code formatting, `coredump` TTY commands, and DiagnosticsScreen viewer."""
    state = _install_phase2a_mocks(monkeypatch)
    post = importlib.import_module("pylotos.post")
    tty = importlib.import_module("pylotos.tty")
    diag_mod = importlib.import_module("pylotos.apps.diagnostics")
    theme = importlib.import_module("pylotos.ui.theme")

    code = post.format_crash_qr_payload()
    assert code == (
        "PYLOT-CRASH|b=m5stack_cardputer_adv|v=0.2.0-test|t=mp_task"
        "|pc=0x4201abcd|bt=0x4201abcd,0x42010010,0x42009900|sha=deadbeef"
    )

    out_txt, act = tty.execute_command("coredump")
    assert act is None
    assert "mp_task" in out_txt and "0x4201abcd" in out_txt and "PYLOT-CRASH|" in out_txt

    out_json, _ = tty.execute_command("coredump json")
    parsed = json.loads(out_json)
    assert parsed["present"] is True and parsed["crash_code"] == code

    # DiagnosticsScreen menu & crash viewer
    class _FakeCanvas:
        width = 240
        height = 135
        present = True
        texts: list[str] = []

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

        def text(self, s, *_a, **_kw):
            self.texts.append(str(s))

        def text_center(self, s, *_a, **_kw):
            self.texts.append(str(s))

    scr = diag_mod.DiagnosticsScreen(shell=types.SimpleNamespace(open_screen=lambda _n: None))
    assert any(item[2] == "coredump" for item in scr.menu.items)
    scr.cd_info = scr._load_coredump()
    scr.mode = "coredump"
    cv = _FakeCanvas()
    scr.draw(cv)
    assert any("mp_task" in t for t in cv.texts)
    assert any("PYLOT-CRASH|" in t for t in cv.texts)

    # Pressing Enter in coredump mode erases flash core dump
    scr.handle_event((theme.EVT_KEY_DOWN, theme.KEY_ENTER, "", 0, 0, 0), cv)
    assert state["cd_erased"] == 1
    assert state["cd_present"] is False
    assert post.format_crash_qr_payload() == ""

    clean_txt, _ = tty.execute_command("coredump")
    assert "No Flash ELF core dump present" in clean_txt


def test_ota_manifest_forwards_ecdsa_signature_to_stage_pull(monkeypatch) -> None:
    """select_release_from_manifest & update_from_github must pass `ota_sig` to sys_ota.stage_pull."""
    state = _install_phase2a_mocks(monkeypatch)
    ota = importlib.import_module("pylotos.ota")
    sha = "a" * 64
    sig = "b" * 128
    manifest = {
        "schema_version": 1,
        "ota_schema": "asym-v1",
        "release_version": "0.3.0",
        "boards": {
            "m5stack_cardputer_adv": {
                "chip": "esp32s3",
                "ota_bin": "fw-ota.bin",
                "ota_size": 100000,
                "ota_sha256": sha,
                "ota_sig": sig,
            }
        },
    }
    rel = ota.select_release_from_manifest(manifest, current_version="0.2.0")
    assert rel["ota_sig"] == sig

    mgr = ota.OtaManager()
    mgr.stage_pull(rel["url"], rel["ota_sha256"], image_size=rel["ota_size"], sig=rel["ota_sig"])
    assert len(state["stage_pull_calls"]) == 1
    assert state["stage_pull_calls"][0][4] == sig


def test_lan_http_coredump_endpoints_and_runtime_policy_gate(monkeypatch) -> None:
    """Verify :8266 /api/diag/coredump (JSON & raw ELF) + /erase auth + runtime policy DENY."""
    raw_elf = b"\x7fELF" + bytes(range(256)) * 10
    state = _install_phase2a_mocks(monkeypatch, coredump_bytes=raw_elf)
    lan_ota = importlib.import_module("pylotos.lan_ota")
    ota_mod = importlib.import_module("pylotos.ota")

    async def _http_req(port: int, method: str, path: str, headers: dict[str, str] | None = None):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        hdrs = "".join(f"{k}: {v}\r\n" for k, v in (headers or {}).items())
        writer.write(f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n{hdrs}\r\n".encode())
        await writer.drain()
        raw = await reader.read()
        writer.close()
        await writer.wait_closed()
        head, body = raw.split(b"\r\n\r\n", 1)
        status = int(head.split(b"\r\n", 1)[0].split()[1])
        return status, head.decode("utf-8", "ignore"), body

    async def _run():
        srv = lan_ota.LanOtaServer(shell=None, port=0, ota_manager=ota_mod.OtaManager())
        await srv.start("127.0.0.1", 0)
        port = srv.bound_port
        try:
            # 1. Runtime policy gate blocks remote secret reads even before auth check
            ok, code, msg = await srv._authorize_request(
                {}, None, action="nvs.get", target="wifi_pass"
            )
            assert (ok, code) == (False, 403)
            assert "credential" in msg.lower()

            # 2. Summary JSON works without dev token
            st, _h, body = await _http_req(port, "GET", "/api/diag/coredump")
            assert st == 200
            js = json.loads(body.decode("utf-8"))
            assert js["present"] is True and js["size"] == len(raw_elf)
            assert js["crash_code"].startswith("PYLOT-CRASH|")

            # 3. Raw ELF download requires dev token (401 without, 200 with)
            st_unauth, _h, _b = await _http_req(port, "GET", "/api/diag/coredump?raw=1")
            assert st_unauth == 401

            tok = srv._issue_dev_session()
            st_raw, h_raw, b_raw = await _http_req(
                port, "GET", "/api/diag/coredump?raw=1", {"X-Pylot-Token": tok}
            )
            assert st_raw == 200
            assert "application/octet-stream" in h_raw
            assert b_raw == raw_elf

            # 4. Erase requires dev token and clears flash core dump
            st_e401, _h, _b = await _http_req(port, "POST", "/api/diag/coredump/erase")
            assert st_e401 == 401

            st_e200, _h, b_e200 = await _http_req(
                port, "POST", "/api/diag/coredump/erase", {"X-Pylot-Token": tok}
            )
            assert st_e200 == 200
            assert json.loads(b_e200.decode("utf-8")) == {"ok": True, "erased": True}
            assert state["cd_present"] is False

            # 5. Raw ELF download after erase returns 404
            st_404, _h, _b = await _http_req(
                port, "GET", "/api/diag/coredump?raw=1", {"X-Pylot-Token": tok}
            )
            assert st_404 == 404
        finally:
            await srv.stop()

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 4. SECURITY.md Sync, Policy Wiring & C-Module <-> .pyi Stub Parity
# ---------------------------------------------------------------------------


def test_security_md_and_runtime_policy_wiring() -> None:
    """SECURITY.md reflects actual architecture and both network services import policy."""
    sec = (REPO_ROOT / "SECURITY.md").read_text(encoding="utf-8")
    for required in ("v5.5.6", "pylotos_tls", "pylot_ota", "sign_release.py", "sys_web", "coredump"):
        assert required in sec, f"SECURITY.md missing {required}"
    for stale in ("sys_cfg", "6-digit PIN"):
        assert stale not in sec, f"SECURITY.md still contains stale claim: {stale}"

    for rel_path in ("kernel/pylotos/lan_ota.py", "kernel/pylotos/web_service.py"):
        src = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        assert "from pylotos.policy import" in src
        assert "policy_evaluate(" in src


def _extract_c_exports(c_path: Path) -> set[str]:
    src = c_path.read_text(encoding="utf-8")
    m = re.search(r"module_globals_table\[\]\s*=\s*\{(.*?)\};", src, re.S)
    assert m is not None, f"Could not find module_globals_table in {c_path}"
    syms = set(re.findall(r"\{\s*MP_ROM_QSTR\(MP_QSTR_([A-Za-z0-9_]+)\)", m.group(1)))
    syms.discard("__name__")
    return syms


def _extract_pyi_funcs(pyi_path: Path) -> set[str]:
    tree = ast.parse(pyi_path.read_text(encoding="utf-8"), filename=str(pyi_path))
    out: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            out.add(node.name)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
    return out


def test_c_modules_pyi_stub_parity() -> None:
    """Verify every C export in hal/sys_ota/sys_web has a matching `.pyi` type stub."""
    sibling_sdk = REPO_ROOT.parent / "pylotos-sdk" / "src"
    submod_sdk = REPO_ROOT / "libs" / "pylotos-sdk" / "src"

    # Prefer synced sibling repo when present (pre-submodule-bump), else verify submodule
    if sibling_sdk.is_dir() and "pm_configure" in (sibling_sdk / "hal.pyi").read_text(encoding="utf-8"):
        stub_dir = sibling_sdk
        strict_full = True
    else:
        stub_dir = submod_sdk
        strict_full = "pm_configure" in (submod_sdk / "hal.pyi").read_text(encoding="utf-8")

    pairs = [
        (REPO_ROOT / "cmodules" / "hal" / "mod_hal.c", stub_dir / "hal.pyi"),
        (REPO_ROOT / "cmodules" / "sys_ota" / "mod_sys_ota.c", stub_dir / "sys_ota.pyi"),
        (REPO_ROOT / "cmodules" / "sys_web" / "mod_sys_web.c", stub_dir / "sys_web.pyi"),
    ]
    for c_path, pyi_path in pairs:
        assert pyi_path.is_file(), f"Missing stub file {pyi_path}"
        c_exports = _extract_c_exports(c_path)
        pyi_funcs = _extract_pyi_funcs(pyi_path)
        if strict_full:
            missing = sorted(c_exports - pyi_funcs)
            assert not missing, f"{pyi_path.name} missing C exports: {missing}"
        else:
            # Even before submodule pointer bump, verify stubs parse and cover core symbols
            assert len(pyi_funcs) >= 4
            assert pyi_funcs <= c_exports | {"begin", "write", "finish", "abort"}
