"""Phase 4E Wired Network & Industrial Fieldbus C HAL host test suite.

Covers:
1. Portable C11 core (`drivers/include/hal_wired_core.h`) compiled with `-std=c11 -Wall -Wextra -Werror`:
   - Multi-interface priority route selection (`eth_spi` > `eth_rmii` > `usb_ncm` > `wifi_sta` > `ppp_uart`)
   - Hot-plug Ethernet link-down failover & failover counter tracking
   - `bridge_if_mask` interface access control
   - CAN/CAN FD (64 B) ringbuffer + hardware acceptance filter + tail-drop accounting
   - RS-485 ringbuffer + overrun drop accounting
2. All 30 `boards/*/board.json` `"wired"` capability schemas
3. `tools/build.py` SoC flag guards (`--enable-rmii` on ESP32 only, `--usb-mode ncm` on ESP32-S3 only)
4. Wired overlays (`m5stack_lan_w5500`, `esp32_rmii_lan8720`, `grove_can_twai`, `grove_rs485_unit`),
   `policy.py` `bridge_ifaces` enforcement, `tty.py` `wired` CLI commands, and OS examples.
"""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DRIVERS_INC = REPO_ROOT / "drivers" / "include"
KERNEL_DIR = REPO_ROOT / "kernel"
SDK_SRC = REPO_ROOT / "libs" / "pylotos-sdk" / "src"

