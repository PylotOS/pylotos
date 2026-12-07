"""Host tests for PylotOS modular firmware registry, CLI/TUI, binary metadata, & C11 headers."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import modules_registry as reg
import pytest
from module_tui import ModuleTuiState

REPO_ROOT = Path(__file__).resolve().parents[2]
BOARDS_DIR = REPO_ROOT / "boards"


def _load_all_boards() -> dict[str, dict]:
    boards: dict[str, dict] = {}
    for bdir in sorted(BOARDS_DIR.iterdir()):
        meta_path = bdir / "board.json"
        if meta_path.is_file():
            boards[bdir.name] = json.loads(meta_path.read_text(encoding="utf-8"))
    return boards


def _fake_ota0_size(flash_mb: int) -> int:
    if flash_mb >= 16:
        return 0x3E0000
    if flash_mb >= 8:
        return 0x320000
    return 0x220000


def test_registry_catalog_shape():
    assert len(reg.SELECTABLE_MODULES) == 33
    assert reg.CORE_MODULES == ("core_hal", "sys_ota", "core_os")
    assert set(reg.BUILD_PROFILES.keys()) == {
        "default",
        "minimal",
        "vision_camera",
        "headless_iot",
        "industrial",
        "full",
    }
    assert "camera" in reg.SELECTABLE_MODULES
    assert "icd" in reg.SELECTABLE_MODULES


def test_all_boards_and_compatible_profiles_resolve():
    boards = _load_all_boards()
    assert len(boards) >= 30

    for board_id, meta in boards.items():
        flash_mb = int(meta.get("flash_mb", meta.get("flash", {}).get("size_mb", 4)) or 4)
        ota0 = _fake_ota0_size(flash_mb)

        # Default profile must succeed on every board
        res_def = reg.resolve_modules(meta, profile="default", ota0_size=ota0)
        assert res_def.board_id == board_id
        assert res_def.profile == "default"
        assert res_def.variant_slug == "default"
        assert "mdns" in res_def.enabled_modules

        # Minimal profile must succeed on every board and drop heavy modules
        res_min = reg.resolve_modules(meta, profile="minimal", ota0_size=ota0)
        assert res_min.enabled_modules == ("mdns",)
        assert any("display_ui" in w or "ota_key" in w for w in res_min.warnings)

        # Headless IoT & Full filter incompatible modules cleanly via profile
        res_iot = reg.resolve_modules(meta, profile="headless_iot", ota0_size=ota0)
        assert "display_ui" not in res_iot.enabled_modules
        assert "mqtt_ha" in res_iot.enabled_modules

        # Vision camera is only requested on boards with camera-compatible chips
        if reg.is_module_compatible(reg.SELECTABLE_MODULES["camera"], meta)[0]:
            res_cam = reg.resolve_modules(meta, profile="vision_camera", ota0_size=ota0)
            assert "camera" in res_cam.enabled_modules
            assert "sshd" not in res_cam.enabled_modules
            assert "nrf" not in res_cam.enabled_modules
            assert "rf_sx1262" not in res_cam.enabled_modules


def test_delta_and_explicit_lists_and_dependencies():
    boards = _load_all_boards()
    atoms3r = boards["m5stack_atoms3r"]

    # Delta syntax adds camera and drops sshd, nfc
    res = reg.resolve_modules(atoms3r, profile="default", module_specs="+camera,-sshd,-nfc")
    assert "camera" in res.enabled_modules
    assert "sshd" not in res.enabled_modules
    assert "nfc" not in res.enabled_modules
    assert "display_ui" in res.enabled_modules
    assert res.variant_slug.startswith("default-")

    # Explicit list with lvgl auto-enables display_ui via depends_on
    res_lvgl = reg.resolve_modules(atoms3r, module_specs="lvgl,mdns")
    assert "lvgl" in res_lvgl.enabled_modules
    assert "display_ui" in res_lvgl.enabled_modules
    assert "mdns" in res_lvgl.enabled_modules

    # acme requires_any web_ui/web_admin -> auto-enables web_ui when neither is active
    res_acme = reg.resolve_modules(atoms3r, module_specs="acme,mdns")
    assert "acme" in res_acme.enabled_modules
    assert "web_ui" in res_acme.enabled_modules


def test_hardware_guards_and_protected_core_rejections():
    boards = _load_all_boards()
    nanoc6 = boards["m5stack_nanoc6"]
    cardputer = boards["m5stack_cardputer_adv"]
    atoms3r = boards["m5stack_atoms3r"]

    # ESP32-C6 has no DVP/CSI camera slot
    with pytest.raises(ValueError, match="camera"):
        reg.resolve_modules(nanoc6, profile="default", module_specs="+camera")

    # 0-PSRAM board cannot enable lvgl
    assert int(nanoc6.get("psram_mb", 0) or 0) == 0
    with pytest.raises(ValueError, match="PSRAM"):
        reg.resolve_modules(nanoc6, profile="default", module_specs="+lvgl")

    # edge_ai is ESP32-S3 only + >= 8 MiB flash
    classic_4m = next(
        b for b in boards.values() if b["chip"] == "esp32" and int(b.get("flash_mb", 4) or 4) < 8
    )
    with pytest.raises(ValueError, match="edge_ai"):
        reg.resolve_modules(classic_4m, profile="default", module_specs="+edge_ai")

    # eth_rmii is ESP32 classic only, rejected on ESP32-S3
    with pytest.raises(ValueError, match="eth_rmii"):
        reg.resolve_modules(atoms3r, profile="default", module_specs="+eth_rmii")

    # Protected core cannot be disabled
    for core_id in reg.CORE_MODULES:
        with pytest.raises(ValueError, match="Protected"):
            reg.resolve_modules(cardputer, profile="default", module_specs=f"-{core_id}")

    # Warning emitted when camera enabled on 0-PSRAM board
    nopsram_cam_board = next(
        (
            b
            for b in boards.values()
            if reg.is_module_compatible(reg.SELECTABLE_MODULES["camera"], b)[0]
            and int(b.get("psram_mb", 0) or 0) == 0
        ),
        None,
    )
    if nopsram_cam_board is not None:
        res_cam_nopsram = reg.resolve_modules(
            nopsram_cam_board, profile="default", module_specs="+camera"
        )
        assert any("PSRAM" in w for w in res_cam_nopsram.warnings)


def test_build_config_json_and_toml_roundtrip_and_generators(tmp_path):
    boards = _load_all_boards()
    atoms3r = boards["m5stack_atoms3r"]
    res = reg.resolve_modules(
        atoms3r,
        profile="vision_camera",
        module_specs="+mqtt_ha",
        ota0_size=0x320000,
    )

    json_path = tmp_path / "custom.json"
    toml_path = tmp_path / "custom.toml"
    cfg_payload = {
        "board": "m5stack_atoms3r",
        "profile": res.profile,
        "modules": list(res.enabled_modules),
    }
    reg.save_build_config(json_path, cfg_payload)
    reg.save_build_config(toml_path, cfg_payload)

    loaded_json = reg.load_build_config(json_path)
    loaded_toml = reg.load_build_config(toml_path)
    assert loaded_json["board"] == "m5stack_atoms3r"
    assert loaded_toml["profile"] == "vision_camera"
    assert "camera" in loaded_toml["modules"]
    assert "mqtt_ha" in loaded_toml["modules"]

    # Header & CMake & Frozen manifest generation
    hdr = reg.render_fw_meta_header(res, version="1.2.3")
    assert "#define PYLOTOS_FW_META_JSON" in hdr
    mod_hal_c = (REPO_ROOT / "cmodules" / "hal" / "mod_hal.c").read_text(encoding="utf-8")
    assert '"@@PYLOT_FW_META_V1:" PYLOTOS_FW_META_JSON' in mod_hal_c

    meta_json = json.dumps(
        {
            "board_id": res.board_id,
            "chip": res.chip,
            "version": "1.2.3",
            "profile": res.profile,
            "variant": res.variant_slug,
            "modules": list(res.enabled_modules),
        },
        separators=(",", ":"),
    )
    meta = reg.extract_firmware_meta(reg.FW_META_MARKER + meta_json.encode("utf-8") + b"\n")
    assert meta is not None
    assert meta["board_id"] == "m5stack_atoms3r"
    assert meta["profile"] == "vision_camera"
    assert "camera" in meta["modules"]

    cmake_frag = reg.render_cmake_fragment(res, atoms3r, version="1.2.3")
    assert "set(PYLOTOS_MOD_CAMERA 1)" in cmake_frag
    assert "set(PYLOTOS_MOD_SSHD 0)" in cmake_frag
    assert "set(PYLOTOS_ENABLE_CAMERA ON)" in cmake_frag
    common_cmake = (REPO_ROOT / "boards" / "common" / "pylotos_common.cmake").read_text(
        encoding="utf-8"
    )
    assert "sdkconfig.camera" in common_cmake

    frozen = reg.render_frozen_manifest(res, repo_root=REPO_ROOT)
    assert "pylotos/ota.py" in frozen
    assert "pylotos/tui.py" not in frozen
    assert "pylotos/git_sync.py" not in frozen

    # write_if_changed avoids touching mtime on identical content
    gen_file = tmp_path / "meta.h"
    assert reg.write_if_changed(gen_file, hdr) is True
    assert reg.write_if_changed(gen_file, hdr) is False

    # Catalog export for web flasher
    cat = reg.export_web_catalog()
    assert len(cat["modules"]) == 33
    assert len(cat["profiles"]) == 6


def test_module_tui_state_interaction():
    boards = _load_all_boards()
    atoms3r = boards["m5stack_atoms3r"]
    tui = ModuleTuiState(atoms3r, ota0_size=0x320000, initial_profile="default")

    assert tui.profile == "default"
    assert len(tui.visible_items) == 33
    tui.move(1)
    assert tui.cursor == 1

    # Switch to minimal preset then enable camera
    tui.apply_profile("minimal")
    assert tui.selected == {"mdns"}
    cam_idx = next(i for i, m in enumerate(tui.visible_items) if m.id == "camera")
    tui.cursor = cam_idx
    assert tui.toggle_current() is True
    assert "camera" in tui.selected

    # Cycling category filters narrows visible list and returns to "all"
    cats_seen = [tui.category_filter]
    for _ in range(len(reg.CATEGORIES) + 1):
        cats_seen.append(tui.cycle_category())
    assert cats_seen[0] == "all"
    assert cats_seen[-1] == "all"

    cli_cmd = tui.cli_command()
    assert "--board m5stack_atoms3r" in cli_cmd
    assert "--profile minimal" in cli_cmd
    assert "+camera" in cli_cmd

    lines = tui.render_lines(width=96, height=24)
    assert any("PylotOS Module Configurator" in line for line in lines)


def test_binary_metadata_python_and_node_cross_check():
    boards = _load_all_boards()
    cardputer = boards["m5stack_cardputer_adv"]
    res = reg.resolve_modules(cardputer, profile="vision_camera", ota0_size=0x320000)
    meta_json = json.dumps(
        {
            "board_id": res.board_id,
            "chip": res.chip,
            "version": "2.4.0",
            "profile": res.profile,
            "variant": res.variant_slug,
            "modules": list(res.enabled_modules),
        },
        separators=(",", ":"),
    )
    fake_bin = (
        b"\xe9\x00" + b"\x00" * 30 + b"\x32\x54\xcd\xab" + b"\xff" * 128
        + reg.FW_META_MARKER + meta_json.encode("utf-8") + b"\n\x00\xff\xff"
    )

    py_parsed = reg.extract_firmware_meta(fake_bin)
    assert py_parsed is not None
    assert py_parsed["board_id"] == "m5stack_cardputer_adv"
    assert py_parsed["profile"] == "vision_camera"
    assert "camera" in py_parsed["modules"]

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")

    cat = reg.export_web_catalog()
    ota_lan_js = (REPO_ROOT / "website" / "ota_lan.js").as_posix()
    mod_builder_js = (REPO_ROOT / "website" / "module_builder.js").as_posix()
    script = f"""
