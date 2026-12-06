"""Declarative background Service lifecycle manager (`pylotos.services`).

Discovers background services declared via `/apps/<name>/manifest.json` with
`"type": "service"` (or `"service": true`), supporting `on_boot`, `delay_s`,
optional `max_heap_kb` memory guard, cooperative `start()`/`stop()`, and
`pylotos.events` `TOPIC_SERVICE_STATE` notifications.
"""

import gc
import os
import sys

import hal

from pylotos import app_config, app_store
from pylotos._compat import asleep_ms, asyncio, create_task, is_coro, json, mem_free
from pylotos.events import TOPIC_SERVICE_STATE, events


def _free_heap_kb():
    try:
        if hasattr(hal, "mem_info"):
            return int(hal.mem_info().get("heap_free_bytes", 0)) // 1024
    except Exception:
        pass
    return mem_free() // 1024


class ServiceContext:
    """Cooperative runtime context passed to a service's `run(ctx)` entry point."""

    def __init__(self, name, manifest, stop_flag):
        self.name = name
        self.manifest = manifest
        self.events = events
        self.config = app_config.load(app_name=name)
        self._stop_flag = stop_flag

    def should_stop(self):
        return bool(self._stop_flag[0])

    def log(self, msg, level="info"):
        app_store.log_buf.append("[SVC:{}] {}".format(self.name, msg), level)


