"""Host unit tests for CalVer (YYYY.M.P), root VERSION, and channel manifests."""

from __future__ import annotations

import hashlib
import http.server
import json
import shutil
import struct
import subprocess
import sys
import threading
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import calver  # noqa: E402
import gen_channel_manifest  # noqa: E402
import local_build  # noqa: E402
import ota_push  # noqa: E402
import provision  # noqa: E402


def test_calver_parsing_and_numeric_ordering() -> None:
    # No leading zero in month; numeric comparison prevents "2026.9.0" > "2026.12.0"
    assert calver.is_newer_calver("2026.12.0", "2026.9.0")
    assert not calver.is_newer_calver("2026.9.0", "2026.12.0")

    ordered = [
        "0.1.0-ci.155.2093b05",
        "2026.12.0.dev20261125",
        "2026.12.0.dev20261206",
        "2026.12.0b0",
        "2026.12.0b1",
        "2026.12.0",
        "2026.12.1",
        "2027.1.0.dev20261206",
        "2027.1.0b0",
        "2027.1.0",
    ]
    for i in range(len(ordered) - 1):
        assert calver.compare_versions(ordered[i], ordered[i + 1]) == -1, (
            f"Expected {ordered[i]} < {ordered[i + 1]}"
        )
        assert calver.is_newer_calver(ordered[i + 1], ordered[i])

    # Reject leading zero in month and leading 'v' in strict mode
    with pytest.raises(ValueError):
        calver.parse_calver("2026.01.0", allow_legacy=False)
    with pytest.raises(ValueError):
        calver.parse_calver("v2026.12.0", allow_legacy=False)


def test_project_ver_31_char_limit_and_repo_version() -> None:
    assert calver.validate_project_ver("2027.12.0.dev20261206+b0c5717") == "2027.12.0.dev20261206+b0c5717"
    with pytest.raises(ValueError):
        calver.validate_project_ver("2027.12.0.dev20261206+0123456789abcdef")

    ver = calver.read_repo_version(REPO_ROOT, utc_now=datetime(2026, 12, 6, tzinfo=UTC))
    assert ver.endswith(".dev20261206")
    assert len(ver) <= calver.PROJECT_VER_MAX_LEN
    assert calver.channel_from_version(ver) == "devel"


def test_channel_normalization() -> None:
    assert calver.normalize_channel("stable") == "stable"
    assert calver.normalize_channel("beta") == "beta"
    assert calver.normalize_channel("devel") == "devel"
    assert calver.normalize_channel("dev") == "devel"
    with pytest.raises(ValueError):
        calver.normalize_channel("nightly")