const fs = require('fs');
const g = globalThis;
g.window = g;
require({json.dumps(ota_lan_js)});
require({json.dumps(mod_builder_js)});

const binHex = {json.dumps(fake_bin.hex())};
const bytes = Uint8Array.from(Buffer.from(binHex, 'hex'));
const parsed = g.PylotOTA.parseFirmwareMetadata(bytes);
const diff = g.PylotOTA.computeModuleDiff(['display_ui', 'sshd', 'nfc'], parsed.modules);

const cat = {json.dumps(cat)};
const nanoc6 = {{ board_id: 'm5stack_nanoc6', chip: 'esp32c6', flash_mib: 4, psram_mib: 0 }};
const camMod = cat.modules.find((m) => m.id === 'camera');
const compatC6 = g.PylotModuleBuilder.isModuleCompatible(camMod, nanoc6);

const atoms3r = {{ board_id: 'm5stack_atoms3r', chip: 'esp32s3', flash_mib: 8, psram_mib: 8 }};
const visionMods = g.PylotModuleBuilder.profileModulesForBoard(cat, 'vision_camera', atoms3r);
visionMods.add('mqtt_ha');
const cli = g.PylotModuleBuilder.buildCliCommand(cat, atoms3r, 'vision_camera', visionMods);
const gh = g.PylotModuleBuilder.buildGhWorkflowCommand(cat, atoms3r, 'vision_camera', visionMods);

