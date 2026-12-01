"""Atomic `/apps` storage, `.bak` rollback, provenance meta, and log ring buffer (`pylotos.app_store`).

Designed for 100% MicroPython + LittleFS compatibility (zero `os.path` / `os.makedirs`,
bounded `2 KiB` streaming chunks, and configurable root path for host unit tests).
"""

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import binascii
import hashlib
import os
import time

_APPS_ROOT = "/apps"
_BAK_DIR = ".bak"
_META_DIR = ".meta"
_TMP_UPLOAD = ".tmp_upload"
_TMP_CFG = ".tmp_cfg"
_STAT_DIR_BIT = 0x4000
_CHUNK_COPY = 2048

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))


def get_root():
    """Return active `/apps` root directory path."""
    return _APPS_ROOT


def set_root(path):
    """Override `/apps` root directory (primarily for host unit tests)."""
    global _APPS_ROOT
    clean = str(path or "/apps").replace("\\", "/").rstrip("/")
    _APPS_ROOT = clean or "/"


def _join(base, *parts):
    out = str(base).replace("\\", "/").rstrip("/")
    for part in parts:
        p = str(part or "").strip("/\\")
        if p:
            if out == "/":
                out = "/" + p
            else:
                out = out + "/" + p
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
    if st is None or (st[0] & _STAT_DIR_BIT) != 0:
        return 0
    return int(st[6])


def _ensure_dir(path):
    if not path or _is_dir(path):
        return
    # Build segments iteratively so MicroPython without os.makedirs works reliably
    norm = str(path).replace("\\", "/")
    prefix = "/" if norm.startswith("/") else ""
    segs = [s for s in norm.split("/") if s]
    cur = prefix
    # Handle Windows drive prefix ("C:") in host tests
    if not prefix and segs and len(segs[0]) == 2 and segs[0][1] == ":":
        cur = segs[0]
        segs = segs[1:]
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
    parent = dst_path.rsplit("/", 1)[0]
    _ensure_dir(parent)
    tmp_path = dst_path + ".tmp"
    with open(src_path, "rb") as fin:
        with open(tmp_path, "wb") as fout:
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
    if not seg or seg in (".", "..") or seg.startswith("."):
        return False
    if len(seg) > 64:
        return False
    for ch in seg:
        o = ord(ch)
        if o < 32 or ch in ("/", "\\", ":", "*", "?", '"', "<", ">", "|"):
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
    segs = [s for s in raw.split("/") if s != ""]
    if not segs or len(segs) > 2:
        raise ValueError("App path must be <file> or <pkg>/<file>")
    for seg in segs:
        if not _is_valid_segment(seg):
            raise ValueError("Forbidden path segment: " + seg)
    clean_rel = "/".join(segs)
    return (clean_rel, _join(_APPS_ROOT, clean_rel))


def _is_app_name_char(ch):
    o = ord(ch)
    return (48 <= o <= 57) or (65 <= o <= 90) or (97 <= o <= 122) or ch in ("_", "-")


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
        if not _is_app_name_char(ch):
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
    if is_pkg:
        rel = app_name + "/config.json"
    else:
        rel = app_name + ".json"
    return (rel, _join(_APPS_ROOT, rel))


def app_name_from_path(rel_or_abs):
    """Infer normalized app name from a `/apps/<name>.py`, `<pkg>/...`, or arbitrary path."""
    s = str(rel_or_abs or "").strip().replace("\\", "/")
    root_prefix = _APPS_ROOT.replace("\\", "/").rstrip("/") + "/"
    if s.startswith(root_prefix):
        s = s[len(root_prefix):]
    elif s.startswith("/apps/"):
        s = s[6:]
    elif "/" in s:
        s = s.rsplit("/", 1)[-1]
    s = s.lstrip("/")
    if "/" in s:
        pkg = s.split("/", 1)[0]
        return normalize_app_name(pkg)
    return normalize_app_name(s)


