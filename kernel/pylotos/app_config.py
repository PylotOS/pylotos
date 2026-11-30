"""Ergonomic per-app companion JSON config helper (`pylotos.app_config`).

Allows running identical `.py` application code across an entire fleet while
each device loads and persists its own `/apps/<app>.json` (or `<pkg>/config.json`):

    from pylotos import app_config

    cfg = app_config.load({"room": "Default", "interval_ms": 2000})
    app_config.save(cfg)
"""

from pylotos import app_store

_active_app_name = None


def set_active_app(name):
    """Bind the currently executing app name (called by `AppRunnerScreen`)."""
    global _active_app_name
    _active_app_name = str(name) if name else None


def get_active_app():
    """Return the bound active app name or None."""
    return _active_app_name


def load(defaults=None, app_name=None):
    """Load `/apps/<app>.json`, deep-merged over `defaults`."""
    target = app_name or _active_app_name
    base = app_store.deep_merge({}, defaults) if isinstance(defaults, dict) else {}
    if not target:
        return base
    stored = app_store.read_app_config(target)
    if stored:
        return app_store.deep_merge(base, stored)
    return base


def save(data, app_name=None):
    """Atomically save `data` dict back to `/apps/<app>.json`."""
    target = app_name or _active_app_name
    if not target:
        raise ValueError("No active app name bound for app_config.save()")
    return app_store.write_app_config(target, data)


class AppConfigHandle:
    """App-bound config facade injected as `app_config` into `/apps` script globals."""

    def __init__(self, app_name):
        self.app_name = app_name

    def load(self, defaults=None):
        """Load this app's JSON config deep-merged onto optional `defaults`."""
        return load(defaults=defaults, app_name=self.app_name)

    def save(self, data):
        """Atomically persist `data` into this app's JSON config file."""
        return save(data, app_name=self.app_name)