console.log(JSON.stringify({{ parsed, diff, compatC6, cli, gh }}));
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=True)
    out = json.loads(proc.stdout.strip())
    assert out["parsed"]["board_id"] == "m5stack_cardputer_adv"
    assert out["parsed"]["profile"] == "vision_camera"
    assert "camera" in out["parsed"]["modules"]
    assert out["diff"]["missing"] == ["nfc", "sshd"]
    assert "camera" in out["diff"]["added"]
    assert out["compatC6"]["ok"] is False
    assert "--profile vision_camera --modules +mqtt_ha" in out["cli"]
    assert "gh workflow run custom-firmware.yml" in out["gh"]


def test_c11_headers_and_ota_nvs_auth_helpers(tmp_path):
    gcc = shutil.which("gcc")
    if gcc is None:
        pytest.skip("gcc not installed")

    (tmp_path / "esp_err.h").write_text(
        "#pragma once\ntypedef int esp_err_t;\n#define ESP_OK 0\n#define ESP_FAIL (-1)\n",
        encoding="utf-8",
    )
    src = tmp_path / "test_c11.c"
    exe = tmp_path / "test_c11.exe"
    src.write_text(
        """
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "hal_board.h"
#include "hal_camera.h"
#include "pylot_ota_nvs.h"

int main(void) {
    assert(HAL_CAP_CAMERA == (1u << 17));
    assert(hal_camera_is_compiled() == false);

    const char *cfg = "{\\"ssid\\":\\"lab\\",\\"ota_key\\":\\"s3cr3t\\",\\"port\\":8266}";
    char key[64] = {0};
    assert(pylot_ota_extract_auth_key(cfg, key, sizeof(key)));
    assert(strcmp(key, "s3cr3t") == 0);

    const char *cfg_fallback = "{\\"admin_pass\\":\\"adm1n\\"}";
    memset(key, 0, sizeof(key));
    assert(pylot_ota_extract_auth_key(cfg_fallback, key, sizeof(key)));
    assert(strcmp(key, "adm1n") == 0);

    uint32_t port = 0;
    assert(pylot_ota_json_extract_u32(cfg, "port", &port));
    assert(port == 8266);

    char preimage[256] = {0};
    assert(pylot_ota_build_auth_preimage("n1", "s3cr3t", "deadbeef", preimage, sizeof(preimage)));
    assert(strcmp(preimage, "n1:s3cr3t:deadbeef") == 0);
    return 0;
}
""",
        encoding="utf-8",
    )
    subprocess.run(
        [
            gcc,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            f"-I{tmp_path.as_posix()}",
            f"-I{(REPO_ROOT / 'drivers' / 'include').as_posix()}",
            f"-I{(REPO_ROOT / 'cmodules' / 'sys_ota' / 'include').as_posix()}",
            str(src),
            "-o",
            str(exe),
        ],
        check=True,
    )
    subprocess.run([str(exe)], check=True)


def test_all_kernel_python_files_registered_in_modules_registry():
    """Ensure every Python file under `kernel/` is frozen by `tools/modules_registry.py`."""
    reg_src = (REPO_ROOT / "tools" / "modules_registry.py").read_text(encoding="utf-8")
    kernel_dir = REPO_ROOT / "kernel"
    missing = []
    for py_file in sorted(kernel_dir.rglob("*.py")):
        rel = py_file.relative_to(kernel_dir).as_posix()
        if rel.startswith("manifest"):
            continue
        if f'"{rel}"' not in reg_src:
            missing.append(rel)
    assert missing == [], f"Kernel Python files missing from modules_registry.py: {missing}"