def deep_merge(base, patch):
    """Recursively merge dict `patch` onto `base`, returning a new dict."""
    out = dict(base) if isinstance(base, dict) else {}
    if not isinstance(patch, dict):
        return out
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        elif isinstance(v, dict):
            out[k] = deep_merge({}, v)
        else:
            out[k] = v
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
        parent = dst_path.rsplit("/", 1)[0]
        _ensure_dir(parent)
        self._clean_rel = clean_rel
        self._dst_path = dst_path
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
            delta = max(0, next_size - self._existing_size)
            check_quota(delta, quota_kb=self._quota_kb)
        self._fp.write(chunk)
        self._hash.update(chunk)
        self._size = next_size
        return self._size

    def finish(self):
        if self._fp is None:
            raise OSError("No active app upload")
        fp = self._fp
        self._fp = None
        try:
            fp.close()
        except Exception:
            pass

        digest = binascii.hexlify(self._hash.digest()).decode("utf-8").lower()
        if self._expected_sha and digest != self._expected_sha:
            self._remove_tmp()
            raise ValueError("SHA-256 mismatch on uploaded file")

        backed_up = False
        if self._make_backup and self._clean_rel.endswith(".py") and _exists(self._dst_path):
            bak_path = _join(_APPS_ROOT, _BAK_DIR, self._clean_rel)
            _copy_file(self._dst_path, bak_path)
            backed_up = True

        _atomic_replace(self._tmp_path, self._dst_path)
        return {
            "path": self._clean_rel,
            "size": self._size,
            "sha256": digest,
            "backed_up": backed_up,
        }

    def _remove_tmp(self):
        if self._tmp_path and _exists(self._tmp_path):
            try:
                os.remove(self._tmp_path)
            except Exception:
                pass

    def abort(self):
        if self._fp is not None:
            try:
                self._fp.close()
            except Exception:
                pass
            self._fp = None
        self._remove_tmp()


def has_backup(name):
    """Return True if a `.bak` backup exists for app `name`."""
    try:
        _app_name, entry_rel, _entry_abs, _is_pkg = app_entry_info(name)
        return _exists(_join(_APPS_ROOT, _BAK_DIR, entry_rel))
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


def read_app_config(name):
    """Load JSON dict from `/apps/<name>.json` (or package `config.json`)."""
    try:
        _rel, cfg_abs = app_config_info(name)
    except ValueError:
        return {}
    if not _exists(cfg_abs) or _is_dir(cfg_abs):
        return {}
    try:
        with open(cfg_abs, "r") as fp:
            data = json.loads(fp.read())
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write_app_config(name, data):
    """Atomically write JSON dict `data` to `/apps/<name>.json`."""
    if not isinstance(data, dict):
        raise ValueError("App config must be a JSON object")
    _rel, cfg_abs = app_config_info(name)
    _ensure_dir(_APPS_ROOT)
    _ensure_dir(cfg_abs.rsplit("/", 1)[0])
    tmp_path = _join(_APPS_ROOT, _TMP_CFG)
    payload = json.dumps(data)
    with open(tmp_path, "w") as fp:
        fp.write(payload)
    _atomic_replace(tmp_path, cfg_abs)
    return data


def update_app_config(name, patch, mode="merge"):
    """Update app config in `merge` (recursive deep-merge) or `replace` mode."""
    if not isinstance(patch, dict):
        raise ValueError("config must be a JSON object")
    m = str(mode or "merge").lower()
    if m not in ("merge", "replace"):
        raise ValueError("mode must be 'merge' or 'replace'")
    if m == "replace":
        merged = dict(patch)
    else:
        existing = read_app_config(name)
        merged = deep_merge(existing, patch)
    return write_app_config(name, merged)


