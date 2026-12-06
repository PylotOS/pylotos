"""Host unit tests for CalVer (YYYY.M.P), root VERSION, and channel manifests."""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import calver  # noqa: E402
import gen_channel_manifest  # noqa: E402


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
    assert(!pylot_ota_normalize_channel("nightly", ch));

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
