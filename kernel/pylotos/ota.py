"""PylotOS Dual-OTA firmware manager (`pylotos.ota`).

Coordinates native C `sys_ota` streaming Push OTA (for LAN Web Flasher updates)
and HTTPS Pull OTA (for GitHub Releases), keeping user NVS configuration and
`/apps` LittleFS user data untouched across firmware slot swaps.
"""

import os

import hal
import sys_ota

from pylotos import app_store
from pylotos._compat import asleep_ms, binascii, hard_reset, json, sha256_hex, ticks_ms
from pylotos.config import cfg
from pylotos.wifi import wifi

try:
    from pylotos.ui import theme
    from pylotos.ui.widgets import draw_footer, draw_status_bar
except ImportError:
    theme = None
    draw_footer = None
    draw_status_bar = None

ESP_IMAGE_MAGIC = 0xE9
ESP_APP_DESC_MAGIC = 0xABCD5432
_UA = {"User-Agent": "PylotOS-OTA/2.0"}
FW_META_MARKER = b"@@PYLOT_FW_META_V1:"


class ModuleDriftError(ValueError):
    """Raised when an OTA target drops active firmware modules without explicit override."""

    def __init__(self, message, missing_modules=None, added_modules=None, affected_apps=None):
        super().__init__(message)
        self.missing_modules = list(missing_modules or [])
        self.added_modules = list(added_modules or [])
        self.affected_apps = list(affected_apps or [])

    def to_dict(self):
        """Return a JSON-serializable error payload for HTTP / CLI responses."""
        return {
            "error": str(self),
            "code": "module_drift",
            "missing_modules": list(self.missing_modules),
            "added_modules": list(self.added_modules),
            "affected_apps": list(self.affected_apps),
        }


def extract_firmware_meta(data):
    """Extract embedded `@@PYLOT_FW_META_V1:{...}` JSON from a firmware image buffer."""
    if not data:
        return None
    idx = data.find(FW_META_MARKER)
    if idx < 0:
        return None
    start = idx + len(FW_META_MARKER)
    end_nl = data.find(b"\n", start, start + 2048)
    end_nul = data.find(b"\x00", start, start + 2048)
    end = min(len(data), start + 2048)
    if end_nl >= 0 and end_nl < end:
        end = end_nl
    if end_nul >= 0 and end_nul < end:
        end = end_nul
    try:
        raw = bytes(data[start:end]).decode("utf-8", "ignore").strip()
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return None
        mods = parsed.get("modules")
        if isinstance(mods, list):
            clean_mods = []
            for m in mods:
                s = str(m).strip()
                if s:
                    clean_mods.append(s)
            parsed["modules"] = clean_mods
        return parsed
    except Exception:
        return None


def compute_module_diff(current_modules, target_modules, check_apps=True):
    """Compute `(missing_modules, added_modules, affected_apps)` between two module lists."""
    cur_set = set()
    for m in current_modules or ():
        s = str(m).strip()
        if s:
            cur_set.add(s)
    tgt_set = set()
    for m in target_modules or ():
        s = str(m).strip()
        if s:
            tgt_set.add(s)
    missing = sorted(cur_set - tgt_set)
    added = sorted(tgt_set - cur_set)
    affected = []
    if check_apps and missing and hasattr(app_store, "find_apps_affected_by_removed_modules"):
        try:
            affected = app_store.find_apps_affected_by_removed_modules(missing)
        except Exception:
            affected = []
    return {
        "missing_modules": missing,
        "added_modules": added,
        "affected_apps": affected,
    }


def parse_semver(version):
    """Parse a SemVer string with optional leading `'v'` and prerelease suffix."""
    clean = str(version or "").strip()
    if clean.startswith("v"):
        clean = clean[1:]
    core, pre = clean.split("-", 1) if "-" in clean else (clean, "")
    parts = core.split(".")
    if len(parts) != 3 or not (parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit()):
        raise ValueError("Invalid semantic version: {!r}".format(version))
    return (int(parts[0]), int(parts[1]), int(parts[2]), pre)