def read_app_meta(name):
    """Read provenance metadata (`repo`, `ref`, `commit`, etc.) for `name`."""
    try:
        app_name = normalize_app_name(name)
    except ValueError:
        return None
    mpath = _join(_APPS_ROOT, _META_DIR, app_name + ".json")
    if not _exists(mpath):
        return None
    try:
        with open(mpath, "r") as fp:
            data = json.loads(fp.read())
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def write_app_meta(name, meta):
    """Atomically store provenance metadata (`repo`, `ref`, `commit`) for `name`."""
    if not isinstance(meta, dict):
        return None
    app_name = normalize_app_name(name)
    _ensure_dir(_join(_APPS_ROOT, _META_DIR))
    clean = dict(meta)
    clean["updated_ms"] = int(_ticks_ms())
    mpath = _join(_APPS_ROOT, _META_DIR, app_name + ".json")
    tmp_path = _join(_APPS_ROOT, _TMP_CFG)
    with open(tmp_path, "w") as fp:
        fp.write(json.dumps(clean))
    _atomic_replace(tmp_path, mpath)
    return clean


def read_file_bytes(rel_path):
    """Read raw file bytes + `(sha256, size)` for a validated `/apps` relative path."""
    clean_rel, abs_path = resolve_apps_path(rel_path)
    if not _exists(abs_path) or _is_dir(abs_path):
        raise OSError("File not found: " + clean_rel)
    h = hashlib.sha256()
    out = bytearray()
    with open(abs_path, "rb") as fp:
        while True:
            chunk = fp.read(_CHUNK_COPY)
            if not chunk:
                break
            h.update(chunk)
            out.extend(chunk)
    digest = binascii.hexlify(h.digest()).decode("utf-8").lower()
    return (clean_rel, bytes(out), digest)


def delete_app(name, include_config=False):
    """Delete an app (single `.py` or package dir), its `.bak`/`.meta`, and optionally `.json`."""
    app_name = normalize_app_name(name)
    pkg_dir = _join(_APPS_ROOT, app_name)
    py_file = _join(_APPS_ROOT, app_name + ".py")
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

    for extra in (
        _join(_APPS_ROOT, _BAK_DIR, app_name + ".py"),
        _join(_APPS_ROOT, _BAK_DIR, app_name),
        _join(_APPS_ROOT, _META_DIR, app_name + ".json"),
    ):
        if _exists(extra):
            try:
                _remove_tree(extra)
            except Exception:
                pass

    return existed


def vfs_stats():
    """Return LittleFS capacity telemetry `{total_kb, free_kb, used_kb}`."""
    if not hasattr(os, "statvfs"):
        return {"total_kb": 0, "free_kb": 0, "used_kb": 0}
    target = _APPS_ROOT if _exists(_APPS_ROOT) else "/"
    try:
        try:
            st = os.statvfs(target)
        except OSError:
            if target == "/":
                raise
            st = os.statvfs("/")
        bsize = int(st[0])
        total_kb = (bsize * int(st[2])) // 1024
        free_kb = (bsize * int(st[3])) // 1024
        used_kb = max(0, total_kb - free_kb)
        return {"total_kb": total_kb, "free_kb": free_kb, "used_kb": used_kb}
    except Exception:
        return {"total_kb": 0, "free_kb": 0, "used_kb": 0}


