"""Mutex-safe microSD FAT32 VFS mount & `/sd/apps` discovery (`pylotos.storage`).

Wraps PylotOS's pure-C `hal.sd_*` block device driver (`drivers/storage/hal_sdcard.c`)
in a MicroPython VFS simple block device so FAT32 microSD cards mount cleanly at `/sd`
on both shared-SPI boards (Core2, CoreS3, Fire, Core Basic, LilyGO T-Deck, Waveshare LCDs)
and dedicated-SPI boards (Cardputer ADV, Cardputer, LilyGO T-Embed, Sunton CYD).
"""

import os

try:
    import vfs as _vfs  # type: ignore
except ImportError:
    _vfs = None

import hal

SD_MOUNT_POINT = "/sd"
SD_APPS_DIR = "/sd/apps"

_mounted_point = ""
_block_dev = None


class SDBlockDev:
    """MicroPython VFS simple block device backed by C `hal.sd_*`."""

    def __init__(self, info=None):
        inf = info if isinstance(info, dict) else (hal.sd_info() if hasattr(hal, "sd_info") else {})
        self.sector_size = int(inf.get("sector_size", 512) or 512)
        self.sector_count = int(inf.get("sector_count", 0) or 0)

    def readblocks(self, block_num, buf):
        hal.sd_readblocks(int(block_num), buf)

    def writeblocks(self, block_num, buf):
        hal.sd_writeblocks(int(block_num), buf)

    def ioctl(self, op, arg):
        _ = arg
        if op == 4:
            return self.sector_count
        if op == 5:
            return self.sector_size
        return 0


def _vfs_mount(dev, mount_point):
    if _vfs is not None and hasattr(_vfs, "mount"):
        _vfs.mount(dev, mount_point)
        return
    if hasattr(os, "mount"):
        os.mount(dev, mount_point)
        return
    raise OSError("VFS mount not supported in this runtime")


def _vfs_umount(mount_point):
    if _vfs is not None and hasattr(_vfs, "umount"):
        _vfs.umount(mount_point)
        return
    if hasattr(os, "umount"):
        os.umount(mount_point)
        return
    raise OSError("VFS umount not supported in this runtime")


def is_sd_mounted():
    """Return True when the microSD card is actively mounted."""
    return bool(_mounted_point)


def mount_sd(mount_point=None, freq_khz=16000):
    """Initialize the microSD card over C SPI HAL and mount FAT32 at `mount_point`."""
    global _mounted_point, _block_dev
    mp = str(mount_point or SD_MOUNT_POINT).rstrip("/") or SD_MOUNT_POINT
    if _mounted_point == mp:
        return status()
    if _mounted_point:
        umount_sd(_mounted_point)
    if not hasattr(hal, "sd_init"):
        raise OSError("microSD C HAL unavailable in this firmware")

    info = hal.sd_init(int(freq_khz))
    bdev = SDBlockDev(info)
    try:
        _vfs_mount(bdev, mp)
    except Exception:
        if hasattr(hal, "sd_deinit"):
            hal.sd_deinit()
        raise
    _block_dev = bdev
    _mounted_point = mp
    return status()


def umount_sd(mount_point=None):
    """Unmount the microSD VFS and release C SPI SD device handles."""
    global _mounted_point, _block_dev
    mp = str(mount_point or _mounted_point or SD_MOUNT_POINT)
    was_mounted = bool(_mounted_point)
    if _mounted_point:
        try:
            _vfs_umount(mp)
        except Exception:
            pass
    _mounted_point = ""
    _block_dev = None
    if hasattr(hal, "sd_deinit"):
        try:
            hal.sd_deinit()
        except Exception:
            pass
    return was_mounted