def test_generate_channel_manifest_rfc_schema(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    (dist / "recovery").mkdir(parents=True)
    (dist / "m5stack_cardputer_adv").mkdir(parents=True)

    (dist / "recovery" / "recovery-esp32s3.json").write_text(
        json.dumps({"chip": "esp32s3", "bin": "recovery-esp32s3.bin", "sha256": "a" * 64, "size": 624000}),
        encoding="utf-8",
    )
    (dist / "m5stack_cardputer_adv" / "artifact.json").write_text(
        json.dumps(
            {
                "board_id": "m5stack_cardputer_adv",
                "chip": "esp32s3",
                "ota_bin": "pylotos-m5stack_cardputer_adv-2026.12.0-ota.bin",
                "ota_size": 1785420,
                "ota_sha256": "b" * 64,
                "full_bin": "pylotos-m5stack_cardputer_adv-2026.12.0-full.bin",
                "full_size": 4032000,
                "full_sha256": "c" * 64,
                "ota0_size": 3276800,
            }
        ),
        encoding="utf-8",
    )

    m = gen_channel_manifest.generate_channel_manifest(
        dist,
        channel="stable",
        version="2026.12.0",
        commit="b0c5717",
        published_at="2026-12-06T20:00:00Z",
    )
    assert m["channel"] == "stable"
    assert m["version"] == "2026.12.0"
    assert m["commit"] == "b0c5717"
    assert m["ota_schema"] == "asym-v1"
    assert m["recovery"]["esp32s3"]["url"].endswith("/releases/download/2026.12.0/recovery-esp32s3.bin")
    b = m["boards"]["m5stack_cardputer_adv"]
    assert b["mcu"] == "esp32s3"
    assert b["min_ota0_size"] == 3276800
    assert b["size"] == 1785420
    assert b["sha256"] == "b" * 64
    assert b["ota_url"].endswith("/releases/download/2026.12.0/pylotos-m5stack_cardputer_adv-2026.12.0-ota.bin")
    assert b["full_url"].endswith("/releases/download/2026.12.0/pylotos-m5stack_cardputer_adv-2026.12.0-full.bin")


def test_ota_cross_channel_downgrade_and_cli_channel(monkeypatch) -> None:
    import types

    kernel_dir = REPO_ROOT / "kernel"
    if str(kernel_dir) not in sys.path:
        sys.path.insert(0, str(kernel_dir))

    nvs_store: dict[str, object] = {}
    hal_stub = types.ModuleType("hal")
    hal_stub.describe = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "chip": "esp32s3",
        "kernel_version": "2027.1.0.dev20261206",
        "build_profile": "default",
    }
    hal_stub.board_info = lambda: {"board_id": "m5stack_cardputer_adv", "chip": "esp32s3", "kernel_version": "2027.1.0.dev20261206"}
    hal_stub.nvs_get = lambda k, d=None: nvs_store.get(k, d)
    hal_stub.nvs_set = lambda k, v: nvs_store.__setitem__(k, v) or True
    monkeypatch.setitem(sys.modules, "hal", hal_stub)

    ota_stub = types.ModuleType("sys_ota")
    ch_state = {"ch": "devel"}
    ota_stub.status = lambda: {"state": "valid", "running_slot": "ota_0", "ota_schema": "asym-v1", "ota_0_size": 3276800}
    ota_stub.get_channel = lambda: ch_state["ch"]
    ota_stub.set_channel = lambda c: ch_state.__setitem__("ch", c) or c
    monkeypatch.setitem(sys.modules, "sys_ota", ota_stub)

    from pylotos import ota as ota_mod
    from pylotos import tty as tty_mod

    monkeypatch.setattr(ota_mod, "hal", hal_stub)
    monkeypatch.setattr(ota_mod, "sys_ota", ota_stub)
    monkeypatch.setattr(tty_mod, "hal", hal_stub)

    # 1. Cross-channel downgrade: running 2027.1.0.dev20261206 (devel) -> target 2026.12.0 (stable) MUST be allowed
    stable_manifest = {
        "channel": "stable",
        "version": "2026.12.0",
        "commit": "b0c5717",
        "ota_schema": "asym-v1",
        "boards": {
            "m5stack_cardputer_adv": {
                "mcu": "esp32s3",
                "ota_url": "https://github.com/PylotOS/pylotos/releases/download/2026.12.0/pylotos-m5stack_cardputer_adv-2026.12.0-ota.bin",
                "min_ota0_size": 3276800,
                "size": 1785420,
                "sha256": "b" * 64,
            }
        },
    }
    rel = ota_mod.select_release_from_manifest(stable_manifest, current_version="2027.1.0.dev20261206")
    assert rel["cross_channel"] is True
    assert rel["update_available"] is True
    assert rel["release_version"] == "2026.12.0"
    assert rel["ota_sha256"] == "b" * 64

    # 2. Same-channel older version MUST NOT be flagged as update
    older_stable = dict(stable_manifest, version="2026.9.0")
    rel_old = ota_mod.select_release_from_manifest(older_stable, current_version="2026.12.0")
    assert rel_old["cross_channel"] is False
    assert rel_old["update_available"] is False

    # 3. CLI `ota channel` & `ota channel stable`
    out_get, _ = tty_mod.execute_command("ota channel")
    assert "2027.1.0.dev20261206" in out_get and "[devel]" in out_get
    out_set, _ = tty_mod.execute_command("ota channel stable")
    assert "stable" in out_set
    assert ch_state["ch"] == "stable"


