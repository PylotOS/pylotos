"""Atomic `/apps` storage, `.bak` rollback, provenance meta, and log ring buffer (`pylotos.app_store`).

Designed for 100% MicroPython + LittleFS compatibility (zero `os.path` / `os.makedirs`,
bounded `2 KiB` streaming chunks, and configurable root path for host unit tests).
"""

import os

from pylotos._compat import binascii, hashlib, json, sha256_hex, ticks_ms

_APPS_ROOT = "/apps"
_BAK_DIR = ".bak"
_META_DIR = ".meta"
_TMP_UPLOAD = ".tmp_upload"
_TMP_CFG = ".tmp_cfg"
_STAT_DIR_BIT = 0x4000
_CHUNK_COPY = 2048


def get_root():
    """Return active `/apps` root directory path."""
    return _APPS_ROOT


def set_root(path):
    """Override `/apps` root directory (primarily for host unit tests)."""
    global _APPS_ROOT
    _APPS_ROOT = str(path or "/apps").replace("\\", "/").rstrip("/") or "/"


def _join(base, *parts):
    out = str(base).replace("\\", "/").rstrip("/")
    for part in parts:
        p = str(part or "").strip("/\\")
        if p:
            out = ("/" + p) if out == "/" else (out + "/" + p)
    return out


def _stat(path):
    try:
        return os.stat(path)
    except OSError:
        return None


def _exists(path):
    return _stat(path) is not None


def _is_dir(path):
    st = _stat(path)
    return st is not None and (st[0] & _STAT_DIR_BIT) != 0


def _file_size(path):
    st = _stat(path)
    return 0 if (st is None or (st[0] & _STAT_DIR_BIT) != 0) else int(st[6])


def _ensure_dir(path):
    if not path or _is_dir(path):
        return
    norm = str(path).replace("\\", "/")
    prefix = "/" if norm.startswith("/") else ""
    segs = []
    for s in norm.split("/"):
        if s:
            segs.append(s)
    cur = prefix
    if not prefix and segs and len(segs[0]) == 2 and segs[0][1] == ":":
        cur, segs = segs[0], segs[1:]
    for seg in segs:
        cur = (cur + "/" + seg) if cur and cur != "/" else (prefix + seg)
        if not _is_dir(cur):
            try:
                os.mkdir(cur)
            except OSError:
                if not _is_dir(cur):
                    raise


def _atomic_replace(src_tmp, dst_path):
    if _exists(dst_path) and not _is_dir(dst_path):
        os.remove(dst_path)
    os.rename(src_tmp, dst_path)


def _copy_file(src_path, dst_path):
    _ensure_dir(dst_path.rsplit("/", 1)[0])
    tmp_path = dst_path + ".tmp"
    with open(src_path, "rb") as fin, open(tmp_path, "wb") as fout:
        while True:
            buf = fin.read(_CHUNK_COPY)
            if not buf:
                break
            fout.write(buf)
    _atomic_replace(tmp_path, dst_path)


def _remove_tree(path):
    if not _exists(path):
        return
    if not _is_dir(path):
        os.remove(path)
        return
    for name in os.listdir(path):
        _remove_tree(_join(path, name))
    os.rmdir(path)


def _is_valid_segment(seg):
    if not seg or seg in (".", "..") or seg.startswith(".") or len(seg) > 64:
        return False
    for ch in seg:
        if ord(ch) < 32 or ch in '/\\:*?"<>|':
            return False
    return True


def resolve_apps_path(rel_path):
    """Validate and resolve a relative path under `/apps` (`(clean_rel, abs_path)`)."""
    if rel_path is None:
        raise ValueError("Empty app path")
    raw = str(rel_path).strip()
    if not raw or "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise ValueError("Invalid app path")
    if ":" in raw:
        raise ValueError("Invalid character in app path")
    segs = []
    for s in raw.split("/"):
        if s:
            segs.append(s)
    if not segs or len(segs) > 4:
        raise ValueError("App path must have 1-4 segments (<file> or <pkg>/.../file)")
    for seg in segs:
        if not _is_valid_segment(seg):
            raise ValueError("Forbidden path segment: " + seg)
    clean_rel = "/".join(segs)
    return (clean_rel, _join(_APPS_ROOT, clean_rel))


def _walk_rel_files(base_dir, prefix="", max_depth=3):
    """Return sorted relative file paths under `base_dir` (skipping dot-prefixed entries)."""
    out = []
    try:
        entries = sorted(os.listdir(base_dir))
    except Exception:
        return out
    for name in entries:
        if not name or name.startswith("."):
            continue
        full = _join(base_dir, name)
        rel = (prefix + "/" + name) if prefix else name
        if _is_dir(full):
            if max_depth > 1:
                out.extend(_walk_rel_files(full, rel, max_depth - 1))
        else:
            out.append(rel)
    return out


