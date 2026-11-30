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
