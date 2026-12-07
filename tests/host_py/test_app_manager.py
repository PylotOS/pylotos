"""Host unit & loopback HTTP integration tests for Phase 6.1 App Manager Engine."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _install_app_mgr_mocks(
    tmp_path: Path,
    *,
    ota_key: str = "",
    boot_btn: bool = False,
):
    """Install stateful `hal`, `sys_ota`, `framebuf`, and isolated `app_store` root."""
    nvs_store: dict[tuple[str, str], str] = {}
    if ota_key:
        nvs_store[("pylotos", "cfg")] = json.dumps({"ver": 1, "ota_key": ota_key})

    heap_state = {"free": 180 * 1024}
    beeps: list[tuple[int, int, int]] = []
    splash_updates: list[tuple] = []

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "audio", "wifi", "ble"]
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.2.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps
    hal_mod.mem_info = lambda: {
        "heap_free_bytes": heap_state["free"],
        "heap_min_free_bytes": heap_state["free"],
        "heap_largest_block_bytes": 110 * 1024,
        "dma_free_bytes": 120 * 1024,
        "dma_largest_block_bytes": 90 * 1024,
        "psram_bytes": 0,
        "oom_count": 0,
        "oom_last_size": 0,
        "oom_last_caps": 0,
    }
    hal_mod.describe = lambda: {
        "kernel_version": "0.2.0-test",
        "api_version": 3,
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": hal_mod.mem_info(),
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }
    hal_mod.display_info = lambda: {
        "present": True,
        "controller": "ST7789V2",
        "width": 240,
        "height": 135,
    }
    hal_mod.display_backlight = lambda _p: None
    hal_mod.display_fill = lambda _c: None
    hal_mod.display_blit = lambda *_a: None
    hal_mod.display_stream = lambda _e=None: False
    hal_mod.boot_splash = lambda: splash_updates.append(("SPLASH",))
    hal_mod.boot_splash_progress = lambda *a: splash_updates.append(a)
    hal_mod.power_status = lambda: {"pmic": "GPIO_ADC", "present": True, "battery_mv": 4100, "battery_pct": 92}
    hal_mod.buf_hash = lambda buf, off=0, length=None: sum(memoryview(buf)[off : off + (length or len(buf) - off)])
    hal_mod.input_poll = lambda: None
    hal_mod.boot_btn_pressed = lambda: boot_btn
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
        "slot_size": 0x300000,
    }
    ota_mod.confirm_boot = lambda: True
    ota_mod.http_get = lambda url, headers=None, max_bytes=65536: (404, b"", "")

    fb_mod = types.ModuleType("framebuf")
    fb_mod.RGB565 = 1

    class DummyFB:
        def __init__(self, buf, w, h, fmt):
            self.buf, self.w, self.h, self.fmt = buf, w, h, fmt

        def fill(self, _c):
            pass

        def rect(self, *_a):
            pass

        def fill_rect(self, *_a):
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
    if not hasattr(os, "statvfs"):
        os.statvfs = lambda _p: (4096, 4096, 512, 400, 400, 0, 0, 0, 0, 255)  # type: ignore[attr-defined]

    for m in [name for name in list(sys.modules) if name == "pylotos" or name.startswith("pylotos.")]:
        sys.modules.pop(m, None)

    apps_dir = tmp_path / "apps"
    apps_dir.mkdir(parents=True, exist_ok=True)
    app_store = importlib.import_module("pylotos.app_store")
    app_store.set_root(str(apps_dir))
    app_store.log_buf.clear()

    return {"apps_dir": apps_dir, "heap": heap_state, "nvs": nvs_store, "beeps": beeps}


def _http_req(
    url: str,
    *,
    method: str = "GET",
    body: bytes | dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    hdrs = dict(headers or {})
    data = None
    if isinstance(body, dict):
        data = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    elif isinstance(body, (bytes, bytearray)):
        data = bytes(body)
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return (resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read())
    except urllib.error.HTTPError as exc:
        return (exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read())


async def _do(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


def test_app_store_safety_atomic_backup_and_config(tmp_path: Path) -> None:
    """Verify path sandboxing, atomic SHA-256 upload, `.bak` rollback, and deep-merge config."""
    env = _install_app_mgr_mocks(tmp_path)
    app_store = importlib.import_module("pylotos.app_store")

    # 1. Path traversal / hidden dir protection (supports up to 4 segments for pkg/screens/*.py)
    for bad in ("../evil.py", "/abs.py", "a/b/c/d/e.py", ".meta/foo.json", "foo\\bar.py", ""):
        try:
            app_store.resolve_apps_path(bad)
            raise AssertionError(f"Expected ValueError for {bad!r}")
        except ValueError:
            pass

    # 2. Atomic upload with valid SHA-256 + backup + failed SHA rollback preservation
    w = app_store.AtomicFileWriter()
    v1 = b"print('version 1')\n"
    w.begin("demo.py", expected_sha256=hashlib.sha256(v1).hexdigest())
    w.write(v1)
    r1 = w.finish()
    assert r1["backed_up"] is False
    assert (env["apps_dir"] / "demo.py").read_bytes() == v1

    # Attempt corrupted upload -> old demo.py MUST stay intact
    w2 = app_store.AtomicFileWriter()
    w2.begin("demo.py", expected_sha256="0" * 64)
    w2.write(b"print('corrupted')\n")
    try:
        w2.finish()
        raise AssertionError("Expected SHA-256 mismatch error")
    except ValueError:
        pass
    assert (env["apps_dir"] / "demo.py").read_bytes() == v1

    # Valid v2 upload -> creates .bak/demo.py -> rollback restores v1
    v2 = b"print('version 2')\n"
    w3 = app_store.AtomicFileWriter()
    w3.begin("demo.py", expected_sha256=hashlib.sha256(v2).hexdigest())
    w3.write(v2)
    r3 = w3.finish()
    assert r3["backed_up"] is True
    assert (env["apps_dir"] / "demo.py").read_bytes() == v2

    app_store.rollback_app("demo")
    assert (env["apps_dir"] / "demo.py").read_bytes() == v1

    # 3. Companion config merge vs replace + meta provenance
    app_store.write_app_config("demo", {"room": "Kitchen", "cal": {"offset": 1.5, "scale": 1.0}})
    merged = app_store.update_app_config("demo", {"cal": {"offset": 2.2}, "role": "sensor"}, mode="merge")
    assert merged == {"room": "Kitchen", "cal": {"offset": 2.2, "scale": 1.0}, "role": "sensor"}

    app_store.write_app_meta("demo", {"repo": "PylotOS/sample-apps", "ref": "main", "commit": "abc1234"})
    inv = app_store.list_apps()
    assert len(inv["apps"]) == 1
    assert inv["apps"][0]["meta"]["commit"] == "abc1234"


def test_lan_app_manager_end_to_end_with_key(tmp_path: Path) -> None:
    """Exercise `/api/apps/*` auth, upload, run, logs, Dev Hooks, stop, rollback & delete."""
    env = _install_app_mgr_mocks(tmp_path, ota_key="DevSecretKey")
    os_mod = importlib.import_module("pylotos.os")
    ota_mod = importlib.import_module("pylotos.ota")

    async def scenario() -> None:
        shell = os_mod.PylotOSShell()
        await shell.lan_ota.start("127.0.0.1", 0)
        base = f"http://127.0.0.1:{shell.lan_ota.bound_port}"

        try:
            # 1. Public list yields fresh nonce + storage stats
            st_c, _, raw_l = await _do(_http_req, f"{base}/api/apps/list")
            assert st_c == 200
            list_obj = json.loads(raw_l)
            nonce = list_obj["nonce"]
            assert list_obj["storage"]["free_kb"] > 0

            # 2. Protected routes reject missing X-Pylot-Token
            unauth_c, _, _ = await _do(_http_req, f"{base}/api/apps/logs")
            assert unauth_c == 401

            # 3. Acquire 30-min sliding Dev Session Token via SHA-256 challenge-response
            digest = ota_mod.sha256_hex(f"{nonce}:DevSecretKey:apps-session")
            ac, _, araw = await _do(
                _http_req,
                f"{base}/api/apps/auth",
                method="POST",
                body={"nonce": nonce, "auth_digest": digest},
            )
            assert ac == 200
            auth_data = json.loads(araw)
            token = auth_data["token"]
            assert auth_data["ttl_sec"] == 1800
            tok_hdr = {"X-Pylot-Token": token}

            # 4. Upload v1 app + config merge + meta provenance + run
            v1_src = (
                b"import asyncio\n"
                b"from pylotos import app_config\n"
                b"cfg = app_config.load({'room': 'default', 'step': 1})\n"
                b"TELEMETRY = {'room': cfg['room'], 'step': cfg['step'], 'pings': 0}\n"
                b"def do_ping(arg=None):\n"
                b"    TELEMETRY['pings'] += 1\n"
                b"    print('PING', TELEMETRY['pings'], arg)\n"
                b"    return {'pong': TELEMETRY['pings']}\n"
                b"ACTIONS = {'ping': do_ping}\n"
                b"async def run(cv):\n"
                b"    print('BOOTED', cfg['room'], cfg['local_cal'])\n"
                b"    while not should_stop():\n"
                b"        await asyncio.sleep(0.03)\n"
            )
            sha_v1 = hashlib.sha256(v1_src).hexdigest()

            # Pre-seed local calibration key on device, then merge shared config
            await _do(
                _http_req,
                f"{base}/api/apps/config",
                method="POST",
                headers=tok_hdr,
                body={"app": "sensor", "mode": "replace", "config": {"local_cal": 42, "room": "Old"}},
            )
            mc, _, mraw = await _do(
                _http_req,
                f"{base}/api/apps/config",
                method="POST",
                headers=tok_hdr,
                body={"app": "sensor", "mode": "merge", "config": {"room": "StudioA"}},
            )
            assert mc == 200
            assert json.loads(mraw)["config"] == {"local_cal": 42, "room": "StudioA"}

            up_hdrs = {
                **tok_hdr,
                "X-Pylot-SHA256": sha_v1,
                "X-Pylot-Meta": json.dumps({"repo": "PylotOS/apps", "ref": "main", "commit": "111aaaa"}),
            }
            uc, _, uraw = await _do(
                _http_req,
                f"{base}/api/apps/upload?path=sensor.py&run=1",
                method="POST",
                headers=up_hdrs,
                body=v1_src,
            )
            assert uc == 200
            assert json.loads(uraw)["started"] is True
            await asyncio.sleep(0.08)

            # 5. Inspect live Wi-Fi logs, TELEMETRY, Heap delta & invoke ACTIONS RPC
            lc, _, lraw = await _do(_http_req, f"{base}/api/apps/logs?since=0", headers=tok_hdr)
            assert lc == 200
            logs_obj = json.loads(lraw)
            assert logs_obj["running"] is True
            assert any("BOOTED StudioA 42" in ln["text"] for ln in logs_obj["lines"])
            seq1 = logs_obj["seq"]

            # Simulate heap allocation while app is running to verify heap_delta_kb
            env["heap"]["free"] = 164 * 1024
            sc, _, sraw = await _do(_http_req, f"{base}/api/apps/state", headers=tok_hdr)
            assert sc == 200
            st_obj = json.loads(sraw)
            assert st_obj["telemetry"]["room"] == "StudioA"
            assert "ping" in st_obj["actions"]
            assert st_obj["heap_delta_kb"] == -16

            rc, _, rraw = await _do(
                _http_req,
                f"{base}/api/apps/action",
                method="POST",
                headers=tok_hdr,
                body={"action": "ping", "args": "hello"},
            )
            assert rc == 200
            assert json.loads(rraw)["result"] == {"pong": 1}

            # Incremental log read (since=seq1) catches the ping stdout line!
            _, _, l2raw = await _do(_http_req, f"{base}/api/apps/logs?since={seq1}", headers=tok_hdr)
            assert any("PING 1 hello" in ln["text"] for ln in json.loads(l2raw)["lines"])

            # 6. Read back raw file with SHA header & stop running app
            rd_c, rd_h, rd_b = await _do(_http_req, f"{base}/api/apps/read?path=sensor.py", headers=tok_hdr)
            assert rd_c == 200 and rd_b == v1_src and rd_h["x-pylot-sha256"] == sha_v1

            stc, _, _ = await _do(_http_req, f"{base}/api/apps/stop", method="POST", headers=tok_hdr, body={})
            assert stc == 200
            await asyncio.sleep(0.05)
            assert shell.app_running is False

            # 7. Upload crashing v2 with rollback_guard=1 -> auto-rolls back to v1!
            env["heap"]["free"] = 180 * 1024
            bad_v2 = b"raise RuntimeError('boom on startup')\n"
            bad_c, _, _ = await _do(
                _http_req,
                f"{base}/api/apps/upload?path=sensor.py&run=1&rollback_guard=1",
                method="POST",
                headers={**tok_hdr, "X-Pylot-SHA256": hashlib.sha256(bad_v2).hexdigest()},
                body=bad_v2,
            )
            assert bad_c == 200
            await asyncio.sleep(0.1)
            assert (env["apps_dir"] / "sensor.py").read_bytes() == v1_src
            _, _, l3raw = await _do(_http_req, f"{base}/api/apps/logs?since={seq1}", headers=tok_hdr)
            l3 = json.loads(l3raw)
            assert l3["last_exit"] == "rolled_back"
            assert any("ROLLBACK" in ln["text"] for ln in l3["lines"])

            # 8. Autostart toggle + delete app + config
            auc, _, auraw = await _do(
                _http_req,
                f"{base}/api/apps/autostart",
                method="POST",
                headers=tok_hdr,
                body={"app": "sensor"},
            )
            assert auc == 200 and json.loads(auraw)["boot_app"] == "sensor"

            dc, _, _ = await _do(
                _http_req,
                f"{base}/api/apps/delete",
                method="POST",
                headers=tok_hdr,
                body={"app": "sensor", "include_config": True},
            )
            assert dc == 200
            assert not (env["apps_dir"] / "sensor.py").exists()
            assert not (env["apps_dir"] / "sensor.json").exists()
        finally:
            await shell.lan_ota.stop()

    asyncio.run(scenario())


def test_confirm_dialog_session_boot_escape_and_tty(tmp_path: Path) -> None:
    """Verify no-key ConfirmDialog dev session, Boot-btn safe-boot escape, and TTY `apps` CLI."""
    # 1. No ota_key -> ConfirmDialog requested once, grants 30-min session
    _install_app_mgr_mocks(tmp_path, ota_key="", boot_btn=True)
    os_mod = importlib.import_module("pylotos.os")
    tty_mod = importlib.import_module("pylotos.tty")
    cfg = importlib.import_module("pylotos.config").cfg
    app_store = importlib.import_module("pylotos.app_store")

    async def confirm_scenario() -> None:
        shell = os_mod.PylotOSShell()
        await shell.lan_ota.start("127.0.0.1", 0)
        base = f"http://127.0.0.1:{shell.lan_ota.bound_port}"
        try:
            async def auto_approve():
                while shell._modal is None:
                    await asyncio.sleep(0.01)
                shell._modal._resolve(True)
                shell._modal = None

            approver = asyncio.create_task(auto_approve())
            ac, _, araw = await _do(
                _http_req,
                f"{base}/api/apps/auth",
                method="POST",
                body={"scope": "Browser Studio"},
            )
            await approver
            assert ac == 200
            token = json.loads(araw)["token"]

            # Subsequent protected upload works WITHOUT triggering ConfirmDialog again!
            assert shell._modal is None
            src = b"print('hi from safe app')\n"
            uc, _, _ = await _do(
                _http_req,
                f"{base}/api/apps/upload?path=demo_safe.py",
                method="POST",
                headers={"X-Pylot-Token": token, "X-Pylot-SHA256": hashlib.sha256(src).hexdigest()},
                body=src,
            )
            assert uc == 200
        finally:
            await shell.lan_ota.stop()

    asyncio.run(confirm_scenario())

    # 2. TTY subcommands + Safe-boot bypass when Boot button (G0/BtnA) is held
    shell2 = os_mod.PylotOSShell()
    out_auto, _ = tty_mod.execute_command("apps autostart demo_safe", shell2)
    assert "demo_safe" in out_auto
    assert cfg.get("boot_mode") == "app" and cfg.get("boot_app") == "demo_safe"

    out_cfg, _ = tty_mod.execute_command('apps config demo_safe {"mode":"field"}', shell2)
    assert '"field"' in out_cfg

    out_ls, _ = tty_mod.execute_command("apps", shell2)
    assert "demo_safe.py" in out_ls and "BOOT" in out_ls and "CFG" in out_ls

    # Run `shell2.run_async()` briefly while `boot_btn_pressed()` == True -> must NOT auto-start!
    async def check_safe_boot() -> None:
        task = asyncio.create_task(shell2.run_async())
        await asyncio.sleep(0.05)
        assert shell2.app_running is False
        shell2.running = False
        await task

    asyncio.run(check_safe_boot())

    out_rm, _ = tty_mod.execute_command("apps rm demo_safe", shell2)
    assert "Removed" in out_rm
    assert app_store.list_apps()["apps"] == []

    # 3. MicroPython-safe normalize_app_name & AppLogBuffer newline handling
    assert app_store.normalize_app_name("/apps/hello_pylot-2.py") == "hello_pylot-2"
    for bad_name in ("app.space", "árvíz", "a/b/c", "../evil", "bad$char"):
        with pytest.raises(ValueError):
            app_store.normalize_app_name(bad_name)

    buf = app_store.AppLogBuffer()
    buf.append("line1\r\nline2\n")
    buf.append("line3\rline4")
    lines = [ln["text"] for ln in buf.read_since(0)["lines"]]
    assert lines == ["line1", "line2", "line3", "line4"]


def test_js_app_mgr_templates_bundles_and_syntax() -> None:
    """Verify `website/app_mgr.js`, `github_source.js`, & `apps_ui.js` syntax, configs, and GitHub client."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js not installed")

    app_mgr_js = (REPO_ROOT / "website" / "app_mgr.js").as_posix()
    github_js = (REPO_ROOT / "website" / "github_source.js").as_posix()
    apps_ui_js = (REPO_ROOT / "website" / "apps_ui.js").as_posix()

    subprocess.run([node, "--check", app_mgr_js], check=True)
    subprocess.run([node, "--check", github_js], check=True)
    subprocess.run([node, "--check", apps_ui_js], check=True)

    script = f"""
const Apps = require({json.dumps(app_mgr_js)});
if (!Apps.validateAppName("sensor_node-1").ok) throw new Error("valid name rejected");
if (Apps.validateAppName("../bad").ok) throw new Error("traversal accepted");

const merged = Apps.deepMerge(
  {{ room: "Default", net: {{ topic: "lab/a", qos: 0 }}, pins: [1, 2] }},
  {{ net: {{ topic: "lab/b" }} }}
);
if (merged.net.topic !== "lab/b" || merged.net.qos !== 0 || merged.room !== "Default") {{
  throw new Error("deepMerge failed: " + JSON.stringify(merged));
}}

const baseCfg = {{
  node: "{{{{hostname}}}}",
  endpoint: "mqtt://10.0.0.1/pylot/{{{{ip}}}}",
  slot: {{ "$int": "{{{{index1}}}}" }},
  enabled: {{ "$bool": "true" }},
  thresholds: {{ warn: 30, crit: 50 }},
}};
const overrides = {{
  "pylot-core2-01": {{
    role: "gateway",
    thresholds: {{ crit: 75 }},
  }},
}};
const dev = {{
  device_id: "m5stack_core2-aabbcc",
  hostname: "pylot-core2-01",
  ip: "10.189.20.42",
  mac: "AA:BB:CC:11:22:33",
  board_id: "m5stack_core2",
}};
const resolved = Apps.resolveConfigForDevice(baseCfg, overrides, dev, 2);
if (resolved.node !== "pylot-core2-01") throw new Error("hostname template failed");
if (resolved.endpoint !== "mqtt://10.0.0.1/pylot/10.189.20.42") throw new Error("ip template failed");
if (resolved.slot !== 3) throw new Error("expected integer slot 3, got " + typeof resolved.slot + ":" + resolved.slot);
if (resolved.enabled !== true) throw new Error("bool template failed");
if (resolved.role !== "gateway" || resolved.thresholds.warn !== 30 || resolved.thresholds.crit !== 75) {{
  throw new Error("override deep-merge failed: " + JSON.stringify(resolved));
}}

const bundle = Apps.exportAppBundle({{
  app_name: "sensor",
  files: [{{ path: "sensor.py", content: "print('hi')\\n" }}],
  base_config: baseCfg,
  device_overrides: overrides,
  deploy_mode: "code_merge",
}});
const roundtrip = Apps.importAppBundle(JSON.stringify(bundle));
if (roundtrip.app_name !== "sensor" || roundtrip.files[0].path !== "sensor.py") {{
  throw new Error("bundle roundtrip failed");
}}

if (Apps.parseActionArgInput("   ") !== undefined) throw new Error("empty arg failed");
if (Apps.parseActionArgInput("42") !== 42) throw new Error("int arg parse failed");
if (Apps.parseActionArgInput('{{"fast":true}}').fast !== true) throw new Error("json arg parse failed");
if (Apps.parseActionArgInput("hello world") !== "hello world") throw new Error("string arg failed");

const GH = require({json.dumps(github_js)});
const p1 = GH.parseRepoInput("https://github.com/PylotOS/sensor-node/tree/dev/apps/temp");
if (!p1.ok || p1.slug !== "PylotOS/sensor-node" || p1.hintRef !== "dev" || p1.hintSubpath !== "apps/temp") {{
  throw new Error("parseRepoInput HTTPS tree failed: " + JSON.stringify(p1));
}}
const p2 = GH.parseRepoInput("git@github.com:org/private-app.git");
if (!p2.ok || p2.slug !== "org/private-app") {{
  throw new Error("parseRepoInput SSH failed: " + JSON.stringify(p2));
}}

const utfTxt = "Helló PylotOS űáé🚀";
const dec = GH.decodeBase64Utf8(Buffer.from(utfTxt, "utf8").toString("base64"));
if (dec !== utfTxt) throw new Error("UTF-8 decode mismatch: " + dec);

const treeItems = [
  {{ type: "blob", path: "README.md" }},
  {{ type: "blob", path: "apps/temp/main.py" }},
  {{ type: "blob", path: "apps/temp/drivers.py" }},
  {{ type: "blob", path: "apps/temp/config.json" }},
  {{ type: "blob", path: "apps/temp/nested/ignore.py" }},
];
const ext = GH.extractAppEntriesFromTree(treeItems, "apps/temp");
if (ext.pyFiles.length !== 2 || ext.pyFiles[0].name !== "main.py" || !ext.configFile || ext.defaultAppName !== "temp") {{
  throw new Error("extractAppEntriesFromTree failed: " + JSON.stringify(ext));
}}

const driftSame = GH.isDeviceCommitOutdated(
  {{ apps: [{{ name: "temp", meta: {{ repo: "PylotOS/sensor-node", commit: "abc1234deadbeef" }} }}] }},
  "temp",
  "PylotOS/sensor-node",
  "abc1234deadbeef"
);
if (driftSame.outdated) throw new Error("matching commit reported outdated");
const driftOld = GH.isDeviceCommitOutdated(
  {{ apps: [{{ name: "temp", meta: {{ repo: "PylotOS/sensor-node", commit: "1111111" }} }}] }},
  "temp",
  "PylotOS/sensor-node",
  "2222222"
);
if (!driftOld.outdated) throw new Error("different commit not marked outdated");

(async () => {{
  const hdr = GH.buildHeaders("ghp_secret", "W/\\"etag1\\"");
  if (hdr.Authorization !== "Bearer ghp_secret" || hdr["If-None-Match"] !== "W/\\"etag1\\"") {{
    throw new Error("buildHeaders failed: " + JSON.stringify(hdr));
  }}
  const mockFetch = async (url, init) => {{
    if (url.endsWith("/commits/main") && init.headers["If-None-Match"] === "\\"e1\\"") {{
      return {{ status: 304, ok: false, headers: new Map([["ETag", "\\"e1\\""], ["X-RateLimit-Remaining", "4999"]]), json: async () => ({{}}) }};
    }}
    if (url.endsWith("/commits/main")) {{
      return {{
        status: 200,
        ok: true,
        headers: new Map([["ETag", "\\"e2\\""], ["X-RateLimit-Remaining", "4998"]]),
        json: async () => ({{ sha: "abcdef1234567", commit: {{ message: "feat: hi\\nbody", author: {{ name: "dev", date: "2026-11-30" }} }} }}),
      }};
    }}
    if (url.includes("/git/trees/")) {{
      return {{ status: 200, ok: true, headers: new Map(), json: async () => ({{ tree: treeItems }}) }};
    }}
    if (url.includes("/contents/apps/temp/main.py")) {{
      return {{ status: 200, ok: true, headers: new Map(), json: async () => ({{ encoding: "base64", content: Buffer.from("print('m')").toString("base64") }}) }};
    }}
    if (url.includes("/contents/apps/temp/drivers.py")) {{
      return {{ status: 200, ok: true, headers: new Map(), json: async () => ({{ encoding: "base64", content: Buffer.from("X=1").toString("base64") }}) }};
    }}
    if (url.includes("/contents/apps/temp/config.json")) {{
      return {{ status: 200, ok: true, headers: new Map(), json: async () => ({{ encoding: "base64", content: Buffer.from('{{"room":"Greenhouse"}}').toString("base64") }}) }};
    }}
    throw new Error("Unexpected mock fetch URL: " + url);
  }};

  const r304 = await GH.fetchHeadCommit("org", "repo", "main", "", "\\"e1\\"", mockFetch);
  if (r304.changed !== false || r304.etag !== "\\"e1\\"") throw new Error("304 handling failed");
  const r200 = await GH.fetchHeadCommit("org", "repo", "main", "", "\\"e0\\"", mockFetch);
  if (!r200.changed || r200.short_sha !== "abcdef1") throw new Error("200 head handling failed");

  const loaded = await GH.loadAppFromCommit("org", "repo", "abcdef1234567", "apps/temp", {{ pat: "tok", ref: "main", includeConfig: true }}, mockFetch);
  if (loaded.app_name !== "temp" || loaded.files.length !== 2 || loaded.files[0].path !== "temp/main.py" || !loaded.has_repo_config || loaded.base_config.room !== "Greenhouse" || loaded.meta.commit !== "abcdef1234567") {{
    throw new Error("loadAppFromCommit failed: " + JSON.stringify(loaded));
  }}
}})().catch((e) => {{ console.error(e); process.exit(1); }});
"""
    subprocess.run([node, "-e", script], check=True)


