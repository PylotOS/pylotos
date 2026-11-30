"""PylotOS frozen Python kernel package (`import pylotos`).

This package is compiled directly into firmware ROM via `kernel/manifest.py`,
so it remains available even if the LittleFS `/vfs` partition is erased or a
user script crashes.
"""

import hal
import sys_ota

try:
    import os as _os

    if hasattr(_os, "path") and "__path__" in globals():
        _sdk_pkg = _os.path.normpath(
            _os.path.join(_os.path.dirname(__file__), "..", "..", "libs", "pylotos-sdk", "src", "pylotos")
        )
        if _os.path.isdir(_sdk_pkg) and _sdk_pkg not in __path__:
            __path__.append(_sdk_pkg)
except Exception:
    pass


def info():
    """Return a combined snapshot of hardware metadata and OTA partition state.

    Returns:
        dict: Dictionary containing `"board"` (from `hal.board_info()`) and
            `"ota"` (from `sys_ota.status()`).
    """
    return {
        "board": hal.board_info(),
        "ota": sys_ota.status(),
    }


def describe():
    """Return the full machine-readable device descriptor for IDEs and AI agents.

    Returns:
        dict: Structured metadata including kernel version, board ID, hardware
            revision, capabilities, live heap/PSRAM bytes, and OTA slot state.
    """
    return hal.describe()


def safe_boot_check():
    """Confirm a freshly flashed OTA firmware slot after basic health checks pass.

    When ESP-IDF boots into a newly written OTA image (`PENDING_VERIFY`), failure
    to call `sys_ota.confirm_boot()` before the next reset triggers an automatic
    hardware rollback to the previous working slot.

    Returns:
        bool: True if a pending OTA boot was confirmed, False if already confirmed.
    """
    ota = sys_ota.status()
    if ota.get("rollback_pending"):
        sys_ota.confirm_boot()
        return True
    return False