def list_apps(active_app=None, boot_app="", boot_mode="launcher"):
    """Return complete `/apps` inventory with config/backup/provenance flags and storage stats."""
    apps = []
    if _is_dir(_APPS_ROOT):
        try:
            entries = sorted(os.listdir(_APPS_ROOT))
        except Exception:
            entries = []
    else:
        entries = []

    seen = set()
    auto_target = boot_app if boot_mode == "app" else ""

    for item in entries:
        if item.startswith("."):
            continue
        full = _join(_APPS_ROOT, item)
        if _is_dir(full):
            main_py = _join(full, "main.py")
            if not _exists(main_py):
                continue
            try:
                app_name = normalize_app_name(item)
            except ValueError:
                continue
            if app_name in seen:
                continue
            seen.add(app_name)
            pkg_files = sorted(f for f in os.listdir(full) if not f.startswith("."))
            cfg_rel = app_name + "/config.json"
            cfg_abs = _join(full, "config.json")
            has_cfg = _exists(cfg_abs)
            apps.append({
                "name": app_name,
                "entry": app_name + "/main.py",
                "is_package": True,
                "size": _file_size(main_py),
                "config_path": cfg_rel,
                "has_config": has_cfg,
                "config_size": _file_size(cfg_abs) if has_cfg else 0,
                "has_backup": _exists(_join(_APPS_ROOT, _BAK_DIR, app_name, "main.py")),
                "running": active_app == app_name,
                "autostart": auto_target == app_name,
                "meta": read_app_meta(app_name),
                "files": pkg_files,
            })
        elif item.endswith(".py"):
            try:
                app_name = normalize_app_name(item)
            except ValueError:
                continue
            if app_name in seen:
                continue
            seen.add(app_name)
            cfg_rel = app_name + ".json"
            cfg_abs = _join(_APPS_ROOT, cfg_rel)
            has_cfg = _exists(cfg_abs)
            apps.append({
                "name": app_name,
                "entry": item,
                "is_package": False,
                "size": _file_size(full),
                "config_path": cfg_rel,
                "has_config": has_cfg,
                "config_size": _file_size(cfg_abs) if has_cfg else 0,
                "has_backup": _exists(_join(_APPS_ROOT, _BAK_DIR, item)),
                "running": active_app == app_name,
                "autostart": auto_target == app_name,
                "meta": read_app_meta(app_name),
                "files": [item],
            })

    return {
        "apps": apps,
        "storage": vfs_stats(),
    }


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
        self._lines = []
        self._bytes = 0

    def append(self, text, level="stdout"):
        raw = str(text if text is not None else "")
        norm = raw.replace("\r\n", "\n").replace("\r", "\n")
        parts = norm.split("\n")
        if len(parts) > 1 and parts[-1] == "":
            parts.pop()
        for line in parts:
            self._seq += 1
            if len(line) > 512:
                line = line[:509] + "..."
            entry = {"seq": self._seq, "level": level, "text": line}
            cost = len(line) + 16
            self._lines.append(entry)
            self._bytes += cost
            while (self._bytes > self.max_bytes or len(self._lines) > self.max_lines) and len(self._lines) > 1:
                dropped = self._lines.pop(0)
                self._bytes = max(0, self._bytes - (len(dropped["text"]) + 16))

    def read_since(self, since_seq=0):
        s = int(since_seq or 0)
        lines = [item for item in self._lines if item["seq"] > s]
        return {"seq": self._seq, "lines": lines}


log_buf = AppLogBuffer()


# --- `/apps` Storage Quota & App Store Catalog (`apps-index.json` / `.pylot-app`) ---


def _dir_size_bytes(path):
    if not _exists(path):
        return 0
    if not _is_dir(path):
        return _file_size(path)
    total = 0
    try:
        names = os.listdir(path)
    except Exception:
        return 0
    for name in names:
        total += _dir_size_bytes(_join(path, name))
    return total


def apps_usage_bytes():
    """Return total byte footprint currently occupied under `/apps`."""
    return _dir_size_bytes(_APPS_ROOT)


def check_quota(extra_bytes=0, quota_kb=0):
    """Enforce optional `/apps` storage quota (`quota_kb > 0`), raising ValueError if exceeded."""
    qkb = int(quota_kb or 0)
    if qkb <= 0:
        return True
    used = apps_usage_bytes()
    limit = qkb * 1024
    if (used + int(extra_bytes or 0)) > limit:
        raise ValueError(
            "App storage quota exceeded ({} + {} B > {} KiB)".format(used, int(extra_bytes or 0), qkb)
        )
    return True


def _board_caps_set(board_caps=None):
    if board_caps is not None:
        return {str(c).strip().lower() for c in board_caps if str(c).strip()}
    try:
        import hal

        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        return {str(c).strip().lower() for c in (binfo.get("caps") or [])}
    except Exception:
        return set()


def _board_chip(chip=None):
    if chip is not None:
        return str(chip).strip().lower()
    try:
        import hal

        binfo = hal.board_info() if hasattr(hal, "board_info") else {}
        return str(binfo.get("chip", "") or "").strip().lower()
    except Exception:
        return ""