def test_device_git_autopull_token_protection_and_rollback(tmp_path: Path) -> None:
    """Verify write-only NVS `gh_token`, `:8266/api/apps/git/*`, 304 ETag, and 5s crash rollback."""
    env = _install_app_mgr_mocks(tmp_path, ota_key="dev-secret-key")
    cfg = importlib.import_module("pylotos.config").cfg
    policy_mod = importlib.import_module("pylotos.policy")
    os_mod = importlib.import_module("pylotos.os")
    tty_mod = importlib.import_module("pylotos.tty")
    app_store = importlib.import_module("pylotos.app_store")
    sys_ota_mod = sys.modules["sys_ota"]

    # Seed existing per-device config + working v1 app (for .bak crash-rollback test)
    v1_code = b"print('working-v1')\n"
    w = app_store.AtomicFileWriter()
    w.begin("sensor.py", make_backup=False)
    w.write(v1_code)
    w.finish()
    app_store.write_app_config("sensor", {"room": "Greenhouse-1", "interval_ms": 2000})

    state = {
        "sha": "1111111111111111111111111111111111111111",
        "etag": '"etag-v1"',
        "py": b"from pylotos import app_config\ncfg = app_config.load({'interval_ms': 1000, 'mode': 'git'})\nprint('pulled-v2', cfg['room'], cfg['interval_ms'], cfg['mode'])\n",
        "cfg_json": b'{"interval_ms": 1500, "git_flag": true}',
        "seen_auth": [],
    }

    def fake_http_get(url: str, headers=None, max_bytes=65536):
        hdrs = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
        if "authorization" in hdrs:
            state["seen_auth"].append(hdrs["authorization"])
        if url.endswith("/commits/main"):
            if hdrs.get("if-none-match") == state["etag"]:
                return (304, b"", state["etag"])
            return (200, state["sha"].encode("utf-8"), state["etag"])
        if "/contents/apps/sensor?ref=" in url:
            listing = [
                {"name": "main.py", "path": "apps/sensor/main.py", "type": "file"},
                {"name": "config.json", "path": "apps/sensor/config.json", "type": "file"},
            ]
            # Test single-file mode by returning single main or single sensor.py
            listing[0] = {"name": "sensor.py", "path": "apps/sensor/sensor.py", "type": "file"}
            return (200, json.dumps(listing).encode("utf-8"), "")
        if "sensor.py?ref=" in url:
            return (200, state["py"], "")
        if "config.json?ref=" in url:
            return (200, state["cfg_json"], "")
        return (404, b"", "")

    sys_ota_mod.http_get = fake_http_get

    async def scenario() -> None:
        shell = os_mod.PylotOSShell()
        await shell.lan_ota.start("127.0.0.1", 0)
        base = f"http://127.0.0.1:{shell.lan_ota.bound_port}"
        try:
            # 1. Authenticate dev session + configure Git Auto-Pull with private PAT
            lc, _, lraw = await _do(_http_req, f"{base}/api/apps/list")
            assert lc == 200
            nonce = json.loads(lraw)["nonce"]
            digest = hashlib.sha256(f"{nonce}:dev-secret-key:apps-session".encode()).hexdigest()
            ac, _, araw = await _do(
                _http_req,
                f"{base}/api/apps/auth",
                method="POST",
                body={"nonce": nonce, "auth_digest": digest, "scope": "Phase6.4"},
            )
            assert ac == 200
            tok_hdr = {"X-Pylot-Token": json.loads(araw)["token"]}

            cc, _, craw = await _do(
                _http_req,
                f"{base}/api/apps/git/config",
                method="POST",
                headers=tok_hdr,
                body={
                    "enabled": True,
                    "repo": "https://github.com/PylotOS/fleet-demos.git",
                    "ref": "main",
                    "subpath": "apps/sensor",
                    "app": "sensor",
                    "interval_s": 120,
                    "on_boot": True,
                    "merge_cfg": True,
                    "auto_run": True,
                    "gh_token": "github_pat_TOPSECRET123",
                },
            )
            assert cc == 200
            cfg_res = json.loads(craw)
            assert cfg_res["enabled"] is True
            assert cfg_res["repo"] == "PylotOS/fleet-demos"
            assert cfg_res["has_token"] is True
            assert b"github_pat_TOPSECRET123" not in craw

            # Verify NVS masking & hard policy denial over LAN
            assert cfg.public_dict()["gh_token"] == "********"
            assert policy_mod.evaluate("nvs.get", "gh_token", "lan")[0] == policy_mod.DENY

            gc_code, _, gc_raw = await _do(_http_req, f"{base}/api/apps/git/status")
            assert gc_code == 200
            assert b"github_pat_TOPSECRET123" not in gc_raw
            assert json.loads(gc_raw)["has_token"] is True

            # 2. Trigger pull -> verifies Bearer header, downloads .py, deep-merges config, keeps .bak!
            sc, _, sraw = await _do(
                _http_req, f"{base}/api/apps/git/sync", method="POST", headers=tok_hdr, body={}
            )
            assert sc == 200
            s_obj = json.loads(sraw)
            assert s_obj["updated"] is True and s_obj["commit"] == state["sha"]
            await asyncio.sleep(0.08)
            assert "Bearer github_pat_TOPSECRET123" in state["seen_auth"]
            merged_cfg = app_store.read_app_config("sensor")
            assert merged_cfg["room"] == "Greenhouse-1"
            assert merged_cfg["interval_ms"] == 1500
            assert merged_cfg["git_flag"] is True
            assert app_store.has_backup("sensor") is True

            # 3. Second pull without force hits 304 Not Modified!
            sc2, _, sraw2 = await _do(
                _http_req, f"{base}/api/apps/git/sync", method="POST", headers=tok_hdr, body={}
            )
            assert sc2 == 200 and json.loads(sraw2)["reason"] == "not_modified"

            # 4. Push broken v3 commit -> auto-rolls back to v2 within 5s crash guard!
            state["sha"] = "2222222222222222222222222222222222222222"
            state["etag"] = '"etag-v3"'
            state["py"] = b"raise RuntimeError('broken commit from git')\n"
            sc3, _, _ = await _do(
                _http_req, f"{base}/api/apps/git/sync", method="POST", headers=tok_hdr, body={}
            )
            assert sc3 == 200
            await asyncio.sleep(0.1)
            restored_bytes = (env["apps_dir"] / "sensor.py").read_bytes()
            assert b"pulled-v2" in restored_bytes
            assert shell._screens["apps"].last_exit == "rolled_back"

            # 5. Clear token via TTY & re-saving config preserves clear state
            out_tok, _ = tty_mod.execute_command("apps git token clear", shell)
            assert "Cleared" in out_tok
            out_st, _ = tty_mod.execute_command("apps git status", shell)
            assert '"has_token": false' in out_st.lower()
        finally:
            await shell.lan_ota.stop()

    asyncio.run(scenario())


