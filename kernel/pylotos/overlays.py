"""Declarative Hardware Overlay Manager (`/apps/.overlays/*.json` + NVS persistence).

Enables zero-code attachment of Grove, EXT, and Cap expansion modules (including
the M5Stack Cardputer ADV Cap LoRa-1262 with `PI4IOE5V6408 @ 0x43 P0` RF-switch guard)
through the pin-guarded C HAL `attach()` entry points.
"""

import os

import hal

from pylotos._compat import json
from pylotos.config import cfg

OVERLAYS_DIR = "/apps/.overlays"

# Built-in verified hardware overlays for common M5Stack / Grove / EXT modules
# Format: id|name|boards|subsystem|driver|port|params(k=v,...)|region
_OV_SPEC = (
    "cardputer_adv_cap_lora1262|Cardputer ADV Cap LoRa-1262|m5stack_cardputer_adv|rf|sx1262|ext_cap|"
    "spi_host=2,cs=5,rst=3,busy=6,irq=4,rf_sw_port=0,rf_sw_addr=67,rf_sw_pin=0,dio2_sw=F,dio3_tcxo=T|EU868\n"
    "grove_nfc_ws1850s|M5Stack RFID2 Unit (WS1850S)||nfc|ws1850s|grove_a|addr=40,use_spi=F|\n"
    "grove_nfc_pn532|Grove PN532 NFC Module||nfc|pn532|grove_a|addr=36,use_spi=F|\n"
    "grove_gnss_uart|Grove GPS/GNSS Unit (NMEA/UBX)||gnss|uart_gnss|grove_a|uart=1,baud=9600|\n"
    "m5stack_lan_w5500|M5Stack LAN Base/Module (W5500 SPI Ethernet)||eth|w5500|mbus|spi_host=1,cs=5,irq=35,rst=33,dhcp=T|\n"
    "esp32_rmii_lan8720|Classic ESP32 Internal EMAC + LAN8720 RMII PHY|"
    "generic_esp32,m5stack_core_basic,m5stack_core2,m5stack_fire|eth|lan8720|rmii|mdc=23,mdio=18,phy_addr=1,rst=-1,dhcp=T|\n"
    "grove_can_twai|M5Stack CAN Unit (Native TWAI Transceiver)||can|twai|grove_b|tx=26,rx=36,bitrate=500000,listen_only=F|\n"
    "ext_mcp2515_can|External SPI MCP2515 / MCP2518FD CAN Controller||can|mcp2515|spi_ext|spi_host=1,cs=10,irq=11,bitrate=500000|\n"
    "grove_rs485_unit|M5Stack RS485 Unit (Hardware DE/RE Half-Duplex)||rs485|uart_rs485|grove_c|"
    "uart=1,tx=17,rx=16,de=21,baudrate=9600,parity=0,stop_bits=1|\n"
    "ext_oled_ssd1306_i2c|External 0.96\" OLED (SSD1306 128x64 I2C)||display|SSD1306|grove_a|"
    "width=128,height=64,i2c_port=0,addr=60|\n"
    "ext_oled_sh1107_m5|M5Stack 1.3\" OLED Unit (SH1107 128x64 I2C)||display|SH1107|grove_a|"
    "width=128,height=64,i2c_port=0,addr=60|\n"
    "ext_tft_st7789_240x240|External 1.3\"/1.54\" SPI TFT (ST7789 240x240)||display|ST7789|spi_ext|"
    "width=240,height=240,spi_host=1,cs=5,dc=4,rst=-1,pclk_hz=40000000|\n"
    "xiao_round_gc9a01|Seeed XIAO Round Display (GC9A01 240x240 SPI)|seeed_xiao_esp32s3,seeed_xiao_esp32c3,seeed_xiao_esp32c6|"
    "display|GC9A01|xiao_shield|width=240,height=240,spi_host=1,cs=2,dc=4,rst=-1,pclk_hz=40000000|"
)

BUILTIN_OVERLAYS = {}
for _ln in _OV_SPEC.split("\n"):
    _oid, _nm, _bds, _sub, _drv, _prt, _ps, _reg = _ln.split("|")
    _pd = {}
    for _kv in _ps.split(","):
        _k, _v = _kv.split("=")
        _pd[_k] = True if _v == "T" else (False if _v == "F" else int(_v))
    _doc = {
        "id": _oid,
        "name": _nm,
        "boards": _bds.split(",") if _bds else [],
        "subsystem": _sub,
        "driver": _drv,
        "port": _prt,
        "params": _pd,
    }
    if _reg:
        _doc["region"] = _reg
    BUILTIN_OVERLAYS[_oid] = _doc

