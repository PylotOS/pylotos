"""Dynamic `/apps/*.py` application launcher with lifecycle, logs, and Dev Hooks (`pylotos.apps.app_runner`)."""

import gc
import io
import sys

import hal

from pylotos import app_config, app_store
from pylotos._compat import asleep_ms, asyncio, create_task, is_coro, mem_free
from pylotos._compat import ticks_diff as _ticks_diff
from pylotos._compat import ticks_ms as _ticks_ms
from pylotos.config import cfg
from pylotos.events import TOPIC_APP_STARTED, TOPIC_APP_STOPPED, events

try:
    from pylotos import storage
except ImportError:
    storage = None

try:
    from pylotos.ui import theme
    from pylotos.ui.widgets import MenuList, draw_footer, draw_status_bar
except ImportError:
    theme = None
    MenuList = None
    draw_footer = None
    draw_status_bar = None

_BOOT_ONCE_NVS_KEY = "boot_once_app"


def schedule_soft_reset_app(app_name):
    """Persist a one-shot app name in NVS for MicroHydra-style clean-heap reboot launch."""
    clean = app_store.normalize_app_name(app_name)
    if hasattr(hal, "nvs_set_str"):
        hal.nvs_set_str("pylotos", _BOOT_ONCE_NVS_KEY, clean)
    return clean


def consume_boot_once_app():
    """Read and immediately erase any pending one-shot soft-reset app name from NVS."""
    if not hasattr(hal, "nvs_get_str"):
        return ""
    try:
        val = hal.nvs_get_str("pylotos", _BOOT_ONCE_NVS_KEY) or ""
    except Exception:
        return ""
    if val:
        try:
            if hasattr(hal, "nvs_erase"):
                hal.nvs_erase("pylotos", _BOOT_ONCE_NVS_KEY)
            elif hasattr(hal, "nvs_set_str"):
                hal.nvs_set_str("pylotos", _BOOT_ONCE_NVS_KEY, "")
        except Exception:
            pass
    return str(val).strip()


def _current_heap_kb():
    try:
        if hasattr(hal, "mem_info"):
            return int(hal.mem_info().get("heap_free_bytes", 0)) // 1024
        if hasattr(hal, "describe"):
            return int(hal.describe().get("memory", {}).get("heap_free_bytes", 0)) // 1024
    except Exception:
        pass
    return mem_free() // 1024


def _format_exception(exc):
    if hasattr(sys, "print_exception"):
        try:
            buf = io.StringIO()
            sys.print_exception(exc, buf)
            txt = buf.getvalue()
            if txt:
                return txt
        except Exception:
            pass
    try:
        import traceback

        return traceback.format_exc()
    except Exception:
        return "{}: {}".format(type(exc).__name__, exc)


def _json_safe_value(val, depth=0):
    if depth > 4:
        return str(val)
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, dict):
        out = {}
        for k, v in val.items():
            out[str(k)] = _json_safe_value(v, depth + 1)
        return out
    if isinstance(val, (list, tuple)):
        out = []
        for x in val:
            out.append(_json_safe_value(x, depth + 1))
        return out
    return str(val)


