"""Autonomous on-device GitHub branch Auto-Pull engine (`pylotos.git_sync`).

Fetches updates directly from GitHub REST API v3 over verified TLS
(`sys_ota.http_get`), supports conditional `ETag` (`304 Not Modified`) polling,
private repositories via write-only NVS `gh_token`, local config deep-merge,
and automatic 5s `.bak` crash rollback.
"""

import gc

import sys_ota

from pylotos import app_store
from pylotos._compat import binascii, json, ticks_diff, ticks_ms
from pylotos.config import cfg
from pylotos.ota import ota_mgr

_MAX_PY_BYTES = 131072
_API_BASE = "https://api.github.com/repos/"


def parse_repo_slug(raw):
    """Normalize `'owner/repo'` or `'https://github.com/owner/repo[.git]'`."""
    s = str(raw or "").strip()
    if not s:
        return ""
    for pfx in ("https://github.com/", "http://github.com/", "github.com/"):
        if s.startswith(pfx):
            s = s[len(pfx) :]
            break
    parts = []
    for p in s.strip("/").split("/"):
        if p:
            parts.append(p)
    if len(parts) < 2:
        raise ValueError("Repository must be 'owner/repo'")
    owner, repo = parts[0], parts[1][:-4] if parts[1].endswith(".git") else parts[1]
    if not owner or not repo:
        raise ValueError("Invalid GitHub repository slug")
    for seg in (owner, repo):
        for ch in seg:
            o = ord(ch)
            if not ((48 <= o <= 57) or (65 <= o <= 90) or (97 <= o <= 122) or ch in "._-"):
                raise ValueError("Invalid character in repo slug: " + seg)
    return owner + "/" + repo


def _clean_subpath(raw):
    segs = []
    for p in str(raw or "").replace("\\", "/").strip("/").split("/"):
        if not p or p == ".":
            continue
        if p == "..":
            raise ValueError("Invalid '..' in subpath")
        segs.append(p)
    return "/".join(segs)


def _extract_file_bytes(raw_bytes):
    if isinstance(raw_bytes, str):
        raw_bytes = raw_bytes.encode("utf-8")
    if raw_bytes.lstrip().startswith(b"{"):
        try:
            obj = json.loads(raw_bytes.decode("utf-8"))
            if isinstance(obj, dict) and obj.get("encoding") == "base64" and "content" in obj:
                return binascii.a2b_base64(str(obj["content"]).replace("\n", "").replace("\r", ""))
        except Exception:
            pass
    return raw_bytes


