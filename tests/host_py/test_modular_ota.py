"""Host tests for modular OTA drift guards, variant manifests, recovery & headless boot."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import shutil
import subprocess
import sys
import types
from pathlib import Path

import build_site
import gen_manifest
import pytest
import sign_release

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeHal:
    def __init__(
        self,
        board_id="m5stack_atoms3r",
        chip="esp32s3",
        profile="default",
        modules=("display_ui", "web_ui", "web_admin", "sshd", "mdns", "sdcard"),
        caps=("display", "sdcard"),
    ):
        self._info = {
            "board_id": board_id,
            "chip": chip,
            "kernel_version": "0.9.0",
            "build_profile": profile,
            "modules": list(modules),
            "caps": list(caps),
        }

    def board_info(self):
        return dict(self._info)

    def describe(self):
        return dict(self._info)

    def has_cap(self, name):
        return name in self._info["caps"]


class _FakeSysOta:
    def __init__(self, ota_schema="asym-v1", ota0_size=0x320000):
        self._st = {
            "ota_schema": ota_schema,
            "ota_0_size": ota0_size,
            "slot_size": ota0_size,
            "running": "ota_0",
            "next_slot": "ota_0",
        }
        self.staged = None
        self.confirmed = False

    def status(self):
        return dict(self._st)

    def stage_push(self, *args, **kwargs):
        self.staged = {"args": args, "kwargs": kwargs}
        return {"port": 8266, "ota_0_size": self._st["ota_0_size"]}

    def confirm_boot(self):
        self.confirmed = True
        return True

    def rollback(self):
        return True


def _make_hal_module(fake_hal: _FakeHal) -> types.ModuleType:
    mod = types.ModuleType("hal")
    mod.board_info = fake_hal.board_info
    mod.describe = fake_hal.describe
    mod.has_cap = fake_hal.has_cap
    mod.display_info = lambda: {"present": fake_hal.has_cap("display"), "width": 128, "height": 128}
    mod.input_poll = lambda: None
    return mod


def _make_sys_ota_module(fake_ota: _FakeSysOta) -> types.ModuleType:
    mod = types.ModuleType("sys_ota")
    mod.status = fake_ota.status
    mod.stage_push = fake_ota.stage_push
    mod.confirm_boot = fake_ota.confirm_boot
    mod.rollback = fake_ota.rollback
    mod.nvs_get = lambda ns, k: None
    mod.nvs_set = lambda ns, k, v: True
    return mod


@pytest.fixture
def pylotos_env():
    """Install temporary host mocks for `hal` / `sys_ota` / `pylotos` and restore afterwards."""
    fake_hal = _FakeHal()
    fake_sys_ota = _FakeSysOta()
    managed = ("hal", "sys_ota", "pylotos")
    saved = {k: sys.modules.get(k, "__MISSING__") for k in managed}
    saved_pylotos = {
        k: sys.modules.get(k, "__MISSING__")
        for k in list(sys.modules)
        if k.startswith("pylotos.")
    }
    for k in saved_pylotos:
        sys.modules.pop(k, None)
    sys.modules.pop("pylotos", None)

    sys.modules["hal"] = _make_hal_module(fake_hal)
    sys.modules["sys_ota"] = _make_sys_ota_module(fake_sys_ota)

    import pylotos
    from pylotos import app_store, ota, tty
    from pylotos.config import cfg
    from pylotos.lan_ota import LanOtaServer

    cfg.reload()
    yield {
        "hal": fake_hal,
        "sys_ota": fake_sys_ota,
        "pylotos": pylotos,
        "app_store": app_store,
        "cfg": cfg,
        "ota": ota,
        "tty": tty,
        "LanOtaServer": LanOtaServer,
    }

    for k in list(sys.modules):
        if k.startswith("pylotos."):
            sys.modules.pop(k, None)
    for k, v in saved_pylotos.items():
        if v != "__MISSING__":
            sys.modules[k] = v
    for k, v in saved.items():
        if v == "__MISSING__":
            sys.modules.pop(k, None)
        else:
            sys.modules[k] = v


def _write_artifact(
    directory: Path,
    name: str,
    bin_name: str,
    board_id: str,
    chip: str,
    profile: str,
    modules: list[str],
    variant: str | None = None,
):
    bin_path = directory / bin_name
    payload = b"\xe9\x00" + b"\x00" * 30 + b"\x32\x54\xcd\xab" + f"{board_id}:{profile}".encode()
    bin_path.write_bytes(payload)
    sha = hashlib.sha256(payload).hexdigest()
    art = {
        "board_id": board_id,
        "chip": chip,
        "ota_bin": bin_name,
        "ota_size": len(payload),
        "ota_sha256": sha,
        "full_bin": bin_name.replace("-ota.bin", "-full.bin"),
        "full_size": len(payload) + 1024,
        "full_sha256": sha,
        "ota_schema": "asym-v1",
        "min_ota0_size": 0x200000,
        "min_kernel_version": "0.1.0",
        "build_profile": profile,
        "modules": modules,
    }
    if variant:
        art["variant"] = variant
    (directory / name).write_text(json.dumps(art), encoding="utf-8")


def test_gen_manifest_and_sign_release_with_variants(tmp_path):
    bdir = tmp_path / "m5stack_atoms3r"
    bdir.mkdir()
    _write_artifact(
        bdir,
        "artifact.json",
        "pylotos-m5stack_atoms3r-ota.bin",
        "m5stack_atoms3r",
        "esp32s3",
        "default",
        ["display_ui", "sshd", "mdns"],
    )
    _write_artifact(
        bdir,
        "artifact-minimal.json",
        "pylotos-m5stack_atoms3r-minimal-ota.bin",
        "m5stack_atoms3r",
        "esp32s3",
        "minimal",
        ["mdns"],
        variant="minimal",
    )
    _write_artifact(
        bdir,
        "artifact-vision_camera.json",
        "pylotos-m5stack_atoms3r-vision_camera-ota.bin",
        "m5stack_atoms3r",
        "esp32s3",
        "vision_camera",
        ["camera", "display_ui", "mdns"],
        variant="vision_camera",
    )

    manifest = gen_manifest.generate_manifest(tmp_path, "1.0.0", channel="stable")
    entry = manifest["boards"]["m5stack_atoms3r"]
    assert entry["build_profile"] == "default"
    assert set(entry["variants"].keys()) == {"minimal", "vision_camera"}
    assert entry["variants"]["vision_camera"]["ota_bin"] == "pylotos-m5stack_atoms3r-vision_camera-ota.bin"
    assert "camera" in entry["variants"]["vision_camera"]["modules"]

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    sums_path = tmp_path / "SHA256SUMS.txt"
    gen_manifest.write_checksums(manifest, sums_path)
    sums_text = sums_path.read_text(encoding="utf-8")
    assert "pylotos-m5stack_atoms3r-ota.bin" in sums_text
    assert "pylotos-m5stack_atoms3r-minimal-ota.bin" in sums_text
    assert "pylotos-m5stack_atoms3r-vision_camera-ota.bin" in sums_text

    openssl = shutil.which("openssl")
    if openssl is not None:
        priv = tmp_path / "ec_priv.pem"
        pub = tmp_path / "ec_pub.pem"
        subprocess.run(
            [openssl, "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", str(priv)],
            check=True,
        )
        subprocess.run(
            [openssl, "ec", "-in", str(priv), "-pubout", "-out", str(pub)],
            check=True,
        )
        signed = sign_release.sign_manifest(manifest_path, priv, pub)
        assert signed["boards"]["m5stack_atoms3r"]["ota_sig"]
        assert signed["boards"]["m5stack_atoms3r"]["variants"]["vision_camera"]["ota_sig"]
        assert sign_release.verify_manifest(manifest_path, pub) is True


def test_app_store_module_compatibility_and_affected_apps(pylotos_env, tmp_path, monkeypatch):
    app_store = pylotos_env["app_store"]
    monkeypatch.setattr(app_store, "_APPS_ROOT", str(tmp_path))

    cam_pkg = tmp_path / "cam_viewer"
    cam_pkg.mkdir()
    (cam_pkg / "manifest.json").write_text(
        json.dumps({"id": "cam_viewer", "requires_modules": ["camera"]}),
        encoding="utf-8",
    )
    (cam_pkg / "main.py").write_text("print('cam')\n", encoding="utf-8")

    (tmp_path / "mqtt_bridge.py").write_text(
        "from pylotos import mqtt_ha\nprint('ok')\n",
        encoding="utf-8",
    )

    affected_default = app_store.find_apps_affected_by_removed_modules(["camera", "mqtt_ha"])
    assert affected_default == [
        {"app": "cam_viewer", "missing_modules": ["camera"]},
        {"app": "mqtt_bridge", "missing_modules": ["mqtt_ha"]},
    ]
    affected_explicit = app_store.find_apps_affected_by_removed_modules(["camera"], apps_dir=tmp_path)
    assert affected_explicit == [{"app": "cam_viewer", "missing_modules": ["camera"]}]

    catalog = {
        "apps": [
            {"id": "cam_tool", "requires_caps": [], "requires_modules": ["camera"], "chips": []},
            {"id": "basic_tool", "requires_caps": [], "requires_modules": ["mdns"], "chips": []},
        ]
    }
    filtered = app_store.filter_catalog(
        catalog,
        board_caps=[],
        chip="esp32s3",
        board_modules=["mdns", "display_ui"],
    )
    by_id = {it["id"]: it for it in filtered["apps"]}
    assert by_id["cam_tool"]["compatible"] is False
    assert by_id["cam_tool"]["missing_modules"] == ["camera"]
    assert by_id["basic_tool"]["compatible"] is True
    assert by_id["basic_tool"]["missing_modules"] == []


def test_ota_select_release_variants_and_module_drift(pylotos_env, tmp_path, monkeypatch):
    app_store = pylotos_env["app_store"]
    ota = pylotos_env["ota"]
    monkeypatch.setattr(app_store, "_APPS_ROOT", str(tmp_path))
    (tmp_path / "ui_clock.py").write_text("import pylotos.ui\n", encoding="utf-8")

    fake_hal = _FakeHal(
        profile="default",
        modules=("display_ui", "sshd", "mdns"),
    )
    fake_sys_ota = _FakeSysOta()
    monkeypatch.setattr(ota, "hal", fake_hal)
    monkeypatch.setattr(ota, "sys_ota", fake_sys_ota)

    manifest = {
        "schema_version": 1,
        "release_version": "1.2.0",
        "ota_schema": "asym-v1",
        "boards": {
            "m5stack_atoms3r": {
                "chip": "esp32s3",
                "build_profile": "default",
                "modules": ["display_ui", "sshd", "mdns"],
                "ota_bin": "pylotos-m5stack_atoms3r-ota.bin",
                "ota_size": 1000,
                "ota_sha256": "a" * 64,
                "variants": {
                    "minimal": {
                        "build_profile": "minimal",
                        "modules": ["mdns"],
                        "ota_bin": "pylotos-m5stack_atoms3r-minimal-ota.bin",
                        "ota_size": 500,
                        "ota_sha256": "b" * 64,
                    },
                    "vision_camera": {
                        "build_profile": "vision_camera",
                        "modules": ["camera", "display_ui", "sshd", "mdns"],
                        "ota_bin": "pylotos-m5stack_atoms3r-vision_camera-ota.bin",
                        "ota_size": 1100,
                        "ota_sha256": "c" * 64,
                    },
                },
            }
        },
    }

    rel = ota.select_release_from_manifest(manifest, preferred_profile="vision_camera")
    assert rel["build_profile"] == "vision_camera"
    assert rel["ota_bin"] == "pylotos-m5stack_atoms3r-vision_camera-ota.bin"
    assert "camera" in rel["module_diff"]["added_modules"]

    with pytest.raises(ota.ModuleDriftError) as exc_info:
        ota.select_release_from_manifest(manifest, preferred_profile="minimal")
    err = exc_info.value
    assert err.missing_modules == ["display_ui", "sshd"]
    assert err.affected_apps == [{"app": "ui_clock", "missing_modules": ["display_ui"]}]

    rel_forced = ota.select_release_from_manifest(
        manifest, preferred_profile="minimal", allow_module_loss=True
    )
    assert rel_forced["build_profile"] == "minimal"
    assert rel_forced["module_diff"]["missing_modules"] == ["display_ui", "sshd"]

    info = ota.ota_mgr.info()
    assert info["build_profile"] == "default"
    assert "display_ui" in info["modules"]


def test_lan_ota_prepare_module_drift_and_headless_strict_key(pylotos_env, monkeypatch):
    ota = pylotos_env["ota"]
    cfg = pylotos_env["cfg"]
    pylotos = pylotos_env["pylotos"]
    LanOtaServer = pylotos_env["LanOtaServer"]

    async def _run():
        fake_hal = _FakeHal(profile="minimal", modules=("mdns",), caps=())
        fake_sys_ota = _FakeSysOta()
        monkeypatch.setattr(ota, "hal", fake_hal)
        monkeypatch.setattr(ota, "sys_ota", fake_sys_ota)
        monkeypatch.setattr(pylotos, "modules", lambda: list(fake_hal._info["modules"]))
        monkeypatch.setattr(pylotos, "has_module", lambda name: name in fake_hal._info["modules"])

        monkeypatch.setitem(cfg._data, "ota_key", "")
        monkeypatch.setitem(cfg._data, "admin_pass", "")

        class _FakeWriter:
            def __init__(self):
                self.buf = bytearray()

            def write(self, data):
                self.buf.extend(data)

            async def drain(self):
                return None

            def get_extra_info(self, name, default=None):
                return ("127.0.0.1", 12345)

        srv = LanOtaServer(ota_manager=ota.ota_mgr)
        srv.bound_port = 8266

        # 1) Module drift blocks with 409 before auth
        w1 = _FakeWriter()
        st1, body1 = await srv._handle_prepare(
            {
                "mode": "push",
                "board_id": "m5stack_atoms3r",
                "size": 1024,
                "sha256": "a" * 64,
                "version": "1.0.0",
                "target_modules": [],
            },
            w1,
        )
        assert st1 == 409
        assert body1["code"] == "module_drift"

        # 2) force_module_change=True with missing display_ui & unset ota_key -> 403
        w2 = _FakeWriter()
        st2, _body2 = await srv._handle_prepare(
            {
                "mode": "push",
                "board_id": "m5stack_atoms3r",
                "size": 1024,
                "sha256": "a" * 64,
                "version": "1.0.0",
                "target_modules": [],
                "force_module_change": True,
            },
            w2,
        )
        assert st2 == 403

        # 3) Setting ota_key & providing valid SHA-256 challenge digest authorizes (200)
        monkeypatch.setitem(cfg._data, "ota_key", "supersecret")
        nonce = srv._issue_nonce()
        sha = "a" * 64
        digest = hashlib.sha256(f"{nonce}:supersecret:{sha}".encode()).hexdigest()

        w3 = _FakeWriter()
        st3, body3 = await srv._handle_prepare(
            {
                "mode": "push",
                "board_id": "m5stack_atoms3r",
                "size": 1024,
                "sha256": sha,
                "version": "1.0.0",
                "target_modules": [],
                "force_module_change": True,
                "nonce": nonce,
                "auth_digest": digest,
            },
            w3,
        )
        assert st3 == 200
        assert body3["authorized"] is True

    asyncio.run(_run())


def test_minimal_headless_os_boot_isolates_boot_app_import_error(pylotos_env, monkeypatch):
    app_store = pylotos_env["app_store"]
    cfg = pylotos_env["cfg"]
    pylotos = pylotos_env["pylotos"]

    hidden = (
        "pylotos.ui",
        "pylotos.git_sync",
        "pylotos.tui",
        "pylotos.improv_ble",
        "pylotos.mdns",
        "pylotos.captive_dns",
        "pylotos.web_service",
    )
    saved = {k: sys.modules.get(k, "__MISSING__") for k in hidden}
    for k in hidden:
        sys.modules[k] = None

    try:
        import pylotos.os as os_mod

        importlib.reload(os_mod)
        assert os_mod.WebService is None

        fake_hal = _FakeHal(profile="minimal", modules=("mdns",), caps=())
        fake_sys_ota = _FakeSysOta()
        fake_sys_ota._st["rollback_pending"] = True
        sys.modules["sys_ota"] = _make_sys_ota_module(fake_sys_ota)
        monkeypatch.setattr(os_mod, "hal", fake_hal)
        monkeypatch.setattr(pylotos, "sys_ota", fake_sys_ota)
        monkeypatch.setitem(cfg._data, "boot_mode", "app")
        monkeypatch.setitem(cfg._data, "boot_app", "camera_app")
        monkeypatch.setattr(os_mod, "consume_boot_once_app", lambda: "")
        monkeypatch.setattr(os_mod.wifi, "poll", lambda: None)
        monkeypatch.setattr(os_mod.wifi, "has_network", lambda: False)
        monkeypatch.setattr(os_mod.wifi, "start_rescue_ap_if_unconfigured", lambda: None)
        monkeypatch.setattr(os_mod.wifi, "is_ap_active", lambda: False)
        monkeypatch.setattr(os_mod.wifi, "is_connected", lambda: False)
        monkeypatch.setattr(os_mod.wifi, "status", lambda: {})
        monkeypatch.setattr(os_mod.services, "start_boot_services", lambda: asyncio.sleep(0))

        shell = os_mod.PylotOSShell()
        assert shell.cv.present is False
        assert isinstance(shell.web_svc, os_mod._HeadlessWebService)
        shell.tty.print_prompt = lambda: None
        shell.tty.poll_once = lambda: None
        shell.lan_ota.start = lambda *a, **kw: asyncio.sleep(0)
        shell.lan_ota.stop = lambda *a, **kw: asyncio.sleep(0)

        async def _fail_import(*args, **kwargs):
            raise ImportError("No module named 'hal.camera'")

        monkeypatch.setattr(shell, "start_app_async", _fail_import)

        async def _drive():
            task = asyncio.create_task(shell.run_async())
            for _ in range(25):
                if shell._boot_confirmed:
                    shell.running = False
                    break
                await asyncio.sleep(0.02)
            shell.running = False
            await task

        asyncio.run(_drive())
        assert fake_sys_ota.confirmed is True
        logs = app_store.log_buf.read_since(0)["lines"]
        assert any("missing firmware module" in item["text"] for item in logs)
    finally:
        for k, val in saved.items():
            if val == "__MISSING__":
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = val


def test_tty_modules_command(pylotos_env, monkeypatch):
    pylotos = pylotos_env["pylotos"]
    tty = pylotos_env["tty"]

    monkeypatch.setattr(pylotos, "build_profile", lambda: "vision_camera")
    monkeypatch.setattr(pylotos, "modules", lambda: ["camera", "display_ui", "mdns"])

    txt, act = tty.execute_command("modules")
    assert act is None
    assert "vision_camera" in txt
    assert "camera, display_ui, mdns" in txt

    js, act2 = tty.execute_command("modules json")
    assert act2 is None
    data = json.loads(js)
    assert data["build_profile"] == "vision_camera"
    assert data["modules"] == ["camera", "display_ui", "mdns"]


def test_ci_workflows_and_site_builder_outputs(tmp_path):
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for board_id in ("m5stack_cardputer_adv", "m5stack_atoms3r", "m5stack_nanoc6"):
        assert board_id in ci_text
    assert "vision_camera" in ci_text
    assert "minimal" in ci_text
    assert "pylotos-m5stack_cardputer_adv-default-firmware" in ci_text

    custom_wf = (REPO_ROOT / ".github" / "workflows" / "custom-firmware.yml").read_text(
        encoding="utf-8"
    )
    assert "workflow_dispatch" in custom_wf
    assert "espressif/idf:v5.5.6" in custom_wf

    site_out = tmp_path / "site"
    build_site.build_site(output_dir=site_out)
    assert (site_out / "flash" / "modules_catalog.json").is_file()
    assert (site_out / "flash" / "module_builder.js").is_file()
    index_html = (site_out / "flash" / "index.html").read_text(encoding="utf-8")
    assert "mod-builder-panel" in index_html
    assert "module_builder.js" in index_html