for _p in (str(KERNEL_DIR), str(SDK_SRC)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def test_c11_hal_wired_core_failover_can_and_rs485_rings(tmp_path: Path) -> None:
    """Compile and run strict C11 unit tests against drivers/include/hal_wired_core.h."""
    src = tmp_path / "test_wired_core.c"
    exe = tmp_path / "test_wired_core"
    src.write_text(
        r"""
#include <assert.h>
#include <stdio.h>
#include <string.h>
#include "hal_wired_core.h"

int main(void) {
    /* 1. Multi-interface route table & hot-plug failover */
    hal_net_route_table_t rt;
    hal_net_route_init(&rt);
    assert(rt.active_route == -1);
    assert(hal_net_iface_from_name("eth_spi") == HAL_NET_IF_ETH_SPI);
    assert(hal_net_iface_from_name("usb_ncm") == HAL_NET_IF_USB_NCM);
    assert(hal_net_iface_from_name("bogus") == -1);

    /* Wi-Fi comes up first */
    assert(hal_net_route_set_link(&rt, HAL_NET_IF_WIFI_STA, true, true, 0xC0A8012Au) == HAL_NET_IF_WIFI_STA);
    assert(rt.failover_count == 0);

    /* W5500 Ethernet hot-plugs with higher priority (100 > 50) -> route promotes */
    assert(hal_net_route_set_link(&rt, HAL_NET_IF_ETH_SPI, true, true, 0x0A0A0019u) == HAL_NET_IF_ETH_SPI);
    assert(rt.failover_count == 1);

    /* USB-NCM plugs in (80), Ethernet remains active */
    assert(hal_net_route_set_link(&rt, HAL_NET_IF_USB_NCM, true, true, 0xC0A80702u) == HAL_NET_IF_ETH_SPI);

    /* Ethernet cable unplugged -> deterministic failover to USB-NCM */
    assert(hal_net_route_set_link(&rt, HAL_NET_IF_ETH_SPI, false, false, 0u) == HAL_NET_IF_USB_NCM);
    assert(rt.failover_count == 2);

    /* Bridge interface restriction mask */
    rt.bridge_if_mask = HAL_NET_IF_BIT(HAL_NET_IF_ETH_SPI) | HAL_NET_IF_BIT(HAL_NET_IF_USB_NCM);
    assert(hal_net_bridge_allowed(&rt, HAL_NET_IF_ETH_SPI) == true);
    assert(hal_net_bridge_allowed(&rt, HAL_NET_IF_USB_NCM) == true);
    assert(hal_net_bridge_allowed(&rt, HAL_NET_IF_WIFI_STA) == false);

    /* 2. CAN / CAN FD (64 B) ringbuffer (capacity 3 = 2 usable SPSC slots) + acceptance filter + tail-drop */
    hal_can_msg_t can_slots[3];
    hal_can_ring_t cring;
    hal_can_ring_init(&cring, can_slots, 3);
    hal_can_ring_set_filter(&cring, 0x7E8u, 0x7F8u);

    hal_can_msg_t m1;
    memset(&m1, 0, sizeof(m1));
    m1.id = 0x123u;
    m1.dlc = 4;
    assert(hal_can_ring_push(&cring, &m1) == false); /* filtered out */
    assert(cring.rx_filtered == 1 && cring.rx_dropped == 0);

    hal_can_msg_t m2;
    memset(&m2, 0, sizeof(m2));
    m2.id = 0x7E8u;
    m2.dlc = 64;
    m2.fd = true;
    m2.data[0] = 0xAA;
    m2.data[63] = 0x55;
    assert(hal_can_ring_push(&cring, &m2) == true);
    assert(hal_can_ring_push(&cring, &m2) == true);
    assert(hal_can_ring_push(&cring, &m2) == false); /* ring full -> dropped */
    assert(cring.rx_dropped == 1);

    hal_can_msg_t out;
    assert(hal_can_ring_pop(&cring, &out) == true);
    assert(out.id == 0x7E8u && out.dlc == 64 && out.fd == true && out.data[63] == 0x55);

    /* 3. RS-485 ringbuffer (capacity 5 = 4 usable SPSC bytes) + overrun accounting */
    uint8_t rs_buf[5];
    hal_rs485_ring_t rring;
    hal_rs485_ring_init(&rring, rs_buf, sizeof(rs_buf));
    const uint8_t payload[6] = {1, 2, 3, 4, 5, 6};
    assert(hal_rs485_ring_push(&rring, payload, sizeof(payload)) == 4);
    assert(rring.rx_dropped == 2);
    uint8_t dst[4] = {0};
    assert(hal_rs485_ring_pop_into(&rring, dst, sizeof(dst)) == 4);
    assert(dst[0] == 1 && dst[3] == 4);

    puts("HAL_WIRED_CORE_OK");
    return 0;
}
""",
        encoding="utf-8",
    )
    subprocess.run(
        ["gcc", "-std=c11", "-Wall", "-Wextra", "-Werror", f"-I{DRIVERS_INC}", str(src), "-o", str(exe)],
        check=True,
    )
    res = subprocess.run([str(exe)], check=True, capture_output=True, text=True)
    assert "HAL_WIRED_CORE_OK" in res.stdout


def test_all_30_boards_have_valid_wired_schema() -> None:
    """Every board.json across all 30 boards declares accurate wired hardware capabilities."""
    boards = sorted((REPO_ROOT / "boards").glob("*/board.json"))
    assert len(boards) == 30
    for bpath in boards:
        doc = json.loads(bpath.read_text(encoding="utf-8"))
        wired = doc.get("wired")
        assert isinstance(wired, dict), f"{bpath} missing wired block"
        chip = doc["chip"]
        assert wired["twai_native"] is True
        assert wired["rs485_uart_hw"] is True
        assert wired["rmii_emac"] is (chip == "esp32")
        assert wired["usb_ncm"] is (chip == "esp32s3")
        assert isinstance(wired["spi_eth_ready"], bool)
        if chip == "esp32c6":
            assert wired["twai_controllers"] == 2
        else:
            assert wired["twai_controllers"] == 1


def test_build_py_enforces_rmii_and_usb_ncm_soc_guards() -> None:
    """Verify tools/build.py rejects --enable-rmii on non-esp32 and --usb-mode ncm on non-esp32s3."""
    bad_rmii = subprocess.run(
        [sys.executable, "tools/build.py", "--board", "m5stack_cores3", "--enable-rmii"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert bad_rmii.returncode != 0
    assert "rmii" in (bad_rmii.stderr + bad_rmii.stdout).lower()

    bad_ncm = subprocess.run(
        [sys.executable, "tools/build.py", "--board", "m5stack_core2", "--usb-mode", "ncm"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert bad_ncm.returncode != 0
    assert "esp32-s3" in (bad_ncm.stderr + bad_ncm.stdout).lower()


def test_wired_overlays_policy_and_tty_wired_commands() -> None:
    """Verify wired overlays dispatch to hal.net/can/rs485, policy filters ifaces, and tty `wired` works."""
    from pylotos_sim.mock_hal import install_sim

    install_sim("m5stack_cores3")
    # Ensure we import the real OS kernel modules rather than standalone simulator stubs
    for mod_name in ("pylotos.overlays", "pylotos.policy", "pylotos.tty"):
        sys.modules.pop(mod_name, None)

    import hal
    from pylotos import overlays, policy, tty

    # Overlays validate & apply cleanly for eth, can, rs485
    cat = overlays.load_overlays(str(REPO_ROOT / "examples" / "overlays"))
    for oid in ("m5stack_lan_w5500", "grove_can_twai", "grove_rs485_unit", "grove_rs485_modbus"):
        assert oid in cat
    res_eth = overlays.apply_overlay("m5stack_lan_w5500")
    assert res_eth["ok"] and res_eth["subsystem"] == "eth"
    assert hal.net.active_route() == "eth_spi"

    res_can = overlays.apply_overlay("grove_can_twai")
    assert res_can["ok"] and hal.can.stats()["active"] is True

    res_rs = overlays.apply_overlay("grove_rs485_unit")
    assert res_rs["ok"] and hal.rs485.stats()["active"] is True

    # Classic ESP32 RMII overlay rejects ESP32-S3 board
    with pytest.raises(ValueError, match="incompatible"):
        overlays.validate_overlay(cat["esp32_rmii_lan8720"], board_id="m5stack_cores3")
    assert overlays.validate_overlay(cat["esp32_rmii_lan8720"], board_id="m5stack_core2") is True

    # Policy interface access restriction (`bridge_ifaces`)
    eng = policy.PolicyEngine()
    eng.set_bridge_ifaces(["eth_spi", "usb_ncm"])
    assert eng.is_interface_allowed("eth_spi") is True
    assert eng.is_interface_allowed("wifi_sta") is False
    dec_wifi, _ = eng.evaluate("board.describe", source="lan", iface="wifi_sta")
    dec_eth, _ = eng.evaluate("board.describe", source="lan", iface="eth_spi")
    assert dec_wifi == policy.DENY
    assert dec_eth == policy.ALLOW

    # USB TTY `wired` diagnostic commands
    out_st, act = tty.execute_command("wired status")
    assert act is None
    st_json = json.loads(out_st)
    assert st_json["active_route"] == "eth_spi"
    assert st_json["can"]["active"] is True
    assert st_json["rs485"]["active"] is True

    out_net, _ = tty.execute_command("wired net")
    assert json.loads(out_net)["active_route"] == "eth_spi"

    out_rst, _ = tty.execute_command("wired reset")
    assert "Released 2" in out_rst
    assert hal.can.stats()["active"] is False
    assert hal.rs485.stats()["active"] is False
    assert hal.net.active_route() == "eth_spi"  # OS-owned net survives reset!


def test_wired_os_examples_valid_json_and_micropython_ast() -> None:
    """Ensure new wired overlay JSONs and wired_hil_bench.py parse cleanly for MicroPython."""
    for ov_file in ("m5stack_lan_w5500.json", "grove_rs485_modbus.json"):
        doc = json.loads((REPO_ROOT / "examples" / "overlays" / ov_file).read_text(encoding="utf-8"))
        assert doc["id"] and doc["subsystem"] in ("eth", "rs485")

    bench = REPO_ROOT / "examples" / "apps" / "wired_hil_bench.py"
    src = bench.read_text(encoding="utf-8")
    assert "from __future__ import" not in src
    ast.parse(src, filename=str(bench))