def _normalize_bundle_relpath(raw_name):
    """Validate and normalize a relative file path inside a `.ppkg` / `.pylot-app` bundle."""
    r = str(raw_name or "").strip()
    if not r or "\x00" in r or "\\" in r or r.startswith("/") or ":" in r:
        raise ValueError("Invalid bundle filename: " + r)
    segs = []
    for s in r.split("/"):
        if s:
            segs.append(s)
    if not segs or len(segs) > 3:
        raise ValueError("Invalid bundle filename: " + r)
    for seg in segs:
        if not _is_valid_segment(seg):
            raise ValueError("Invalid bundle filename: " + r)
    return "/".join(segs)


def normalize_app_name(name):
    """Normalize `<name>` or `/apps/<name>.py` into bare app identifier."""
    s = str(name or "").strip()
    if s.startswith("/apps/"):
        s = s[6:]
    elif s.startswith("apps/"):
        s = s[5:]
    s = s.strip("/")
    if s.endswith("/main.py"):
        s = s[:-8]
    elif s.endswith(".py"):
        s = s[:-3]
    if not s or "/" in s or "\\" in s or not _is_valid_segment(s):
        raise ValueError("Invalid app name")
    for ch in s:
        o = ord(ch)
        if not ((48 <= o <= 57) or (65 <= o <= 90) or (97 <= o <= 122) or ch in "_-"):
            raise ValueError("App name may only contain [A-Za-z0-9_-]")
    if len(s) > 48:
        raise ValueError("App name too long (max 48 chars)")
    return s


def app_entry_info(name):
    """Return `(app_name, entry_rel, entry_abs, is_package)` for existing/new app."""
    app_name = normalize_app_name(name)
    pkg_dir = _join(_APPS_ROOT, app_name)
    pkg_main = _join(pkg_dir, "main.py")
    if _is_dir(pkg_dir) and _exists(pkg_main):
        return (app_name, app_name + "/main.py", pkg_main, True)
    single_rel = app_name + ".py"
    return (app_name, single_rel, _join(_APPS_ROOT, single_rel), False)


def app_config_info(name):
    """Return `(cfg_rel, cfg_abs)` alongside single-file app or inside package dir."""
    app_name, _entry_rel, _entry_abs, is_pkg = app_entry_info(name)
    rel = (app_name + "/config.json") if is_pkg else (app_name + ".json")
    return (rel, _join(_APPS_ROOT, rel))


def app_name_from_path(rel_or_abs):
    """Infer normalized app name from a `/apps/<name>.py`, `<pkg>/...`, or arbitrary path."""
    s = str(rel_or_abs or "").strip().replace("\\", "/")
    root_prefix = _APPS_ROOT.replace("\\", "/").rstrip("/") + "/"
    if s.startswith(root_prefix):
        s = s[len(root_prefix) :]
    elif s.startswith("/apps/"):
        s = s[6:]
    elif "/" in s:
        s = s.rsplit("/", 1)[-1]
    s = s.lstrip("/")
    return normalize_app_name(s.split("/", 1)[0] if "/" in s else s)


def deep_merge(base, patch):
    """Recursively merge dict `patch` onto `base`, returning a new dict."""
    out = dict(base) if isinstance(base, dict) else {}
    if not isinstance(patch, dict):
        return out
    for k, v in patch.items():
        out[k] = deep_merge(out.get(k) if isinstance(out.get(k), dict) else {}, v) if isinstance(v, dict) else v
    return out


