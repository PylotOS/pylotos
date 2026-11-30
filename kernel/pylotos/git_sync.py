"""Autonomous on-device GitHub branch Auto-Pull engine (`pylotos.git_sync`).

Fetches updates directly from GitHub REST API v3 over verified TLS
(`sys_ota.http_get`), supports conditional `ETag` (`304 Not Modified`) polling,
private repositories via write-only NVS `gh_token`, local config deep-merge,
and automatic 5s `.bak` crash rollback.
"""

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import binascii
import gc
import time

import sys_ota

from pylotos import app_store
from pylotos.config import cfg
from pylotos.ota import ota_mgr

_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))
_ticks_diff = getattr(time, "ticks_diff", lambda a, b: a - b)

_MAX_PY_BYTES = 131072
_API_BASE = "https://api.github.com"


def _is_slug_char(ch):
    o = ord(ch)
    return (
        (48 <= o <= 57)
        or (65 <= o <= 90)
        or (97 <= o <= 122)
        or ch in (".", "_", "-")
    )


def parse_repo_slug(raw):
    """Normalize `'owner/repo'` or `'https://github.com/owner/repo[.git]'`."""
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith("https://github.com/"):
        s = s[19:]
    elif s.startswith("http://github.com/"):
        s = s[18:]
    elif s.startswith("github.com/"):
        s = s[11:]
    s = s.strip("/")
    parts = [p for p in s.split("/") if p]
    if len(parts) < 2:
        raise ValueError("Repository must be 'owner/repo'")
    owner = parts[0]
    repo = parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        raise ValueError("Invalid GitHub repository slug")
    for seg in (owner, repo):
        for ch in seg:
            if not _is_slug_char(ch):
                raise ValueError("Invalid character in repo slug: " + seg)
    return owner + "/" + repo


def _clean_subpath(raw):
    s = str(raw or "").replace("\\", "/").strip("/")
    segs = [p for p in s.split("/") if p and p != "."]
    for p in segs:
        if p == "..":
            raise ValueError("Invalid '..' in subpath")
    return "/".join(segs)


def _decode_gh_payload(status_body_etag):
    _status, raw_bytes, _etag = status_body_etag
    if isinstance(raw_bytes, bytes):
        text = raw_bytes.decode("utf-8", "ignore")
    else:
        text = str(raw_bytes or "")
    return json.loads(text)


def _extract_sha(raw_bytes):
    text = raw_bytes.decode("utf-8", "ignore").strip() if isinstance(raw_bytes, bytes) else str(raw_bytes or "").strip()
    if text.startswith("{"):
        obj = json.loads(text)
        sha = str(obj.get("sha", "") or "").strip()
    else:
        sha = text
    if len(sha) < 7:
        raise ValueError("Invalid commit SHA from GitHub")
    return sha


def _extract_file_bytes(raw_bytes, content_type_hint=""):
    if isinstance(raw_bytes, str):
        raw_bytes = raw_bytes.encode("utf-8")
    # `Accept: application/vnd.github.raw+json` normally returns raw bytes directly,
    # while fallback endpoints may return base64-encoded JSON content.
    stripped = raw_bytes.lstrip()
    if stripped.startswith(b"{"):
        try:
            obj = json.loads(raw_bytes.decode("utf-8"))
            if isinstance(obj, dict) and obj.get("encoding") == "base64" and "content" in obj:
                b64 = str(obj["content"]).replace("\n", "").replace("\r", "")
                return binascii.a2b_base64(b64)
        except Exception:
            pass
    _ = content_type_hint
    return raw_bytes


