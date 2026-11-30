"""Host unit tests for Phase 8.2 pure-C microSD HAL (`hal_sdcard.c`) & `pylotos.storage`."""

from __future__ import annotations

import importlib
import json
import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _install_sd_mocks(tmp_path: Path):
    """Install stateful `hal`, `sys_ota`, `framebuf`, and `vfs` mocks for microSD tests."""
    sd_root = tmp_path / "sd"
    sd_apps = sd_root / "apps"
    sd_apps.mkdir(parents=True, exist_ok=True)
    internal_apps = tmp_path / "apps"
    internal_apps.mkdir(parents=True, exist_ok=True)

    sector_size = 512
    sector_count = 64
    backing = bytearray(sector_size * sector_count)
    sd_state: dict[str, object] = {
        "ready": False,
        "mounted_at": None,
        "deinit_calls": 0,
    }
    nvs_store: dict[tuple[str, str], str] = {}

    hal_mod = types.ModuleType("hal")
    caps = ["display", "keyboard", "sdcard", "wifi"]
    hal_mod.board_info = lambda: {
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "chip": "esp32s3",
        "hw_revision": "v1.0",
        "kernel_version": "0.1.0-test",
        "caps": list(caps),
    }
    hal_mod.has_cap = lambda c: c in caps
    hal_mod.describe = lambda: {
        "kernel_version": "0.1.0-test",
        "api_version": 3,
        "board_id": "m5stack_cardputer_adv",
        "board_name": "M5Stack Cardputer ADV",
        "hw_revision": "v1.0",
        "chip": "esp32s3",
        "caps": list(caps),
        "memory": {"heap_free_bytes": 196608, "psram_bytes": 0},
        "ota": {"running_slot": "ota_0", "rollback_pending": False},
    }
    hal_mod.display_info = lambda: {
        "present": True,
        "controller": "ST7789V2",
        "width": 240,
        "height": 135,
        "color_mode": "rgb565",
        "shape": "rect",
    }
    hal_mod.display_blit = lambda *_a: None
    hal_mod.power_status = lambda: {"pmic": "GPIO_ADC", "present": False}
    hal_mod.buf_hash = lambda buf, off=0, length=None: sum(
        memoryview(buf)[off : off + (length or len(buf) - off)]
    )
    hal_mod.nvs_get_str = lambda ns, k: nvs_store.get((ns, k))
    hal_mod.nvs_set_str = lambda ns, k, v: (nvs_store.__setitem__((ns, k), str(v)) is None)
    hal_mod.nvs_erase = lambda ns, k: (nvs_store.pop((ns, k), None) is not None)

    def _sd_info():
        return {
            "supported": True,
            "ready": bool(sd_state["ready"]),
            "spi_host": 2,
            "cs": 12,
            "sector_size": sector_size if sd_state["ready"] else 0,
            "sector_count": sector_count if sd_state["ready"] else 0,
            "size_mb": 32 if sd_state["ready"] else 0,
            "name": "SD32G" if sd_state["ready"] else "",
        }

    def _sd_init(_freq_khz: int = 16000):
        sd_state["ready"] = True
        return _sd_info()

    def _sd_deinit():
        sd_state["ready"] = False
        sd_state["deinit_calls"] = int(sd_state["deinit_calls"]) + 1

    def _sd_readblocks(blk: int, buf: bytearray):
        off = blk * sector_size
        buf[:] = backing[off : off + len(buf)]

    def _sd_writeblocks(blk: int, buf: bytes):
        off = blk * sector_size
        backing[off : off + len(buf)] = buf

    hal_mod.sd_init = _sd_init
    hal_mod.sd_deinit = _sd_deinit
    hal_mod.sd_info = _sd_info
    hal_mod.sd_readblocks = _sd_readblocks
    hal_mod.sd_writeblocks = _sd_writeblocks

    vfs_mod = types.ModuleType("vfs")

    def _vfs_mount(_dev, mp: str):
        sd_state["mounted_at"] = mp

    def _vfs_umount(_mp: str):
        sd_state["mounted_at"] = None

    vfs_mod.mount = _vfs_mount
    vfs_mod.umount = _vfs_umount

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
    sys.modules["vfs"] = vfs_mod
    sys.modules["sys_ota"] = ota_mod
    sys.modules["framebuf"] = fb_mod
    for mod_name in [m for m in list(sys.modules) if m == "pylotos" or m.startswith("pylotos.")]:
        sys.modules.pop(mod_name, None)

    return {"sd_root": sd_root, "sd_apps": sd_apps, "internal_apps": internal_apps, "state": sd_state}