def status():
    """Return structured microSD slot, card capacity, and VFS mount status."""
    hw = hal.sd_info() if hasattr(hal, "sd_info") else {"supported": False, "ready": False}
    free_kb = 0
    total_kb = 0
    if _mounted_point:
        try:
            st = os.statvfs(_mounted_point)
            bsize = int(st[0])
            total_kb = (bsize * int(st[2])) // 1024
            free_kb = (bsize * int(st[3])) // 1024
        except Exception:
            pass
    return {
        "supported": bool(hw.get("supported", False)),
        "ready": bool(hw.get("ready", False)),
        "mounted": bool(_mounted_point),
        "mount_point": _mounted_point or SD_MOUNT_POINT,
        "spi_host": int(hw.get("spi_host", 0) or 0),
        "cs": int(hw.get("cs", -1)),
        "sector_size": int(hw.get("sector_size", 0) or 0),
        "sector_count": int(hw.get("sector_count", 0) or 0),
        "size_mb": int(hw.get("size_mb", 0) or 0),
        "name": str(hw.get("name", "") or ""),
        "free_kb": free_kb,
        "total_kb": total_kb,
    }


def _is_dir(path):
    try:
        return (os.stat(path)[0] & 0x4000) != 0
    except OSError:
        return False


def _file_size(path):
    try:
        return int(os.stat(path)[6])
    except OSError:
        return 0


def list_dir(path=None):
    """List directory entries on `/sd` (returns list of `{name, is_dir, size}` dicts)."""
    base = str(path or _mounted_point or SD_MOUNT_POINT).rstrip("/") or SD_MOUNT_POINT
    if not _mounted_point:
        raise OSError("microSD is not mounted (run `sd mount` first)")
    entries = []
    for name in sorted(os.listdir(base)):
        full = base + "/" + name
        isdir = _is_dir(full)
        entries.append({
            "name": name,
            "is_dir": isdir,
            "size": 0 if isdir else _file_size(full),
        })
    return entries


def list_sd_apps(active_app=None, apps_dir=None):
    """Discover executable Python apps under `/sd/apps/` when microSD is mounted."""
    if not _mounted_point and apps_dir is None:
        return []
    root = str(apps_dir or (_mounted_point + "/apps")).rstrip("/")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return []

    found = []
    for item in names:
        if item.startswith("."):
            continue
        full = root + "/" + item
        if item.endswith(".py") and not _is_dir(full):
            app_name = item[:-3]
            found.append({
                "name": app_name,
                "entry": full,
                "size": _file_size(full),
                "running": active_app == app_name or active_app == full,
                "source": "sd",
            })
        elif _is_dir(full):
            main_py = full + "/main.py"
            try:
                os.stat(main_py)
                found.append({
                    "name": item,
                    "entry": main_py,
                    "size": _file_size(main_py),
                    "running": active_app == item or active_app == main_py,
                    "source": "sd",
                })
            except OSError:
                pass
    return found


SD_RECOVERY_BIN = "pylotos-recovery.bin"
SD_RECOVERY_SHA = "pylotos-recovery.sha256"
SD_RECOVERY_SIG = "pylotos-recovery.sig"
SD_CONFIG_FILE = "pylotos-config.json"


def _file_exists(path):
    try:
        os.stat(path)
        return not _is_dir(path)
    except OSError:
        return False


def _read_text_opt(path, max_bytes=4096):
    if not _file_exists(path):
        return ""
    try:
        with open(path, "r") as fp:
            return fp.read(max_bytes).strip()
    except Exception:
        return ""


def inspect_sd_recovery(root=None):
    """Check whether offline recovery artifacts exist on the mounted microSD card."""
    base = str(root or _mounted_point or SD_MOUNT_POINT).rstrip("/")
    if not _mounted_point and root is None:
        return {
            "mounted": False,
            "has_recovery_bin": False,
            "recovery_size": 0,
            "has_sha256": False,
            "has_sig": False,
            "has_config": False,
        }
    bin_path = base + "/" + SD_RECOVERY_BIN
    sha_path = base + "/" + SD_RECOVERY_SHA
    sig_path = base + "/" + SD_RECOVERY_SIG
    cfg_path = base + "/" + SD_CONFIG_FILE
    has_bin = _file_exists(bin_path)
    return {
        "mounted": True,
        "root": base,
        "has_recovery_bin": has_bin,
        "recovery_size": _file_size(bin_path) if has_bin else 0,
        "has_sha256": _file_exists(sha_path),
        "has_sig": _file_exists(sig_path),
        "has_config": _file_exists(cfg_path),
    }


