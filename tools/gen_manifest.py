#!/usr/bin/env python3
"""Generate multi-board GitHub Releases `manifest.json` and `SHA256SUMS.txt`.

Each board build produces a `dist/<board_id>/artifact.json`. This script merges
all board artifacts into a single `schema_version = 1` manifest so every PylotOS
device can safely discover and verify its exact OTA binary from GitHub Releases.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path


def parse_semver(version: str) -> tuple[int, int, int, str]:
    """Parse a SemVer string with optional leading `'v'` and prerelease suffix.

    Args:
        version: Version string such as `"1.2.0"`, `"v0.1.0-beta.1"`.

    Returns:
        Tuple of `(major, minor, patch, prerelease)`.

    Raises:
        ValueError: If the core version does not contain three numeric components.
    """
    clean = version.lstrip("v")
    if "-" in clean:
        core, prerelease = clean.split("-", 1)
    else:
        core, prerelease = clean, ""
    parts = core.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError(f"Invalid semantic version: {version!r}")
    return int(parts[0]), int(parts[1]), int(parts[2]), prerelease


def _compare_prerelease(a: str, b: str) -> int:
    """Compare two SemVer 2.0.0 prerelease strings (`1` if `a > b`, `-1` if `a < b`, `0` if eq)."""
    if a == b:
        return 0
    parts_a = a.split(".") if a else []
    parts_b = b.split(".") if b else []
    for pa, pb in zip(parts_a, parts_b, strict=False):
        if pa == pb:
            continue
        na = bool(pa) and all("0" <= c <= "9" for c in pa)
        nb = bool(pb) and all("0" <= c <= "9" for c in pb)
        if na and nb:
            ia, ib = int(pa), int(pb)
            if ia != ib:
                return 1 if ia > ib else -1
        elif na != nb:
            # Numeric identifiers have lower precedence than non-numeric identifiers
            return -1 if na else 1
        else:
            return 1 if pa > pb else -1
    if len(parts_a) != len(parts_b):
        return 1 if len(parts_a) > len(parts_b) else -1
    return 0


def is_newer_version(candidate: str, current: str) -> bool:
    """Return True if `candidate` SemVer is strictly newer than `current`.

    Follows SemVer 2.0.0 precedence: a stable release (`1.0.0`) is considered
    newer than a prerelease of the same core version (`1.0.0-beta.1`), and
    numeric dot-separated prerelease identifiers are compared numerically.
    """
    c_maj, c_min, c_pat, c_pre = parse_semver(candidate)
    cur_maj, cur_min, cur_pat, cur_pre = parse_semver(current)
    if (c_maj, c_min, c_pat) != (cur_maj, cur_min, cur_pat):
        return (c_maj, c_min, c_pat) > (cur_maj, cur_min, cur_pat)
    if cur_pre and not c_pre:
        return True
    if not cur_pre and c_pre:
        return False
    return _compare_prerelease(c_pre, cur_pre) > 0


def generate_manifest(
    dist_dir: Path,
    release_version: str,
    channel: str = "stable",
    published_at: str | None = None,
) -> dict:
    """Scan `dist/<board>/artifact.json` files and emit a unified manifest dictionary.

    Args:
        dist_dir: Root directory containing per-board `artifact.json` folders.
        release_version: Target release SemVer (leading `'v'` is stripped).
        channel: Release channel (`"stable"`, `"beta"`, or `"dev"`).
        published_at: Optional ISO-8601 UTC timestamp override (used in tests).

    Returns:
        Schema v1 manifest dictionary ready to serialize as `manifest.json`.

    Raises:
        RuntimeError: If no `artifact.json` files are found under `dist_dir`.
    """
    parse_semver(release_version)
    boards: dict[str, dict] = {}
    for artifact_path in sorted(dist_dir.glob("*/artifact.json")):
        data = json.loads(artifact_path.read_text(encoding="utf-8"))
        board_id = data["board_id"]
        entry = {
            "chip": data["chip"],
            "min_kernel_version": data.get("min_kernel_version", "0.1.0"),
            "ota_bin": data["ota_bin"],
            "ota_size": data["ota_size"],
            "ota_sha256": data["ota_sha256"],
            "full_bin": data.get("full_bin"),
            "full_size": data.get("full_size", 0),
            "full_sha256": data.get("full_sha256"),
        }
        if data.get("min_ota0_size"):
            entry["min_ota0_size"] = int(data["min_ota0_size"])
        boards[board_id] = entry

    if not boards:
        raise RuntimeError(f"No board artifact.json files found under {dist_dir}")

    recovery: dict[str, dict] = {}
    for rec_meta_path in sorted(dist_dir.rglob("recovery-*.json")):
        rdata = json.loads(rec_meta_path.read_text(encoding="utf-8"))
        chip = str(rdata.get("chip", "")).lower()
        if chip and rdata.get("bin") and rdata.get("sha256"):
            recovery[chip] = {
                "bin": rdata["bin"],
                "size": int(rdata.get("size", 0)),
                "sha256": rdata["sha256"],
            }

    manifest: dict = {
        "schema_version": 1,
        "ota_schema": "asym-v1",
        "release_version": release_version.lstrip("v"),
        "published_at": published_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "channel": channel,
        "boards": boards,
    }
    if recovery:
        manifest["recovery"] = recovery
    return manifest


def write_checksums(manifest: dict, output_path: Path) -> None:
    """Write a standard `sha256sum`-compatible `SHA256SUMS.txt` file for all assets."""
    lines: list[str] = []
    for _board_id, entry in sorted(manifest["boards"].items()):
        lines.append(f"{entry['ota_sha256']}  {entry['ota_bin']}")
        if entry.get("full_bin") and entry.get("full_sha256"):
            lines.append(f"{entry['full_sha256']}  {entry['full_bin']}")
    for _chip, rentry in sorted((manifest.get("recovery") or {}).items()):
        if rentry.get("bin") and rentry.get("sha256"):
            lines.append(f"{rentry['sha256']}  {rentry['bin']}")
    output_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `python3 tools/gen_manifest.py`."""
    parser = argparse.ArgumentParser(description="Generate PylotOS multi-board release manifest.")
    parser.add_argument("--dist-dir", type=Path, default=Path("dist"))
    parser.add_argument("--version", required=True, help="Release version (e.g., 0.1.0)")
    parser.add_argument("--channel", default="stable", choices=["stable", "beta", "dev"])
    parser.add_argument("--out", type=Path, default=Path("dist/manifest.json"))
    parser.add_argument("--checksums", type=Path, default=Path("dist/SHA256SUMS.txt"))
    args = parser.parse_args(argv)

    manifest = generate_manifest(args.dist_dir, args.version, channel=args.channel)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write_checksums(manifest, args.checksums)
    print(f"Wrote {args.out} ({len(manifest['boards'])} board(s)) and {args.checksums}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
