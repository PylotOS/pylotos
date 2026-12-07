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
        _p = _os.path
        for _rel in (
            ("..", "..", "libs", "pylotos-sdk", "src", "pylotos"),
            ("..", "..", "..", "pylotos-sdk", "src", "pylotos"),
        ):
            _sdk_pkg = _p.normpath(_p.join(_p.dirname(__file__), *_rel))
            if _p.isdir(_sdk_pkg) and _sdk_pkg not in __path__:
                __path__.append(_sdk_pkg)
except Exception:
    pass

# Deterministically clear any app-owned wireless IRQ/attach handles left across soft-reset
# while keeping HAL_OWNER_OS Wi-Fi / Bridge / OTA connectivity intact.
if hasattr(hal, "wireless_reset_app_handles"):
    try:
        hal.wireless_reset_app_handles()
    except Exception:
        pass


def build_profile():
    """Return the firmware's compiled build profile name (e.g. `'default'`, `'minimal'`)."""
    try:
        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        prof = binfo.get("build_profile")
        if prof:
            return str(prof)
    except Exception:
        pass
    return "default"


def modules():
    """Return the list of compiled selectable module IDs (or `None` when unreported)."""
    try:
        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        mods = binfo.get("modules")
        if isinstance(mods, (list, tuple)):
            out = []
            for m in mods:
                s = str(m)
                if s:
                    out.append(s)
            return out
    except Exception:
        pass
    return None


def has_module(name):
    """Return True if optional module `name` is compiled into this firmware build."""
    if name in ("core_hal", "sys_ota", "core_os"):
        return True
    mods = modules()
    if mods is None:
        return True
    return str(name) in mods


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


def safe_boot_check(health_ok=True):
    """Confirm a freshly flashed OTA firmware slot strictly after health checks pass.

    When ESP-IDF boots into a newly written OTA image (`PENDING_VERIFY` or
    `ota_state == "verifying"`), failure to call `sys_ota.confirm_boot()` before
    the next reset triggers an automatic hardware rollback to the Recovery slot
    (`ota_1`), which restores the Last-Known-Good (`lkg_url`) firmware.

    Args:
        health_ok: Must be True (memory, VFS storage, and display/loop initialized)
            before bootloader rollback is cancelled.

    Returns:
        bool: True if a pending OTA boot was confirmed, False otherwise.
    """
    if not health_ok:
        return False
    ota = sys_ota.status()
    if ota.get("rollback_pending") or ota.get("ota_state") == "verifying":
        sys_ota.confirm_boot()
        return True
    return False
