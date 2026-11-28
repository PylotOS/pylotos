# Contributing to PylotOS

Thank you for your interest in contributing to **PylotOS**! This repository follows an industry-standard GitHub Pull Request workflow to keep `main` clean, reviewable, and always buildable.

## Branching & Pull Request Workflow

1. **Never push directly to `main`.** The `main` branch is protected and requires passing CI checks.
2. Create a focused branch from `main`:
   - Features: `feat/<short-name>` (e.g., `feat/axp2101-driver`)
   - Fixes: `fix/<short-name>` (e.g., `fix/core2-spi-lock`)
   - Docs / Chore: `docs/<short-name>`, `chore/<short-name>`
3. Use [Conventional Commits](https://www.conventionalcommits.org/) for commit and PR titles:
   - `feat(pmic): add AXP2101 auto-detection for Core2 v1.1`
   - `fix(ota): increase HTTP redirect TX buffer to 4096 bytes`
   - `docs(boards): document M5Stack Core2 pinout`
4. Open a Pull Request targeting `main`. Once CI passes and review is complete, PRs are merged via **Squash & Merge**, and the feature branch is automatically deleted.

## Coding & Documentation Standards

### Code Comments (Mandatory)
- **C headers & sources (`drivers/`, `boards/`, `cmodules/`):** Every file must include a top-level `@file` Doxygen header block. Document all public structs, enums, vtable hooks, and MicroPython bindings with Doxygen comments (`/** @brief ... @param ... @return ... */`) and explain non-obvious hardware quirks (register values, bus locks, power sequencing) inline.
- **Python modules (`kernel/`, `tools/`, `tests/`):** Every module and public function/class must include a clear docstring (`Args:`, `Returns:`, `Raises:`).

### Tutorials & GitHub Wiki (`docs/wiki/`)
- All tutorials and Wiki guides are version-controlled under `docs/wiki/` and synced automatically to the [PylotOS GitHub Wiki](https://github.com/PylotOS/pylotos/wiki) via `.github/workflows/wiki-sync.yml` on every merge to `main`.
- **Every feature, driver, board, or API change must update the relevant tutorial/Wiki page in the same Pull Request** so documentation never drifts behind the code.

### C Code (`drivers/`, `boards/`, `cmodules/`)
- Pure C11 targeting ESP-IDF `v5.5.x` and MicroPython `v1.29.x`.
- Format all C/H files with `.clang-format` (`clang-format -i <file>`).
- Keep chip drivers (`drivers/`) strictly hardware-agnostic (pass pins/bus handles via config structs; never hardcode board GPIOs inside `drivers/`).
- Return `esp_err_t` consistently and propagate errors cleanly to MicroPython exceptions.

### Python Code (`tools/`, `kernel/`, `tests/`)
- Lint and format with `ruff` (`ruff check .`).
- Note that `kernel/` and `apps/` execute inside **MicroPython** (no CPython-only stdlib assumptions; keep RAM allocations minimal).
- Host tooling (`tools/`) targets Python 3.11+ and must have `pytest` coverage under `tests/host_py/`.

## Adding a New Board

1. Check if the board's chip drivers (PMIC, display, touch, IMU, RTC) already exist under `drivers/`. Add only missing chip drivers there.
2. Create `boards/<vendor>_<model>/` containing:
   - `board.json` (metadata, chip target, flash size, partition profile)
   - `board_config.h` (pinout & bus configuration)
   - `board_init.c` (driver registration / runtime probing)
   - `mpconfigboard.cmake`, `mpconfigboard.h`, `sdkconfig.board`
3. Register the board in `.github/workflows/ci.yml` so every PR verifies compilation.