def verify_catalog_signature(index_doc):
    """Verify optional ECDSA-P256 `signature` on an `apps-index.json` catalog via `sys_ota`."""
    if not isinstance(index_doc, dict):
        return False
    sig = str(index_doc.get("signature", "") or "").strip().lower()
    if not sig:
        return True
    payload = dict(index_doc)
    payload.pop("signature", None)
    # Canonical deterministic JSON digest (sorted keys)
    keys = sorted(payload.keys())
    canon = "{" + ",".join(json.dumps(k) + ":" + json.dumps(payload[k]) for k in keys) + "}"
    digest = binascii.hexlify(hashlib.sha256(canon.encode("utf-8")).digest()).decode("utf-8")
    try:
        import sys_ota

        if hasattr(sys_ota, "verify_ecdsa"):
            return bool(sys_ota.verify_ecdsa(digest, sig))
    except Exception:
        return False
    return False


def filter_catalog(index_doc, board_caps=None, chip=None, only_compatible=False):
    """Filter an `apps-index.json` catalog against active board `HAL_CAP_*` capabilities & chip."""
    if not isinstance(index_doc, dict) or not isinstance(index_doc.get("apps"), list):
        raise ValueError("Invalid apps-index.json catalog schema")
    caps = _board_caps_set(board_caps)
    cur_chip = _board_chip(chip)
    installed_map = {}
    for it in list_apps().get("apps", []):
        installed_map[it["name"]] = (it.get("meta") or {}).get("version", "")

    entries = []
    for raw in index_doc["apps"]:
        if not isinstance(raw, dict):
            continue
        try:
            aid = normalize_app_name(raw.get("id") or raw.get("name") or "")
        except ValueError:
            continue
        req_caps = [str(c).strip().lower() for c in (raw.get("requires_caps") or []) if str(c).strip()]
        missing = [c for c in req_caps if c not in caps]
        chips = [str(c).strip().lower() for c in (raw.get("chips") or []) if str(c).strip()]
        chip_ok = (not chips) or (not cur_chip) or (cur_chip in chips)
        compat = (not missing) and chip_ok
        if only_compatible and not compat:
            continue
        inst_ver = installed_map.get(aid, "")
        cat_ver = str(raw.get("version", "0.1.0") or "0.1.0")
        entries.append(
            {
                "id": aid,
                "name": str(raw.get("name", aid) or aid),
                "version": cat_ver,
                "type": str(raw.get("type", "app") or "app").lower(),
                "description": str(raw.get("description", "") or ""),
                "author": str(raw.get("author", "") or ""),
                "requires_caps": req_caps,
                "missing_caps": missing,
                "chips": chips,
                "compatible": compat,
                "installed": aid in installed_map,
                "installed_version": inst_ver,
                "update_available": (aid in installed_map) and bool(inst_ver) and (inst_ver != cat_ver),
                "bundle_url": str(raw.get("bundle_url", "") or ""),
                "bundle_sha256": str(raw.get("bundle_sha256", "") or "").lower(),
                "bundle_sig": str(raw.get("bundle_sig", "") or "").lower(),
            }
        )
    return {
        "schema_version": int(index_doc.get("schema_version", 1) or 1),
        "catalog_name": str(index_doc.get("name", "PylotOS App Store") or "PylotOS App Store"),
        "apps": entries,
    }


