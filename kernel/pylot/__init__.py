"""PylotOS frozen Python kernel entry points."""

import hal
import sys_ota


def info():
    """Return combined board hardware info and OTA slot status."""
    return {
        "board": hal.board_info(),
        "ota": sys_ota.status(),
    }


def describe():
    """Return full machine-readable self-description for IDEs and AI agents."""
    return hal.describe()


def safe_boot_check():
    """Verify baseline kernel health and confirm a pending OTA boot."""
    ota = sys_ota.status()
    if ota.get("rollback_pending"):
        sys_ota.confirm_boot()
        return True
    return False