def _default_http_get(url, headers=None, max_bytes=65536):
    """Fetch HTTPS URL returning `(status, body_bytes, etag)`."""
    if not str(url or "").startswith("https://"):
        raise ValueError("URL must use https://")
    hdrs = {"User-Agent": "PylotOS-GitSync/1.0"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            hdrs[str(k)] = str(v)

    if hasattr(sys_ota, "http_get"):
        return sys_ota.http_get(url, hdrs, int(max_bytes))

    try:
        import urequests  # type: ignore

        resp = urequests.get(url, headers=hdrs)
        try:
            body = getattr(resp, "content", None)
            if body is None:
                body = str(getattr(resp, "text", "") or "").encode("utf-8")
            if len(body) > int(max_bytes):
                raise ValueError("HTTPS response exceeds max_bytes")
            resp_hdrs = getattr(resp, "headers", None) or {}
            etag = ""
            if isinstance(resp_hdrs, dict):
                etag = resp_hdrs.get("ETag") or resp_hdrs.get("etag") or ""
            return (int(resp.status_code), body, str(etag))
        finally:
            resp.close()
    except ImportError:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(url, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310
                body = resp.read(int(max_bytes) + 1)
                if len(body) > int(max_bytes):
                    raise ValueError("HTTPS response exceeds max_bytes")
                etag = resp.headers.get("ETag") or resp.headers.get("etag") or ""
                return (int(resp.status), body, str(etag))
        except urllib.error.HTTPError as err:
            etag = err.headers.get("ETag") or err.headers.get("etag") or "" if err.headers else ""
            body = err.read() if err.fp else b""
            return (int(err.code), body, str(etag))


class GitSyncManager:
    """Coordinates autonomous on-device GitHub branch polling and safe rollouts."""

    def __init__(self):
        self.busy = False
        self.last_status = "idle"
        self.last_error = ""
        self.last_commit = ""
        self._etag = ""
        self._boot_checked = False
        self._last_check_ms = 0
        self._last_sync_ms = 0

    def get_config_public(self):
        """Return device Git Auto-Pull configuration with secret token masked."""
        return {
            "enabled": bool(cfg.get("git_sync_enabled", False)),
            "repo": str(cfg.get("git_sync_repo", "") or ""),
            "ref": str(cfg.get("git_sync_ref", "main") or "main"),
            "subpath": str(cfg.get("git_sync_subpath", "") or ""),
            "app": str(cfg.get("git_sync_app", "") or ""),
            "interval_s": int(cfg.get("git_sync_interval_s", 300) or 0),
            "on_boot": bool(cfg.get("git_sync_on_boot", True)),
            "merge_cfg": bool(cfg.get("git_sync_merge_cfg", True)),
            "auto_run": bool(cfg.get("git_sync_auto_run", True)),
            "has_token": bool(cfg.get("gh_token", "")),
        }

    def configure(self, params, save=True):
        """Validate and persist Git Auto-Pull settings (protecting write-only `gh_token`)."""
        if not isinstance(params, dict):
            raise ValueError("params must be a dict")
        updates = {}
        reset_cache = False

        if "enabled" in params:
            updates["git_sync_enabled"] = bool(params["enabled"])
        if "repo" in params:
            updates["git_sync_repo"] = parse_repo_slug(params["repo"])
            reset_cache = True
        if "ref" in params:
            ref = str(params["ref"] or "main").strip()
            if not ref or " " in ref:
                raise ValueError("Invalid Git branch/tag ref")
            updates["git_sync_ref"] = ref
            reset_cache = True
        if "subpath" in params:
            updates["git_sync_subpath"] = _clean_subpath(params["subpath"])
            reset_cache = True
        if "app" in params:
            raw_app = str(params["app"] or "").strip()
            updates["git_sync_app"] = app_store.normalize_app_name(raw_app) if raw_app else ""
        if "interval_s" in params:
            iv = int(params["interval_s"] or 0)
            if iv < 0 or iv > 86400:
                raise ValueError("interval_s must be 0 or 30..86400")
            if 0 < iv < 30:
                iv = 30
            updates["git_sync_interval_s"] = iv
        if "on_boot" in params:
            updates["git_sync_on_boot"] = bool(params["on_boot"])
        if "merge_cfg" in params:
            updates["git_sync_merge_cfg"] = bool(params["merge_cfg"])
        if "auto_run" in params:
            updates["git_sync_auto_run"] = bool(params["auto_run"])

        if params.get("clear_token"):
            updates["gh_token"] = ""
            reset_cache = True
        elif "gh_token" in params:
            tok = str(params.get("gh_token") or "").strip()
            if tok:
                updates["gh_token"] = tok
                reset_cache = True

        if updates:
            cfg.update(updates, save=save)
        if reset_cache:
            self._etag = ""
            self._boot_checked = False
        return self.get_config_public()

    def status(self):
        """Return full public Auto-Pull configuration plus live sync state."""
        out = self.get_config_public()
        out["busy"] = self.busy
        out["last_status"] = self.last_status
        out["last_error"] = self.last_error
        out["last_commit"] = self.last_commit
        out["etag_active"] = bool(self._etag)
        out["last_check_ms"] = self._last_check_ms
        out["last_sync_ms"] = self._last_sync_ms
        return out

    def should_poll(self, now_ms, wifi_connected):
        """Return True when an automatic GitHub branch poll should execute."""
        if self.busy or ota_mgr.busy or not wifi_connected:
            return False
        if not bool(cfg.get("git_sync_enabled", False)):
            return False
        if not str(cfg.get("git_sync_repo", "") or "").strip():
            return False
        if bool(cfg.get("git_sync_on_boot", True)) and not self._boot_checked:
            return True
        iv_s = int(cfg.get("git_sync_interval_s", 300) or 0)
        if iv_s < 30 or self._last_check_ms == 0:
            return iv_s >= 30 and self._last_check_ms == 0
        return _ticks_diff(now_ms, self._last_check_ms) >= (iv_s * 1000)

    def _auth_headers(self, accept):
        hdrs = {"Accept": accept}
        tok = str(cfg.get("gh_token", "") or "").strip()
        if tok:
            hdrs["Authorization"] = "Bearer " + tok
        return hdrs

    def _prepare_download(self, force=False, http_get=None):
        fetcher = http_get or _default_http_get
        raw_repo = str(cfg.get("git_sync_repo", "") or "").strip()
        if not raw_repo:
            raise ValueError("git_sync_repo is not configured")
        repo = parse_repo_slug(raw_repo)
        ref = str(cfg.get("git_sync_ref", "main") or "main").strip()
        subpath = _clean_subpath(cfg.get("git_sync_subpath", ""))
        cfg_app = str(cfg.get("git_sync_app", "") or "").strip()

        now = int(_ticks_ms())
        self._last_check_ms = now
        self._boot_checked = True

        # 1. Check commit SHA with conditional ETag (`304` = zero rate-limit quota)
        head_url = "{}/repos/{}/commits/{}".format(_API_BASE, repo, ref)
        head_hdrs = self._auth_headers("application/vnd.github.sha")
        if not force and self._etag:
            head_hdrs["If-None-Match"] = self._etag

        status, body, etag = fetcher(head_url, head_hdrs, 16384)
        if etag:
            self._etag = etag

        if status == 304:
            self.last_status = "not_modified"
            self.last_error = ""
            return {"skipped": True, "updated": False, "reason": "not_modified", "commit": self.last_commit}
        if status != 200:
            raise OSError("GitHub commit check HTTP {}".format(status))

        sha = _extract_sha(body)
        self.last_commit = sha

        # 2. List folder contents at pinned commit SHA
        contents_url = "{}/repos/{}/contents".format(_API_BASE, repo)
        if subpath:
            contents_url = contents_url + "/" + subpath
        contents_url = contents_url + "?ref=" + sha
        c_status, c_body, _ = fetcher(
            contents_url,
            self._auth_headers("application/vnd.github+json"),
            65536,
        )
        if c_status != 200:
            raise OSError("GitHub contents HTTP {}".format(c_status))
        listing = _decode_gh_payload((c_status, c_body, ""))
        if not isinstance(listing, list):
            raise ValueError("Subpath must point to a directory in GitHub repo")

        py_entries = []
        json_entries = {}
        for item in listing:
            if not isinstance(item, dict) or item.get("type") != "file":
                continue
            fname = str(item.get("name", "") or "")
            if not fname or fname.startswith("."):
                continue
            if fname.endswith(".py"):
                py_entries.append(item)
            elif fname.endswith(".json"):
                json_entries[fname.lower()] = item

        if not py_entries:
            raise ValueError("No .py files found in repo subpath")

        if cfg_app:
            app_name = app_store.normalize_app_name(cfg_app)
        elif subpath:
            leaf = subpath.rsplit("/", 1)[-1]
            app_name = app_store.normalize_app_name(leaf)
        elif len(py_entries) == 1:
            app_name = app_store.normalize_app_name(py_entries[0]["name"])
        else:
            non_main = [it["name"] for it in py_entries if it["name"] != "main.py"]
            app_name = app_store.normalize_app_name(non_main[0] if non_main else py_entries[0]["name"])

        if not force:
            meta = app_store.read_app_meta(app_name)
            if isinstance(meta, dict) and meta.get("commit") == sha and meta.get("repo") == repo:
                self.last_status = "up_to_date"
                self.last_error = ""
                return {"skipped": True, "updated": False, "reason": "up_to_date", "commit": sha, "app": app_name}

        # 3. Download each Python file (and optional base config) in bounded chunks
        is_pkg = len(py_entries) > 1 or py_entries[0]["name"] == "main.py"
        downloads = []
        raw_hdrs = self._auth_headers("application/vnd.github.raw+json")
        for item in py_entries:
            fpath = str(item.get("path", "") or item["name"])
            file_url = "{}/repos/{}/contents/{}?ref={}".format(_API_BASE, repo, fpath, sha)
            f_st, f_body, _ = fetcher(file_url, raw_hdrs, _MAX_PY_BYTES)
            if f_st != 200:
                raise OSError("GitHub file fetch failed ({}): HTTP {}".format(item["name"], f_st))
            raw_data = _extract_file_bytes(f_body)
            rel_dst = (app_name + "/" + item["name"]) if is_pkg else (app_name + ".py")
            downloads.append((rel_dst, raw_data))

        cfg_obj = None
        if bool(cfg.get("git_sync_merge_cfg", True)):
            cfg_item = (
                json_entries.get("config.json")
                or json_entries.get("base_config.json")
                or json_entries.get((app_name + ".json").lower())
            )
            if cfg_item is not None:
                cpath = str(cfg_item.get("path", "") or cfg_item["name"])
                c_url = "{}/repos/{}/contents/{}?ref={}".format(_API_BASE, repo, cpath, sha)
                cst, cbody, _ = fetcher(c_url, raw_hdrs, 32768)
                if cst == 200:
                    try:
                        parsed = json.loads(_extract_file_bytes(cbody).decode("utf-8"))
                        if isinstance(parsed, dict):
                            cfg_obj = parsed
                    except Exception:
                        pass

        return {
            "skipped": False,
            "app_name": app_name,
            "sha": sha,
            "repo": repo,
            "ref": ref,
            "subpath": subpath,
            "downloads": downloads,
            "cfg_obj": cfg_obj,
        }

    def _commit_download(self, plan, shell=None):
        app_name = plan["app_name"]
        writer = app_store.AtomicFileWriter()
        for rel_dst, raw_data in plan["downloads"]:
            writer.begin(rel_dst, make_backup=True)
            writer.write(raw_data)
            writer.finish()

        app_store.write_app_meta(
            app_name,
            {
                "source": "device_git_pull",
                "repo": plan["repo"],
                "ref": plan["ref"],
                "commit": plan["sha"],
                "subpath": plan["subpath"],
            },
        )
        if plan["cfg_obj"] is not None:
            app_store.update_app_config(app_name, plan["cfg_obj"], mode="merge")

        if shell is not None and hasattr(shell, "_screens") and "apps" in shell._screens:
            shell._screens["apps"].refresh()

        self._last_sync_ms = int(_ticks_ms())
        self.last_status = "updated"
        self.last_error = ""
        app_store.log_buf.append(
            "[GIT SYNC] {} updated {}@{}".format(app_name, plan["repo"], plan["sha"][:7]),
            "info",
        )

    def sync_now(self, force=False, shell=None, http_get=None):
        """Synchronously check GitHub branch and deploy + restart if commit changed."""
        if self.busy:
            raise RuntimeError("Git sync already in progress")
        self.busy = True
        self.last_status = "syncing"
        self.last_error = ""
        try:
            gc.collect()
            plan = self._prepare_download(force=force, http_get=http_get)
            if plan.get("skipped"):
                return plan
            self._commit_download(plan, shell=shell)
            started = False
            if bool(cfg.get("git_sync_auto_run", True)) and shell is not None:
                shell.start_app(plan["app_name"], rollback_guard_ms=5000)
                started = True
            return {
                "ok": True,
                "updated": True,
                "app": plan["app_name"],
                "commit": plan["sha"],
                "started": started,
            }
        except Exception as exc:
            self.last_status = "error"
            self.last_error = str(exc)
            app_store.log_buf.append("[GIT SYNC] error: " + str(exc), "warn")
            raise
        finally:
            self.busy = False

    async def sync_async(self, force=False, shell=None, http_get=None):
        """Asynchronously pull GitHub updates, stop active app, commit, and start with 5s rollback guard."""
        if self.busy:
            raise RuntimeError("Git sync already in progress")
        self.busy = True
        self.last_status = "syncing"
        self.last_error = ""
        try:
            gc.collect()
            plan = self._prepare_download(force=force, http_get=http_get)
            if plan.get("skipped"):
                return plan

            app_name = plan["app_name"]
            if (
                shell is not None
                and hasattr(shell, "stop_app")
                and getattr(shell, "app_running", False)
            ):
                apps_scr = shell._screens.get("apps") if hasattr(shell, "_screens") else None
                if apps_scr is not None and apps_scr.active_app == app_name:
                    await shell.stop_app()

            self._commit_download(plan, shell=shell)
            started = False
            if bool(cfg.get("git_sync_auto_run", True)) and shell is not None and hasattr(shell, "start_app_async"):
                await shell.start_app_async(app_name, rollback_guard_ms=5000)
                started = True
            return {
                "ok": True,
                "updated": True,
                "app": app_name,
                "commit": plan["sha"],
                "started": started,
            }
        except Exception as exc:
            self.last_status = "error"
            self.last_error = str(exc)
            app_store.log_buf.append("[GIT SYNC] error: " + str(exc), "warn")
            raise
        finally:
            self.busy = False


git_sync = GitSyncManager()