def install_pylot_app_bundle(raw_bytes, board_caps=None, expected_sha256=None, quota_kb=0):
    """Validate and atomically install a `.pylot-app` (`pylot-app-v1`) JSON bundle into `/apps/<id>/`."""
    if isinstance(raw_bytes, str):
        raw = raw_bytes.encode("utf-8")
    else:
        raw = bytes(raw_bytes)
    bundle_sha = binascii.hexlify(hashlib.sha256(raw).digest()).decode("utf-8").lower()
    exp = str(expected_sha256 or "").strip().lower()
    if exp and bundle_sha != exp:
        raise ValueError("Bundle SHA-256 mismatch")

    try:
        doc = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ValueError("Invalid .pylot-app JSON bundle: " + str(exc)) from exc
    if not isinstance(doc, dict) or doc.get("format") != "pylot-app-v1":
        raise ValueError("Unsupported bundle format (expected 'pylot-app-v1')")

    app_id = normalize_app_name(doc.get("id") or "")
    caps = _board_caps_set(board_caps)
    req_caps = [str(c).strip().lower() for c in (doc.get("requires_caps") or []) if str(c).strip()]
    missing = [c for c in req_caps if c not in caps]
    if missing:
        raise ValueError("Board missing required capabilities: " + ", ".join(missing))

    files = doc.get("files")
    if not isinstance(files, dict) or not files:
        raise ValueError("Bundle contains no files")

    decoded_files = []
    total_bytes = 0
    for rel_name, fspec in files.items():
        if "/" in str(rel_name) or "\\" in str(rel_name) or not _is_valid_segment(str(rel_name)):
            raise ValueError("Invalid bundle filename: " + str(rel_name))
        if isinstance(fspec, dict):
            b64_s = fspec.get("content_b64")
            if b64_s is not None:
                fdata = binascii.a2b_base64(str(b64_s).encode("utf-8"))
            else:
                fdata = str(fspec.get("content", "")).encode("utf-8")
            fsha = str(fspec.get("sha256", "") or "").strip().lower()
        else:
            fdata = str(fspec).encode("utf-8")
            fsha = ""
        actual_sha = binascii.hexlify(hashlib.sha256(fdata).digest()).decode("utf-8").lower()
        if fsha and actual_sha != fsha:
            raise ValueError("File SHA-256 mismatch for " + str(rel_name))
        total_bytes += len(fdata)
        decoded_files.append((str(rel_name), fdata, actual_sha))

    check_quota(total_bytes, quota_kb=quota_kb)

    written = []
    for rel_name, fdata, fsha in decoded_files:
        w = AtomicFileWriter()
        w.begin(app_id + "/" + rel_name, expected_sha256=fsha, make_backup=True, quota_kb=quota_kb)
        w.write(fdata)
        written.append(w.finish())

    # Write manifest.json automatically if bundle declares a service and didn't include one
    has_manifest = any(r[0] == "manifest.json" for r in decoded_files)
    if not has_manifest:
        manifest_obj = {
            "id": app_id,
            "name": str(doc.get("name", app_id) or app_id),
            "version": str(doc.get("version", "0.1.0") or "0.1.0"),
            "type": str(doc.get("type", "app") or "app").lower(),
            "entry": str(doc.get("entry", "main.py") or "main.py"),
            "on_boot": bool(doc.get("on_boot", False)),
            "delay_s": float(doc.get("delay_s", 0) or 0),
            "max_heap_kb": int(doc.get("max_heap_kb", 0) or 0),
            "requires_caps": req_caps,
        }
        w = AtomicFileWriter()
        w.begin(app_id + "/manifest.json", make_backup=False, quota_kb=quota_kb)
        w.write(json.dumps(manifest_obj).encode("utf-8"))
        w.finish()

    meta = {
        "source": "app_store",
        "version": str(doc.get("version", "0.1.0") or "0.1.0"),
        "type": str(doc.get("type", "app") or "app").lower(),
        "bundle_sha256": bundle_sha,
    }
    write_app_meta(app_id, meta)
    return {
        "ok": True,
        "app": app_id,
        "version": meta["version"],
        "type": meta["type"],
        "files": [x["path"] for x in written],
        "size": total_bytes,
        "bundle_sha256": bundle_sha,
    }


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
            "App '{}' incompatible (missing caps: {})".format(
                clean_id, ", ".join(entry["missing_caps"]) or "chip"
            )
        )
    url = entry.get("bundle_url", "")
    if not url:
        raise ValueError("Catalog entry missing bundle_url")
    if callable(fetch_fn):
        raw = fetch_fn(url)
    else:
        import sys_ota

        raw = sys_ota.http_get(url)
    return install_pylot_app_bundle(
        raw,
        board_caps=board_caps,
        expected_sha256=entry.get("bundle_sha256") or None,
        quota_kb=quota_kb,
    )

