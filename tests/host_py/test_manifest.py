"""Host unit tests for SemVer comparison and multi-board GitHub Release manifest generation."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from gen_manifest import generate_manifest, is_newer_version, parse_semver, write_checksums

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_ota_semver_fn():
    """Compile CalVer/SemVer version comparison helpers from `kernel/pylotos/ota.py`."""
    ota_path = REPO_ROOT / "kernel" / "pylotos" / "ota.py"
    tree = ast.parse(ota_path.read_text(encoding="utf-8"), str(ota_path))
    wanted = {
        "parse_calver",
        "compare_versions",
        "parse_semver",
        "_compare_prerelease",
        "is_newer_version",
    }
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in wanted]
    mod = ast.Module(body=body, type_ignores=[])
    ns: dict = {}
    exec(compile(mod, str(ota_path), "exec"), ns)
    return ns["is_newer_version"]


_SEMVER_CASES = [
    ("1.0.0", "0.9.9", True),
    ("v1.2.0", "v1.1.9", True),
    ("1.0.0", "1.0.0-beta.1", True),
    ("1.0.0-beta.2", "1.0.0-beta.1", True),
    ("1.0.0-beta.1", "1.0.0", False),
    ("1.0.0", "1.0.0", False),
    ("0.1.0", "0.2.0", False),
    ("0.1.0-ci.10.bbbbbbb", "0.1.0-ci.9.aaaaaaa", True),
    ("0.1.0-ci.95.a1b2c3d", "0.1.0-ci", True),
    ("0.1.0", "0.1.0-ci.95.a1b2c3d", True),
    ("0.1.0-ci.95.a1b2c3d", "0.1.0-ci.95.a1b2c3d", False),
]


@pytest.mark.parametrize("candidate,current,expected", _SEMVER_CASES)
def test_semver_comparison(candidate: str, current: str, expected: bool) -> None:
    ota_is_newer = _load_ota_semver_fn()
    assert is_newer_version(candidate, current) is expected
    assert ota_is_newer(candidate, current) is expected


def test_invalid_semver_raises() -> None:
    with pytest.raises(ValueError):
        parse_semver("1.2")


def test_generate_manifest_and_checksums(tmp_path: Path) -> None:
    core2_dir = tmp_path / "m5stack_core2"
    core2_dir.mkdir()
    (core2_dir / "artifact.json").write_text(
        json.dumps(
            {
                "board_id": "m5stack_core2",
                "chip": "esp32",
                "version": "0.1.0",
                "min_kernel_version": "0.1.0",
                "ota_bin": "pylotos-m5stack_core2-0.1.0-ota.bin",
                "ota_size": 1500000,
                "ota_sha256": "a" * 64,
                "full_bin": "pylotos-m5stack_core2-0.1.0-full.bin",
                "full_size": 1600000,
                "full_sha256": "b" * 64,
            }
        ),
        encoding="utf-8",
    )

    manifest = generate_manifest(
        tmp_path,
        release_version="v0.1.0",
        channel="stable",
        published_at="2026-11-28T18:00:00Z",
    )
    assert manifest["schema_version"] == 1
    assert manifest["release_version"] == "0.1.0"
    assert "m5stack_core2" in manifest["boards"]
    assert manifest["boards"]["m5stack_core2"]["chip"] == "esp32"

    sums_path = tmp_path / "SHA256SUMS.txt"
    write_checksums(manifest, sums_path)
    lines = sums_path.read_text(encoding="utf-8").strip().splitlines()
    assert lines == [
        f"{'a' * 64}  pylotos-m5stack_core2-0.1.0-ota.bin",
        f"{'b' * 64}  pylotos-m5stack_core2-0.1.0-full.bin",
    ]
