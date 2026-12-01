"""Declarative Hardware Overlay Manager (`/apps/.overlays/*.json` + NVS persistence).

Enables zero-code attachment of Grove, EXT, and Cap expansion modules (including
the M5Stack Cardputer ADV Cap LoRa-1262 with `PI4IOE5V6408 @ 0x43 P0` RF-switch guard)
through the pin-guarded C HAL `attach()` entry points.
"""

import json
import os

import hal

from pylotos.config import cfg

OVERLAYS_DIR = "/apps/.overlays"

# Built-in verified hardware overlays for common M5Stack / Grove / EXT modules
BUILTIN_OVERLAYS = {
    "cardputer_adv_cap_lora1262": {
        "id": "cardputer_adv_cap_lora1262",
        "name": "Cardputer ADV Cap LoRa-1262",
        "boards": ["m5stack_cardputer_adv"],
        "subsystem": "rf",
        "driver": "sx1262",
        "port": "ext_cap",
        "params": {
            "spi_host": 2,
            "cs": 5,
            "rst": 3,
            "busy": 6,
            "irq": 4,
            "rf_sw_port": 0,
            "rf_sw_addr": 0x43,
            "rf_sw_pin": 0,
            "dio2_sw": False,
            "dio3_tcxo": True,
        },
        "region": "EU868",
    },
    "grove_nfc_ws1850s": {
        "id": "grove_nfc_ws1850s",
        "name": "M5Stack RFID2 Unit (WS1850S)",
        "boards": [],
        "subsystem": "nfc",
        "driver": "ws1850s",
        "port": "grove_a",
        "params": {"addr": 0x28, "use_spi": False},
    },
    "grove_nfc_pn532": {
        "id": "grove_nfc_pn532",
        "name": "Grove PN532 NFC Module",
        "boards": [],
        "subsystem": "nfc",
        "driver": "pn532",
        "port": "grove_a",
        "params": {"addr": 0x24, "use_spi": False},
    },
    "grove_gnss_uart": {
        "id": "grove_gnss_uart",
        "name": "Grove GPS/GNSS Unit (NMEA/UBX)",
        "boards": [],
        "subsystem": "gnss",
        "driver": "uart_gnss",
        "port": "grove_a",
        "params": {"uart": 1, "baud": 9600},
    },
}


def _overlays_root(base_dir=None):
    return base_dir if base_dir is not None else OVERLAYS_DIR


def load_overlays(base_dir=None):
    """Return merged dict of built-in and `/apps/.overlays/*.json` hardware descriptors."""
    out = {}
    for k, v in BUILTIN_OVERLAYS.items():
        out[k] = dict(v)
    root = _overlays_root(base_dir)
    try:
        names = os.listdir(root)
    except OSError:
        names = []
    for name in sorted(names):
        if not name.endswith(".json"):
            continue
        path = root + "/" + name
        try:
            with open(path, "r") as f:
                doc = json.load(f)
            if isinstance(doc, dict) and doc.get("id"):
                out[str(doc["id"])] = doc
        except Exception:
            pass
    return out


def validate_overlay(doc, board_id=None):
    """Validate an overlay JSON descriptor against schema and board compatibility."""
    if not isinstance(doc, dict):
        raise ValueError("overlay must be a JSON object")
    sub = str(doc.get("subsystem", ""))
    if sub not in ("rf", "nfc", "ir", "gnss"):
        raise ValueError("unsupported overlay subsystem: " + sub)
    if not doc.get("driver"):
        raise ValueError("overlay missing driver")
    boards = doc.get("boards") or []
    bid = board_id
    if bid is None:
        try:
            bid = hal.board_info().get("board_id", "")
        except Exception:
            bid = ""
    if boards and bid and bid not in boards:
        raise ValueError("overlay incompatible with board " + str(bid))
    return True


def apply_overlay(overlay_id, base_dir=None, persist=False):
    """Attach a declared hardware overlay via the pin-guarded C HAL `attach()` API."""
    catalog = load_overlays(base_dir)
    if overlay_id not in catalog:
        raise KeyError("unknown overlay: " + str(overlay_id))
    doc = catalog[overlay_id]
    validate_overlay(doc)

    sub = doc["subsystem"]
    drv = str(doc["driver"])
    port = doc.get("port")
    p = doc.get("params") or {}

    if sub == "rf":
        if doc.get("region") and hasattr(hal.rf, "set_region"):
            hal.rf.set_region(str(doc["region"]))
        hal.rf.attach(
            drv,
            port=port,
            spi_host=int(p.get("spi_host", 0)),
            cs=int(p.get("cs", -1)),
            rst=int(p.get("rst", -1)),
            busy=int(p.get("busy", -1)),
            irq=int(p.get("irq", -1)),
            rf_sw_port=int(p.get("rf_sw_port", -1)),
            rf_sw_addr=int(p.get("rf_sw_addr", 0)),
            rf_sw_pin=int(p.get("rf_sw_pin", 0)),
            dio2_sw=bool(p.get("dio2_sw", True)),
            dio3_tcxo=bool(p.get("dio3_tcxo", True)),
        )
    elif sub == "nfc":
        hal.nfc.attach(
            drv,
            port=port,
            bus_port=int(p.get("bus_port", 0)),
            addr=int(p.get("addr", 0x28)),
            use_spi=bool(p.get("use_spi", False)),
            cs=int(p.get("cs", -1)),
        )
    elif sub == "ir":
        hal.ir.open(int(p.get("tx_gpio", -1)), int(p.get("rx_gpio", -1)), int(p.get("carrier_hz", 38000)))
    elif sub == "gnss":
        hal.gnss.open(
            int(p.get("uart", 1)),
            int(p.get("rx_gpio", -1)),
            int(p.get("tx_gpio", -1)),
            int(p.get("baud", 9600)),
        )

    if persist:
        enabled = list(cfg.get("overlays", []) or [])
        if overlay_id not in enabled:
            enabled.append(overlay_id)
            cfg.set("overlays", enabled)
            cfg.save()
    return {"ok": True, "id": overlay_id, "subsystem": sub, "driver": drv, "port": port}


def remove_overlay(overlay_id):
    """Remove an overlay from persistent NVS config and detach its app-level C HAL handle."""
    enabled = [x for x in (cfg.get("overlays", []) or []) if x != overlay_id]
    cfg.set("overlays", enabled)
    cfg.save()
    if hasattr(hal, "wireless_reset_app_handles"):
        hal.wireless_reset_app_handles()
    return True


def apply_saved_overlays(base_dir=None):
    """Best-effort boot loader for user-enabled NVS overlays."""
    applied = []
    for oid in cfg.get("overlays", []) or []:
        try:
            apply_overlay(str(oid), base_dir=base_dir, persist=False)
            applied.append(str(oid))
        except Exception:
            pass
    return applied