class AppRunnerScreen:
    """Discovers, runs, monitors, and stops user Python scripts in `/apps/` on LittleFS."""

    def __init__(self, shell):
        self.shell = shell
        self.error_msg = ""
        self.active_app = None
        self.last_exit = "idle"
        self.last_error = ""
        self.started_ms = 0
        self.heap_before_kb = 0
        self.heap_after_kb = 0
        self.heap_delta_kb = 0
        self._app_task = None
        self._app_ns = None
        self._child_tasks = []
        self._added_sys_paths = []
        self._modules_snapshot = None
        self._unloaded_modules = 0
        self.menu = (
            MenuList("Apps (/apps)", [], footer_hint="Enter:Run  Esc:Back")
            if MenuList is not None
            else None
        )
        self.refresh()

    def refresh(self):
        rows = [("<- Back", "", "__back__")]
        try:
            apps = app_store.list_apps(
                active_app=self.active_app,
                boot_app=cfg.get("boot_app", ""),
                boot_mode=cfg.get("boot_mode", "launcher"),
            ).get("apps", ())
        except Exception as exc:
            apps = ()
            app_store.log_buf.append("[WARN] app_runner refresh failed: {}".format(exc), "warn")
        for item in apps:
            tags = []
            if item["running"]:
                tags.append("RUN")
            elif item["autostart"]:
                tags.append("BOOT")
            if item["has_config"]:
                tags.append("CFG")
            rows.append((item["name"], " ".join(tags) if tags else "Run", app_store.resolve_apps_path(item["entry"])[1]))
        try:
            sd_apps = storage.list_sd_apps(active_app=self.active_app) if storage is not None else []
        except Exception:
            sd_apps = ()
        for sitem in sd_apps:
            rows.append((sitem["name"], "RUN SD" if sitem["running"] else "SD", sitem["entry"]))
        if not apps and not sd_apps:
            rows.append(("(Drop .py in /apps)", "", "__back__"))
        if self.menu is not None:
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

    def _prepare_isolation(self, path):
        """Snapshot loaded modules and inject `/apps/<pkg>` onto `sys.path` if package app."""
        self._modules_snapshot = set(sys.modules.keys())
        self._added_sys_paths = []
        self._child_tasks = []
        self._unloaded_modules = 0
        norm = str(path or "").replace("\\", "/")
        if "/" in norm:
            parent = norm.rsplit("/", 1)[0]
            root = app_store.get_root().replace("\\", "/").rstrip("/")
            if parent and parent != root and parent not in sys.path:
                sys.path.insert(0, parent)
                self._added_sys_paths.append(parent)

    def _cancel_child_tasks(self):
        """Cancel all `asyncio` tasks spawned by the active app via `spawn_task()`."""
        for task in list(self._child_tasks):
            if hasattr(task, "cancel"):
                try:
                    task.cancel()
                except Exception:
                    pass
        self._child_tasks = []

    def _teardown_isolation(self):
        """Restore `sys.path`, release app-owned C HAL wireless/audio handles, and unload modules."""
        self._cancel_child_tasks()
        for fn_name in ("wireless_reset_app_handles", "audio_close"):
            fn = getattr(hal, fn_name, None)
            if fn:
                try:
                    fn()
                except Exception:
                    pass
        for p in self._added_sys_paths:
            if p in sys.path:
                try:
                    sys.path.remove(p)
                except ValueError:
                    pass
        self._added_sys_paths = []
        if self._modules_snapshot is not None:
            unloaded = 0
            for mname in list(sys.modules.keys()):
                if mname not in self._modules_snapshot and not mname.startswith("pylotos"):
                    sys.modules.pop(mname, None)
                    unloaded += 1
            self._unloaded_modules = unloaded
            self._modules_snapshot = None

    def _should_stop(self):
        return bool(getattr(self.shell, "app_stop_requested", False))

    def _spawn_task(self, coro):
        t = create_task(coro)
        self._child_tasks.append(t)
        return t

    def _build_namespace(self, app_name, path, cv):
        def _app_print(*args, **kwargs):
            parts = []
            for a in args:
                parts.append(str(a))
            app_store.log_buf.append(kwargs.get("sep", " ").join(parts), "stdout")
            print(*args, **kwargs)

        return {
            "__name__": "__main__",
            "__file__": path,
            "cv": cv,
            "shell": self.shell,
            "print": _app_print,
            "events": events,
            "spawn_task": self._spawn_task,
            "APP_CONFIG": app_config.load(app_name=app_name),
            "app_config": app_config.AppConfigHandle(app_name),
            "should_stop": self._should_stop,
        }

    def _handle_app_exception(self, app_name, exc, rollback_guard_ms=0):
        tb = _format_exception(exc)
        self.last_error = tb
        self.error_msg = "{}: {}".format(type(exc).__name__, exc)
        app_store.log_buf.append("[ERROR] " + self.error_msg, "error")
        app_store.log_buf.append(tb.rstrip(), "error")
        if hasattr(sys, "print_exception"):
            sys.print_exception(exc)

        elapsed_ms = _ticks_diff(_ticks_ms(), self.started_ms)
        if rollback_guard_ms > 0 and elapsed_ms <= int(rollback_guard_ms) and app_store.has_backup(app_name):
            try:
                app_store.rollback_app(app_name)
                self.last_exit = "rolled_back"
                app_store.log_buf.append(
                    "[ROLLBACK] Crash within {}ms; restored .bak for {}".format(rollback_guard_ms, app_name),
                    "warn",
                )
                return
            except Exception:
                pass
        self.last_exit = "error"

    def _finalize_run(self, app_name):
        try:
            from pylotos.icd import icd

            if icd.active:
                icd.end_session(self.last_exit)
        except Exception:
            pass
        if isinstance(self._app_ns, dict):
            app_obj = self._app_ns.get("app") or self._app_ns.get("APP")
            if app_obj is not None and hasattr(app_obj, "close"):
                try:
                    app_obj.close()
                except Exception:
                    pass
        app_config.set_active_app(None)
        self._app_ns = None
        self._app_task = None
        self.active_app = None
        self.shell.app_running = False
        self.shell.app_stop_requested = False
        self._teardown_isolation()
        gc.collect()
        self.heap_after_kb = _current_heap_kb()
        self.heap_delta_kb = self.heap_after_kb - self.heap_before_kb
        events.publish(
            TOPIC_APP_STOPPED,
            {
                "app": app_name,
                "exit": self.last_exit,
                "heap_delta_kb": self.heap_delta_kb,
                "unloaded_modules": self._unloaded_modules,
            },
        )
        self._cleanup_after_app()

    def _derive_app_name(self, path):
        raw = str(path or "").replace("\\", "/")
        try:
            return app_store.app_name_from_path(raw)
        except Exception:
            parts = []
            for p in raw.split("/"):
                if p:
                    parts.append(p)
            if not parts:
                return "app"
            last = parts[-1]
            if last == "main.py" and len(parts) >= 2:
                return parts[-2]
            return last[:-3] if last.endswith(".py") else last

    def _resolve_target(self, name_or_path):
        raw = str(name_or_path or "").strip()
        if raw.startswith("sd:"):
            if storage is None:
                raise OSError("sdcard module not compiled in firmware")
            target = raw[3:].strip()
            for item in storage.list_sd_apps():
                if item["name"] == target or item["entry"] == target:
                    return (item["name"], item["entry"])
            raise OSError("SD app not found: " + target)
        if storage is not None:
            sd_prefix = storage.SD_MOUNT_POINT.rstrip("/") + "/apps/"
            if raw.startswith(sd_prefix) and app_store._exists(raw):
                return (self._derive_app_name(raw), raw)
        try:
            app_name, _entry_rel, entry_abs, _is_pkg = app_store.app_entry_info(raw)
            if app_store._exists(entry_abs):
                return (app_name, entry_abs)
        except ValueError:
            pass
        if storage is not None:
            for item in storage.list_sd_apps():
                if item["name"] == raw or item["entry"] == raw:
                    return (item["name"], item["entry"])
        raise OSError("App not found: " + raw)

    def _begin_exec(self, path, clear_keys=False):
        gc.collect()
        app_name = self._derive_app_name(path)
        self.error_msg = ""
        self.last_error = ""
        self.active_app = app_name
        self.last_exit = "running"
        self.started_ms = _ticks_ms()
        self.heap_before_kb = _current_heap_kb()
        self.shell.app_running = True
        self.shell.app_stop_requested = False
        app_config.set_active_app(app_name)
        app_store.log_buf.append("[START] " + app_name, "info")
        if clear_keys and hasattr(self.shell, "_remote_keys"):
            self.shell._remote_keys.clear()
        self._prepare_isolation(path)
        events.publish(TOPIC_APP_STARTED, {"app": app_name, "path": path})
        return app_name

    def _invoke_entry(self, path, app_name, cv, debug=False, stop_on_entry=False):
        with open(path, "r") as fp:
            src = fp.read()
        ns = self._build_namespace(app_name, path, cv)
        if debug:
            from pylotos.icd import icd, instrument_source

            icd.begin_session(app_name, path, ns, stop_on_entry=stop_on_entry)
            ns["__icd_hit__"] = icd.hit
            ns["__icd_trace__"] = icd.trace
            src = instrument_source(src, path)
        self._app_ns = ns
        exec(compile(src, path, "exec"), ns)
        app_obj = ns.get("app") or ns.get("APP")
        if app_obj is not None and hasattr(app_obj, "run_async") and getattr(app_obj, "shell", None) is None:
            app_obj.shell = self.shell
        if callable(ns.get("run")):
            return ns["run"](cv)
        if callable(ns.get("main")):
            return ns["main"]()
        if app_obj is not None and callable(getattr(app_obj, "run_async", None)):
            return app_obj.run_async(cv)
        return None

    def _exec_script(self, path, cv, rollback_guard_ms=0):
        app_name = self._begin_exec(path)
        try:
            res = self._invoke_entry(path, app_name, cv)
            if is_coro(res):
                try:
                    asyncio.run(res)
                except RuntimeError:
                    pass
            self.last_exit = "stopped" if self.shell.app_stop_requested else "ok"
            app_store.log_buf.append("[EXIT] {} ({})".format(app_name, self.last_exit), "info")
        except Exception as exc:
            self._handle_app_exception(app_name, exc, rollback_guard_ms=rollback_guard_ms)
        finally:
            self._finalize_run(app_name)

    async def _exec_script_async(self, path, cv, rollback_guard_ms=0, debug=False, stop_on_entry=False):
        app_name = self._begin_exec(path, clear_keys=True)
        cancelled_exc = getattr(asyncio, "CancelledError", BaseException)
        try:
            res = self._invoke_entry(path, app_name, cv, debug=debug, stop_on_entry=stop_on_entry)
            if is_coro(res):
                await res
            self.last_exit = "stopped" if self.shell.app_stop_requested else "ok"
            app_store.log_buf.append("[EXIT] {} ({})".format(app_name, self.last_exit), "info")
        except cancelled_exc:
            self.last_exit = "stopped"
            app_store.log_buf.append("[STOPPED] " + app_name, "info")
        except Exception as exc:
            self._handle_app_exception(app_name, exc, rollback_guard_ms=rollback_guard_ms)
        finally:
            self._finalize_run(app_name)

    async def stop_app(self):
        """Cooperatively stop the currently running app and restore UI."""
        try:
            from pylotos.icd import icd

            if icd.active:
                icd.end_session("stopped")
        except Exception:
            pass
        if not self.shell.app_running and self._app_task is None:
            return False
        self.shell.app_stop_requested = True
        self._cancel_child_tasks()
        task = self._app_task
        if task is not None:
            if hasattr(task, "cancel"):
                try:
                    task.cancel()
                except Exception:
                    pass
            for _ in range(10):
                if not self.shell.app_running and self._app_task is None:
                    break
                await asleep_ms(20)
        if self.shell.app_running:
            self.last_exit = "stopped"
            self._finalize_run(self.active_app or "")
        return True

    async def start_app_async(self, name_or_path, cv=None, rollback_guard_ms=0, debug=False, stop_on_entry=False):
        """Stop any running app, then start `name_or_path` asynchronously (optionally under ICD)."""
        app_name, entry_abs = self._resolve_target(name_or_path)
        if self.shell.app_running or self._app_task is not None:
            await self.stop_app()
        target_cv = cv if cv is not None else self.shell.cv
        self.shell.app_running = True
        self.active_app = app_name
        self._app_task = create_task(
            self._exec_script_async(
                entry_abs,
                target_cv,
                rollback_guard_ms=rollback_guard_ms,
                debug=debug,
                stop_on_entry=stop_on_entry,
            )
        )
        return app_name

    def _launch_sync_or_task(self, entry_abs, target_cv, rollback_guard_ms=0):
        coro = self._exec_script_async(entry_abs, target_cv, rollback_guard_ms=rollback_guard_ms)
        try:
            self._app_task = create_task(coro)
        except RuntimeError:
            if hasattr(coro, "close"):
                coro.close()
            self.shell.app_running = False
            self._exec_script(entry_abs, target_cv, rollback_guard_ms=rollback_guard_ms)

    def start_app(self, name_or_path, cv=None, rollback_guard_ms=0):
        """Synchronously schedule app startup when the async loop is running."""
        app_name, entry_abs = self._resolve_target(name_or_path)
        self.shell.app_running = True
        self.active_app = app_name
        self._launch_sync_or_task(entry_abs, cv if cv is not None else self.shell.cv, rollback_guard_ms)
        return app_name

    def get_app_state(self):
        """Return live telemetry (`TELEMETRY`), available `ACTIONS`, and heap-delta stats."""
        running = bool(self.shell.app_running)
        heap_now = _current_heap_kb()
        delta = (heap_now - self.heap_before_kb) if running else self.heap_delta_kb
        telemetry = {}
        actions = []
        ns = self._app_ns
        if isinstance(ns, dict):
            raw_tel = ns.get("TELEMETRY")
            if callable(raw_tel):
                try:
                    raw_tel = raw_tel()
                except Exception as exc:
                    raw_tel = {"_error": str(exc)}
            if isinstance(raw_tel, dict):
                telemetry = _json_safe_value(raw_tel)
            raw_act = ns.get("ACTIONS")
            if isinstance(raw_act, dict):
                for k, v in raw_act.items():
                    if callable(v):
                        actions.append(str(k))
                actions.sort()
        return {
            "running": running,
            "active_app": self.active_app,
            "last_exit": self.last_exit,
            "last_error": self.last_error,
            "heap_before_kb": self.heap_before_kb,
            "heap_now_kb": heap_now,
            "heap_delta_kb": delta,
            "telemetry": telemetry,
            "actions": actions,
        }

    async def invoke_app_action(self, action_name, args=None):
        """Invoke a named Dev Hook function from the running script's `ACTIONS` dict."""
        ns = self._app_ns
        if not self.shell.app_running or not isinstance(ns, dict):
            raise OSError("No app is currently running")
        actions = ns.get("ACTIONS")
        if not isinstance(actions, dict) or action_name not in actions:
            raise KeyError("Unknown app action: " + str(action_name))
        fn = actions[action_name]
        if not callable(fn):
            raise ValueError("Action is not callable: " + str(action_name))
        res = fn(args) if args is not None else fn()
        if is_coro(res):
            res = await res
        return {"ok": True, "action": str(action_name), "result": _json_safe_value(res)}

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
        elif kind == "select" and isinstance(act, str) and act != "__back__":
            if not getattr(self.shell, "app_running", False):
                self.shell.app_running = True
                self._launch_sync_or_task(act, cv)

    def draw(self, cv):
        if self.error_msg:
            cv.fill(theme.BG_MIDNIGHT)
            draw_status_bar(cv, "App Crash Isolated")
            draw_footer(cv, "See USB/Wi-Fi Log | Key:OK")
            cv.text("Script raised exception:", 6, 24, theme.RED)
            cv.text(self.error_msg[:28], 6, 40, theme.WHITE)
            if len(self.error_msg) > 28:
                cv.text(self.error_msg[28:56], 6, 54, theme.MUTED)
            return
        self.menu.draw(cv)