class AtomicFileWriter:
    """Streaming SHA-256 + temp-file + `.bak` writer preserving existing files on error."""

    def __init__(self):
        self._fp = None
        self._tmp_path = ""
        self._clean_rel = ""
        self._dst_path = ""
        self._expected_sha = ""
        self._make_backup = True
        self._hash = None
        self._size = 0

    def begin(self, rel_path, expected_sha256=None, make_backup=True, quota_kb=0):
        self.abort()
        clean_rel, dst_path = resolve_apps_path(rel_path)
        _ensure_dir(_APPS_ROOT)
        _ensure_dir(dst_path.rsplit("/", 1)[0])
        self._clean_rel, self._dst_path = clean_rel, dst_path
        self._tmp_path = _join(_APPS_ROOT, _TMP_UPLOAD)
        self._expected_sha = str(expected_sha256 or "").strip().lower()
        self._make_backup = bool(make_backup)
        self._quota_kb = max(0, int(quota_kb or 0))
        self._existing_size = _file_size(dst_path) if _exists(dst_path) else 0
        self._hash = hashlib.sha256()
        self._size = 0
        self._fp = open(self._tmp_path, "wb")

    def write(self, chunk):
        if self._fp is None:
            raise OSError("No active app upload")
        if not chunk:
            return 0
        next_size = self._size + len(chunk)
        if self._quota_kb > 0:
            check_quota(max(0, next_size - self._existing_size), quota_kb=self._quota_kb)
        self._fp.write(chunk)
        self._hash.update(chunk)
        self._size = next_size
        return next_size

    def finish(self):
        if self._fp is None:
            raise OSError("No active app upload")
        fp, self._fp = self._fp, None
        try:
            fp.close()
        except Exception:
            pass
        digest = binascii.hexlify(self._hash.digest()).decode("utf-8").lower()
        if self._expected_sha and digest != self._expected_sha:
            self.abort()
            raise ValueError("SHA-256 mismatch on uploaded file")
        backed_up = False
        if self._make_backup and self._clean_rel.endswith(".py") and _exists(self._dst_path):
            _copy_file(self._dst_path, _join(_APPS_ROOT, _BAK_DIR, self._clean_rel))
            backed_up = True
        _atomic_replace(self._tmp_path, self._dst_path)
        return {"path": self._clean_rel, "size": self._size, "sha256": digest, "backed_up": backed_up}

    def abort(self):
        if self._fp is not None:
            try:
                self._fp.close()
            except Exception:
                pass
            self._fp = None
        if self._tmp_path and _exists(self._tmp_path):
            try:
                os.remove(self._tmp_path)
            except Exception:
                pass


def has_backup(name):
    """Return True if a `.bak` backup exists for app `name`."""
    try:
        return _exists(_join(_APPS_ROOT, _BAK_DIR, app_entry_info(name)[1]))
    except Exception:
        return False


def rollback_app(name):
    """Restore previous `.bak` copy of `<app>.py` (or package `main.py`)."""
    app_name, entry_rel, entry_abs, _is_pkg = app_entry_info(name)
    bak_path = _join(_APPS_ROOT, _BAK_DIR, entry_rel)
    if not _exists(bak_path):
        raise ValueError("No backup available for app '{}'".format(app_name))
    _copy_file(bak_path, entry_abs)
    return {"ok": True, "app": app_name, "restored": entry_rel}


def _read_json_dict(path, default):
    if not _exists(path) or _is_dir(path):
        return default
    try:
        with open(path, "r") as fp:
            data = json.loads(fp.read())
        return data if isinstance(data, dict) else default
    except Exception:
        return default


def _write_json_atomic(path, data):
    _ensure_dir(_APPS_ROOT)
    _ensure_dir(path.rsplit("/", 1)[0])
    tmp_path = _join(_APPS_ROOT, _TMP_CFG)
    with open(tmp_path, "w") as fp:
        fp.write(json.dumps(data))
    _atomic_replace(tmp_path, path)


def read_app_config(name):
    """Load JSON dict from `/apps/<name>.json` (or package `config.json`)."""
    try:
        return _read_json_dict(app_config_info(name)[1], {})
    except ValueError:
        return {}


def write_app_config(name, data):
    """Atomically write JSON dict `data` to `/apps/<name>.json`."""
    if not isinstance(data, dict):
        raise ValueError("App config must be a JSON object")
    _write_json_atomic(app_config_info(name)[1], data)
    return data


def update_app_config(name, patch, mode="merge"):
    """Update app config in `merge` (recursive deep-merge) or `replace` mode."""
    if not isinstance(patch, dict):
        raise ValueError("config must be a JSON object")
    m = str(mode or "merge").lower()
    if m not in ("merge", "replace"):
        raise ValueError("mode must be 'merge' or 'replace'")
    return write_app_config(name, dict(patch) if m == "replace" else deep_merge(read_app_config(name), patch))


def read_app_meta(name):
    """Read provenance metadata (`repo`, `ref`, `commit`, etc.) for `name`."""
    try:
        return _read_json_dict(_join(_APPS_ROOT, _META_DIR, normalize_app_name(name) + ".json"), None)
    except ValueError:
        return None


def write_app_meta(name, meta):
    """Atomically store provenance metadata (`repo`, `ref`, `commit`) for `name`."""
    if not isinstance(meta, dict):
        return None
    app_name = normalize_app_name(name)
    clean = dict(meta)
    clean["updated_ms"] = int(ticks_ms())
    _write_json_atomic(_join(_APPS_ROOT, _META_DIR, app_name + ".json"), clean)
    return clean


