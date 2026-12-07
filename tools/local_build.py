#!/usr/bin/env python3
"""Local PylotOS builder + verifier + USB-less LAN Push orchestrator (`tools/local_build.py`).

Build backend order (`--backend auto`):
  1. **WSL2 ESP-IDF v5.5.6** (primary on Windows; uses Linux ext4 `CCACHE_DIR="$HOME/.cache/pylotos-ccache"`).
  2. **Docker (`espressif/idf:v5.5.6`)** fallback with `pylotos-ccache` volume.
  3. **Native** (`IDF_PATH` already exported in shell).

Crucially, `--push <host>` ALWAYS runs `tools/ota_push.py` in **native host Python**
(Windows Python when invoked on Windows) so mDNS (`*.local`) and LAN/VPN routes work.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from calver import format_custom_version, sanitize_branch

REPO_ROOT = Path(__file__).resolve().parents[1]
IDF_VERSION_TAG = "v5.5.6"
DOCKER_IMAGE = f"espressif/idf:{IDF_VERSION_TAG}"


def _decode_wsl_output(raw: bytes) -> str:
    if not raw:
        return ""
    if b"\x00" in raw:
        return raw.decode("utf-16-le", "ignore").replace("\x00", "")
    return raw.decode("utf-8", "ignore")


def to_wsl_path(win_path: Path | str) -> str:
    """Convert a Windows path (`C:\\foo\\bar`) into `/mnt/c/foo/bar`."""
    raw = str(win_path)
    if len(raw) >= 2 and raw[1] == ":" and raw[0].isalpha():
        drive = raw[0].lower()
        rest = raw[2:].replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}"
    s = str(Path(win_path).resolve())
    if len(s) >= 2 and s[1] == ":" and s[0].isalpha():
        drive = s[0].lower()
        rest = s[2:].replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}"
    return s.replace("\\", "/")


def list_wsl_distros() -> list[str]:
    """Return installed WSL2 Linux distro names, or an empty list if none are installed."""
    wsl = shutil.which("wsl") or shutil.which("wsl.exe")
    if not wsl:
        return []
    res = subprocess.run([wsl, "--list", "--quiet"], capture_output=True, check=False)
    if res.returncode != 0:
        return []
    text = _decode_wsl_output(res.stdout)
    out: list[str] = []
    for line in text.splitlines():
        name = line.strip()
        if name and "docker-desktop" not in name.lower():
            out.append(name)
    return out


def check_wsl_idf(distro: str | None = None) -> dict:
    """Probe WSL2 distro, `~/esp/esp-idf/export.sh` (`v5.5.6`), and Linux `ccache`."""
    distros = list_wsl_distros()
    wsl = shutil.which("wsl") or shutil.which("wsl.exe")
    if not wsl or not distros:
        return {"available": False, "distros": distros, "idf_ok": False, "ccache_ok": False}

    target = distro or distros[0]
    probe_cmd = (
        "test -f \"$HOME/esp/esp-idf/export.sh\" && "
        "(cd \"$HOME/esp/esp-idf\" && git describe --tags 2>/dev/null || echo present) && "
        "(command -v ccache >/dev/null && echo CCACHE_OK || echo CCACHE_MISSING)"
    )
    res = subprocess.run(
        [wsl, "-d", target, "--", "bash", "-lc", probe_cmd],
        capture_output=True,
        text=True,
        check=False,
    )
    out = (res.stdout or "").strip()
    return {
        "available": True,
        "distros": distros,
        "distro": target,
        "idf_ok": res.returncode == 0 and bool(out),
        "idf_ver": out.splitlines()[0] if out else "",
        "ccache_ok": "CCACHE_OK" in out,
    }


def detect_backend(preferred: str = "auto", distro: str | None = None) -> tuple[str, dict]:
    """Select the active build backend (`wsl`, `docker`, or `native`)."""
    wsl_info = check_wsl_idf(distro)
    docker_bin = shutil.which("docker")
    native_idf = bool(os.environ.get("IDF_PATH"))

    if preferred != "auto":
        return preferred, {"wsl": wsl_info, "docker": bool(docker_bin), "native": native_idf}
    if wsl_info.get("available") and wsl_info.get("idf_ok"):
        return "wsl", {"wsl": wsl_info, "docker": bool(docker_bin), "native": native_idf}
    if docker_bin:
        return "docker", {"wsl": wsl_info, "docker": True, "native": native_idf}
    if native_idf:
        return "native", {"wsl": wsl_info, "docker": False, "native": True}
    return "none", {"wsl": wsl_info, "docker": bool(docker_bin), "native": native_idf}


def print_doctor(distro: str | None = None) -> int:
    """Print local WSL2 / Docker / QEMU / LAN Push readiness diagnostics."""
    backend, info = detect_backend("auto", distro)
    wsl = info["wsl"]
    qemu_cand = [
        p
        for p in (
            shutil.which("qemu-system-xtensa"),
            *Path(os.path.expanduser("~/.gemini/antigravity/brain")).glob("*/scratch/**/qemu-system-xtensa*"),
        )
        if p
    ]
    print("=== PylotOS Local Build & Remote Push Doctor ===")
    print(f"Selected backend : {backend}")
    print(f"WSL2 distros     : {wsl.get('distros') or 'NONE (install with: wsl --install -d Ubuntu-24.04)'}")
    print(f"WSL2 ESP-IDF     : {'OK (' + wsl.get('idf_ver', '') + ')' if wsl.get('idf_ok') else 'MISSING (run --setup-wsl-idf once distro exists)'}")
    print(f"WSL2 ccache      : {'OK (~/.cache/pylotos-ccache)' if wsl.get('ccache_ok') else 'MISSING'}")
    print(f"Docker fallback  : {'OK (' + DOCKER_IMAGE + ')' if info['docker'] else 'NOT FOUND'}")
    print(f"Native IDF_PATH  : {'SET' if info['native'] else 'UNSET'}")
    print(f"Native ota_push  : OK ({sys.executable} -> tools/ota_push.py)")
    print(f"Local QEMU probe : {len(qemu_cand)} binary match(es)")
    return 0 if backend != "none" else 1


def setup_wsl_idf(distro: str | None = None) -> int:
    """Install ESP-IDF v5.5.6 and ccache inside an existing WSL2 Linux distribution."""
    distros = list_wsl_distros()
    wsl = shutil.which("wsl") or shutil.which("wsl.exe")
    if not wsl or not distros:
        print(
            "ERROR: No WSL2 Linux distribution found.\n"
            "Run in an elevated PowerShell first:\n"
            "  wsl --install -d Ubuntu-24.04\n"
            "Then re-run: uv run python tools/local_build.py --setup-wsl-idf",
            file=sys.stderr,
        )
        return 1
    target = distro or distros[0]
    script = (
        "set -euo pipefail; "
        "sudo apt-get update && "
        "sudo apt-get install -y git wget flex bison gperf python3 python3-pip python3-venv "
        "cmake ninja-build ccache libffi-dev libssl-dev dfu-util libusb-1.0-0; "
        "mkdir -p ~/esp ~/.cache/pylotos-ccache; "
        "if [ ! -d ~/esp/esp-idf/.git ]; then "
        f"  git clone --branch {IDF_VERSION_TAG} --depth 1 --recursive https://github.com/espressif/esp-idf.git ~/esp/esp-idf; "
        "fi; "
        "cd ~/esp/esp-idf && ./install.sh esp32,esp32s3,esp32c3,esp32c6; "
        "echo 'WSL2 ESP-IDF v5.5.6 + ccache setup complete.'"
    )
    res = subprocess.run([wsl, "-d", target, "--", "bash", "-lc", script], check=False)
    return res.returncode


def run_local_verify(run_qemu: bool = False) -> None:
    """Run local Ruff lint + host Python unit tests (+ optional QEMU smoke) before pushing."""
    print("[local-build] Running Ruff lint...")
    subprocess.run(
        [sys.executable, "-m", "ruff", "check", "tools", "kernel", "tests/host_py/test_calver_and_channels.py"],
        cwd=REPO_ROOT,
        check=True,
    )
    print("[local-build] Running host unit tests...")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "tests/host_py/test_calver_and_channels.py",
            "tests/host_py/test_m4_kernel_optimizations.py",
            "tests/host_py/test_manifest.py",
            "tests/host_py/test_modular_build.py",
            "tests/host_py/test_partitions.py",
            "-q",
        ],
        cwd=REPO_ROOT,
        check=True,
    )
    if run_qemu:
        print("[local-build] Running local QEMU smoke...")
        subprocess.run([sys.executable, "tools/qemu_smoke.py"], cwd=REPO_ROOT, check=True)


def _git_short_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short=7", "HEAD"], cwd=REPO_ROOT, text=True
        ).strip()
    except Exception:
        return "local00"


def _git_current_branch() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=REPO_ROOT, text=True
        ).strip()
    except Exception:
        return ""


def _default_local_version() -> str:
    base = (REPO_ROOT / "VERSION").read_text(encoding="utf-8").strip()
    return format_custom_version(base, _git_short_sha())


def run_build_in_backend(
    backend: str,
    build_args: list[str],
    distro: str | None = None,
) -> int:
    """Execute `python3 tools/build.py ...` inside WSL2, Docker, or native shell."""
    quoted = " ".join(shlex.quote(a) for a in build_args)
    if backend == "wsl":
        wsl = shutil.which("wsl") or shutil.which("wsl.exe")
        distros = list_wsl_distros()
        target = distro or distros[0]
        wsl_repo = to_wsl_path(REPO_ROOT)
        cmd = (
            f"set -euo pipefail; "
            f"mkdir -p \"$HOME/.cache/pylotos-ccache\"; "
            f"export CCACHE_DIR=\"$HOME/.cache/pylotos-ccache\" IDF_CCACHE_ENABLE=1; "
            f". \"$HOME/esp/esp-idf/export.sh\" >/dev/null; "
            f"cd {shlex.quote(wsl_repo)} && python3 tools/build.py {quoted}"
        )
        print(f"[local-build] Backend=WSL2 ({target}), CCACHE_DIR=~/.cache/pylotos-ccache")
        return subprocess.run([wsl, "-d", target, "--", "bash", "-lc", cmd], check=False).returncode

    if backend == "docker":
        docker_bin = shutil.which("docker")
        cmd = (
            "git config --global --add safe.directory '*' && "
            ". /opt/esp/idf/export.sh >/dev/null && "
            f"export IDF_CCACHE_ENABLE=1 && cd /work && python3 tools/build.py {quoted}"
        )
        print(f"[local-build] Backend=Docker ({DOCKER_IMAGE})")
        return subprocess.run(
            [
                docker_bin,
                "run",
                "--rm",
                "-v",
                f"{REPO_ROOT}:/work",
                "-v",
                "pylotos-ccache:/ccache",
                "-e",
                "CCACHE_DIR=/ccache",
                DOCKER_IMAGE,
                "bash",
                "-lc",
                cmd,
            ],
            check=False,
        ).returncode

    if backend == "native":
        return subprocess.run(
            [sys.executable, str(REPO_ROOT / "tools" / "build.py"), *build_args],
            cwd=REPO_ROOT,
            check=False,
        ).returncode

    print(
        "ERROR: No ESP-IDF v5.5.6 backend ready. Run `--doctor` or `--setup-wsl-idf`.",
        file=sys.stderr,
    )
    return 1


def find_ota_bin(board: str, profile: str) -> Path:
    """Locate the packaged `*-ota.bin` under `dist/<board>/` from `artifact*.json`."""
    bdir = REPO_ROOT / "dist" / board
    art_name = "artifact.json" if profile == "default" else f"artifact-{profile}.json"
    art_path = bdir / art_name
    if art_path.is_file():
        data = json.loads(art_path.read_text(encoding="utf-8"))
        cand = bdir / str(data.get("ota_bin", ""))
        if cand.is_file():
            return cand
    matches = sorted(bdir.glob("*-ota.bin"))
    if not matches:
        raise FileNotFoundError(f"No *-ota.bin found under {bdir}")
    return matches[-1]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build locally in WSL2/Docker and optionally push via native LAN OTA.")
    ap.add_argument("--doctor", action="store_true", help="Inspect WSL2/Docker/QEMU/OTA readiness")
    ap.add_argument("--setup-wsl-idf", action="store_true", help="Install ESP-IDF v5.5.6 + ccache inside WSL2")
    ap.add_argument("--wsl-distro", default=None, help="Explicit WSL2 distro name")
    ap.add_argument("--backend", default="auto", choices=("auto", "wsl", "docker", "native"))
    ap.add_argument("--board", default=None, help="Board ID under boards/")
    ap.add_argument("--profile", default="default", help="Build profile preset")
    ap.add_argument("--modules", default=None, help="Optional module delta/list")
    ap.add_argument("--build-recovery", default=None, help="Build recovery chip or 'all'")
    ap.add_argument("--version", default=None, help="Override version (defaults to VERSION+<sha7>)")
    ap.add_argument("--verify", action="store_true", help="Run ruff + host pytest before pushing")
    ap.add_argument("--qemu", action="store_true", help="Include local QEMU smoke test during --verify")
    ap.add_argument("--push", default=None, help="Target device IP/mDNS for native Windows LAN Push OTA")
    ap.add_argument("--ota-key", default="", help="Device Admin/OTA key for --push")
    ap.add_argument("--clean", action="store_true", help="Pass --clean to tools/build.py")
    args = ap.parse_args(argv)

    if args.doctor:
        return print_doctor(args.wsl_distro)
    if args.setup_wsl_idf:
        return setup_wsl_idf(args.wsl_distro)
    if not args.board and not args.build_recovery:
        ap.error("Specify --board <board_id> / --build-recovery, or --doctor / --setup-wsl-idf")

    backend, _ = detect_backend(args.backend, args.wsl_distro)
    if backend == "none":
        print_doctor(args.wsl_distro)
        return 1

    if args.verify:
        run_local_verify(run_qemu=args.qemu)

    version = args.version or _default_local_version()
    build_args = ["--version", version]
    if args.clean:
        build_args.append("--clean")
    if args.build_recovery:
        build_args.extend(["--build-recovery", args.build_recovery])
    if args.board:
        branch = _git_current_branch()
        slug = sanitize_branch(branch).replace("/", "--") if branch and branch not in ("HEAD",) else "local"
        build_args.extend(
            [
                "--board",
                args.board,
                "--profile",
                args.profile,
                "--filename-tag",
                f"{slug}-{_git_short_sha()}",
            ]
        )
        if args.modules:
            build_args.extend(["--modules", args.modules])

    rc = run_build_in_backend(backend, build_args, distro=args.wsl_distro)
    if rc != 0:
        return rc

    if args.push:
        if not args.board:
            ap.error("--push requires --board")
        if not args.verify:
            run_local_verify(run_qemu=args.qemu)
        from ota_push import push_firmware

        ota_bin = find_ota_bin(args.board, args.profile)
        push_firmware(host=args.push, ota_bin=ota_bin, ota_key=args.ota_key)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
