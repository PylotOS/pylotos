"""Host Python schema & cross-repo parity tests for flagship `boards/*/board.json` hardware_rig profiles."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BOARDS_DIR = REPO_ROOT / "boards"
HW_REGISTRY_BOARDS_DIR = REPO_ROOT.parent / "pylotos-hardware" / "catalog" / "boards"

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


def _load_board(board_id: str) -> dict[str, Any]:
    path = BOARDS_DIR / board_id / "board.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_all_boards_have_hardware_rig_schema_and_existing_fields_intact() -> None:
    all_boards = sorted(p.parent.name for p in BOARDS_DIR.glob("*/board.json"))
    assert len(all_boards) == 30
    assert set(FLAGSHIP_BOARDS).issubset(all_boards)

    for board_id in all_boards:
        data = _load_board(board_id)
        assert data["board_id"] == board_id
        assert "radios" in data and "expansion_ports" in data and "wired" in data
        rig = data.get("hardware_rig")
        assert isinstance(rig, dict), f"{board_id} missing hardware_rig"
        assert rig["schema_version"] == "1.0"
        assert isinstance(rig["ota0_max_kib"], int) and rig["ota0_max_kib"] > 0
        assert isinstance(rig["hal_i2c_buses"], list)
        assert isinstance(rig["ports"], list)
        gp = rig["gpio_policy"]
        for req_key in (
            "available_gpios",
            "adc1_gpios",
            "adc2_gpios",
            "strapping_gpios",
            "reserved_gpios",
            "ledc_timers_available",
            "spi_hosts",
        ):
            assert req_key in gp, f"{board_id} gpio_policy missing {req_key}"


def test_verified_real_world_pinout_invariants_across_flagship_boards() -> None:
    tdeck = _load_board("lilygo_t_deck")["hardware_rig"]
    assert tdeck["power_on_gpio"] == 10
    assert tdeck["keyboard_int_gpio"] == 46
    assert tdeck["hal_i2c_buses"][0]["sda"] == 18
    assert tdeck["hal_i2c_buses"][0]["scl"] == 8
    grove = next(p for p in tdeck["ports"] if p["port_id"] == "grove_port")
    assert grove["occupied_in_variant"] == "t_deck_plus"

    tembed = _load_board("lilygo_t_embed")["hardware_rig"]
    assert tembed["hal_i2c_buses"][0]["sda"] == 8
    assert tembed["hal_i2c_buses"][0]["scl"] == 18
    tembed_addrs = {o["address"] for o in tembed["hal_i2c_buses"][0]["onboard_addresses"]}
    assert {"0x24", "0x55", "0x6B"}.issubset(tembed_addrs)

    cores3 = _load_board("m5stack_cores3")["hardware_rig"]
    ext_bus = next(b for b in cores3["hal_i2c_buses"] if b["bus_id"] == "i2c1_port_a")
    int_bus = next(b for b in cores3["hal_i2c_buses"] if b["bus_id"] == "internal_i2c0")
    assert (ext_bus["sda"], ext_bus["scl"]) == (2, 1)
    assert (int_bus["sda"], int_bus["scl"]) == (12, 11)
    cores3_int = {o["address"]: o["device"] for o in int_bus["onboard_addresses"]}
    assert "BMI270" in cores3_int["0x69"]
    assert "0x68" not in cores3_int
    assert "ES7210" in cores3_int["0x40"]
    assert "FT6336U" in cores3_int["0x38"]

    fire = _load_board("m5stack_fire")["hardware_rig"]
    port_c = next(p for p in fire["ports"] if p["port_id"] == "port_c")
    assert port_c["enabled"] is False

    adv = _load_board("m5stack_cardputer_adv")["hardware_rig"]
    spi_host = next(
        h for h in adv["gpio_policy"]["spi_hosts"] if h["host_id"] == "spi3_sd_cap"
    )
    assert (spi_host["sck"], spi_host["mosi"], spi_host["miso"]) == (40, 14, 39)
    assert 12 in spi_host["reserved_cs"]
    adv_int = next(b for b in adv["hal_i2c_buses"] if b["bus_id"] == "internal_i2c0")
    assert (adv_int["sda"], adv_int["scl"]) == (8, 9)
    adv_addrs = {o["address"] for o in adv_int["onboard_addresses"]}
    assert {"0x18", "0x34", "0x68"}.issubset(adv_addrs)

    xiao_c6 = _load_board("seeed_xiao_esp32c6")["hardware_rig"]
    assert "3" in xiao_c6["gpio_policy"]["reserved_gpios"]
    assert "14" in xiao_c6["gpio_policy"]["reserved_gpios"]
    assert 2 not in xiao_c6["gpio_policy"]["strapping_gpios"]
    assert xiao_c6["gpio_policy"]["strapping_gpios"] == [4, 5, 8, 9, 15]

    xiao_c3 = _load_board("seeed_xiao_esp32c3")["hardware_rig"]
    assert 5 in xiao_c3["gpio_policy"]["adc2_gpios"]
    assert xiao_c3["gpio_policy"]["strapping_gpios"] == [2, 8, 9]

    xiao_s3 = _load_board("seeed_xiao_esp32s3")["hardware_rig"]
    assert xiao_s3["gpio_policy"]["xiao_pin_map"]["D4"] == 5
    assert xiao_s3["gpio_policy"]["xiao_pin_map"]["D5"] == 6
    for pin in ("35", "36", "37"):
        assert pin in xiao_s3["gpio_policy"]["reserved_gpios"]


def test_cross_repo_parity_with_pylotos_hardware_registry() -> None:
    if not HW_REGISTRY_BOARDS_DIR.is_dir():
        return

    all_boards = sorted(p.parent.name for p in BOARDS_DIR.glob("*/board.json"))
    assert len(all_boards) == 30
    for board_id in all_boards:
        reg = json.loads((HW_REGISTRY_BOARDS_DIR / f"{board_id}.json").read_text(encoding="utf-8"))
        rig = _load_board(board_id)["hardware_rig"]

        assert rig["ota0_max_kib"] == reg["ota0MaxKib"]
        assert rig["gpio_policy"]["strapping_gpios"] == reg["gpioPolicy"]["strappingGpios"]
        assert rig["gpio_policy"]["reserved_gpios"] == reg["gpioPolicy"]["reservedGpios"]

        reg_buses = [(b["busId"], b["sda"], b["scl"], len(b["onboardAddresses"])) for b in reg["halI2cBuses"]]
        rig_buses = [(b["bus_id"], b["sda"], b["scl"], len(b["onboard_addresses"])) for b in rig["hal_i2c_buses"]]
        assert rig_buses == reg_buses

        reg_ports = [(p["portId"], p.get("enabled", True), p.get("polarity"), p["pins"]) for p in reg["ports"]]
        rig_ports = [(p["port_id"], p.get("enabled", True), p.get("polarity"), p["pins"]) for p in rig["ports"]]
        assert rig_ports == reg_ports