def read_file_bytes(rel_path):
    """Read raw file bytes + `(sha256, size)` for a validated `/apps` relative path."""
    clean_rel, abs_path = resolve_apps_path(rel_path)
    if not _exists(abs_path) or _is_dir(abs_path):
        raise OSError("File not found: " + clean_rel)
    h, out = hashlib.sha256(), bytearray()
    with open(abs_path, "rb") as fp:
        while True:
            chunk = fp.read(_CHUNK_COPY)
            if not chunk:
                break
            h.update(chunk)
            out.extend(chunk)
    return (clean_rel, bytes(out), binascii.hexlify(h.digest()).decode("utf-8").lower())


def delete_app(name, include_config=False):
    """Delete an app (single `.py` or package dir), its `.bak`/`.meta`, and optionally `.json`."""
    app_name = normalize_app_name(name)
    pkg_dir, py_file = _join(_APPS_ROOT, app_name), _join(_APPS_ROOT, app_name + ".py")
    existed = False
    if _is_dir(pkg_dir):
        _remove_tree(pkg_dir)
        existed = True
    elif _exists(py_file):
        os.remove(py_file)
        existed = True
    if include_config:
        cfg_file = _join(_APPS_ROOT, app_name + ".json")
        if _exists(cfg_file):
            os.remove(cfg_file)
            existed = True
    for extra in (_join(_APPS_ROOT, _BAK_DIR, app_name + ".py"), _join(_APPS_ROOT, _BAK_DIR, app_name), _join(_APPS_ROOT, _META_DIR, app_name + ".json")):
        if _exists(extra):
            try:
                _remove_tree(extra)
            except Exception:
                pass
    return existed


def vfs_stats():
    """Return LittleFS capacity telemetry `{total_kb, free_kb, used_kb}`."""
    if hasattr(os, "statvfs"):
        target = _APPS_ROOT if _exists(_APPS_ROOT) else "/"
        try:
            try:
                st = os.statvfs(target)
            except OSError:
                if target == "/":
                    raise
                st = os.statvfs("/")
            bsize = int(st[0])
            total_kb, free_kb = (bsize * int(st[2])) // 1024, (bsize * int(st[3])) // 1024
            return {"total_kb": total_kb, "free_kb": free_kb, "used_kb": max(0, total_kb - free_kb)}
        except Exception:
            pass
    return {"total_kb": 0, "free_kb": 0, "used_kb": 0}


def list_apps(active_app=None, boot_app="", boot_mode="launcher"):
    """Return complete `/apps` inventory with config/backup/provenance flags and storage stats."""
    apps, entries, seen = [], (), set()
    if _is_dir(_APPS_ROOT):
        try:
            entries = sorted(os.listdir(_APPS_ROOT))
        except Exception:
            pass
    auto_target = boot_app if boot_mode == "app" else ""

    for item in entries:
        if item.startswith("."):
            continue
        full = _join(_APPS_ROOT, item)
        is_pkg = _is_dir(full)
        if is_pkg:
            entry_abs = _join(full, "main.py")
            if not _exists(entry_abs):
                continue
        elif item.endswith(".py"):
            entry_abs = full
        else:
            continue
        try:
            app_name = normalize_app_name(item)
        except ValueError:
            continue
        if app_name in seen:
            continue
        seen.add(app_name)
        if is_pkg:
            pkg_files = _walk_rel_files(full)
            manifest = _read_json_dict(_join(full, "manifest.json"), None)
            entry_rel, cfg_rel, cfg_abs = app_name + "/main.py", app_name + "/config.json", _join(full, "config.json")
            bak_path = _join(_APPS_ROOT, _BAK_DIR, app_name, "main.py")
            pkg_size = _dir_size_bytes(full)
        else:
            pkg_files, manifest, entry_rel, cfg_rel = [item], None, item, app_name + ".json"
            cfg_abs, bak_path = _join(_APPS_ROOT, cfg_rel), _join(_APPS_ROOT, _BAK_DIR, item)
            pkg_size = _file_size(entry_abs)
        has_cfg = _exists(cfg_abs)
        apps.append({
            "name": app_name, "entry": entry_rel, "is_package": is_pkg, "size": _file_size(entry_abs),
            "package_size": pkg_size, "manifest": manifest,
            "config_path": cfg_rel, "has_config": has_cfg, "config_size": _file_size(cfg_abs) if has_cfg else 0,
            "has_backup": _exists(bak_path), "running": active_app == app_name, "autostart": auto_target == app_name,
            "meta": read_app_meta(app_name), "files": pkg_files,
        })
    return {"apps": apps, "storage": vfs_stats()}