def apply_sd_recovery(root=None, flash_recovery=True, restore_config=True):
    """Apply offline recovery files from microSD (`/sd/pylotos-config.json` and `/sd/pylotos-recovery.bin`).

    - Merges known keys from `/sd/pylotos-config.json` into NVS (`pylotos:cfg`) so
      Wi-Fi or admin credentials can be restored without internet or USB.
    - Verifies `/sd/pylotos-recovery.bin` (`0xE9` + `0xABCD5432` app header, SHA-256
      against optional `pylotos-recovery.sha256`, and optional ECDSA-P256 `.sig`) and
      streams it into `ota_1` via `sys_ota.flash_recovery_*`.
    """
    import binascii
    import hashlib

    try:
        import json
    except ImportError:
        import ujson as json  # type: ignore

    import sys_ota

    from pylotos.config import DEFAULTS, cfg
    from pylotos.ota import constant_time_eq, validate_app_header

    info = inspect_sd_recovery(root=root)
    if not info.get("mounted"):
        raise OSError("microSD is not mounted")
    base = info["root"]
    result = {
        "config_restored": False,
        "config_keys": [],
        "recovery_flashed": False,
        "recovery_sha256": "",
        "recovery_size": 0,
    }

    if restore_config and info["has_config"]:
        raw_cfg = _read_text_opt(base + "/" + SD_CONFIG_FILE, 8192)
        if raw_cfg:
            parsed = json.loads(raw_cfg)
            if not isinstance(parsed, dict):
                raise ValueError("pylotos-config.json must contain a JSON object")
            updated = []
            for k, v in parsed.items():
                if k in DEFAULTS and k != "ver" and v is not None:
                    cfg.set(k, v, save=False)
                    updated.append(k)
            if updated:
                cfg.save()
                result["config_restored"] = True
                result["config_keys"] = sorted(updated)

    if flash_recovery and info["has_recovery_bin"]:
        bin_path = base + "/" + SD_RECOVERY_BIN
        fsize = _file_size(bin_path)
        if fsize <= 36:
            raise ValueError("pylotos-recovery.bin too small")

        # Pass 1: validate ESP-IDF app header & compute streaming SHA-256
        h = hashlib.sha256()
        first_hdr = b""
        with open(bin_path, "rb") as fp:
            while True:
                chunk = fp.read(4096)
                if not chunk:
                    break
                if len(first_hdr) < 36:
                    first_hdr += chunk[: 36 - len(first_hdr)]
                h.update(chunk)
        ok_hdr, hdr_msg = validate_app_header(first_hdr)
        if not ok_hdr:
            raise ValueError("Invalid pylotos-recovery.bin header: {}".format(hdr_msg))
        computed_sha = binascii.hexlify(h.digest()).decode("utf-8").lower()

        exp_sha_raw = _read_text_opt(base + "/" + SD_RECOVERY_SHA, 256)
        if exp_sha_raw:
            exp_sha = exp_sha_raw.split()[0].strip().lower()
            if len(exp_sha) != 64 or not constant_time_eq(computed_sha, exp_sha):
                raise ValueError("pylotos-recovery.bin SHA-256 mismatch with pylotos-recovery.sha256")

        sig_hex = _read_text_opt(base + "/" + SD_RECOVERY_SIG, 256).split()
        sig_str = sig_hex[0].strip().lower() if sig_hex else ""

        if not hasattr(sys_ota, "flash_recovery_begin"):
            raise RuntimeError("sys_ota.flash_recovery_* bindings unavailable")

        try:
            sys_ota.flash_recovery_begin(fsize, computed_sha, sig_str)
            with open(bin_path, "rb") as fp:
                while True:
                    chunk = fp.read(4096)
                    if not chunk:
                        break
                    sys_ota.flash_recovery_write(chunk)
            got_sha = sys_ota.flash_recovery_finish()
        except Exception:
            if hasattr(sys_ota, "flash_recovery_abort"):
                try:
                    sys_ota.flash_recovery_abort()
                except Exception:
                    pass
            raise

        result["recovery_flashed"] = True
        result["recovery_sha256"] = got_sha or computed_sha
        result["recovery_size"] = fsize

    return result
