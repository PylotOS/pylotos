---
name: pylotos-dev
description: Develop, build, simulate, test, and deploy firmware and MicroPython apps for PylotOS across 30+ ESP32 / ESP32-S3 / ESP32-C3 / ESP32-C6 boards using the unified asymmetric OTA architecture, C-HAL drivers, pylotos-sdk UI toolkit, and LAN MCP Bridge.
---

# PylotOS Developer & Agent Skill

Use this skill whenever working inside the `PylotOS/pylotos` firmware repository, the `PylotOS/pylotos-sdk` UI/simulator package, or deploying MicroPython apps to a PylotOS board over LAN/USB.

## 1. Non-Negotiable Architecture Rules

1. **Never patch the upstream `micropython/` git submodule locally.** All C extensions live in `cmodules/`, all hardware drivers live in `drivers/`, all board definitions live in `boards/<board_id>/`, and all frozen OS Python modules live in `kernel/pylotos/`.
2. **MicroPython Compatibility inside `kernel/` and `libs/pylotos-sdk/src/pylotos/`:**
   - Do **not** use CPython-only string methods (`str.removeprefix`, `str.removesuffix`, `str.isascii`).
   - Do **not** use unsupported encodings like `"latin-1"` (`bytes.decode("utf-8", "ignore")` or `"".join(chr(b) for b in data)`).
   - Avoid `os.path` and `os.makedirs`; use `app_store` helpers or manual `/` splits.
   - Keep `ruff` clean (`ruff check tools kernel tests`).
3. **Asymmetric Recovery-OTA (`asym-v1`) Size Budgets:**
   - Every SoC Recovery binary (`recovery-{esp32,esp32s3,esp32c3,esp32c6}.bin` in `ota_1`, `768 KiB`) MUST stay `<= 736 KiB` (`753,664 B`).
   - Every main PylotOS binary (`*-ota.bin` in `ota_0`) MUST stay `<= ota_0_size - 32 KiB` (`2,195,456 B` on 4 MiB boards like `m5stack_nanoc6`, which runs RISC-V + NimBLE BLE + Wi-Fi 6!).
   - Partition layout is unified across all 30 boards (`partitions/partitions_{4,8,16}MiB_asym_ota.csv`): `nvs @ 0x9000 (24 KiB)`, `otadata @ 0xF000`, `phy_init @ 0x11000`, `nvs_keys @ 0x12000 (4 KiB)`, `coredump @ 0x13000 (52 KiB)`, `ota_0 @ 0x20000`, `ota_1 (768 KiB)`, `vfs`.
4. **C / Python Documentation & Sync:**
   - Every C function/module needs Doxygen headers (`/** ... */`); every Python module/public function needs docstrings.
   - Whenever adding or changing exports in `cmodules/hal/mod_hal.c`, `cmodules/sys_ota/mod_sys_ota.c`, or `cmodules/sys_web/mod_sys_web.c`, sync the matching `.pyi` stubs in `PylotOS/pylotos-sdk/src/{hal,sys_ota,sys_web}.pyi` and verify `tests/host_py/test_phase2a_security_and_diag.py`.
   - Use feature branches, Conventional Commits (`feat(...)`, `fix(...)`, `ci(...)`, `docs(...)`), and Squash & Merge PRs. Never push directly to `main`.

## 2. Repository Map