def test_c11_calver_and_channel_helpers(tmp_path: Path) -> None:
    import shutil
    import subprocess

    gcc = shutil.which("gcc")
    if not gcc:
        pytest.skip("gcc not installed")
    src = tmp_path / "test_calver.c"
    exe = tmp_path / "test_calver"
    src.write_text(
        r"""
#include <assert.h>
#include <string.h>
#include "pylot_ota_nvs.h"

int main(void) {
    char ch[8];
    assert(pylot_ota_normalize_channel("stable", ch) && strcmp(ch, "stable") == 0);
    assert(pylot_ota_normalize_channel("BETA", ch) && strcmp(ch, "beta") == 0);
    assert(pylot_ota_normalize_channel("dev", ch) && strcmp(ch, "devel") == 0);
    assert(pylot_ota_normalize_channel("devel", ch) && strcmp(ch, "devel") == 0);
    assert(pylot_ota_normalize_channel("custom", ch) && strcmp(ch, "custom") == 0);
    assert(!pylot_ota_normalize_channel("nightly", ch));

    char br[PYLOT_OTA_BRANCH_MAX + 1u];
    assert(pylot_ota_sanitize_branch("feat/asym-ota", br) && strcmp(br, "feat/asym-ota") == 0);
    assert(!pylot_ota_sanitize_branch("", br));
    assert(!pylot_ota_sanitize_branch("/leading", br));
    assert(!pylot_ota_sanitize_branch("trailing/", br));
    assert(!pylot_ota_sanitize_branch("a//b", br));
    assert(!pylot_ota_sanitize_branch("feat/../main", br));
    assert(!pylot_ota_sanitize_branch("feat;rm", br));

    char valid_sha[65];
    memset(valid_sha, 'a', 64);
    valid_sha[64] = '\0';
    assert(pylot_ota_can_promote_lkg("stable", "https://github.com/PylotOS/pylotos/releases/download/2026.12.0/fw.bin", valid_sha));
    assert(pylot_ota_can_promote_lkg("beta", "https://github.com/PylotOS/pylotos/releases/download/2026.12.0b0/fw.bin", valid_sha));
    assert(!pylot_ota_can_promote_lkg("devel", "https://github.com/PylotOS/pylotos/releases/download/devel-latest/fw.bin", valid_sha));
    assert(!pylot_ota_can_promote_lkg("custom", "https://github.com/PylotOS/pylotos/releases/download/preview-feat--ota/fw.bin", valid_sha));
    assert(!pylot_ota_can_promote_lkg("stable", "", valid_sha));
    assert(!pylot_ota_can_promote_lkg("stable", "http://insecure.local/fw.bin", valid_sha));
    assert(!pylot_ota_can_promote_lkg("stable", "https://github.com/PylotOS/pylotos/fw.bin", "badsha"));

    assert(pylot_calver_compare("2026.9.0", "2026.12.0") < 0);
    assert(pylot_calver_compare("2026.12.0.dev20261125", "2026.12.0b0") < 0);
    assert(pylot_calver_compare("2026.12.0b0", "2026.12.0b1") < 0);
    assert(pylot_calver_compare("2026.12.0b1", "2026.12.0") < 0);
    assert(pylot_calver_compare("2026.12.0", "2026.12.1") < 0);
    assert(pylot_calver_compare("0.1.0-ci.155.2093b05", "2026.12.0") < 0);
    assert(pylot_calver_compare("2026.12.0", "2026.12.0") == 0);

    pylot_calver_key_t k;
    assert(!pylot_calver_parse("2026.01.0", &k));
    assert(!pylot_calver_parse("v2026.12.0", &k));
    return 0;
}
""",
        encoding="utf-8",
    )
    subprocess.run(
        [gcc, "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{(REPO_ROOT / 'cmodules' / 'sys_ota' / 'include').as_posix()}", str(src), "-o", str(exe)],
        check=True,
    )
    subprocess.run([str(exe)], check=True)