def _default_http_get(url, headers=None, max_bytes=65536):
    """Fetch HTTPS URL returning `(status, body_bytes, etag)`."""
    if not str(url or "").startswith("https://"):
        raise ValueError("URL must use https://")
    hdrs = {"User-Agent": "PylotOS-GitSync/1.0"}
    if isinstance(headers, dict):
        for k, v in headers.items():
            hdrs[str(k)] = str(v)
    lim = int(max_bytes)
    if hasattr(sys_ota, "http_get"):
        return sys_ota.http_get(url, hdrs, lim)
    try:
        import urequests  # type: ignore

        resp = urequests.get(url, headers=hdrs)
        try:
            body = getattr(resp, "content", None)
            if body is None:
                body = str(getattr(resp, "text", "") or "").encode("utf-8")
            if len(body) > lim:
                raise ValueError("HTTPS response exceeds max_bytes")
            rh = getattr(resp, "headers", None) or {}
            return (int(resp.status_code), body, str((rh.get("ETag") or rh.get("etag") or "") if isinstance(rh, dict) else ""))
        finally:
            resp.close()
    except ImportError:
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=hdrs), timeout=15) as resp:  # nosec B310
                body = resp.read(lim + 1)
                if len(body) > lim:
                    raise ValueError("HTTPS response exceeds max_bytes")
                return (int(resp.status), body, str(resp.headers.get("ETag") or resp.headers.get("etag") or ""))
        except urllib.error.HTTPError as err:
            rh = err.headers
            return (int(err.code), err.read() if err.fp else b"", str((rh.get("ETag") or rh.get("etag") or "") if rh else ""))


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

    def effective_ref(self):
        """Resolve Git Auto-Pull ref: `app_branch` -> explicit `git_sync_ref` -> `ota_branch`/`ota_channel`."""
        ab = str(cfg.get("app_branch", "") or "").strip()
        if ab:
            return ab
        explicit = str(cfg.get("git_sync_ref", "main") or "main").strip()
        if explicit and explicit != "main":
            return explicit
        ch = str(cfg.get("ota_channel", "stable") or "stable").strip().lower()
        br = str(cfg.get("ota_branch", "") or "").strip()
        if ch == "custom" and br:
            return br
        if ch in ("stable", "beta", "devel"):
            return ch
        return "devel" if ch == "dev" else explicit

    def get_config_public(self):
        """Return device Git Auto-Pull configuration with secret token masked."""
        return {
            "enabled": bool(cfg.get("git_sync_enabled", False)),
            "repo": str(cfg.get("git_sync_repo", "") or ""),
            "ref": str(cfg.get("git_sync_ref", "main") or "main"),
            "effective_ref": self.effective_ref(),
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
        updates, reset_cache = {}, False

        for bk in ("enabled", "on_boot", "merge_cfg", "auto_run"):
            if bk in params:
                updates["git_sync_" + bk] = bool(params[bk])
        if "repo" in params:
            updates["git_sync_repo"], reset_cache = parse_repo_slug(params["repo"]), True
        if "ref" in params:
            ref = str(params["ref"] or "main").strip()
            if not ref or " " in ref:
                raise ValueError("Invalid Git branch/tag ref")
            updates["git_sync_ref"], reset_cache = ref, True
        if "subpath" in params:
            updates["git_sync_subpath"], reset_cache = _clean_subpath(params["subpath"]), True
        if "app" in params:
            raw_app = str(params["app"] or "").strip()
            updates["git_sync_app"] = app_store.normalize_app_name(raw_app) if raw_app else ""
        if "interval_s" in params:
            iv = int(params["interval_s"] or 0)
            if iv < 0 or iv > 86400:
                raise ValueError("interval_s must be 0 or 30..86400")
            updates["git_sync_interval_s"] = 30 if 0 < iv < 30 else iv
        if params.get("clear_token"):
            updates["gh_token"], reset_cache = "", True
        elif "gh_token" in params:
            tok = str(params.get("gh_token") or "").strip()
            if tok:
                updates["gh_token"], reset_cache = tok, True

        if updates:
            cfg.update(updates, save=save)
        if reset_cache:
            self._etag, self._boot_checked = "", False
        return self.get_config_public()

    def status(self):
        """Return full public Auto-Pull configuration plus live sync state."""
        out = self.get_config_public()
        out.update({
            "busy": self.busy, "last_status": self.last_status, "last_error": self.last_error,
            "last_commit": self.last_commit, "etag_active": bool(self._etag),
            "last_check_ms": self._last_check_ms, "last_sync_ms": self._last_sync_ms,
        })
        return out

    def should_poll(self, now_ms, wifi_connected):
        """Return True when an automatic GitHub branch poll should execute."""
        if (
            self.busy or ota_mgr.busy or not wifi_connected
            or not cfg.get("git_sync_enabled", False)
            or not str(cfg.get("git_sync_repo", "") or "").strip()
        ):
            return False
        if cfg.get("git_sync_on_boot", True) and not self._boot_checked:
            return True
        iv_s = int(cfg.get("git_sync_interval_s", 300) or 0)
        return iv_s >= 30 and (self._last_check_ms == 0 or ticks_diff(now_ms, self._last_check_ms) >= (iv_s * 1000))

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
        ref = self.effective_ref()
        subpath = _clean_subpath(cfg.get("git_sync_subpath", ""))
        cfg_app = str(cfg.get("git_sync_app", "") or "").strip()
        base = _API_BASE + repo + "/"

        self._last_check_ms, self._boot_checked = int(ticks_ms()), True

        head_hdrs = self._auth_headers("application/vnd.github.sha")
        if not force and self._etag:
            head_hdrs["If-None-Match"] = self._etag

        status, body, etag = fetcher(base + "commits/" + ref, head_hdrs, 16384)
        if etag:
            self._etag = etag
        if status == 304:
            self.last_status, self.last_error = "not_modified", ""
            return {"skipped": True, "updated": False, "reason": "not_modified", "commit": self.last_commit}
        if status != 200:
            raise OSError("GitHub commit check HTTP {}".format(status))

        text = (body.decode("utf-8", "ignore") if isinstance(body, bytes) else str(body or "")).strip()
        sha = str(json.loads(text).get("sha", "") or "").strip() if text.startswith("{") else text
        if len(sha) < 7:
            raise ValueError("Invalid commit SHA from GitHub")
        self.last_commit = sha

        tail = ("contents/" + subpath if subpath else "contents") + "?ref=" + sha
        c_status, c_body, _ = fetcher(base + tail, self._auth_headers("application/vnd.github+json"), 65536)
        if c_status != 200:
            raise OSError("GitHub contents HTTP {}".format(c_status))
        listing = json.loads(c_body.decode("utf-8", "ignore") if isinstance(c_body, bytes) else str(c_body or ""))
        if not isinstance(listing, list):
            raise ValueError("Subpath must point to a directory in GitHub repo")

        py_entries, json_entries = [], {}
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
            chosen = cfg_app
        elif subpath:
            chosen = subpath.rsplit("/", 1)[-1]
        else:
            chosen = py_entries[0]["name"]
            for it in py_entries:
                if it["name"] != "main.py":
                    chosen = it["name"]
                    break
        app_name = app_store.normalize_app_name(chosen)

        if not force:
            meta = app_store.read_app_meta(app_name)
            if isinstance(meta, dict) and meta.get("commit") == sha and meta.get("repo") == repo:
                self.last_status, self.last_error = "up_to_date", ""
                return {"skipped": True, "updated": False, "reason": "up_to_date", "commit": sha, "app": app_name}

        is_pkg = len(py_entries) > 1 or py_entries[0]["name"] == "main.py"
        downloads, raw_hdrs = [], self._auth_headers("application/vnd.github.raw+json")
        for item in py_entries:
            fpath = str(item.get("path", "") or item["name"])
            f_st, f_body, _ = fetcher(base + "contents/{}?ref={}".format(fpath, sha), raw_hdrs, _MAX_PY_BYTES)
            if f_st != 200:
                raise OSError("GitHub file fetch failed ({}): HTTP {}".format(item["name"], f_st))
            downloads.append(((app_name + "/" + item["name"]) if is_pkg else (app_name + ".py"), _extract_file_bytes(f_body)))

        cfg_obj = None
        if cfg.get("git_sync_merge_cfg", True):
            cfg_item = json_entries.get("config.json") or json_entries.get("base_config.json") or json_entries.get((app_name + ".json").lower())
            if cfg_item is not None:
                cpath = str(cfg_item.get("path", "") or cfg_item["name"])
                cst, cbody, _ = fetcher(base + "contents/{}?ref={}".format(cpath, sha), raw_hdrs, 32768)
                if cst == 200:
                    try:
                        parsed = json.loads(_extract_file_bytes(cbody).decode("utf-8"))
                        if isinstance(parsed, dict):
                            cfg_obj = parsed
                    except Exception:
                        pass

        return {"skipped": False, "app_name": app_name, "sha": sha, "repo": repo, "ref": ref, "subpath": subpath, "downloads": downloads, "cfg_obj": cfg_obj}

    def _commit_download(self, plan, shell=None):
        app_name, writer = plan["app_name"], app_store.AtomicFileWriter()
        for rel_dst, raw_data in plan["downloads"]:
            writer.begin(rel_dst, make_backup=True)
            writer.write(raw_data)
            writer.finish()
        app_store.write_app_meta(app_name, {
            "source": "device_git_pull", "repo": plan["repo"], "ref": plan["ref"], "commit": plan["sha"], "subpath": plan["subpath"],
        })
        if plan["cfg_obj"] is not None:
            app_store.update_app_config(app_name, plan["cfg_obj"], mode="merge")
        if shell is not None and hasattr(shell, "_screens") and "apps" in shell._screens:
            shell._screens["apps"].refresh()
        self._last_sync_ms, self.last_status, self.last_error = int(ticks_ms()), "updated", ""
        app_store.log_buf.append("[GIT SYNC] {} updated {}@{}".format(app_name, plan["repo"], plan["sha"][:7]), "info")

    def _begin_sync(self, force, http_get):
        if self.busy:
            raise RuntimeError("Git sync already in progress")
        self.busy, self.last_status, self.last_error = True, "syncing", ""
        gc.collect()
        return self._prepare_download(force=force, http_get=http_get)

    def _fail_sync(self, exc):
        self.last_status, self.last_error = "error", str(exc)
        app_store.log_buf.append("[GIT SYNC] error: " + str(exc), "warn")

    def sync_now(self, force=False, shell=None, http_get=None):
        """Synchronously check GitHub branch and deploy + restart if commit changed."""
        try:
            plan = self._begin_sync(force, http_get)
            if plan.get("skipped"):
                return plan
            self._commit_download(plan, shell=shell)
            started = False
            if cfg.get("git_sync_auto_run", True) and shell is not None:
                shell.start_app(plan["app_name"], rollback_guard_ms=5000)
                started = True
            return {"ok": True, "updated": True, "app": plan["app_name"], "commit": plan["sha"], "started": started}
        except Exception as exc:
            self._fail_sync(exc)
            raise
        finally:
            self.busy = False

    async def sync_async(self, force=False, shell=None, http_get=None):
        """Asynchronously pull GitHub updates, stop active app, commit, and start with 5s rollback guard."""
        try:
            plan = self._begin_sync(force, http_get)
            if plan.get("skipped"):
                return plan
            app_name = plan["app_name"]
            if shell is not None and hasattr(shell, "stop_app") and getattr(shell, "app_running", False):
                apps_scr = shell._screens.get("apps") if hasattr(shell, "_screens") else None
                if apps_scr is not None and apps_scr.active_app == app_name:
                    await shell.stop_app()
            self._commit_download(plan, shell=shell)
            started = False
            if cfg.get("git_sync_auto_run", True) and shell is not None and hasattr(shell, "start_app_async"):
                await shell.start_app_async(app_name, rollback_guard_ms=5000)
                started = True
            return {"ok": True, "updated": True, "app": app_name, "commit": plan["sha"], "started": started}
        except Exception as exc:
            self._fail_sync(exc)
            raise
        finally:
            self.busy = False


git_sync = GitSyncManager()