def _compare_prerelease(a, b):
    """Compare two SemVer 2.0.0 prerelease strings (`1` if `a > b`, `-1` if `a < b`, `0` if eq)."""
    if a == b:
        return 0
    parts_a = a.split(".") if a else ()
    parts_b = b.split(".") if b else ()
    for i in range(min(len(parts_a), len(parts_b))):
        pa, pb = parts_a[i], parts_b[i]
        if pa == pb:
            continue
        na, nb = pa.isdigit(), pb.isdigit()
        if na and nb:
            ia, ib = int(pa), int(pb)
            if ia != ib:
                return 1 if ia > ib else -1
        elif na != nb:
            return -1 if na else 1
        else:
            return 1 if pa > pb else -1
    return 0 if len(parts_a) == len(parts_b) else (1 if len(parts_a) > len(parts_b) else -1)


def is_newer_version(candidate, current):
    """Return True if `candidate` SemVer is strictly newer than `current`."""
    c_maj, c_min, c_pat, c_pre = parse_semver(candidate)
    cur_maj, cur_min, cur_pat, cur_pre = parse_semver(current)
    if (c_maj, c_min, c_pat) != (cur_maj, cur_min, cur_pat):
        return (c_maj, c_min, c_pat) > (cur_maj, cur_min, cur_pat)
    if cur_pre and not c_pre:
        return True
    if not cur_pre and c_pre:
        return False
    return _compare_prerelease(c_pre, cur_pre) > 0


def validate_app_header(data):
    """Verify ESP-IDF `*-ota.bin` app image magic (`0xE9` + `0xABCD5432`)."""
    if data is None or len(data) < 36:
        return (False, "firmware header shorter than 36 bytes")
    if data[0] != ESP_IMAGE_MAGIC:
        return (False, "invalid ESP image magic (expected 0xE9)")
    app_magic = data[32] | (data[33] << 8) | (data[34] << 16) | (data[35] << 24)
    if app_magic != ESP_APP_DESC_MAGIC:
        return (False, "not an ESP-IDF OTA app image (expected *-ota.bin, got bootloader/full.bin)")
    return (True, "ok")


def is_sha256_hex(val):
    """Return True if `val` is a 64-char hexadecimal SHA-256 digest."""
    s = str(val or "").strip().lower()
    if len(s) != 64:
        return False
    for c in s:
        if c not in "0123456789abcdef":
            return False
    return True


def _require_sha256(val):
    sha = str(val or "").strip().lower()
    if not is_sha256_hex(sha):
        raise ValueError("sha256 must be a 64-char hex string")
    return sha


def constant_time_eq(a, b):
    """Constant-time string/bytes comparison for HMAC/SHA auth digests."""
    if a is None or b is None:
        return False
    sa, sb = str(a), str(b)
    if len(sa) != len(sb):
        return False
    diff = 0
    for i in range(len(sa)):
        diff |= ord(sa[i]) ^ ord(sb[i])
    return diff == 0


def random_hex(nbytes=16):
    """Generate a hex token using OS/hardware entropy."""
    try:
        return binascii.hexlify(os.urandom(nbytes)).decode("utf-8")
    except Exception:
        return sha256_hex("{}:{}:{}".format(ticks_ms(), id(object()), hal.board_info().get("board_id", "")))[: nbytes * 2]


def get_device_identity():
    """Return `{\"mac\": \"AA:BB:CC:DD:EE:FF\", \"device_id\": \"<board>-<tail6>\"}`."""
    board_id = hal.board_info().get("board_id", "esp32")
    mac_str = "00:00:00:00:00:00"
    tail = "000000"
    try:
        import network  # type: ignore

        raw_mac = network.WLAN(network.STA_IF).config("mac")
        if raw_mac and len(raw_mac) == 6:
            hx = binascii.hexlify(raw_mac).decode("utf-8")
            mac_str = ":".join((hx[0:2], hx[2:4], hx[4:6], hx[6:8], hx[8:10], hx[10:12])).upper()
            tail = hx[6:12].lower()
    except Exception:
        pass
    return {"mac": mac_str, "device_id": "{}-{}".format(board_id, tail)}


def _gh_dl_url(repo, ver, fname):
    return "https://github.com/{}/releases/download/v{}/{}".format(repo, ver, fname)