class AppLogBuffer:
    """Bounded 4 KiB circular line buffer for Wi-Fi `print()` & traceback streaming."""

    def __init__(self, max_bytes=4096, max_lines=80):
        self.max_bytes = int(max_bytes)
        self.max_lines = int(max_lines)
        self._lines = []
        self._bytes = 0
        self._seq = 0

    @property
    def seq(self):
        return self._seq

    def clear(self):
        self._lines, self._bytes = [], 0

    def append(self, text, level="stdout"):
        parts = str(text if text is not None else "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if len(parts) > 1 and parts[-1] == "":
            parts.pop()
        for line in parts:
            self._seq += 1
            if len(line) > 512:
                line = line[:509] + "..."
            self._lines.append({"seq": self._seq, "level": level, "text": line})
            self._bytes += len(line) + 16
            while (self._bytes > self.max_bytes or len(self._lines) > self.max_lines) and len(self._lines) > 1:
                self._bytes = max(0, self._bytes - (len(self._lines.pop(0)["text"]) + 16))

    def read_since(self, since_seq=0):
        s, lines = int(since_seq or 0), []
        for item in self._lines:
            if item["seq"] > s:
                lines.append(item)
        return {"seq": self._seq, "lines": lines}


log_buf = AppLogBuffer()


def _dir_size_bytes(path):
    if not _exists(path):
        return 0
    if not _is_dir(path):
        return _file_size(path)
    total = 0
    try:
        for name in os.listdir(path):
            total += _dir_size_bytes(_join(path, name))
    except Exception:
        return 0
    return total


def apps_usage_bytes():
    """Return total byte footprint currently occupied under `/apps`."""
    return _dir_size_bytes(_APPS_ROOT)


def check_quota(extra_bytes=0, quota_kb=0):
    """Enforce optional `/apps` storage quota (`quota_kb > 0`), raising ValueError if exceeded."""
    qkb = int(quota_kb or 0)
    if qkb > 0:
        used, extra = apps_usage_bytes(), int(extra_bytes or 0)
        if (used + extra) > (qkb * 1024):
            raise ValueError("App storage quota exceeded ({} + {} B > {} KiB)".format(used, extra, qkb))
    return True


def _norm_str_list(items):
    out = []
    for c in items or ():
        s = str(c).strip().lower()
        if s:
            out.append(s)
    return out


def _board_caps_chip(board_caps=None, chip=None):
    binfo = {}
    if board_caps is None or chip is None:
        try:
            import hal

            binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        except Exception:
            pass
    caps = set(_norm_str_list(board_caps if board_caps is not None else binfo.get("caps")))
    cur_chip = str((chip if chip is not None else binfo.get("chip", "")) or "").strip().lower()
    return caps, cur_chip


def verify_catalog_signature(index_doc):
    """Verify optional ECDSA-P256 `signature` on an `apps-index.json` catalog via `sys_ota`."""
    if not isinstance(index_doc, dict):
        return False
    sig = str(index_doc.get("signature", "") or "").strip().lower()
    if not sig:
        return True
    payload = dict(index_doc)
    payload.pop("signature", None)
    parts = []
    for k in sorted(payload.keys()):
        parts.append(json.dumps(k) + ":" + json.dumps(payload[k]))
    digest = sha256_hex("{" + ",".join(parts) + "}")
    try:
        import sys_ota

        return bool(sys_ota.verify_ecdsa(digest, sig)) if hasattr(sys_ota, "verify_ecdsa") else False
    except Exception:
        return False


def _board_modules_set(board_modules=None):
    """Return set of compiled firmware module IDs, or `None` when unreported."""
    if board_modules is not None:
        return set(_norm_str_list(board_modules))
    try:
        import pylotos

        mods = pylotos.modules() if hasattr(pylotos, "modules") else None
        if mods is not None:
            return set(_norm_str_list(mods))
    except Exception:
        pass
    return None


_MODULE_IMPORT_HINTS = (
    ("hal.camera", "camera"),
    ("pylotos.mqtt_ha", "mqtt_ha"),
    ("from pylotos import mqtt_ha", "mqtt_ha"),
    ("pylotos.modbus", "modbus"),
    ("from pylotos import modbus", "modbus"),
    ("pylotos.ui", "display_ui"),
    ("pylotos.ble_dfu", "ble_dfu"),
    ("from pylotos import ble_dfu", "ble_dfu"),
    ("pylotos.sensors", "sensors"),
    ("from pylotos import sensors", "sensors"),
    ("pylotos.rtc", "sensors"),
    ("from pylotos import rtc", "sensors"),
    ("pylotos.storage", "sdcard"),
    ("from pylotos import storage", "sdcard"),
    ("pylotos.overlays", "overlays"),
    ("from pylotos import overlays", "overlays"),
    ("pylotos.wireless", "overlays"),
    ("pylotos.wired", "overlays"),
    ("hal.rf", "rf_sx1262"),
    ("hal.nfc", "nfc"),
    ("hal.ir", "ir"),
    ("hal.gnss", "gnss"),
    ("hal.can", "can"),
    ("hal.rs485", "rs485"),
    ("hal.ulp_", "ulp"),
    ("hal.audio_", "audio_stream"),
)


def find_apps_affected_by_removed_modules(removed_modules, apps_dir=None):
    """Return list of installed `/apps` entries that depend on any module in `removed_modules`."""
    removed = set(_norm_str_list(removed_modules))
    if not removed:
        return []
    root = get_root() if apps_dir is None else str(apps_dir).replace("\\", "/").rstrip("/")
    inv = list_apps() if root == get_root() else {"apps": []}
    if root != get_root():
        # Lightweight directory scan when caller passes a custom test `apps_dir`
        names = []
        try:
            for item in sorted(os.listdir(root)):
                if item.endswith(".py"):
                    names.append({"name": item[:-3], "path": root + "/" + item, "kind": "file", "meta": {}})
                else:
                    sub = root + "/" + item
                    mpath = sub + "/manifest.json"
                    meta = {}
                    try:
                        with open(mpath, "r") as fp:
                            meta = json.loads(fp.read())
                    except Exception:
                        pass
                    ep_rel = str(meta.get("entry") or meta.get("entrypoint") or "main.py")
                    ep = sub + "/" + ep_rel
                    try:
                        os.stat(ep)
                        names.append({"name": item, "path": ep, "kind": "package", "meta": meta})
                    except Exception:
                        pass
            inv = {"apps": names}
        except Exception:
            inv = {"apps": []}

    affected = []
    for app in inv.get("apps", []):
        name = app.get("name", "")
        meta = dict(app.get("meta") or {})
        mpath = root + "/" + name + "/manifest.json"
        try:
            with open(mpath, "r") as fp:
                m_doc = json.loads(fp.read())
            if isinstance(m_doc, dict):
                for k, v in m_doc.items():
                    if k not in meta:
                        meta[k] = v
        except Exception:
            pass
        reasons = set()
        for req_mod in meta.get("requires_modules") or []:
            rm = str(req_mod).strip().lower()
            if rm in removed:
                reasons.add(rm)
        entry_rel = str(app.get("entry", "") or "")
        ep_path = app.get("path") or (root + "/" + entry_rel if entry_rel else "")
        if ep_path:
            try:
                with open(ep_path, "r") as fp:
                    src = fp.read(8192)
                for needle, mod_id in _MODULE_IMPORT_HINTS:
                    if mod_id in removed and needle in src:
                        reasons.add(mod_id)
            except Exception:
                pass
        if reasons:
            affected.append({"app": name, "missing_modules": sorted(reasons)})
    return affected


def filter_catalog(index_doc, board_caps=None, chip=None, only_compatible=False, board_modules=None):
    """Filter an `apps-index.json` catalog against active board capabilities, chip, & modules."""
    if not isinstance(index_doc, dict) or not isinstance(index_doc.get("apps"), list):
        raise ValueError("Invalid apps-index.json catalog schema")
    caps, cur_chip = _board_caps_chip(board_caps, chip)
    mods = _board_modules_set(board_modules)
    installed_map = {}
    for it in list_apps().get("apps", ()):
        installed_map[it["name"]] = (it.get("meta") or {}).get("version", "")

    entries = []
    for raw in index_doc["apps"]:
        if not isinstance(raw, dict):
            continue
        try:
            aid = normalize_app_name(raw.get("id") or raw.get("name") or "")
        except ValueError:
            continue
        req_caps, chips, missing = _norm_str_list(raw.get("requires_caps")), _norm_str_list(raw.get("chips")), []
        for c in req_caps:
            if c not in caps:
                missing.append(c)
        req_mods, missing_mods = _norm_str_list(raw.get("requires_modules")), []
        if mods is not None:
            for m in req_mods:
                if m not in mods:
                    missing_mods.append(m)
        compat = (not missing) and (not missing_mods) and ((not chips) or (not cur_chip) or (cur_chip in chips))
        if only_compatible and not compat:
            continue
        inst_ver, cat_ver = installed_map.get(aid, ""), str(raw.get("version", "0.1.0") or "0.1.0")
        entries.append({
            "id": aid, "name": str(raw.get("name", aid) or aid), "version": cat_ver,
            "type": str(raw.get("type", "app") or "app").lower(),
            "description": str(raw.get("description", "") or ""),
            "author": str(raw.get("author", "") or ""),
            "requires_caps": req_caps, "missing_caps": missing,
            "requires_modules": req_mods, "missing_modules": missing_mods,
            "chips": chips, "compatible": compat,
            "installed": aid in installed_map, "installed_version": inst_ver,
            "update_available": (aid in installed_map) and bool(inst_ver) and (inst_ver != cat_ver),
            "bundle_url": str(raw.get("bundle_url", "") or ""),
            "bundle_sha256": str(raw.get("bundle_sha256") or raw.get("sha256") or "").lower(),
            "bundle_sig": str(raw.get("bundle_sig", "") or "").lower(),
        })
    return {
        "schema_version": int(index_doc.get("schema_version", 1) or 1),
        "catalog_name": str(index_doc.get("name", "PylotOS App Store") or "PylotOS App Store"),
        "apps": entries,
    }


def install_pylot_app_bundle(
    raw_bytes, board_caps=None, expected_sha256=None, quota_kb=0, board_modules=None
):
    """Validate and atomically install a `.ppkg` / `.pylot-app` (`pylot-app-v1`/`v2`) bundle into `/apps/<id>/`."""
    raw = raw_bytes.encode("utf-8") if isinstance(raw_bytes, str) else bytes(raw_bytes)
    bundle_sha = sha256_hex(raw)
    exp = str(expected_sha256 or "").strip().lower()
    if exp and bundle_sha != exp:
        raise ValueError("Bundle SHA-256 mismatch")

    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid .pylot-app JSON bundle: " + str(exc)) from exc
    fmt = doc.get("format") if isinstance(doc, dict) else None
    if not isinstance(doc, dict) or fmt not in ("pylot-app-v1", "pylot-app-v2"):
        raise ValueError("Unsupported bundle format (expected 'pylot-app-v1' or 'pylot-app-v2')")

    app_id = normalize_app_name(doc.get("id") or "")
    caps, _ = _board_caps_chip(board_caps, "")
    req_caps, missing = _norm_str_list(doc.get("requires_caps")), []
    for c in req_caps:
        if c not in caps:
            missing.append(c)
    if missing:
        raise ValueError("Board missing required capabilities: " + ", ".join(missing))

    mods = _board_modules_set(board_modules)
    req_mods, missing_mods = _norm_str_list(doc.get("requires_modules")), []
    if mods is not None:
        for m in req_mods:
            if m not in mods:
                missing_mods.append(m)
    if missing_mods:
        raise ValueError("Firmware missing required modules: " + ", ".join(missing_mods))

    files = doc.get("files")
    if isinstance(files, list):
        items = []
        for entry in files:
            if not isinstance(entry, dict) or not entry.get("path"):
                raise ValueError("Bundle file list entries must include 'path'")
            items.append((entry.get("path"), entry))
    elif isinstance(files, dict) and files:
        items = list(files.items())
    else:
        raise ValueError("Bundle contains no files")
    if not items:
        raise ValueError("Bundle contains no files")

    decoded_files, total_bytes, has_manifest = [], 0, False
    for raw_name, fspec in items:
        rname = _normalize_bundle_relpath(raw_name)
        if isinstance(fspec, dict):
            b64_s = fspec.get("content_b64")
            fdata = binascii.a2b_base64(str(b64_s).encode("utf-8")) if b64_s is not None else str(fspec.get("content", "")).encode("utf-8")
            fsha = str(fspec.get("sha256", "") or "").strip().lower()
        else:
            fdata, fsha = str(fspec).encode("utf-8"), ""
        actual_sha = sha256_hex(fdata)
        if fsha and actual_sha != fsha:
            raise ValueError("File SHA-256 mismatch for " + rname)
        if rname == "manifest.json":
            has_manifest = True
        total_bytes += len(fdata)
        decoded_files.append((rname, fdata, actual_sha))

    check_quota(total_bytes, quota_kb=quota_kb)

    written_paths, w = [], AtomicFileWriter()
    for rel_name, fdata, fsha in decoded_files:
        w.begin(app_id + "/" + rel_name, expected_sha256=fsha, make_backup=True, quota_kb=quota_kb)
        w.write(fdata)
        written_paths.append(w.finish()["path"])

    ver, atype = str(doc.get("version", "0.1.0") or "0.1.0"), str(doc.get("type", "app") or "app").lower()
    if not has_manifest:
        syn_manifest = {
            "id": app_id,
            "name": str(doc.get("name", app_id) or app_id),
            "version": ver,
            "type": atype,
            "entry": str(doc.get("entry", "main.py") or "main.py"),
            "on_boot": bool(doc.get("on_boot")),
            "delay_s": float(doc.get("delay_s", 0) or 0),
            "max_heap_kb": int(doc.get("max_heap_kb", 0) or 0),
            "requires_caps": req_caps,
            "requires_modules": req_mods,
        }
        if doc.get("description") is not None:
            syn_manifest["description"] = str(doc.get("description") or "")
        if doc.get("author") is not None:
            syn_manifest["author"] = str(doc.get("author") or "")
        if isinstance(doc.get("screens"), list):
            syn_manifest["screens"] = list(doc.get("screens"))
        if doc.get("style"):
            syn_manifest["style"] = str(doc.get("style"))
        if "autostart" in doc:
            syn_manifest["autostart"] = bool(doc.get("autostart"))
        w.begin(app_id + "/manifest.json", make_backup=False, quota_kb=quota_kb)
        w.write(json.dumps(syn_manifest).encode("utf-8"))
        w.finish()

    write_app_meta(app_id, {"source": "app_store", "format": fmt, "version": ver, "type": atype, "bundle_sha256": bundle_sha})
    return {
        "ok": True,
        "format": fmt,
        "app": app_id,
        "version": ver,
        "type": atype,
        "files": written_paths,
        "size": total_bytes,
        "bundle_sha256": bundle_sha,
    }


def read_user_style(app_name=None):
    """Read global `/apps/user.pcss` and optional per-app `/apps/<app_name>/user.pcss`."""
    parts = []
    global_path = _join(_APPS_ROOT, "user.pcss")
    if _exists(global_path) and not _is_dir(global_path):
        try:
            with open(global_path, "r") as fp:
                txt = fp.read()
            if txt:
                parts.append(txt)
        except Exception:
            pass
    if app_name:
        try:
            clean = normalize_app_name(app_name)
            app_path = _join(_APPS_ROOT, clean, "user.pcss")
            if _exists(app_path) and not _is_dir(app_path):
                with open(app_path, "r") as fp:
                    txt = fp.read()
                if txt:
                    parts.append(txt)
        except Exception:
            pass
    return "\n".join(parts)


def write_user_style(css_text, app_name=None):
    """Atomically save global `user.pcss` or per-app `<app_name>/user.pcss` under `/apps`."""
    rel = (normalize_app_name(app_name) + "/user.pcss") if app_name else "user.pcss"
    w = AtomicFileWriter()
    w.begin(rel, make_backup=False)
    w.write(str(css_text or "").encode("utf-8"))
    return w.finish()


def install_from_catalog(app_id, index_doc, fetch_fn=None, board_caps=None, chip=None, quota_kb=0):
    """Install a compatible app/service from an `apps-index.json` catalog."""
    if not verify_catalog_signature(index_doc):
        raise ValueError("Catalog ECDSA signature verification failed")
    clean_id = normalize_app_name(app_id)
    cat = filter_catalog(index_doc, board_caps=board_caps, chip=chip, only_compatible=False)
    entry = None
    for item in cat["apps"]:
        if item["id"] == clean_id:
            entry = item
            break
    if entry is None:
        raise ValueError("App not found in catalog: " + clean_id)
    if not entry["compatible"]:
        raise ValueError(
            "App '{}' incompatible (missing caps: {})".format(clean_id, ", ".join(entry["missing_caps"]) or "chip")
        )
    url = entry.get("bundle_url", "")
    if not url:
        raise ValueError("Catalog entry missing bundle_url")
    if callable(fetch_fn):
        raw = fetch_fn(url)
    else:
        import sys_ota

        try:
            raw = sys_ota.http_get(url, {"User-Agent": "PylotOS-Store/1.0"}, 524288)
        except TypeError:
            raw = sys_ota.http_get(url)
    if isinstance(raw, tuple) and len(raw) >= 2:
        status, raw = raw[0], raw[1]
        if int(status) != 200:
            raise OSError("HTTP {} fetching {}".format(status, url))
    return install_pylot_app_bundle(
        raw,
        board_caps=board_caps,
        expected_sha256=entry.get("bundle_sha256") or None,
        quota_kb=quota_kb,
    )