def test_nested_package_paths_ppkg_v2_and_user_style(tmp_path: Path) -> None:
    """Support 4-segment package paths, pylot-app-v2 (.ppkg) dict/list files, and user.pcss."""
    env = _install_app_mgr_mocks(tmp_path)
    app_store = importlib.import_module("pylotos.app_store")

    assert app_store.resolve_apps_path("thermo/screens/overview.py")[0] == "thermo/screens/overview.py"
    assert app_store.resolve_apps_path("thermo/assets/ui/icon.bin")[0] == "thermo/assets/ui/icon.bin"
    for bad in ("thermo/a/b/c/d.py", "thermo/../evil.py"):
        with pytest.raises(ValueError):
            app_store.resolve_apps_path(bad)

    manifest_doc = {
        "id": "thermo",
        "name": "Modular Thermo",
        "version": "1.2.0",
        "entry": "main.py",
        "screens": ["overview"],
        "style": "style.pcss",
    }
    dict_bundle = {
        "format": "pylot-app-v2",
        "id": "thermo",
        "name": "Modular Thermo",
        "version": "1.2.0",
        "requires_caps": ["display"],
        "files": {
            "main.py": "from screens.overview import build_screen\n",
            "screens/__init__.py": "",
            "screens/overview.py": "def build_screen(): return 'std'\n",
            "screens/overview_round.py": "def build_screen(): return 'round'\n",
            "style.pcss": "@media (display: round) { Grid { cols: 1; } }\n",
            "manifest.json": json.dumps(manifest_doc),
        },
    }
    res = app_store.install_pylot_app_bundle(
        json.dumps(dict_bundle),
        board_caps=["display"],
    )
    assert res["ok"] is True
    assert res["format"] == "pylot-app-v2"
    assert "thermo/screens/overview.py" in res["files"]
    assert (env["apps_dir"] / "thermo" / "screens" / "overview_round.py").exists()

    inv = app_store.list_apps()
    app_entry = next(it for it in inv["apps"] if it["name"] == "thermo")
    assert "screens/overview.py" in app_entry["files"]
    assert "style.pcss" in app_entry["files"]
    assert app_entry["manifest"]["version"] == "1.2.0"
    assert app_entry["package_size"] >= app_entry["size"]

    # List form of files (synthesizes manifest.json when omitted)
    list_bundle = {
        "format": "pylot-app-v2",
        "id": "thermo_list",
        "name": "Thermo List",
        "version": "2.0.0",
        "description": "List files format test",
        "screens": ["main"],
        "style": "style.pcss",
        "board_caps": ["display"],
        "files": [
            {"path": "main.py", "content": "x = 1\n"},
            {"path": "screens/main.py", "content": "y = 2\n"},
            {"path": "style.pcss", "content": ":root { --accent: #10B981; }\n"},
        ],
    }
    res2 = app_store.install_pylot_app_bundle(json.dumps(list_bundle), board_caps=["display"])
    assert res2["ok"] is True
    inv2 = app_store.list_apps()
    app2 = next(it for it in inv2["apps"] if it["name"] == "thermo_list")
    assert "screens/main.py" in app2["files"]
    assert app2["manifest"]["style"] == "style.pcss"
    assert app2["manifest"]["description"] == "List files format test"

    # Global + per-app user.pcss round-trip
    app_store.write_user_style(":root { --bg: #010203; }\n")
    app_store.write_user_style(".kpi { accent: #F59E0B; }\n", app_name="thermo")
    combined_css = app_store.read_user_style("thermo")
    assert "--bg: #010203" in combined_css
    assert ".kpi { accent: #F59E0B; }" in combined_css


