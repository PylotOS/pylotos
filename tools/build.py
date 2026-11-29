#!/usr/bin/env python3
"""Cross-platform firmware build and packaging CLI for PylotOS.

Invokes ESP-IDF (`idf.py`) out-of-tree against the unmodified `micropython/`
submodule, passing PylotOS's board directory, C `USER_C_MODULES`, and frozen
Python manifest. Produces two cleanly separated binary artifacts per board:

1. `pylotos-<board>-<version>-ota.bin`: Application-only image (`micropython.bin`)
   safe to stream into `ota_0`/`ota_1` during GitHub Releases OTA updates.
2. `pylotos-<board>-<version>-full.bin`: Merged flash image (bootloader +
   partition table + `ota_data_initial` + app) for first-time USB / Web Flasher
   installation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MPY_DIR = REPO_ROOT / "micropython"
ESP32_PORT_DIR = MPY_DIR / "ports" / "esp32"
BOARDS_DIR = REPO_ROOT / "boards"
CMODULES_CMAKE = REPO_ROOT / "cmodules" / "micropython.cmake"
KERNEL_MANIFEST = REPO_ROOT / "kernel" / "manifest.py"
DIST_DIR = REPO_ROOT / "dist"


def sha256_file(path: Path) -> str:
    """Compute the lowercase hex SHA-256 digest of a file using 64 KiB chunks.

    Args:
        path: Path to the file to hash.

    Returns:
        64-character lowercase hexadecimal SHA-256 string.
    """
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_board_meta(board: str) -> dict:
    """Load and parse `boards/<board>/board.json`.

    Args:
        board: Canonical board ID (directory name under `boards/`).

    Returns:
        Parsed JSON metadata dictionary.

    Raises:
        FileNotFoundError: If the board's `board.json` does not exist.
    """
    meta_path = BOARDS_DIR / board / "board.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"Board metadata not found: {meta_path}")
    return json.loads(meta_path.read_text(encoding="utf-8"))


def run(cmd: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> None:
    """Execute a subprocess command with clear logging and strict error propagation."""
    print(f"[pylotos-build] $ {' '.join(cmd)}")
    subprocess.run(cmd, cwd=cwd, env=env, check=True)


def ensure_mpy_cross(jobs: int) -> None:
    """Compile MicroPython's host bytecode compiler (`mpy-cross`) if not already built.

    `mpy-cross` is required to freeze `kernel/` Python sources into `.mpy` bytecode
    embedded directly in firmware ROM.
    """
    mpy_cross_bin = MPY_DIR / "mpy-cross" / "build" / "mpy-cross"
    if os.name == "nt":
        mpy_cross_bin = mpy_cross_bin.with_suffix(".exe")
    if not mpy_cross_bin.is_file():
        run(["make", "-C", str(MPY_DIR / "mpy-cross"), f"-j{jobs}"])


def build_board(board: str, version: str, jobs: int, clean: bool = False) -> Path:
    """Compile and package OTA + full firmware binaries for a single board.

    Args:
        board: Board ID under `boards/` (e.g., `"m5stack_core2"`).
        version: Semantic version string baked into `PYLOTOS_VERSION`.
        jobs: Parallelism level for `mpy-cross`.
        clean: If True, delete `build/<board>` before building.

    Returns:
        Path to `dist/<board>/` containing packaged binaries and `artifact.json`.
    """
    meta = load_board_meta(board)
    board_dir = BOARDS_DIR / board
    build_dir = REPO_ROOT / "build" / board

    if clean and build_dir.exists():
        shutil.rmtree(build_dir)

    ensure_mpy_cross(jobs)

    # Invoke idf.py with an out-of-tree build directory (`-B`) so the upstream
    # `micropython/` submodule stays completely clean and unmodified.
    idf_cmd = [
        "idf.py",
        "-C",
        str(ESP32_PORT_DIR),
        "-B",
        str(build_dir),
        f"-DMICROPY_BOARD={board}",
        f"-DMICROPY_BOARD_DIR={board_dir}",
        f"-DUSER_C_MODULES={CMODULES_CMAKE}",
        f"-DMICROPY_FROZEN_MANIFEST={KERNEL_MANIFEST}",
        f"-DPYLOTOS_VERSION={version}",
        "build",
    ]
    run(idf_cmd)

    # Package separate OTA (app-only) and FULL (merged) binaries for release tooling.
    out_dir = DIST_DIR / board
    out_dir.mkdir(parents=True, exist_ok=True)

    ota_src = build_dir / "micropython.bin"
    full_src = build_dir / "firmware.bin"
    if not ota_src.is_file():
        raise FileNotFoundError(f"Expected OTA app image missing: {ota_src}")

    ota_name = f"pylotos-{board}-{version}-ota.bin"
    full_name = f"pylotos-{board}-{version}-full.bin"
    ota_dst = out_dir / ota_name
    full_dst = out_dir / full_name

    shutil.copy2(ota_src, ota_dst)
    if full_src.is_file():
        shutil.copy2(full_src, full_dst)
    else:
        # Merge bootloader + partition table + ota_data_initial + app via esptool
        # using ESP-IDF's generated `flash_args` file.
        flash_args = build_dir / "flash_args"
        if flash_args.is_file():
            args = flash_args.read_text(encoding="utf-8").split()
            chip = meta["chip"]
            run(
                [
                    sys.executable,
                    "-m",
                    "esptool",
                    "--chip",
                    chip,
                    "merge_bin",
                    "-o",
                    str(full_dst),
                    *args,
                ],
                cwd=build_dir,
            )

    artifact_meta = {
        "board_id": board,
        "chip": meta["chip"],
        "version": version,
        "min_kernel_version": meta.get("min_kernel_version", "0.1.0"),
        "ota_bin": ota_name,
        "ota_size": ota_dst.stat().st_size,
        "ota_sha256": sha256_file(ota_dst),
        "full_bin": full_name if full_dst.is_file() else None,
        "full_size": full_dst.stat().st_size if full_dst.is_file() else 0,
        "full_sha256": sha256_file(full_dst) if full_dst.is_file() else None,
    }
    (out_dir / "artifact.json").write_text(
        json.dumps(artifact_meta, indent=2) + "\n", encoding="utf-8"
    )
    print(f"[pylotos-build] Packaged {board} -> {out_dir}")
    print(
        f"  OTA : {ota_name} ({artifact_meta['ota_size']:,} bytes, "
        f"sha256={artifact_meta['ota_sha256'][:16]}...)"
    )
    if full_dst.is_file():
        print(f"  FULL: {full_name} ({artifact_meta['full_size']:,} bytes)")
    return out_dir


def default_dev_version() -> str:
    """Return a local dev SemVer stamped with the short git commit SHA when available."""
    try:
        sha = subprocess.check_output(
            ["git", "rev-parse", "--short=7", "HEAD"],
            cwd=REPO_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        if sha:
            return f"0.1.0-dev.{sha}"
    except (OSError, subprocess.SubprocessError):
        pass
    return "0.1.0-dev"


def main(argv: list[str] | None = None) -> int:
    """CLI entry point for `python3 tools/build.py`."""
    parser = argparse.ArgumentParser(description="Build PylotOS firmware for an ESP32 board.")
    parser.add_argument(
        "--board", required=True, help="Board ID under boards/ (e.g., m5stack_core2)"
    )
    parser.add_argument(
        "--version",
        default=None,
        help="Semantic version string (defaults to 0.1.0-dev.<short_sha>)",
    )
    parser.add_argument(
        "-j", "--jobs", type=int, default=os.cpu_count() or 4, help="Parallel build jobs"
    )
    parser.add_argument("--clean", action="store_true", help="Clean build directory before building")
    args = parser.parse_args(argv)

    version = args.version or default_dev_version()
    build_board(board=args.board, version=version, jobs=args.jobs, clean=args.clean)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
