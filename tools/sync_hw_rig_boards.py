#!/usr/bin/env python3
"""Synchronize canonical `hardware_rig` profiles from PylotOS/pylotos-hardware into PylotOS boards/*/board.json."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

PYLOTOS_ROOT = Path(__file__).resolve().parent.parent
HW_BOARDS_DIR = PYLOTOS_ROOT.parent / "pylotos-hardware" / "catalog" / "boards"

FLAGSHIP_BOARDS = [
    "seeed_xiao_esp32s3",
    "seeed_xiao_esp32c3",
    "seeed_xiao_esp32c6",
    "m5stack_cores3",
    "m5stack_core2",
    "m5stack_core_basic",
    "m5stack_fire",
    "m5stack_cardputer_adv",
    "m5stack_dial",
    "m5stack_stickc_plus2",
    "lilygo_t_deck",
    "lilygo_t_embed",
]


def _to_snake_hw_rig(reg: dict[str, Any]) -> dict[str, Any]:
    hal_i2c_buses = []
    for bus in reg.get("halI2cBuses", []):
        entry: dict[str, Any] = {
            "bus_id": bus["busId"],
            "port_ids": list(bus.get("portIds", [])),
            "sda": int(bus["sda"]),
            "scl": int(bus["scl"]),
            "initialized_at_boot": bool(bus.get("initializedAtBoot", False)),
            "onboard_addresses": [
                {
                    "address": ob["address"],
                    "device": ob["device"],
                    **({"notes": ob["notes"]} if "notes" in ob else {}),
                }
                for ob in bus.get("onboardAddresses", [])
            ],
        }
        hal_i2c_buses.append(entry)

    ports = []
    for port in reg.get("ports", []):
        p_entry: dict[str, Any] = {
            "port_id": port["portId"],
            "label": port["label"],
            "kind": port["kind"],
            "enabled": bool(port.get("enabled", True)),
        }
        if port.get("disabledReason"):
            p_entry["disabled_reason"] = port["disabledReason"]
        if port.get("polarity"):
            p_entry["polarity"] = port["polarity"]
        p_entry["pins"] = dict(port.get("pins", {}))
        p_entry["shared_with"] = list(port.get("sharedWith", []))
        if port.get("occupiedInVariant"):
            p_entry["occupied_in_variant"] = port["occupiedInVariant"]
        if port.get("notes"):
            p_entry["notes"] = port["notes"]
        ports.append(p_entry)

    gp = reg["gpioPolicy"]
    spi_hosts = []
    for host in gp.get("spiHosts", []):
        h_entry: dict[str, Any] = {
            "host_id": host["hostId"],
            "sck": int(host["sck"]),
            "mosi": int(host["mosi"]),
            "miso": int(host["miso"]),
            "reserved_cs": list(host.get("reservedCs", [])),
        }
        if host.get("sharedWith"):
            h_entry["shared_with"] = host["sharedWith"]
        spi_hosts.append(h_entry)

    gpio_policy: dict[str, Any] = {
        "available_gpios": list(gp.get("availableGpios", [])),
        "adc1_gpios": list(gp.get("adc1Gpios", [])),
        "adc2_gpios": list(gp.get("adc2Gpios", [])),
        "strapping_gpios": list(gp.get("strappingGpios", [])),
        "input_only_gpios": list(gp.get("inputOnlyGpios", [])),
        "reserved_gpios": dict(gp.get("reservedGpios", {})),
        "ledc_timers_available": list(gp.get("ledcTimersAvailable", [0, 1, 2, 3])),
        "spi_hosts": spi_hosts,
    }
    if "xiaoPinMap" in gp and gp["xiaoPinMap"]:
        gpio_policy["xiao_pin_map"] = dict(gp["xiaoPinMap"])

    hw_rig: dict[str, Any] = {
        "schema_version": "1.0",
        "ota0_max_kib": int(reg["ota0MaxKib"]),
    }
    if reg["id"] == "lilygo_t_deck":
        hw_rig["power_on_gpio"] = 10
        hw_rig["keyboard_int_gpio"] = 46

    hw_rig["hal_i2c_buses"] = hal_i2c_buses
    hw_rig["ports"] = ports
    hw_rig["gpio_policy"] = gpio_policy
    return hw_rig


def _sync_board_ids(
    board_ids: list[str], hw_boards_dir: Path, pylotos_root: Path
) -> list[str]:
    if not hw_boards_dir.is_dir():
        raise FileNotFoundError(f"Hardware registry boards dir not found: {hw_boards_dir}")

    updated: list[str] = []
    for board_id in board_ids:
        reg_path = hw_boards_dir / f"{board_id}.json"
        target_path = pylotos_root / "boards" / board_id / "board.json"
        if not reg_path.is_file():
            raise FileNotFoundError(f"Registry board missing: {reg_path}")
        if not target_path.is_file():
            raise FileNotFoundError(f"Target board.json missing: {target_path}")

        reg = json.loads(reg_path.read_text(encoding="utf-8"))
        board_json = json.loads(target_path.read_text(encoding="utf-8"))
        board_json["hardware_rig"] = _to_snake_hw_rig(reg)
        target_path.write_text(json.dumps(board_json, indent=2) + "\n", encoding="utf-8")
        updated.append(board_id)

    return updated


def sync_flagship_boards(
    hw_boards_dir: Path = HW_BOARDS_DIR, pylotos_root: Path = PYLOTOS_ROOT
) -> list[str]:
    return _sync_board_ids(list(FLAGSHIP_BOARDS), hw_boards_dir, pylotos_root)


def sync_all_boards(
    hw_boards_dir: Path = HW_BOARDS_DIR, pylotos_root: Path = PYLOTOS_ROOT
) -> list[str]:
    board_ids = sorted(
        p.parent.name for p in (pylotos_root / "boards").glob("*/board.json")
    )
    return _sync_board_ids(board_ids, hw_boards_dir, pylotos_root)


def main() -> int:
    updated = sync_all_boards()
    print(f"Synchronized hardware_rig metadata into {len(updated)} board.json files.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
