#!/usr/bin/env python3
"""CalVer (YYYY.M.P) version parser, comparator, and `VERSION` reader for PylotOS.

Implements the 3-channel CalVer contract:
  - ``stable``: ``YYYY.M.P`` (e.g. ``2026.12.0``, ``2026.12.1``)
  - ``beta``:   ``YYYY.M.0bN`` (e.g. ``2026.12.0b0``, ``2026.12.0b1``)
  - ``devel``:  ``YYYY.M.0.devYYYYMMDD`` (e.g. ``2026.12.0.dev20261207``)
  - ``custom``: ``YYYY.M.0.dev0+<sha7>`` (feature branch OTA preview)

Sorting key (RFC §3.3):
  ``(year, month, patch, channel_rank, pre_num)``
  where ``channel_rank`` is ``0`` (devel), ``1`` (beta), ``2`` (stable).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

VALID_CHANNELS: tuple[str, ...] = ("stable", "beta", "devel", "custom")
PROJECT_VER_MAX_LEN: int = 31
BRANCH_MAX_LEN: int = 64

_BRANCH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")

_CALVER_RE = re.compile(
    r"^(?P<year>[2-9]\d{3})\.(?P<month>[1-9]|1[0-2])\.(?P<patch>0|[1-9]\d*)"
    r"(?:(?P<beta>b(?P<beta_num>0|[1-9]\d*))|(?P<dev>\.dev(?P<dev_num>0|\d{8})))?"
    r"(?:\+(?P<meta>[0-9A-Za-z._-]+))?$"
)

_LEGACY_RE = re.compile(
    r"^v?(?P<maj>\d+)\.(?P<min>\d+)\.(?P<pat>\d+)(?:-(?P<pre>[0-9A-Za-z._-]+))?$"
)


def normalize_channel(channel: str | None) -> str:
    """Normalize a channel name (`dev` -> `devel`) and validate membership."""
    raw = str(channel or "stable").strip().lower()
    if raw == "dev":
        raw = "devel"
    if raw not in VALID_CHANNELS:
        raise ValueError(f"Invalid OTA channel {channel!r}; expected one of {VALID_CHANNELS}")
    return raw


def sanitize_branch(branch: str | None) -> str:
    """Validate and normalize a Git branch name (`feat/asym-ota`), rejecting traversal."""
    raw = str(branch or "").strip()
    if not raw:
        raise ValueError("Branch name must not be empty")
    if len(raw) > BRANCH_MAX_LEN:
        raise ValueError(f"Branch name exceeds {BRANCH_MAX_LEN} chars: {raw!r}")
    if raw.startswith("/") or raw.endswith("/") or "//" in raw or ".." in raw:
        raise ValueError(f"Invalid branch name {branch!r}")
    segments = raw.split("/")
    for seg in segments:
        if not seg or seg == "." or not _BRANCH_SEGMENT_RE.match(seg):
            raise ValueError(f"Invalid branch segment {seg!r} in {branch!r}")
    return raw


def branch_to_slug(branch: str) -> str:
    """Convert a sanitized branch name (`feat/asym-ota`) into a release asset slug (`feat--asym-ota`)."""
    return sanitize_branch(branch).replace("/", "--")


def branch_to_tag(branch: str) -> str:
    """Return the rolling GitHub Pre-release tag for a custom branch (`preview-feat--asym-ota`)."""
    return f"preview-{branch_to_slug(branch)}"


def format_custom_version(base_version: str, commit_sha: str) -> str:
    """Format a custom-branch CalVer (`2026.12.0.dev0+<sha7>`) fitting within 31 chars."""
    base = str(base_version or "").strip()
    sha = re.sub(r"[^0-9A-Za-z]", "", str(commit_sha or "").strip().lower())[:7]
    if not sha:
        raise ValueError("Commit SHA must not be empty for custom branch version")
    parse_calver(base, allow_legacy=False)
    ver = f"{base}+{sha}"
    return validate_project_ver(ver)


def validate_project_ver(version: str) -> str:
    """Ensure `version` fits inside ESP-IDF's 32-byte `esp_app_desc_t.version` (<= 31 chars)."""
    ver = str(version or "").strip()
    if not ver:
        raise ValueError("Version string must not be empty")
    if len(ver) > PROJECT_VER_MAX_LEN:
        raise ValueError(
            f"Version {ver!r} ({len(ver)} chars) exceeds ESP-IDF PROJECT_VER limit of "
            f"{PROJECT_VER_MAX_LEN} chars"
        )
    return ver


def parse_calver(version: str, *, allow_legacy: bool = True) -> tuple[int, int, int, int, int]:
    """Parse CalVer into the 5-tuple `(year, month, patch, channel_rank, pre_num)`.

    When `allow_legacy=True` (default), legacy SemVer strings such as
    `0.1.0-ci.150.d122733` are mapped cleanly below any `2026+` CalVer release
    so devices running legacy firmware smoothly upgrade to CalVer.
    """
    ver = str(version or "").strip()
    m = _CALVER_RE.match(ver)
    if m:
        year = int(m.group("year"))
        month = int(m.group("month"))
        patch = int(m.group("patch"))
        if m.group("dev") is not None:
            return (year, month, patch, 0, int(m.group("dev_num")))
        if m.group("beta") is not None:
            return (year, month, patch, 1, int(m.group("beta_num")))
        return (year, month, patch, 2, 0)

    if allow_legacy:
        lm = _LEGACY_RE.match(ver)
        if lm:
            maj, mn, pat = int(lm.group("maj")), int(lm.group("min")), int(lm.group("pat"))
            pre = lm.group("pre") or ""
            if not pre:
                return (maj, mn, pat, 2, 0)
            low = pre.lower()
            nums = [int(tok) for tok in re.findall(r"\d+", low)]
            pnum = nums[0] if nums else 0
            rank = 1 if "beta" in low else 0
            return (maj, mn, pat, rank, pnum)

    raise ValueError(f"Invalid CalVer version: {version!r}")


def channel_from_version(version: str) -> str:
    """Infer the release channel (`devel` | `beta` | `stable`) from a version string."""
    _, _, _, rank, _ = parse_calver(version, allow_legacy=True)
    return ("devel", "beta", "stable")[rank]


def compare_versions(a: str, b: str) -> int:
    """Compare two versions numerically (`-1` if `a < b`, `0` if equal, `1` if `a > b`)."""
    ka = parse_calver(a, allow_legacy=True)
    kb = parse_calver(b, allow_legacy=True)
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    return 0


def is_newer_calver(candidate: str, current: str) -> bool:
    """Return True iff `candidate` is strictly newer than `current`."""
    return compare_versions(candidate, current) > 0


def read_repo_version(
    repo_root: Path | None = None,
    *,
    dev_date: str | None = None,
    utc_now: datetime | None = None,
) -> str:
    """Read root `VERSION` file, optionally expanding `.dev0` -> `.devYYYYMMDD`."""
    root = repo_root or Path(__file__).resolve().parents[1]
    ver_file = root / "VERSION"
    base = ver_file.read_text(encoding="utf-8").strip()
    if base.endswith(".dev0"):
        stamp = dev_date or (utc_now or datetime.now(UTC)).strftime("%Y%m%d")
        if not re.fullmatch(r"\d{8}", stamp):
            raise ValueError(f"Invalid dev_date {stamp!r}; expected YYYYMMDD")
        base = base[:-1] + stamp
    parse_calver(base, allow_legacy=False)
    return validate_project_ver(base)
