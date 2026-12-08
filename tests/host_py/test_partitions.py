"""Host unit tests validating PylotOS Dual-OTA partitions, board profiles, and CI coverage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
PARTITIONS_DIR = REPO_ROOT / "partitions"
BOARDS_DIR = REPO_ROOT / "boards"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
ALL_BOARDS_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "build-all-boards.yml"
RELEASE_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "release.yml"

PARTITION_EXPECTATIONS = [
    ("partitions_16MiB_asym_ota.csv", 16 * 1024 * 1024, 0x3E0000, 0xB40000),
    ("partitions_8MiB_asym_ota.csv", 8 * 1024 * 1024, 0x320000, 0x400000),
    ("partitions_4MiB_asym_ota.csv", 4 * 1024 * 1024, 0x220000, 0x100000),
]

REQUIRED_BOARD_FILES = (
    "board.json",
    "board_config.h",
    "board_init.c",
    "mpconfigboard.cmake",
    "mpconfigboard.h",
    "sdkconfig.board",
)


def parse_partitions(csv_path: Path) -> list[dict]:
    entries = []
    for raw in csv_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split(",")]
        assert len(parts) >= 5, f"Malformed partition row in {csv_path}: {raw}"
        entries.append(
            {
                "name": parts[0],
                "type": parts[1],
                "subtype": parts[2],
                "offset": int(parts[3], 0),
                "size": int(parts[4], 0),
                "flags": parts[5] if len(parts) > 5 else "",
            }
        )
    return entries


@pytest.mark.parametrize(
    "filename,expected_total,expected_ota0,expected_vfs", PARTITION_EXPECTATIONS
)
def test_asym_ota_partition_layout(
    filename: str, expected_total: int, expected_ota0: int, expected_vfs: int
) -> None:
    path = PARTITIONS_DIR / filename
    assert path.is_file(), f"Missing partition table: {path}"
    rows = parse_partitions(path)
    by_name = {r["name"]: r for r in rows}

    # Required Unified Asymmetric Recovery-OTA + future-proof security/diagnostics partitions
    for req in ("nvs", "otadata", "phy_init", "nvs_keys", "coredump", "ota_0", "ota_1", "vfs"):
        assert req in by_name, f"{filename} missing required partition {req!r}"

    # Web Flasher NVS v2 compatibility invariant (0x9000, 24 KiB) + alignment gap utilization
    assert by_name["nvs"]["offset"] == 0x9000
    assert by_name["nvs"]["size"] == 0x6000
    assert by_name["otadata"]["offset"] == 0xF000
    assert by_name["otadata"]["size"] == 0x2000
    assert by_name["phy_init"]["offset"] == 0x11000
    assert by_name["phy_init"]["size"] == 0x1000
    assert by_name["nvs_keys"]["offset"] == 0x12000
    assert by_name["nvs_keys"]["size"] == 0x1000
    assert by_name["nvs_keys"]["flags"] == "encrypted"
    assert by_name["coredump"]["offset"] == 0x13000
    assert by_name["coredump"]["size"] == 0xD000

    # No overlapping ranges and sorted offsets
    prev_end = 0
    for r in rows:
        assert r["offset"] >= prev_end, f"Overlap in {filename} at {r['name']}"
        assert r["size"] > 0
        prev_end = r["offset"] + r["size"]

    # Total flash coverage matches exact flash size
    assert prev_end == expected_total, (
        f"{filename} ends at 0x{prev_end:X}, expected 0x{expected_total:X}"
    )

    # App slots must be 64 KiB aligned; ota_0 < 4 MiB XIP cap; ota_1 is fixed 768 KiB Recovery
    for slot in ("ota_0", "ota_1"):
        assert by_name[slot]["offset"] % 0x10000 == 0, f"{slot} offset not 64 KiB aligned"
        assert by_name[slot]["size"] <= 0x400000, f"{slot} exceeds 4 MiB ESP32 MMU cache limit"
    assert by_name["ota_0"]["offset"] == 0x20000
    assert by_name["ota_0"]["size"] == expected_ota0
    assert by_name["ota_1"]["size"] == 0xC0000
    assert by_name["vfs"]["size"] == expected_vfs


def test_board_manifests_and_ci_coverage() -> None:
    """Validate every board directory under boards/ has complete files and workflow coverage."""
    ci_text = CI_WORKFLOW.read_text(encoding="utf-8")
    all_boards_text = ALL_BOARDS_WORKFLOW.read_text(encoding="utf-8")
    release_text = RELEASE_WORKFLOW.read_text(encoding="utf-8")
    assert (
        "- m5stack_cardputer_adv" in ci_text
        or "board: m5stack_cardputer_adv" in ci_text
        or '"board":"m5stack_cardputer_adv"' in ci_text
    ), (
        "Active reference board m5stack_cardputer_adv missing from .github/workflows/ci.yml"
    )
    for wf_name, wf_text in (
        ("ci.yml", ci_text),
        ("build-all-boards.yml", all_boards_text),
        ("release.yml", release_text),
    ):
        assert "build-recovery:" in wf_text, f"{wf_name} missing 4-SoC build-recovery job"
        for chip in ("esp32", "esp32s3", "esp32c3", "esp32c6"):
            assert f"- {chip}" in wf_text, f"{wf_name} build-recovery missing chip {chip}"
    all_boards_dynamic = "fromJson(needs.discover.outputs.boards)" in all_boards_text
    release_dynamic = "fromJson(needs.prepare.outputs.boards)" in release_text

    board_dirs = sorted(
        d for d in BOARDS_DIR.iterdir() if d.is_dir() and d.name != "common"
    )
    assert len(board_dirs) >= 30, f"Expected multi-brand ESP32 portfolio, found {len(board_dirs)}"

    seen_chips: set[str] = set()
    seen_vendors: set[str] = set()
    for bdir in board_dirs:
        for req_file in REQUIRED_BOARD_FILES:
            assert (bdir / req_file).is_file(), f"Board {bdir.name} missing {req_file}"

        meta = json.loads((bdir / "board.json").read_text(encoding="utf-8"))
        assert meta["board_id"] == bdir.name
        assert meta.get("vendor"), f"Board {bdir.name} missing vendor field"
        assert meta["chip"] in {"esp32", "esp32s3", "esp32c3", "esp32c6", "esp32p4"}
        seen_chips.add(meta["chip"])
        seen_vendors.add(meta["vendor"])

        # Verify bootloader offset matches Espressif chip convention
        expected_offset = "0x1000" if meta["chip"] == "esp32" else "0x0"
        assert meta["flash_offset"] == expected_offset, (
            f"Board {bdir.name} ({meta['chip']}) should use flash_offset {expected_offset}"
        )

        # Verify referenced partition table exists and matches declared flash_mb
        part_path = REPO_ROOT / meta["partition_table"]
        assert part_path.is_file(), f"Board {bdir.name} references missing {part_path}"
        rows = parse_partitions(part_path)
        total_mb = (rows[-1]["offset"] + rows[-1]["size"]) // (1024 * 1024)
        assert total_mb == meta["flash_mb"], (
            f"Board {bdir.name} flash_mb={meta['flash_mb']} != partition size {total_mb} MiB"
        )

        # Every board profile must be built in the full-portfolio and release matrices
        assert all_boards_dynamic or f"- {bdir.name}" in all_boards_text, (
            f"Board {bdir.name} missing from .github/workflows/build-all-boards.yml"
        )
        assert release_dynamic or f"- {bdir.name}" in release_text, (
            f"Board {bdir.name} missing from .github/workflows/release.yml"
        )

    assert {"esp32", "esp32s3", "esp32c3", "esp32c6"}.issubset(seen_chips)
    assert {
        "M5Stack",
        "Generic",
        "Seeed Studio",
        "Waveshare",
        "LilyGO",
        "Sunton / CYD",
        "Adafruit",
        "Heltec",
    }.issubset(seen_vendors)


def test_4mib_boards_ota0_size_gate_2144kib() -> None:
    """Ensure every 4 MiB board honors the Patch v1.1 2144 KiB ota_0 ceiling."""
    import sys

    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    import tools.build as build_tool

    assert build_tool.MAX_4MIB_OTA0_BYTES == 2144 * 1024
    four_mib_boards = [
        d for d in sorted(BOARDS_DIR.iterdir())
        if d.is_dir() and d.name != "common"
        and int(json.loads((d / "board.json").read_text(encoding="utf-8")).get("flash_mb", 0)) == 4
    ]
    assert len(four_mib_boards) >= 5
    for bdir in four_mib_boards:
        meta = json.loads((bdir / "board.json").read_text(encoding="utf-8"))
        part_rows = parse_partitions(REPO_ROOT / meta["partition_table"])
        ota0 = next(r for r in part_rows if r["name"] == "ota_0")
        assert ota0["size"] == 0x220000
        assert (ota0["size"] - build_tool.APP_HEADROOM_BYTES) <= build_tool.MAX_4MIB_OTA0_BYTES
        rig = meta.get("hardware_rig") or {}
        assert int(rig.get("ota0_max_kib", 0)) <= 2144, (
            f"4 MiB board {bdir.name} exceeds 2144 KiB ota0_max_kib gate"
        )