def test_branch_sanitization_custom_manifest_and_git_sync_ref(tmp_path: Path, monkeypatch) -> None:
    assert calver.sanitize_branch("feat/asym-ota") == "feat/asym-ota"
    assert calver.branch_to_slug("feat/asym-ota") == "feat--asym-ota"
    assert calver.branch_to_tag("feat/asym-ota") == "preview-feat--asym-ota"
    assert calver.format_custom_version("2026.12.0.dev0", "a1b2c3d4e5") == "2026.12.0.dev0+a1b2c3d"

    for bad in ("", "/lead", "trail/", "a//b", "../secret", "feat/../main", "bad branch", "a" * 65):
        with pytest.raises(ValueError):
            calver.sanitize_branch(bad)

    rec = tmp_path / "recovery"
    rec.mkdir()
    (rec / "recovery-esp32s3.json").write_text(
        json.dumps({"chip": "esp32s3", "bin": "recovery-esp32s3-feat--asym-ota-a1b2c3d.bin", "size": 600000, "sha256": "c" * 64}),
        encoding="utf-8",
    )
    bdir = tmp_path / "m5stack_cardputer_adv"
    bdir.mkdir()
    (bdir / "artifact.json").write_text(
        json.dumps(
            {
                "board_id": "m5stack_cardputer_adv",
                "chip": "esp32s3",
                "ota0_size": 3276800,
                "ota_bin": "pylotos-m5stack_cardputer_adv-feat--asym-ota-a1b2c3d-ota.bin",
                "ota_size": 1700000,
                "ota_sha256": "d" * 64,
            }
        ),
        encoding="utf-8",
    )
    m = gen_channel_manifest.generate_channel_manifest(
        tmp_path,
        channel="custom",
        branch="feat/asym-ota",
        version="2026.12.0.dev0+a1b2c3d",
        commit="a1b2c3d",
    )
    assert m["channel"] == "custom"
    assert m["branch"] == "feat/asym-ota"
    assert "/download/preview-feat--asym-ota/" in m["boards"]["m5stack_cardputer_adv"]["ota_url"]
    assert list(m["boards"]) == ["m5stack_cardputer_adv"]

    kernel_dir = REPO_ROOT / "kernel"
    if str(kernel_dir) not in sys.path:
        sys.path.insert(0, str(kernel_dir))
    import types

    hal_stub = types.ModuleType("hal")
    hal_stub.describe = lambda: {"board_id": "m5stack_nanoc6", "chip": "esp32c6", "kernel_version": "2026.12.0.dev0+1111111"}
    hal_stub.board_info = lambda: {"board_id": "m5stack_nanoc6", "chip": "esp32c6", "kernel_version": "2026.12.0.dev0+1111111"}
    hal_stub.nvs_get = lambda k, d=None: d
    hal_stub.nvs_set = lambda k, v: True
    ota_stub = types.ModuleType("sys_ota")
    ota_stub.status = lambda: {"state": "valid", "running_slot": "ota_0", "ota_schema": "asym-v1", "ota_0_size": 2228224, "ota_channel": "custom", "ota_branch": "feat/asym-ota"}
    monkeypatch.setitem(sys.modules, "hal", hal_stub)
    monkeypatch.setitem(sys.modules, "sys_ota", ota_stub)

    from pylotos import ota as ota_mod

    monkeypatch.setattr(ota_mod, "hal", hal_stub)
    monkeypatch.setattr(ota_mod, "sys_ota", ota_stub)
    # Missing board in partial preview raises BOARD_NOT_IN_PREVIEW
    with pytest.raises(ValueError, match="BOARD_NOT_IN_PREVIEW"):
        ota_mod.select_release_from_manifest(m)
    # Matching board updates whenever remote commit differs (even same base version)
    m["boards"]["m5stack_nanoc6"] = dict(m["boards"]["m5stack_cardputer_adv"], mcu="esp32c6", chip="esp32c6", min_ota0_size=2228224)
    rel = ota_mod.select_release_from_manifest(m, current_version="2026.12.0.dev0+0000000")
    assert rel["update_available"] is True
    rel_same = ota_mod.select_release_from_manifest(m, current_version="2026.12.0.dev0+a1b2c3d")
    assert rel_same["update_available"] is False


