"""Dynamic `/apps/*.py` application launcher with crash isolation (`pylot.apps.app_runner`)."""

try:
    import asyncio
except ImportError:
    import uasyncio as asyncio  # type: ignore

import gc
import os
import sys

import hal

from pylot.ui import theme
from pylot.ui.widgets import MenuList, draw_footer, draw_status_bar


def _create_task(coro):
    if hasattr(asyncio, "create_task"):
        return asyncio.create_task(coro)
    return asyncio.get_event_loop().create_task(coro)


def _is_coro(obj):
    return obj is not None and (hasattr(obj, "send") or hasattr(obj, "__next__"))


class AppRunnerScreen:
    """Discovers and runs user Python scripts placed in `/apps/` on LittleFS."""

    def __init__(self, shell):
        self.shell = shell
        self.error_msg = ""
        self.menu = MenuList("Apps (/apps)", [], footer_hint="Enter:Run  Esc:Back")
        self.refresh()

    def refresh(self):
        rows = [("<- Back", "", "__back__")]
        try:
            files = sorted(f for f in os.listdir("/apps") if f.endswith(".py"))
        except Exception:
            files = []
        for fname in files:
            rows.append((fname[:-3], "Run", "/apps/" + fname))
        if not files:
            rows.append(("(Drop .py in /apps)", "", "__back__"))
        self.menu.set_items(rows)

    def _cleanup_after_app(self):
        if hasattr(hal, "input_poll"):
            while hal.input_poll() is not None:
                pass
        if hasattr(self.shell, "_remote_keys"):
            self.shell._remote_keys.clear()
        self.refresh()
        self.shell.cv.invalidate()
        self.shell.mark_dirty()
        self.shell.render_now()
        gc.collect()

    def _exec_script(self, path, cv):
        gc.collect()
        self.error_msg = ""
        self.shell.app_running = True
        try:
            with open(path, "r") as fp:
                src = fp.read()
            ns = {"__name__": "__main__", "__file__": path, "cv": cv, "shell": self.shell}
            exec(src, ns)
            if callable(ns.get("run")):
                res = ns["run"](cv)
                if _is_coro(res):
                    try:
                        asyncio.run(res)
                    except RuntimeError:
                        pass
            elif callable(ns.get("main")):
                res = ns["main"]()
                if _is_coro(res):
                    try:
                        asyncio.run(res)
                    except RuntimeError:
                        pass
        except Exception as exc:
            if hasattr(sys, "print_exception"):
                sys.print_exception(exc)
            self.error_msg = "{}: {}".format(type(exc).__name__, exc)
        finally:
            self.shell.app_running = False
            self._cleanup_after_app()

    async def _exec_script_async(self, path, cv):
        gc.collect()
        self.error_msg = ""
        self.shell.app_running = True
        if hasattr(self.shell, "_remote_keys"):
            self.shell._remote_keys.clear()
        try:
            with open(path, "r") as fp:
                src = fp.read()
            ns = {"__name__": "__main__", "__file__": path, "cv": cv, "shell": self.shell}
            exec(src, ns)
            if callable(ns.get("run")):
                res = ns["run"](cv)
                if _is_coro(res):
                    await res
            elif callable(ns.get("main")):
                res = ns["main"]()
                if _is_coro(res):
                    await res
        except Exception as exc:
            if hasattr(sys, "print_exception"):
                sys.print_exception(exc)
            self.error_msg = "{}: {}".format(type(exc).__name__, exc)
        finally:
            self.shell.app_running = False
            self._cleanup_after_app()

    def handle_event(self, evt, cv):
        if self.error_msg:
            if evt and evt[0] in (theme.EVT_KEY_DOWN, theme.EVT_TOUCH):
                self.error_msg = ""
            return

        res = self.menu.handle_event(evt, cv)
        if not res:
            return
        kind, act = res
        if kind == "back" or act == "__back__":
            self.shell.open_screen("launcher")
        elif kind == "select" and isinstance(act, str) and act.startswith("/apps/"):
            if not getattr(self.shell, "app_running", False):
                self.shell.app_running = True
                try:
                    _create_task(self._exec_script_async(act, cv))
                except RuntimeError:
                    self.shell.app_running = False
                    self._exec_script(act, cv)

    def draw(self, cv):
        if self.error_msg:
            cv.fill(theme.BG_MIDNIGHT)
            draw_status_bar(cv, "App Crash Isolated")
            draw_footer(cv, "See USB TTY  |  Any key:OK")
            cv.text("Script raised exception:", 6, 24, theme.RED)
            cv.text(self.error_msg[:28], 6, 40, theme.WHITE)
            if len(self.error_msg) > 28:
                cv.text(self.error_msg[28:56], 6, 54, theme.MUTED)
            return
        self.menu.draw(cv)