_ATTACH_SPECS = {
    "rf": "spi_host=0 cs=-1 rst=-1 busy=-1 irq=-1 rf_sw_port=-1 rf_sw_addr=0 rf_sw_pin=0 dio2_sw=T dio3_tcxo=T",
    "nfc": "bus_port=0 addr=40 use_spi=F cs=-1",
    "eth": "spi_host=1 cs=-1 irq=-1 rst=-1 mdc=23 mdio=18 phy_addr=1 dhcp=T",
    "can": "tx=-1 rx=-1 bitrate=500000 listen_only=F spi_host=-1 cs=-1 irq=-1",
    "rs485": "uart=1 tx=-1 rx=-1 de=-1 baudrate=9600 parity=0 stop_bits=1 turnaround=0",
}


def _extract_kw(p, spec, port):
    kw = {"port": port}
    for tok in spec.split():
        k, d = tok.split("=")
        if d in ("T", "F"):
            kw[k] = bool(p.get(k, d == "T"))
        else:
            kw[k] = int(p.get(k, int(d)))
    return kw


def load_overlays(base_dir=None):
    """Return merged dict of built-in and `/apps/.overlays/*.json` hardware descriptors."""
    out = {}
    for k, v in BUILTIN_OVERLAYS.items():
        out[k] = dict(v)
    root = OVERLAYS_DIR if base_dir is None else base_dir
    try:
        names = os.listdir(root)
    except OSError:
        names = ()
    for name in sorted(names):
        if not name.endswith(".json"):
            continue
        try:
            with open(root + "/" + name, "r") as f:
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
    if sub not in ("rf", "nfc", "ir", "gnss", "eth", "can", "rs485", "display"):
        raise ValueError("unsupported overlay subsystem: " + sub)
    if not doc.get("driver"):
        raise ValueError("overlay missing driver")
    boards = doc.get("boards") or ()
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

    sub, drv, port, p = doc["subsystem"], str(doc["driver"]), doc.get("port"), doc.get("params") or {}

    if sub == "ir":
        hal.ir.open(int(p.get("tx_gpio", -1)), int(p.get("rx_gpio", -1)), int(p.get("carrier_hz", 38000)))
    elif sub == "gnss":
        hal.gnss.open(int(p.get("uart", 1)), int(p.get("rx_gpio", -1)), int(p.get("tx_gpio", -1)), int(p.get("baud", 9600)))
    elif sub == "display":
        is_oled = drv in ("SSD1306", "SSD1315", "SH1106", "SH1107")
        bus = "i2c" if is_oled else "spi"
        cmode = "mono" if is_oled else "rgb565"
        shp = "round" if drv == "GC9A01" else "rect"
        hal.display_attach(
            drv,
            int(p.get("width", 128)),
            int(p.get("height", 64)),
            color_mode=cmode,
            shape=shp,
            bus=bus,
            i2c_port=int(p.get("i2c_port", 0)),
            addr=int(p.get("addr", 0x3C)),
            spi_host=int(p.get("spi_host", 1)),
            sclk=int(p.get("sclk", -1)),
            mosi=int(p.get("mosi", -1)),
            miso=int(p.get("miso", -1)),
            cs=int(p.get("cs", -1)),
            dc=int(p.get("dc", -1)),
            rst=int(p.get("rst", -1)),
            pclk_hz=int(p.get("pclk_hz", 40000000)),
        )
    else:
        kw = _extract_kw(p, _ATTACH_SPECS[sub], port)
        if sub == "rf":
            if doc.get("region") and hasattr(hal.rf, "set_region"):
                hal.rf.set_region(str(doc["region"]))
            hal.rf.attach(drv, **kw)
        elif sub == "nfc":
            hal.nfc.attach(drv, **kw)
        elif sub == "eth":
            hal.net.attach_eth(drv, **kw)
        elif sub == "can":
            hal.can.attach(drv, **kw)
        elif sub == "rs485":
            hal.rs485.attach(**kw)

    if persist:
        enabled = list(cfg.get("overlays", []) or [])
        if overlay_id not in enabled:
            enabled.append(overlay_id)
            cfg.set("overlays", enabled)
            cfg.save()
    return {"ok": True, "id": overlay_id, "subsystem": sub, "driver": drv, "port": port}


def remove_overlay(overlay_id):
    """Remove an overlay from persistent NVS config and detach its app-level C HAL handle."""
    enabled = []
    for x in cfg.get("overlays", []) or ():
        if x != overlay_id:
            enabled.append(x)
    cfg.set("overlays", enabled)
    cfg.save()
    for fn_name in ("wireless_reset_app_handles", "wired_reset_app_handles", "display_detach"):
        fn = getattr(hal, fn_name, None)
        if fn:
            fn()
    return True


def apply_saved_overlays(base_dir=None):
    """Best-effort boot loader for user-enabled NVS overlays."""
    applied = []
    for oid in cfg.get("overlays", []) or ():
        try:
            apply_overlay(str(oid), base_dir=base_dir, persist=False)
            applied.append(str(oid))
        except Exception:
            pass
    return applied
