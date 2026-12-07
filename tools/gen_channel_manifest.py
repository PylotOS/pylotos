#!/usr/bin/env python3
"""Generate per-channel static manifest JSON (`channels/{stable,beta,devel}.json` or `channels/branches/<branch>.json`).

Consumes `dist/<board>/artifact.json` and `dist/recovery/recovery-<chip>.json`
produced by `tools/build.py` and emits the RFC v2 §4.3 channel manifest schema.
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from calver import (
    branch_to_tag,
    normalize_channel,
    parse_calver,
    sanitize_branch,
    validate_project_ver,
)

DEFAULT_REPO = "PylotOS/pylotos"
DEFAULT_OTA_SCHEMA = "asym-v1"


def generate_channel_manifest(
    dist_dir: Path,
    *,
    channel: str,
    version: str,
    commit: str,
    branch: str | None = None,
    repo: str = DEFAULT_REPO,
    release_tag: str | None = None,
    ota_schema: str = DEFAULT_OTA_SCHEMA,
    published_at: str | None = None,
) -> dict:
    """Build a static channel manifest dict matching RFC v2 §4.3."""
    ch = normalize_channel(channel)
    ver = validate_project_ver(version)
    parse_calver(ver, allow_legacy=True)
    short_commit = str(commit or "").strip()[:12]
    norm_branch: str | None = None
    if ch == "custom":
        norm_branch = sanitize_branch(branch)
        default_tag = branch_to_tag(norm_branch)
    elif ch == "devel":
        default_tag = "devel-latest"
    else:
        default_tag = ver
    tag = str(release_tag or default_tag).strip()
    dl_base = f"https://github.com/{repo}/releases/download/{tag}"

    recovery: dict[str, dict] = {}
    rec_dir = dist_dir / "recovery"
    if rec_dir.is_dir():
        for rec_json in sorted(rec_dir.glob("recovery-*.json")):
            data = json.loads(rec_json.read_text(encoding="utf-8"))
            chip = str(data["chip"]).lower()
            rbin = data["bin"]
            recovery[chip] = {
                "url": f"{dl_base}/{rbin}",
                "sha256": data["sha256"],
                "size": int(data.get("size", 0) or 0),
                "bin": rbin,
            }

    boards: dict[str, dict] = {}
    for art_path in sorted(dist_dir.glob("*/artifact.json")):
        if art_path.parent.name == "recovery":
            continue
        data = json.loads(art_path.read_text(encoding="utf-8"))
        board_id = data["board_id"]
        ota_bin = data["ota_bin"]
        full_bin = data.get("full_bin") or ""
        entry: dict[str, object] = {
            "mcu": str(data["chip"]).lower(),
            "chip": str(data["chip"]).lower(),
            "ota_url": f"{dl_base}/{ota_bin}",
            "full_url": f"{dl_base}/{full_bin}" if full_bin else "",
            "ota_bin": ota_bin,
            "full_bin": full_bin,
            "min_ota0_size": int(data.get("ota0_size", data.get("ota_size", 0)) or 0),
            "size": int(data["ota_size"]),
            "sha256": data["ota_sha256"],
        }
        if data.get("full_size") is not None:
            entry["full_size"] = int(data["full_size"])
        if data.get("full_sha256"):
            entry["full_sha256"] = data["full_sha256"]
        if data.get("ota_sig"):
            entry["ota_sig"] = data["ota_sig"]
        boards[board_id] = entry

    if not boards:
        raise FileNotFoundError(f"No board artifact.json files found under {dist_dir}")

    out = {
        "schema_version": 2,
        "channel": ch,
        "version": ver,
        "release_version": ver,
        "commit": short_commit,
        "published_at": published_at or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ota_schema": ota_schema,
        "recovery": recovery,
        "boards": boards,
    }
    if norm_branch is not None:
        out["branch"] = norm_branch
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate PylotOS channel manifest JSON")
    ap.add_argument("--dist-dir", type=Path, default=Path("dist"))
    ap.add_argument("--channel", required=True, choices=("stable", "beta", "devel", "custom"))
    ap.add_argument("--branch", default=None, help="Git branch name when --channel custom")
    ap.add_argument("--version", required=True)
    ap.add_argument("--commit", default="")
    ap.add_argument("--repo", default=DEFAULT_REPO)
    ap.add_argument("--tag", default=None, help="GitHub Release tag (default: 'devel-latest', 'preview-<slug>', or version)")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)

    manifest = generate_channel_manifest(
        args.dist_dir,
        channel=args.channel,
        version=args.version,
        commit=args.commit,
        branch=args.branch,
        repo=args.repo,
        release_tag=args.tag,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {args.out} ({manifest['channel']} {manifest['version']}, {len(manifest['boards'])} boards)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