def test_c_sdcard_driver_and_all_11_sd_board_profiles() -> None:
    """Verify `hal_sdcard.c` mutex locking and dedicated SPI pins on all SD-capable boards."""
    src = (REPO_ROOT / "drivers" / "storage" / "hal_sdcard.c").read_text(encoding="utf-8")
    assert src.count("hal_spi_bus_lock(") >= 3
    assert src.count("hal_spi_bus_unlock(") >= 3
    assert "sdspi_host_init_device" in src
    assert "sdmmc_card_init" in src
    assert "sdmmc_read_sectors" in src
    assert "sdmmc_write_sectors" in src

    dedicated_sd_boards = {
        "m5stack_cardputer_adv",
        "m5stack_cardputer",
        "lilygo_t_embed",
        "cyd_esp32_2432s028",
    }
    sd_boards_found: set[str] = set()
    for board_init in sorted((REPO_ROOT / "boards").glob("*/board_init.c")):
        bid = board_init.parent.name
        txt = board_init.read_text(encoding="utf-8")
        if "HAL_CAP_SDCARD" in txt:
            sd_boards_found.add(bid)
            assert "hal_spi_preinit_cs(" in txt, f"{bid} missing SD CS pre-init"
            if bid in dedicated_sd_boards:
                assert ".sd_sck_gpio" in txt, f"{bid} missing .sd_sck_gpio"
                assert ".sd_mosi_gpio" in txt, f"{bid} missing .sd_mosi_gpio"
                assert ".sd_miso_gpio" in txt, f"{bid} missing .sd_miso_gpio"

    assert len(sd_boards_found) == 11, f"Expected 11 SD boards, found {sorted(sd_boards_found)}"


def test_sd_blockdev_mount_cli_admin_and_sd_apps_runner(tmp_path: Path) -> None:
    """Verify SDBlockDev I/O, `sd` CLI, Admin mount/umount, and `/sd/apps/*.py` execution."""
    env = _install_sd_mocks(tmp_path)
    storage = importlib.import_module("pylotos.storage")
    app_store = importlib.import_module("pylotos.app_store")
    tty = importlib.import_module("pylotos.tty")
    lan_ota = importlib.import_module("pylotos.lan_ota")
    admin = importlib.import_module("pylotos.admin")
    os_mod = importlib.import_module("pylotos.os")

    app_store.APPS_ROOT = str(env["internal_apps"])
    storage.SD_MOUNT_POINT = str(env["sd_root"])
    storage.SD_APPS_DIR = str(env["sd_apps"])

    # Create a runnable app on the simulated microSD card
    sd_script = env["sd_apps"] / "sd_demo.py"
    sd_script.write_text('print("HELLO_FROM_MICROSD")\n', encoding="utf-8")

    # 1. Initially unmounted
    st0 = storage.status()
    assert st0["supported"] is True and st0["mounted"] is False
    out0, _ = tty.execute_command("sd status")
    assert "unmounted" in out0

    # 2. Mount via AdminController and test SDBlockDev read/write/ioctl
    shell = os_mod.PylotOSShell()
    ctrl = admin.AdminController(shell)
    res_m = ctrl.run_action("sd_mount")
    assert res_m["ok"] is True and res_m["sd"]["mounted"] is True
    assert storage.is_sd_mounted() is True

    bdev = storage._block_dev
    assert bdev is not None
    assert bdev.ioctl(4, 0) == 64
    assert bdev.ioctl(5, 0) == 512
    payload = b"PYLOTOS_SD_TEST" + bytes(512 - 15)
    bdev.writeblocks(2, payload)
    out_buf = bytearray(512)
    bdev.readblocks(2, out_buf)
    assert bytes(out_buf) == payload

    # 3. CLI `sd ls`, `sd json`, `apps list` & LAN read-only guard
    assert lan_ota._is_readonly_tty_cmd("sd status") is True
    assert lan_ota._is_readonly_tty_cmd("sd json") is True
    assert lan_ota._is_readonly_tty_cmd("sd ls") is True
    assert lan_ota._is_readonly_tty_cmd("sd mount") is False
    assert lan_ota._is_readonly_tty_cmd("sd umount") is False

    ls_out, _ = tty.execute_command("sd ls")
    assert "apps/" in ls_out
    json_out, _ = tty.execute_command("sd json")
    assert json.loads(json_out)["mounted"] is True
    apps_out, _ = tty.execute_command("apps list")
    assert "sd_demo" in apps_out and "[SD]" in apps_out

    # 4. Run `/sd/apps/sd_demo.py` through AppRunnerScreen (`sd:sd_demo`)
    started = shell.start_app("sd:sd_demo")
    assert started == "sd_demo"
    logs = app_store.log_buf.read_since(0)["lines"]
    assert any("HELLO_FROM_MICROSD" in ln["text"] for ln in logs)

    # 5. Unmount cleanly
    res_u = ctrl.run_action("sd_umount")
    assert res_u["ok"] is True and res_u["sd"]["mounted"] is False
    assert env["state"]["deinit_calls"] >= 1