class ServiceManager:
    """Manages discovery, boot autostart, heap guards, and cancellation of `/apps` services."""

    def __init__(self):
        self._specs = {}   # name -> manifest dict
        self._procs = {}   # name -> {"task", "stop", "state", "error", "heap_delta_kb", "pkg_dir"}

    def discover(self):
        """Scan `/apps/*/manifest.json` for declarative background services."""
        root = app_store.get_root()
        found = []
        self._specs = {}
        if not app_store._is_dir(root):
            return found
        try:
            entries = sorted(os.listdir(root))
        except Exception:
            return found

        for item in entries:
            if item.startswith("."):
                continue
            pkg = app_store._join(root, item)
            if not app_store._is_dir(pkg):
                continue
            mpath = app_store._join(pkg, "manifest.json")
            if not app_store._exists(mpath):
                continue
            try:
                with open(mpath, "r") as fp:
                    raw = json.load(fp)
            except Exception:
                continue
            if not isinstance(raw, dict):
                continue
            if str(raw.get("type", "")).lower() != "service" and not raw.get("service"):
                continue
            try:
                name = app_store.normalize_app_name(raw.get("id") or item)
            except ValueError:
                continue
            entry = str(raw.get("entry", "main.py") or "main.py").lstrip("/")
            entry_abs = app_store._join(pkg, entry)
            if not app_store._exists(entry_abs):
                continue
            spec = {
                "name": name,
                "title": str(raw.get("name", name) or name),
                "version": str(raw.get("version", "0.1.0") or "0.1.0"),
                "entry": entry,
                "entry_abs": entry_abs,
                "pkg_dir": pkg,
                "on_boot": bool(raw.get("on_boot")),
                "delay_s": max(0.0, float(raw.get("delay_s", 0) or 0)),
                "max_heap_kb": max(0, int(raw.get("max_heap_kb", 0) or 0)),
                "min_free_heap_kb": max(0, int(raw.get("min_free_heap_kb", 24) or 24)),
            }
            self._specs[name] = spec
            found.append(spec)
        return found

    def _emit_state(self, name, state, error=""):
        events.publish(
            TOPIC_SERVICE_STATE,
            {"service": name, "state": state, "error": str(error or "")},
        )

    def _set_state(self, name, proc, state, error=""):
        proc["state"] = state
        if error:
            proc["error"] = error
        self._emit_state(name, state, error)

    async def _run_service(self, spec, proc):
        name = spec["name"]
        delay_ms = int(spec.get("delay_s", 0) * 1000)
        pkg_dir = spec["pkg_dir"]
        added_path = False
        before_mods = set(sys.modules.keys())
        heap_before = _free_heap_kb()
        cancelled_exc = getattr(asyncio, "CancelledError", BaseException)
        try:
            if delay_ms > 0 and proc.get("boot_launch"):
                self._set_state(name, proc, "delayed")
                elapsed = 0
                while elapsed < delay_ms and not proc["stop"][0]:
                    step = min(100, delay_ms - elapsed)
                    await asleep_ms(step)
                    elapsed += step
                if proc["stop"][0]:
                    self._set_state(name, proc, "stopped")
                    return

            free_kb = _free_heap_kb()
            min_free = int(spec.get("min_free_heap_kb", 24) or 0)
            if free_kb > 0 and min_free > 0 and free_kb < min_free:
                self._set_state(
                    name, proc, "oom_guarded", "Insufficient heap ({} KB < {} KB)".format(free_kb, min_free)
                )
                return

            self._set_state(name, proc, "running")
            if pkg_dir not in sys.path:
                sys.path.insert(0, pkg_dir)
                added_path = True

            with open(spec["entry_abs"], "r") as fp:
                src = fp.read()
            ctx = ServiceContext(name, spec, proc["stop"])
            ns = {
                "__name__": "__service__",
                "__file__": spec["entry_abs"],
                "ctx": ctx,
                "events": events,
                "APP_CONFIG": ctx.config,
                "should_stop": ctx.should_stop,
            }
            exec(src, ns)
            fn = ns.get("run") or ns.get("main")
            if callable(fn):
                res = fn(ctx) if ns.get("run") is fn else fn()
                if is_coro(res):
                    await res
            self._set_state(name, proc, "stopped")
        except cancelled_exc:
            self._set_state(name, proc, "stopped")
        except Exception as exc:
            err = "{}: {}".format(type(exc).__name__, exc)
            app_store.log_buf.append("[SVC:{} ERROR] {}".format(name, err), "error")
            self._set_state(name, proc, "error", err)
        finally:
            if added_path and pkg_dir in sys.path:
                try:
                    sys.path.remove(pkg_dir)
                except ValueError:
                    pass
            # Unload non-core modules imported exclusively by this service
            for mname in list(sys.modules.keys()):
                if mname not in before_mods and not mname.startswith("pylotos"):
                    sys.modules.pop(mname, None)
            gc.collect()
            heap_after = _free_heap_kb()
            proc["heap_delta_kb"] = heap_after - heap_before
            max_h = int(spec.get("max_heap_kb", 0) or 0)
            if max_h > 0 and heap_before > 0 and (heap_before - heap_after) > max_h:
                app_store.log_buf.append(
                    "[SVC:{} WARN] Heap delta exceeded {} KB".format(name, max_h), "warn"
                )
            proc["task"] = None

    async def start(self, name, boot_launch=False):
        """Start a discovered background service by name."""
        key = app_store.normalize_app_name(name)
        if key not in self._specs:
            self.discover()
        spec = self._specs.get(key)
        if spec is None:
            raise OSError("Service not found: " + key)
        cur = self._procs.get(key)
        if cur is not None and cur.get("task") is not None and cur.get("state") in ("running", "delayed"):
            return True
        proc = {
            "task": None,
            "stop": [False],
            "state": "starting",
            "error": "",
            "heap_delta_kb": 0,
            "boot_launch": bool(boot_launch),
        }
        self._procs[key] = proc
        proc["task"] = create_task(self._run_service(spec, proc))
        return True

    async def stop(self, name):
        """Cooperatively stop a running background service."""
        key = app_store.normalize_app_name(name)
        proc = self._procs.get(key)
        if proc is None:
            return False
        proc["stop"][0] = True
        task = proc.get("task")
        if task is not None:
            if hasattr(task, "cancel"):
                try:
                    task.cancel()
                except Exception:
                    pass
            for _ in range(10):
                if proc.get("task") is None:
                    break
                await asleep_ms(15)
        proc["state"] = "stopped"
        return True

    async def stop_all(self):
        """Stop all running background services cleanly."""
        for name in list(self._procs.keys()):
            await self.stop(name)

    async def start_boot_services(self):
        """Discover and start all declarative services marked `on_boot: true`."""
        started = []
        for spec in self.discover():
            if spec.get("on_boot"):
                try:
                    if await self.start(spec["name"], boot_launch=True):
                        started.append(spec["name"])
                except Exception as exc:
                    app_store.log_buf.append(
                        "[SVC:{} WARN] autostart failed: {}".format(spec["name"], exc), "warn"
                    )
        return started

    def _fmt_status(self, key, spec):
        proc = self._procs.get(key) or {}
        st = proc.get("state", "stopped")
        return {
            "name": key,
            "title": spec["title"],
            "version": spec["version"],
            "on_boot": spec["on_boot"],
            "delay_s": spec["delay_s"],
            "max_heap_kb": spec["max_heap_kb"],
            "state": st,
            "running": st in ("running", "delayed"),
            "error": proc.get("error", ""),
            "heap_delta_kb": proc.get("heap_delta_kb", 0),
        }

    def status(self, name=None):
        """Return JSON-serializable runtime status for one or all services."""
        if name is None:
            return {"services": self.list_services()}
        self.discover()
        key = app_store.normalize_app_name(name)
        spec = self._specs.get(key)
        if spec is None:
            raise OSError("Service not found: " + key)
        return self._fmt_status(key, spec)

    def list_services(self):
        """Return list of all discovered services with live runtime status."""
        self.discover()
        out = []
        for name in sorted(self._specs):
            out.append(self._fmt_status(name, self._specs[name]))
        return out


services = ServiceManager()