def test_app_runner_imports_and_unloads_package_screens(tmp_path: Path) -> None:
    """Package runner adds `/apps/<pkg>` to sys.path so `screens.*` imports cleanly and unloads on exit."""
    env = _install_app_mgr_mocks(tmp_path)
    app_store = importlib.import_module("pylotos.app_store")
    os_mod = importlib.import_module("pylotos.os")

    pkg_dir = env["apps_dir"] / "modpkg"
    (pkg_dir / "screens").mkdir(parents=True, exist_ok=True)
    (pkg_dir / "screens" / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "screens" / "overview.py").write_text("LABEL = 'FROM_OVERVIEW'\n", encoding="utf-8")
    (pkg_dir / "main.py").write_text("import screens.overview\nRESULT = screens.overview.LABEL\n", encoding="utf-8")

    shell = os_mod.PylotOSShell()
    runner = shell._screens["apps"]
    entry_abs = str(pkg_dir / "main.py")
    runner._prepare_isolation(entry_abs)
    try:
        ns: dict = {"__name__": "__main__", "__file__": entry_abs}
        exec(compile((pkg_dir / "main.py").read_text(encoding="utf-8"), entry_abs, "exec"), ns)
        assert ns["RESULT"] == "FROM_OVERVIEW"
        assert "screens" in sys.modules
        assert "screens.overview" in sys.modules
    finally:
        runner._teardown_isolation()

    assert "screens.overview" not in sys.modules
    assert "screens" not in sys.modules
    assert app_store.list_apps()["apps"][0]["is_package"] is True