def select_release_from_manifest(
    manifest,
    current_version=None,
    repo=None,
    preferred_profile=None,
    allow_module_loss=False,
):
    """Match a schema v1 GitHub `manifest.json` against the running board/chip/slot/modules."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("Unsupported OTA manifest schema")

    desc = hal.describe()
    board_id = desc.get("board_id", "")
    chip = desc.get("chip", "")
    cur_ver = current_version or desc.get("kernel_version", "0.0.0")
    cur_profile = str(
        preferred_profile or cfg.get("ota_profile", "") or desc.get("build_profile", "default") or "default"
    )
    cur_modules = desc.get("modules") if isinstance(desc.get("modules"), (list, tuple)) else []

    ota_st = sys_ota.status()
    dev_schema = str(ota_st.get("ota_schema", "") or "")
    man_schema = str(manifest.get("ota_schema", "") or "")
    if dev_schema and man_schema and man_schema != dev_schema:
        raise ValueError(
            "OTA schema mismatch: manifest requires '{}', device runs '{}'".format(man_schema, dev_schema)
        )
    slot_size = int(ota_st.get("ota_0_size", ota_st.get("slot_size", 0)) or 0)

    base_entry = (manifest.get("boards") or {}).get(board_id)
    if not isinstance(base_entry, dict):
        raise ValueError("No firmware entry for board '{}'".format(board_id))

    entry = dict(base_entry)
    selected_variant = str(entry.get("build_profile", "default") or "default")
    variants = base_entry.get("variants")
    if cur_profile != "default" and isinstance(variants, dict) and isinstance(variants.get(cur_profile), dict):
        entry.update(variants[cur_profile])
        selected_variant = cur_profile

    entry_chip = str(entry.get("chip", "")).lower()
    if chip and entry_chip and entry_chip != str(chip).lower():
        raise ValueError("Chip mismatch: manifest has {}, device is {}".format(entry_chip, chip))

    min_ota0 = int(entry.get("min_ota0_size", 0) or 0)
    if slot_size > 0 and min_ota0 > 0 and slot_size < min_ota0:
        raise ValueError(
            "Partition ota_0 ({} B) smaller than required min_ota0_size ({} B); reflash full.bin".format(
                slot_size, min_ota0
            )
        )

    ota_size = int(entry.get("ota_size", 0) or 0)
    if slot_size > 0 and ota_size > slot_size:
        raise ValueError("OTA image ({} B) exceeds slot size ({} B)".format(ota_size, slot_size))

    rel_ver = str(manifest.get("release_version", "0.0.0")).lstrip("v")
    min_ver = str(entry.get("min_kernel_version", "0.0.0"))
    try:
        if parse_semver(cur_ver)[:3] < parse_semver(min_ver)[:3]:
            raise ValueError("Requires kernel >= {} before upgrading to {}".format(min_ver, rel_ver))
    except ValueError as exc:
        if "Requires kernel" in str(exc):
            raise

    target_modules = entry.get("modules") if isinstance(entry.get("modules"), (list, tuple)) else None
    diff = {"missing_modules": [], "added_modules": [], "affected_apps": []}
    if cur_modules and target_modules is not None:
        diff = compute_module_diff(cur_modules, target_modules, check_apps=True)
        if diff["missing_modules"] and not allow_module_loss:
            raise ModuleDriftError(
                "OTA target '{}' drops active firmware modules: {}".format(
                    selected_variant, ", ".join(diff["missing_modules"])
                ),
                missing_modules=diff["missing_modules"],
                added_modules=diff["added_modules"],
                affected_apps=diff["affected_apps"],
            )
    try:
        update_avail = is_newer_version(rel_ver, cur_ver)
    except ValueError:
        update_avail = rel_ver != str(cur_ver).lstrip("v")

    ota_bin = entry.get("ota_bin", "")
    target_repo = repo or cfg.get("ota_repo", "PylotOS/pylotos")
    url = entry.get("ota_url") or _gh_dl_url(target_repo, rel_ver, ota_bin)

    rec_map = manifest.get("recovery") or {}
    rec_entry = rec_map.get(str(chip).lower()) if isinstance(rec_map, dict) else None
    rec_info = None
    if isinstance(rec_entry, dict) and rec_entry.get("bin"):
        rec_info = {
            "bin": rec_entry["bin"],
            "size": int(rec_entry.get("size", 0) or 0),
            "sha256": str(rec_entry.get("sha256", "") or ""),
            "sig": str(rec_entry.get("sig", "") or ""),
            "url": rec_entry.get("url") or _gh_dl_url(target_repo, rel_ver, rec_entry["bin"]),
        }

    return {
        "board_id": board_id,
        "chip": chip,
        "current_version": cur_ver,
        "release_version": rel_ver,
        "channel": manifest.get("channel", "stable"),
        "ota_schema": man_schema or dev_schema or "legacy",
        "build_profile": selected_variant,
        "modules": list(target_modules) if target_modules is not None else None,
        "module_diff": diff,
        "update_available": update_avail,
        "ota_bin": ota_bin,
        "ota_size": ota_size,
        "ota_sha256": entry.get("ota_sha256", ""),
        "ota_sig": str(entry.get("ota_sig", "") or ""),
        "url": url,
        "recovery": rec_info,
    }


def _http_get_json(url):
    """Fetch JSON over verified-TLS HTTPS (`sys_ota.http_get`, `urequests`, or `urllib`)."""
    if hasattr(sys_ota, "http_get") and str(url).startswith("https://"):
        status, body, _etag = sys_ota.http_get(url, _UA, 131072)
        if status != 200:
            raise OSError("HTTP {}".format(status))
        return json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    try:
        import urequests  # type: ignore

        resp = urequests.get(url, headers=_UA)
        try:
            if resp.status_code != 200:
                raise OSError("HTTP {}".format(resp.status_code))
            return resp.json()
        finally:
            resp.close()
    except ImportError:
        import urllib.request

        with urllib.request.urlopen(urllib.request.Request(url, headers=_UA), timeout=15) as resp:  # nosec B310
            return json.loads(resp.read().decode("utf-8"))


class OtaManager:
    """High-level coordinator for streaming Push OTA and HTTPS Pull OTA."""

    def __init__(self):
        self.busy = False
        self._stage = "idle"
        self.progress_pct = 0
        self.written_bytes = 0
        self.total_bytes = 0
        self.target_version = ""
        self.title = "LAN OTA"
        self.detail = ""
        self.last_error = ""
        self._last_draw_bytes = 0
        self._last_draw_pct = -1

    def _check_busy(self):
        if self.busy:
            raise RuntimeError("OTA update already in progress")

    def _mark_staged(self, version, cv):
        self.busy = True
        self.stage = "rebooting"
        self.progress_pct = 15
        self.target_version = str(version or "")
        self.last_error = ""
        self.draw_progress(cv, "Recovery OTA", "Rebooting to ota_1...", 15)

    @property
    def stage(self):
        return self._stage

    @stage.setter
    def stage(self, value):
        val = str(value or "idle")
        changed = val != getattr(self, "_stage", None)
        self._stage = val
        if changed:
            try:
                from pylotos.events import TOPIC_OTA_STATE, events

                events.publish(
                    TOPIC_OTA_STATE,
                    {"stage": val, "progress_pct": self.progress_pct, "version": self.target_version},
                )
            except Exception:
                pass

    def info(self):
        """Return device identity, active/next OTA slot, and auth mode telemetry."""
        desc = hal.describe()
        ota = sys_ota.status()
        wf = wifi.status()
        ident = get_device_identity()
        has_key = bool(cfg.effective_admin_pass())
        apps_inv = app_store.list_apps(
            boot_app=cfg.get("boot_app", ""),
            boot_mode=cfg.get("boot_mode", "launcher"),
        )
        return {
            "service": "pylotos-ota",
            "api_version": 1,
            "device_id": ident["device_id"],
            "mac": ident["mac"],
            "hostname": cfg.get("hostname", ""),
            "ip": wf.get("ip", ""),
            "ssid": wf.get("ssid", ""),
            "rssi": wf.get("rssi", 0),
            "board_id": desc.get("board_id", ""),
            "board_name": desc.get("board_name", ""),
            "chip": desc.get("chip", ""),
            "hw_revision": desc.get("hw_revision", ""),
            "version": desc.get("kernel_version", "0.1.0"),
            "build_profile": desc.get("build_profile", "default"),
            "modules": list(desc.get("modules")) if isinstance(desc.get("modules"), (list, tuple)) else None,
            "display": hal.display_info() if hasattr(hal, "display_info") else {"present": False},
            "ota": ota,
            "auth_mode": "key" if has_key else "confirm",
            "lan_ota": bool(cfg.get("lan_ota", True)),
            "apps_summary": {
                "count": len(apps_inv["apps"]),
                "boot_app": cfg.get("boot_app", "") if cfg.get("boot_mode") == "app" else "",
                "free_kb": apps_inv["storage"].get("free_kb", 0),
            },
            "busy": self.busy,
            "stage": self.stage,
            "progress_pct": self.progress_pct,
        }

    def validate_target(self, board_id=None, image_size=0):
        """Verify board compatibility and OTA slot capacity before flashing."""
        info = self.info()
        if board_id and str(board_id) != info["board_id"]:
            return (
                False,
                409,
                "Board mismatch: firmware is for '{}', device is '{}'".format(board_id, info["board_id"]),
            )
        slot_size = int(info["ota"].get("slot_size", 0) or 0)
        if slot_size > 0 and image_size > slot_size:
            return (False, 413, "Firmware ({} B) exceeds OTA slot ({} B)".format(image_size, slot_size))
        return (True, 200, "ok")

    def check_module_drift(self, target_modules, force_module_change=False):
        """Check whether `target_modules` drops active modules or impacts installed apps."""
        if not isinstance(target_modules, (list, tuple)):
            return (True, {"missing_modules": [], "added_modules": [], "affected_apps": []})
        desc = hal.describe() if hasattr(hal, "describe") else {}
        cur_modules = desc.get("modules") if isinstance(desc.get("modules"), (list, tuple)) else None
        if not cur_modules:
            return (True, {"missing_modules": [], "added_modules": [], "affected_apps": []})
        diff = compute_module_diff(cur_modules, target_modules, check_apps=True)
        if diff["missing_modules"] and not force_module_change:
            return (False, diff)
        return (True, diff)

    def render_overlay(self, cv):
        """Render the full-screen OTA progress overlay onto `cv`."""
        if cv is None or not getattr(cv, "present", False) or theme is None:
            return
        pct = max(0, min(100, int(self.progress_pct)))
        title = self.title or "LAN OTA"
        detail = self.detail or ""

        def _render(c):
            c.fill(theme.BG_MIDNIGHT)
            draw_status_bar(c, title)
            draw_footer(c, "Do not power off!")
            c.text_center("OTA Firmware Update", 24, theme.GOLD_HI)
            if self.target_version:
                c.text_center("v" + str(self.target_version), 38, theme.CYAN)
            bar_y = max(56, c.height // 2 - 4)
            c.progress_bar(12, bar_y, max(40, c.width - 24), 12, pct, theme.CYAN)
            c.text_center("{}%  {}".format(pct, detail), bar_y + 20, theme.TEXT)

        cv.render(_render)

    def draw_progress(self, cv, title, detail, pct):
        """Update progress state and render the on-device OTA progress screen."""
        self.title = str(title or "LAN OTA")
        self.detail = str(detail or "")
        self.progress_pct = max(0, min(100, int(pct)))
        self.render_overlay(cv)

    def begin_push(self, image_size, sha256, board_id=None, version="", cv=None):
        """Begin a streaming Push OTA session into the inactive OTA partition."""
        self._check_busy()
        sz = int(image_size or 0)
        ok, _code, msg = self.validate_target(board_id=board_id, image_size=sz)
        if not ok:
            raise ValueError(msg)

        res = sys_ota.begin(sz, sha256)
        self.busy = True
        self.stage = "flashing"
        self.progress_pct = 0
        self.written_bytes = 0
        self.total_bytes = sz
        self.target_version = str(version or "")
        self.last_error = ""
        self._last_draw_bytes = 0
        self._last_draw_pct = -1
        self.draw_progress(cv, "LAN OTA", "Starting...", 0)
        return res

    def write_push(self, chunk, cv=None):
        """Write a firmware chunk and throttle LCD redraws to preserve TCP speed."""
        if not self.busy:
            raise RuntimeError("No active OTA session")
        total_written = int(sys_ota.write(chunk))
        self.written_bytes = total_written
        pct = min(99, (total_written * 100) // self.total_bytes) if self.total_bytes > 0 else 0
        self.progress_pct = pct
        if cv is not None and (total_written - self._last_draw_bytes >= 32768 or pct - self._last_draw_pct >= 5):
            self._last_draw_bytes = total_written
            self._last_draw_pct = pct
            self.draw_progress(cv, "LAN OTA", "{} KB".format(total_written // 1024), pct)
        return total_written

    def finish_push(self, set_boot=True, cv=None):
        """Verify SHA-256 + ESP-IDF image checksum and activate next boot slot."""
        if not self.busy:
            raise RuntimeError("No active OTA session")
        try:
            self.stage = "verifying"
            self.draw_progress(cv, "LAN OTA", "Verifying...", 100)
            computed_sha = sys_ota.finish(bool(set_boot))
            self.stage = "rebooting"
            self.progress_pct = 100
            self.draw_progress(cv, "LAN OTA", "Rebooting!", 100)
            return computed_sha
        except Exception as exc:
            self.last_error = str(exc)
            self.stage = "error"
            raise
        finally:
            self.busy = False

    def abort_push(self):
        """Abort any active Push OTA write and release the session lock."""
        try:
            if hasattr(sys_ota, "abort"):
                sys_ota.abort()
        finally:
            self.busy = False
            self.stage = "idle"

    def fetch_manifest(self, repo=None, channel=None):
        """Download the multi-board `manifest.json` for `repo` and `channel`."""
        target_repo = repo or cfg.get("ota_repo", "PylotOS/pylotos")
        ch = channel or cfg.get("ota_channel", "stable")
        if ch == "stable":
            return _http_get_json("https://github.com/{}/releases/latest/download/manifest.json".format(target_repo))

        for rel in _http_get_json("https://api.github.com/repos/{}/releases?per_page=10".format(target_repo)):
            if rel.get("draft"):
                continue
            for asset in rel.get("assets", ()):
                if asset.get("name") == "manifest.json":
                    manifest = _http_get_json(asset["browser_download_url"])
                    if ch == "dev" or manifest.get("channel") in (ch, "stable"):
                        return manifest
        raise RuntimeError("No matching {} release manifest found".format(ch))

    def check_github_update(self, repo=None, channel=None, preferred_profile=None, allow_module_loss=False):
        """Fetch the release manifest and check whether a newer firmware exists."""
        return select_release_from_manifest(
            self.fetch_manifest(repo=repo, channel=channel),
            repo=repo,
            preferred_profile=preferred_profile,
            allow_module_loss=allow_module_loss,
        )

    def is_asymmetric(self):
        """Return True when the running firmware uses `asym-v1` Recovery-OTA."""
        if hasattr(sys_ota, "stage_push") or hasattr(sys_ota, "stage_pull"):
            return True
        try:
            return sys_ota.status().get("ota_schema") == "asym-v1"
        except Exception:
            return False

    def stage_push(self, image_size, sha256, token, board_id=None, version="", port=8266, cv=None):
        """Stage a hybrid LAN Push OTA in `pylot_ota` NVS and arm Recovery (`ota_1`)."""
        self._check_busy()
        sz = int(image_size or 0)
        ok, _code, msg = self.validate_target(board_id=board_id, image_size=sz)
        if not ok:
            raise ValueError(msg)
        sha = _require_sha256(sha256)
        if not hasattr(sys_ota, "stage_push"):
            raise RuntimeError("sys_ota.stage_push() unavailable on legacy dual-OTA firmware")

        res = sys_ota.stage_push(sha, str(token), sz, int(port or 8266), False)
        self._mark_staged(version, cv)
        return res

    def stage_pull(self, url, sha256, image_size=0, version="", cv=None, sig=""):
        """Stage an HTTPS/HTTP Pull OTA in `pylot_ota` NVS and arm Recovery (`ota_1`)."""
        self._check_busy()
        sha = _require_sha256(sha256)
        if not hasattr(sys_ota, "stage_pull"):
            raise RuntimeError("sys_ota.stage_pull() unavailable on legacy dual-OTA firmware")

        sz = int(image_size or 0)
        sig_clean = str(sig or "").strip().lower()
        if sig_clean:
            try:
                res = sys_ota.stage_pull(str(url), sha, sz, False, sig_clean)
            except TypeError:
                res = sys_ota.stage_pull(str(url), sha, sz, False)
        else:
            res = sys_ota.stage_pull(str(url), sha, sz, False)
        self._mark_staged(version, cv)
        return res

    def update_recovery(self, url, sha256, cv=None):
        """Update the `ota_1` Recovery firmware in-place without switching boot partition."""
        self._check_busy()
        if not hasattr(sys_ota, "update_recovery"):
            raise RuntimeError("sys_ota.update_recovery() unavailable")
        self.busy = True
        self.stage = "flashing"
        self.last_error = ""
        try:
            self.draw_progress(cv, "Recovery Update", "Updating ota_1...", 50)
            got = sys_ota.update_recovery(str(url), str(sha256))
            self.stage = "idle"
            self.progress_pct = 100
            self.draw_progress(cv, "Recovery Update", "Updated ota_1 OK", 100)
            return got
        except Exception as exc:
            self.last_error = str(exc)
            self.stage = "error"
            raise
        finally:
            self.busy = False

    def pull_url(self, url, sha256=None, version="", cv=None, image_size=0, sig=""):
        """Install an HTTPS `*-ota.bin` image via `asym-v1` Recovery staging or legacy pull."""
        if self.is_asymmetric() and hasattr(sys_ota, "stage_pull"):
            self.stage_pull(url, sha256, image_size=image_size, version=version, cv=cv, sig=sig)
            return str(sha256 or "").strip().lower()

        self._check_busy()
        self.busy = True
        self.stage = "pulling"
        self.progress_pct = 0
        self.written_bytes = 0
        self.total_bytes = 0
        self.target_version = str(version or "")
        self.last_error = ""
        self._last_draw_pct = -1

        def _on_prog(written, total):
            self.written_bytes = written
            self.total_bytes = total
            pct = (written * 100) // total if total > 0 else 0
            self.progress_pct = min(100, pct)
            if cv is not None and (self.progress_pct - self._last_draw_pct >= 5 or pct >= 100):
                self._last_draw_pct = self.progress_pct
                self.draw_progress(cv, "GitHub OTA", "{} KB".format(written // 1024), pct)

        try:
            self.draw_progress(cv, "GitHub OTA", "Connecting...", 0)
            computed = sys_ota.flash_url(url, sha256, _on_prog)
            self.stage = "rebooting"
            self.progress_pct = 100
            self.draw_progress(cv, "GitHub OTA", "Rebooting!", 100)
            return computed
        except Exception as exc:
            self.last_error = str(exc)
            self.stage = "error"
            raise
        finally:
            self.busy = False

    def update_from_github(
        self, force=False, cv=None, repo=None, channel=None, force_module_change=False
    ):
        """Check GitHub Releases and install the board's `*-ota.bin` if newer (or forced)."""
        rel = self.check_github_update(
            repo=repo,
            channel=channel,
            allow_module_loss=bool(force_module_change),
        )
        if not rel["update_available"] and not force:
            return {"updated": False, "reason": "up_to_date", "release": rel}
        sha = self.pull_url(
            rel["url"],
            sha256=rel["ota_sha256"] or None,
            version=rel["release_version"],
            cv=cv,
            image_size=rel.get("ota_size", 0),
            sig=rel.get("ota_sig", ""),
        )
        return {
            "updated": True,
            "mode": "asym_pull" if self.is_asymmetric() else "pull",
            "sha256": sha,
            "release": rel,
        }

    async def schedule_reboot(self, delay_ms=400, reboot_fn=None):
        """Wait briefly so TCP responses flush, then soft-reset the controller."""
        await asleep_ms(delay_ms)
        if callable(reboot_fn):
            reboot_fn()
            return
        hard_reset()


ota_mgr = OtaManager()