| Path | Purpose |
| :--- | :--- |
| `boards/<board_id>/` | 30 board configs (`board.json`, `board_init.c`, `sdkconfig.board`, `mpconfigboard.*`) |
| `boards/common/` | Shared CMake (`pylotos_common.cmake`), `sdkconfig.common`, `sdkconfig.c6_4mb_nimble`, opt-in security overlays (`sdkconfig.security_*`, `sdkconfig.debug_sanitizers`) |
| `cmodules/hal/` | Core C-HAL MicroPython module (`hal`: display, input, power, `esp_pm`, IMU, RTC, SD, mDNS, coredump) |
| `cmodules/sys_ota/` | Asymmetric OTA staging, ECDSA-P256 verification, offline SD recovery (`pylot_ota_nvs.h`, `mod_sys_ota.c`) |
| `cmodules/sys_web/` | Core 0 C HTTP/HTTPS Web Dashboard (`:80`/`:443`), Control Center Admin (`:8080`/`:8443`), Captive Portal redirects, and native C SSHv2 (`:22`) |
| `recovery/` | Ultra-minimal pure-C 4-SoC Pull + Token-guarded Push Recovery (`ota_1`) |
| `kernel/pylotos/` | Frozen MicroPython OS (`os.py`, `post.py`, `ota.py`, `lan_ota.py`, `wifi.py`, `captive_dns.py`, `improv.py`, `storage.py`, `policy.py`, `tty.py`, `tui.py`, `mdns.py`) |
| `libs/pylotos-sdk/` | Submodule (`PylotOS/pylotos-sdk`): adaptive `pylotos.ui` toolkit, IDE `.pyi` stubs, `ui_renderer.js`, and `pylotos-sim` |
| `tools/` | `build.py`, `gen_manifest.py`, `sign_release.py`, `provision.py`, `mcp_bridge/` |

## 3. Standard Verification Commands

Run host linting and tests before opening any PR:

```bash
ruff check tools kernel tests
PYTHONPATH=kernel:tools:libs/pylotos-sdk/src pytest tests/host_py -v
```

Inside `PylotOS/pylotos-sdk`:

```bash
ruff check src tests
pytest -v
```

## 4. Building Firmware & Recovery (ESP-IDF v5.5.6)

```bash
# Build all 4 SoC recovery images (<= 736 KiB gate enforced automatically):
python3 tools/build.py --build-recovery all

# Build a board (e.g. Xtensa S3 or RISC-V C6 + NimBLE):
python3 tools/build.py --board m5stack_cardputer_adv
python3 tools/build.py --board m5stack_nanoc6

# Modular firmware selection (presets, +/- deltas, interactive TUI, saved profiles):
python3 tools/build.py --board m5stack_atoms3r --profile vision_camera --list-modules
python3 tools/build.py --board m5stack_cardputer_adv --modules +camera,-nfc,-sshd
python3 tools/build.py --board m5stack_atoms3r --configure

# Opt-in security / sanitizer builds:
python3 tools/build.py --board m5stack_cardputer_adv --security-profile hmac_nvs
python3 tools/build.py --board m5stack_cardputer_adv --debug-sanitizers
```

## 5. Developing & Testing Apps with `pylotos-sdk` + `pylotos-sim`

Apps live under `/apps/<name>.py` or `/apps/<pkg>/main.py` and use `import pylotos.ui as ui`:

- Declare reactive `ui.State`, `ui.Screen`s, `ui.Card`/`ui.Grid`/`ui.Metric`/`ui.Gauge`/`ui.Sparkline`/`ui.Button`/`ui.Slider`/`ui.Switch`, and `@app.every(ms)` timers.
- Preview locally across display profiles without hardware:
  ```bash
  pylotos-sim my_app.py --board m5stack_cardputer_adv --port 8080
  ```

## 6. Deploying & Debugging Over LAN via MCP Bridge (`tools/mcp_bridge`)

When a physical PylotOS device is reachable on the LAN (`:8266`), prefer the MCP Bridge (`python3 -m tools.mcp_bridge`) over manual `curl` calls:

1. Call `discover_devices` to locate `<hostname>.local` via `_pylotos._tcp.local.` mDNS.
2. Call `describe_board` to inspect board ID, capabilities (`hal.has_cap`), free heap, and `asym-v1` OTA state.
3. Call `deploy_app(path="my_app.py", content=..., run=True, rollback_guard=True)` for atomic SHA-256 upload with automatic `.bak` crash rollback.
4. Call `read_logs`, `capture_screenshot` (returns live PNG of the physical screen), `send_input`, `run_tty`, and `read_coredump` to inspect behavior and diagnose panics.
5. For firmware updates, call `trigger_ota` first without `confirm=True` (dry-run), inspect the target slot/version, and only pass `confirm=True` after explicit user approval.
