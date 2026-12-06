#!/usr/bin/env python3
"""Cross-platform interactive terminal module configurator (`menuconfig`-style).

Works with `curses` on POSIX terminals and native `msvcrt` + ANSI escape codes
on Windows PowerShell / Windows Terminal without any third-party dependencies.
The core `ModuleTuiState` state machine is pure Python and fully unit-tested.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from modules_registry import (
    BUILD_PROFILES,
    CATEGORIES,
    SELECTABLE_MODULES,
    ModuleSpec,
    ResolvedBuildConfig,
    default_modules_for_board,
    is_module_compatible,
    resolve_modules,
    save_build_config,
)

PROFILE_ORDER: tuple[str, ...] = tuple(BUILD_PROFILES.keys())


class ModuleTuiState:
    """Pure-Python interactive state machine for selecting PylotOS firmware modules."""

    def __init__(
        self,
        board_meta: dict,
        ota0_size: int = 0,
        initial_profile: str = "default",
        initial_modules: str | list[str] | None = None,
    ) -> None:
        self.board_meta = board_meta
        self.board_id = str(board_meta.get("board_id", ""))
        self.ota0_size = int(ota0_size or 0)
        self.profile = initial_profile if initial_profile in BUILD_PROFILES else "default"
        initial_res = resolve_modules(
            board_meta,
            profile=self.profile,
            module_specs=initial_modules,
            ota0_size=self.ota0_size,
        )
        self.selected: set[str] = set(initial_res.enabled_modules)
        self.category_filter: str = "all"
        self.cursor: int = 0
        self.scroll: int = 0
        self.status_msg: str = "Space: toggle | 1-6: preset | C: filter | S: save | B: build | Q: quit"
        self._items: list[ModuleSpec] = []
        self._rebuild_items()

    def _rebuild_items(self) -> None:
        if self.category_filter == "all":
            self._items = list(SELECTABLE_MODULES.values())
        else:
            self._items = [
                s for s in SELECTABLE_MODULES.values() if s.category == self.category_filter
            ]
        if self._items:
            self.cursor = max(0, min(self.cursor, len(self._items) - 1))
        else:
            self.cursor = 0

    @property
    def visible_items(self) -> list[ModuleSpec]:
        """Return currently displayed module specs under the active category filter."""
        return self._items

    @property
    def current_spec(self) -> ModuleSpec | None:
        """Return the highlighted module spec, or None when list is empty."""
        if not self._items:
            return None
        return self._items[self.cursor]

    def move(self, delta: int) -> None:
        """Move selection cursor up or down by `delta`."""
        if not self._items:
            return
        self.cursor = max(0, min(len(self._items) - 1, self.cursor + delta))

    def cycle_category(self) -> str:
        """Cycle the active category filter (`all` -> each category -> `all`)."""
        order = ["all", *[c["id"] for c in CATEGORIES]]
        idx = order.index(self.category_filter) if self.category_filter in order else 0
        self.category_filter = order[(idx + 1) % len(order)]
        self.cursor = 0
        self.scroll = 0
        self._rebuild_items()
        self.status_msg = f"Filter: {self.category_filter}"
        return self.category_filter

    def apply_profile(self, profile_name: str) -> ResolvedBuildConfig:
        """Reset current selection to a named preset (`default`, `minimal`, etc.)."""
        res = resolve_modules(
            self.board_meta,
            profile=profile_name,
            ota0_size=self.ota0_size,
        )
        self.profile = profile_name
        self.selected = set(res.enabled_modules)
        self.status_msg = f"Applied preset '{profile_name}' ({len(self.selected)} modules)"
        return res

    def toggle_current(self) -> bool:
        """Toggle the highlighted module, enforcing hardware compatibility & dependencies."""
        spec = self.current_spec
        if spec is None:
            return False
        compat, reason = is_module_compatible(spec, self.board_meta)
        if not compat:
            self.status_msg = f"Blocked: {reason}"
            return False

        if spec.id in self.selected:
            next_set = set(self.selected)
            next_set.discard(spec.id)
            # Check if any enabled module hard-depends on this one
            dependents = [
                m for m in next_set if spec.id in SELECTABLE_MODULES[m].depends_on
            ]
            for dep in dependents:
                next_set.discard(dep)
            try:
                res = resolve_modules(
                    self.board_meta,
                    profile="default",
                    module_specs=sorted(next_set),
                    ota0_size=self.ota0_size,
                )
            except ValueError as exc:
                self.status_msg = f"Cannot disable: {exc}"
                return False
            self.selected = set(res.enabled_modules)
            if dependents:
                self.status_msg = f"Disabled {spec.id} (also disabled {', '.join(dependents)})"
            else:
                self.status_msg = f"Disabled {spec.id}"
            return True

        next_set = set(self.selected)
        next_set.add(spec.id)
        try:
            res = resolve_modules(
                self.board_meta,
                profile="default",
                module_specs=sorted(next_set),
                ota0_size=self.ota0_size,
            )
        except ValueError as exc:
            self.status_msg = f"Blocked: {exc}"
            return False
        self.selected = set(res.enabled_modules)
        self.status_msg = f"Enabled {spec.id}"
        return True

    def resolved(self) -> ResolvedBuildConfig:
        """Resolve the current selection against `self.board_meta`."""
        # Preserve profile context if selection still matches it, else compute delta
        if not self.selected:
            return resolve_modules(
                self.board_meta,
                profile="minimal",
                module_specs=["-mdns"],
                ota0_size=self.ota0_size,
            )
        base = resolve_modules(
            self.board_meta,
            profile=self.profile,
            ota0_size=self.ota0_size,
        )
        base_set = set(base.enabled_modules)
        adds = sorted(self.selected - base_set)
        dels = sorted(base_set - self.selected)
        if not adds and not dels:
            return base
        delta = [f"+{m}" for m in adds] + [f"-{m}" for m in dels]
        return resolve_modules(
            self.board_meta,
            profile=self.profile,
            module_specs=delta,
            ota0_size=self.ota0_size,
        )

    def cli_command(self) -> str:
        """Return an equivalent `python3 tools/build.py` CLI invocation."""
        res = self.resolved()
        base = resolve_modules(self.board_meta, profile=self.profile, ota0_size=self.ota0_size)
        base_set = set(base.enabled_modules)
        cur_set = set(res.enabled_modules)
        adds = sorted(cur_set - base_set)
        dels = sorted(base_set - cur_set)
        parts = ["python3", "tools/build.py", "--board", self.board_id]
        if self.profile != "default" or adds or dels:
            parts.extend(["--profile", self.profile])
        if adds or dels:
            delta = ",".join([f"+{m}" for m in adds] + [f"-{m}" for m in dels])
            parts.extend(["--modules", delta])
        return " ".join(parts)

    def to_config_dict(self) -> dict:
        """Return a JSON/TOML-serializable build configuration object."""
        res = self.resolved()
        default_set = default_modules_for_board(self.board_meta)
        cur_set = set(res.enabled_modules)
        return {
            "board": self.board_id,
            "profile": res.profile,
            "modules": list(res.enabled_modules),
            "delta_from_default": (
                [f"+{m}" for m in sorted(cur_set - default_set)]
                + [f"-{m}" for m in sorted(default_set - cur_set)]
            ),
        }

    def render_lines(self, width: int = 88, height: int = 26) -> list[str]:
        """Render the full terminal UI frame as fixed-width strings."""
        res = self.resolved()
        w = max(60, width)
        h = max(16, height)
        lines: list[str] = []

        header = (
            f" PylotOS Module Configurator | {self.board_id} ({res.chip}, "
            f"{res.flash_mb}M Flash, {res.psram_mb}M PSRAM) "
        )
        lines.append(header[:w].ljust(w, "="))

        est_mib = res.estimated_ota_bytes / (1024 * 1024)
        if res.ota0_limit > 0:
            lim_mib = res.ota0_limit / (1024 * 1024)
            ratio = min(1.0, res.estimated_ota_bytes / res.ota0_limit)
            bar_len = 20
            filled = int(round(ratio * bar_len))
            bar = "#" * filled + "." * (bar_len - filled)
            budget = f"[{bar}] ~{est_mib:.2f} / {lim_mib:.2f} MiB ({ratio * 100:.0f}%)"
        else:
            budget = f"Est: ~{est_mib:.2f} MiB"

        presets_bar = " ".join(f"{i + 1}:{p}" for i, p in enumerate(PROFILE_ORDER))
        lines.append(f" Preset: {res.profile:<14} {budget}"[:w])
        lines.append(f" Presets [{presets_bar}] | Filter: {self.category_filter}"[:w])
        lines.append("-" * w)

        reserved_rows = 8 + (1 if res.warnings else 0)
        list_rows = max(5, h - reserved_rows)
        if self.cursor < self.scroll:
            self.scroll = self.cursor
        elif self.cursor >= self.scroll + list_rows:
            self.scroll = self.cursor - list_rows + 1

        visible_slice = self._items[self.scroll : self.scroll + list_rows]
        for idx, spec in enumerate(visible_slice):
            abs_idx = self.scroll + idx
            pointer = ">" if abs_idx == self.cursor else " "
            compat, reason = is_module_compatible(spec, self.board_meta)
            if not compat:
                chk = "[-]"
                extra = f"({reason[:28]})"
            elif spec.id in res.enabled_modules:
                chk = "[x]"
                extra = spec.title
            else:
                chk = "[ ]"
                extra = spec.title
            row = f"{pointer} {chk} {spec.id:<14} {spec.est_flash_kb:>4}K  {extra}"
            lines.append(row[:w])

        while len(lines) < 4 + list_rows:
            lines.append("")

        lines.append("-" * w)
        cur = self.current_spec
        if cur is not None:
            lines.append(f" {cur.id}: {cur.description}"[:w])
        else:
            lines.append(" No modules in this category."[:w])
        if res.warnings:
            lines.append(f" ! {res.warnings[0]}"[:w])
        lines.append(f" {self.status_msg}"[:w])
        return lines


def _prompt_save_path(default_path: Path) -> Path:
    print(f"\nSave build config path [{default_path}]: ", end="", flush=True)
    raw = input().strip()
    return Path(raw) if raw else default_path


def _run_ansi_windows(state: ModuleTuiState, save_default: Path) -> str | None:
    import msvcrt

    sys.stdout.write("\x1b[?25l")
    try:
        while True:
            cols = os.get_terminal_size().columns if sys.stdout.isatty() else 90
            rows = os.get_terminal_size().lines if sys.stdout.isatty() else 26
            frame = "\x1b[H\x1b[J" + "\n".join(state.render_lines(cols, rows))
            sys.stdout.write(frame)
            sys.stdout.flush()

            ch = msvcrt.getwch()
            if ch in ("\x00", "\xe0"):
                ext = msvcrt.getwch()
                if ext == "H":
                    state.move(-1)
                elif ext == "P":
                    state.move(1)
                continue
            low = ch.lower()
            if ch in (" ", "\r"):
                state.toggle_current()
            elif low == "k":
                state.move(-1)
            elif low == "j":
                state.move(1)
            elif low == "c":
                state.cycle_category()
            elif ch in ("1", "2", "3", "4", "5", "6"):
                state.apply_profile(PROFILE_ORDER[int(ch) - 1])
            elif low == "s":
                sys.stdout.write("\x1b[?25h")
                out = _prompt_save_path(save_default)
                save_build_config(out, state.to_config_dict())
                state.status_msg = f"Saved config -> {out}"
                sys.stdout.write("\x1b[?25l")
            elif low == "p":
                state.status_msg = state.cli_command()
            elif low == "b":
                return "build"
            elif low == "q" or ch == "\x1b":
                return None
    finally:
        sys.stdout.write("\x1b[?25h\n")
        sys.stdout.flush()


def _run_curses_posix(state: ModuleTuiState, save_default: Path) -> str | None:
    import curses

    result: dict[str, str | None] = {"action": None}

    def _loop(stdscr) -> None:
        curses.curs_set(0)
        stdscr.keypad(True)
        while True:
            stdscr.erase()
            h, w = stdscr.getmaxyx()
            for y, line in enumerate(state.render_lines(w - 1, h)):
                if y < h - 1:
                    stdscr.addnstr(y, 0, line, w - 1)
            stdscr.refresh()
            key = stdscr.getch()
            if key in (curses.KEY_UP, ord("k"), ord("K")):
                state.move(-1)
            elif key in (curses.KEY_DOWN, ord("j"), ord("J")):
                state.move(1)
            elif key in (ord(" "), 10, 13):
                state.toggle_current()
            elif key in (ord("c"), ord("C")):
                state.cycle_category()
            elif ord("1") <= key <= ord("6"):
                state.apply_profile(PROFILE_ORDER[key - ord("1")])
            elif key in (ord("s"), ord("S")):
                curses.endwin()
                out = _prompt_save_path(save_default)
                save_build_config(out, state.to_config_dict())
                state.status_msg = f"Saved config -> {out}"
                stdscr.refresh()
            elif key in (ord("p"), ord("P")):
                state.status_msg = state.cli_command()
            elif key in (ord("b"), ord("B")):
                result["action"] = "build"
                return
            elif key in (ord("q"), ord("Q"), 27):
                result["action"] = None
                return

    curses.wrapper(_loop)
    return result["action"]


def run_interactive_tui(
    board_meta: dict,
    ota0_size: int = 0,
    initial_profile: str = "default",
    initial_modules: str | list[str] | None = None,
    save_default: Path | None = None,
) -> tuple[str | None, ModuleTuiState]:
    """Launch the interactive terminal module selector; returns `(action, state)`.

    `action` is `"build"` when the user presses `B`, or `None` on quit.
    """
    state = ModuleTuiState(
        board_meta=board_meta,
        ota0_size=ota0_size,
        initial_profile=initial_profile,
        initial_modules=initial_modules,
    )
    default_cfg = save_default or Path(f"pylotos-build-{state.board_id}.json")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("\n".join(state.render_lines(88, 36)))
        print("\nCLI equivalent:")
        print(f"  {state.cli_command()}")
        print("\nJSON config:")
        print(json.dumps(state.to_config_dict(), indent=2))
        return (None, state)

    if os.name == "nt":
        action = _run_ansi_windows(state, default_cfg)
    else:
        action = _run_curses_posix(state, default_cfg)
    return (action, state)