def test_two_page_nvs_v2_and_js_graceful_lkg_skip(tmp_path: Path) -> None:
    cfg_json = provision.build_config_payload({"hostname": "pylot-test", "ota_channel": "custom", "ota_branch": "feat/asym-ota"})
    nvs_bin = provision.generate_nvs_partition(
        cfg_json,
        ota_meta={"ota_channel": "custom", "ota_branch": "feat/asym-ota", "lkg_url": "https://pylotos.org/fw.bin", "lkg_sha": "e" * 64},
    )
    assert len(nvs_bin) == provision.NVS_PARTITION_SIZE
    decoded = json.loads(provision.parse_nvs_str_entry(nvs_bin))
    assert decoded["ota_channel"] == "custom"
    assert decoded["ota_branch"] == "feat/asym-ota"
    # Page 1 should have ACTIVE NVS v2 page header (`seq_no = 1`) and `"pylot_ota"` namespace
    page1 = nvs_bin[4096:8192]
    assert struct.unpack_from("<I", page1, 0)[0] == provision.NVS_PAGE_ACTIVE
    assert struct.unpack_from("<I", page1, 4)[0] == 1
    assert page1[64 + 8 : 64 + 17] == b"pylot_ota"

    node = shutil.which("node")
    if node:
        ref_file = tmp_path / "py_nvs.bin"
        ref_file.write_bytes(nvs_bin)
        js_path = (REPO_ROOT / "website" / "nvs_gen.js").as_posix()
        res = subprocess.run(
            [
                node,
                "-e",
                (
                    "const fs = require('fs');"
                    f"require({js_path!r});"
                    "const cfg = globalThis.PylotNVS.buildConfigJson({hostname:'pylot-test',ota_channel:'custom',ota_branch:'feat/asym-ota'});"
                    "const p1 = globalThis.PylotNVS.generateNvsPartition(cfg,'pylotos','cfg',{ota_channel:'custom',ota_branch:'feat/asym-ota',lkg_url:'',lkg_sha:''});"
                    "const p2 = globalThis.PylotNVS.generateNvsPartition(cfg,'pylotos','cfg',{ota_channel:'custom',ota_branch:'feat/asym-ota',lkg_url:'https://pylotos.org/fw.bin',lkg_sha:'"
                    + ("e" * 64)
                    + "'});"
                    f"const ref = fs.readFileSync({ref_file.as_posix()!r});"
                    "if (p1.length !== 24576 || p2.length !== 24576) process.exit(2);"
                    "console.log('JS_NVS_OK', Buffer.from(p2).equals(ref));"
                ),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "JS_NVS_OK true" in res.stdout


def test_ota_push_mock_server_and_local_build_doctor(tmp_path: Path) -> None:
    fw_body = b"\xe9" + (b"\x00" * 31) + struct.pack("<I", 0xABCD5432) + b'@@PYLOT_FW_META_V1:{"board_id":"m5stack_nanoc6","version":"2026.12.0.dev0+abc1234"}\n' + (b"\x55" * 4096)
    fw_path = tmp_path / "pylotos-m5stack_nanoc6-dev-ota.bin"
    fw_path.write_bytes(fw_body)
    fw_sha = hashlib.sha256(fw_body).hexdigest()
    state = {"phase": "ota_0", "pushed_bytes": b"", "last_prep": None}

    class MockHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            if self.path == "/api/ota/info":
                payload = {
                    "board_id": "m5stack_nanoc6",
                    "auth_mode": "key",
                    "nonce": "nonce1234",
                    "version": "2026.12.0.dev0+abc1234" if state["phase"] == "done" else "2026.12.0",
                    "ota_channel": "custom",
                    "stage": "idle",
                    "ota": {"running_slot": "ota_0", "ota_0_size": 2228224, "lkg_url": "https://pylotos.org/stable.bin"},
                }
            elif self.path == "/api/ota/status":
                state["phase"] = "ota_1"
                payload = {"running_slot": "ota_1", "stage": "recovery_ready", "ota_0_size": 2228224}
            else:
                self.send_response(404)
                self.end_headers()
                return
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):
            clen = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(clen)
            if self.path == "/api/ota/prepare":
                prep = json.loads(body.decode("utf-8"))
                state["last_prep"] = prep
                expected = ota_push.compute_auth_digest("nonce1234", "secret12", fw_sha)
                if prep.get("auth_digest") != expected:
                    self.send_response(401)
                    self.end_headers()
                    return
                resp = json.dumps(
                    {"authorized": True, "mode": "asym_push", "token": "tok999", "push_port": self.server.server_port, "reboot_wait_ms": 50}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)
            elif self.path == "/api/ota/push":
                assert self.headers.get("X-Pylot-Token") == "tok999"
                state["pushed_bytes"] = body
                state["phase"] = "done"
                resp = json.dumps({"ok": True, "sha256": hashlib.sha256(body).hexdigest()}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        res = ota_push.push_firmware(
            host="127.0.0.1",
            ota_bin=fw_path,
            port=srv.server_port,
            ota_key="secret12",
            timeout_s=15.0,
        )
        assert res["ok"] is True
        assert state["pushed_bytes"] == fw_body
        assert state["last_prep"]["sha256"] == fw_sha
    finally:
        srv.shutdown()
        srv.server_close()

    assert local_build.to_wsl_path(Path("C:/Users/gbpep/repo")) == "/mnt/c/Users/gbpep/repo"
    assert isinstance(local_build.print_doctor(), int)
