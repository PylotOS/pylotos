"""PylotOS Dual-OTA firmware manager (`pylotos.ota`).

Coordinates native C `sys_ota` streaming Push OTA (for LAN Web Flasher updates)
and HTTPS Pull OTA (for GitHub Releases), keeping user NVS configuration and
`/apps` LittleFS user data untouched across firmware slot swaps.
"""

try:
    import asyncio
except ImportError:
    import uasyncio as asyncio  # type: ignore

try:
    import json
except ImportError:
    import ujson as json  # type: ignore

import binascii
import hashlib
import os
import time

import hal
import sys_ota

from pylotos import app_store
from pylotos.config import cfg
from pylotos.ui import theme
from pylotos.ui.widgets import draw_footer, draw_status_bar
from pylotos.wifi import wifi

ESP_IMAGE_MAGIC = 0xE9
ESP_APP_DESC_MAGIC = 0xABCD5432

_sleep_ms = getattr(time, "sleep_ms", lambda ms: time.sleep(ms / 1000.0))
_ticks_ms = getattr(time, "ticks_ms", lambda: int(time.monotonic() * 1000))


def parse_semver(version):
    """Parse a SemVer string with optional leading `'v'` and prerelease suffix."""
    clean = str(version or "").strip()
    if clean.startswith("v"):
        clean = clean[1:]
    if "-" in clean:
        core, pre = clean.split("-", 1)
    else:
        core, pre = clean, ""
    parts = core.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        raise ValueError("Invalid semantic version: {!r}".format(version))
    return (int(parts[0]), int(parts[1]), int(parts[2]), pre)


def _compare_prerelease(a, b):
    """Compare two SemVer 2.0.0 prerelease strings (`1` if `a > b`, `-1` if `a < b`, `0` if eq)."""
    if a == b:
        return 0
    parts_a = a.split(".") if a else []
    parts_b = b.split(".") if b else []
    n = min(len(parts_a), len(parts_b))
    for i in range(n):
        pa = parts_a[i]
        pb = parts_b[i]
        if pa == pb:
            continue
        na = bool(pa) and all("0" <= c <= "9" for c in pa)
        nb = bool(pb) and all("0" <= c <= "9" for c in pb)
        if na and nb:
            ia = int(pa)
            ib = int(pb)
            if ia != ib:
                return 1 if ia > ib else -1
        elif na != nb:
            return -1 if na else 1
        else:
            return 1 if pa > pb else -1
    if len(parts_a) != len(parts_b):
        return 1 if len(parts_a) > len(parts_b) else -1
    return 0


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
    app_magic = (
        data[32] | (data[33] << 8) | (data[34] << 16) | (data[35] << 24)
    )
    if app_magic != ESP_APP_DESC_MAGIC:
        return (
            False,
            "not an ESP-IDF OTA app image (expected *-ota.bin, got bootloader/full.bin)",
        )
    return (True, "ok")


def sha256_hex(data):
    """Return lowercase 64-char SHA-256 hex digest for `bytes` or UTF-8 `str`."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    h = hashlib.sha256()
    h.update(data)
    return binascii.hexlify(h.digest()).decode("utf-8").lower()


def constant_time_eq(a, b):
    """Constant-time string/bytes comparison for HMAC/SHA auth digests."""
    if a is None or b is None:
        return False
    sa = str(a)
    sb = str(b)
    if len(sa) != len(sb):
        return False
    diff = 0
    for i in range(len(sa)):
        diff |= ord(sa[i]) ^ ord(sb[i])
    return diff == 0


def random_hex(nbytes=16):
    """Generate a hex token using OS/hardware entropy."""
    try:
        raw = os.urandom(nbytes)
        return binascii.hexlify(raw).decode("utf-8")
    except Exception:
        seed = "{}:{}:{}".format(_ticks_ms(), id(object()), hal.board_info().get("board_id", ""))
        return sha256_hex(seed)[: nbytes * 2]


def get_device_identity():
    """Return `{\"mac\": \"AA:BB:CC:DD:EE:FF\", \"device_id\": \"<board>-<tail6>\"}`."""
    binfo = hal.board_info()
    board_id = binfo.get("board_id", "esp32")
    mac_str = "00:00:00:00:00:00"
    tail = "000000"
    try:
        import network  # type: ignore

        wlan = network.WLAN(network.STA_IF)
        raw_mac = wlan.config("mac")
        if raw_mac and len(raw_mac) == 6:
            mac_str = ":".join("{:02X}".format(b) for b in raw_mac)
            tail = "".join("{:02x}".format(b) for b in raw_mac[3:6])
    except Exception:
        pass
    return {
        "mac": mac_str,
        "device_id": "{}-{}".format(board_id, tail),
    }


def select_release_from_manifest(manifest, current_version=None, repo=None):
    """Match a schema v1 GitHub `manifest.json` against the running board/chip/slot."""
    if not isinstance(manifest, dict) or manifest.get("schema_version") != 1:
        raise ValueError("Unsupported OTA manifest schema")

    desc = hal.describe()
    board_id = desc.get("board_id", "")
    chip = desc.get("chip", "")
    cur_ver = current_version or desc.get("kernel_version", "0.0.0")
    ota_st = sys_ota.status()
    dev_schema = str(ota_st.get("ota_schema", "") or "")
    man_schema = str(manifest.get("ota_schema", "") or "")
    if dev_schema and man_schema and man_schema != dev_schema:
        raise ValueError(
            "OTA schema mismatch: manifest requires '{}', device runs '{}'".format(
                man_schema, dev_schema
            )
        )
    slot_size = int(ota_st.get("ota_0_size", ota_st.get("slot_size", 0)) or 0)

    boards = manifest.get("boards") or {}
    entry = boards.get(board_id)
    if not isinstance(entry, dict):
        raise ValueError("No firmware entry for board '{}'".format(board_id))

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
            raise ValueError(
                "Requires kernel >= {} before upgrading to {}".format(min_ver, rel_ver)
            )
    except ValueError as exc:
        if "Requires kernel" in str(exc):
            raise

    update_avail = False
    try:
        update_avail = is_newer_version(rel_ver, cur_ver)
    except ValueError:
        update_avail = rel_ver != str(cur_ver).lstrip("v")

    ota_bin = entry.get("ota_bin", "")
    target_repo = repo or cfg.get("ota_repo", "PylotOS/pylotos")
    url = entry.get("ota_url") or "https://github.com/{}/releases/download/v{}/{}".format(
        target_repo, rel_ver, ota_bin
    )

    rec_map = manifest.get("recovery") or {}
    rec_entry = rec_map.get(str(chip).lower()) if isinstance(rec_map, dict) else None
    rec_info = None
    if isinstance(rec_entry, dict) and rec_entry.get("bin"):
        rec_url = rec_entry.get("url") or "https://github.com/{}/releases/download/v{}/{}".format(
            target_repo, rel_ver, rec_entry["bin"]
        )
        rec_info = {
            "bin": rec_entry["bin"],
            "size": int(rec_entry.get("size", 0) or 0),
            "sha256": str(rec_entry.get("sha256", "") or ""),
            "sig": str(rec_entry.get("sig", "") or ""),
            "url": rec_url,
        }

    return {
        "board_id": board_id,
        "chip": chip,
        "current_version": cur_ver,
        "release_version": rel_ver,
        "channel": manifest.get("channel", "stable"),
        "ota_schema": man_schema or dev_schema or "legacy",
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
        status, body, _etag = sys_ota.http_get(url, {"User-Agent": "PylotOS-OTA/2.0"}, 131072)
        if status != 200:
            raise OSError("HTTP {}".format(status))
        if isinstance(body, bytes):
            body = body.decode("utf-8")
        return json.loads(body)
    try:
        import urequests  # type: ignore

        resp = urequests.get(url, headers={"User-Agent": "PylotOS-OTA/2.0"})
        try:
            if resp.status_code != 200:
                raise OSError("HTTP {}".format(resp.status_code))
            return resp.json()
        finally:
            resp.close()
    except ImportError:
        import urllib.request

        req = urllib.request.Request(url, headers={"User-Agent": "PylotOS-OTA/2.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:  # nosec B310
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
        has_key = bool(cfg.get("ota_key", ""))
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
            "display": (
                hal.display_info() if hasattr(hal, "display_info") else {"present": False}
            ),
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
                "Board mismatch: firmware is for '{}', device is '{}'".format(
                    board_id, info["board_id"]
                ),
            )
        slot_size = int(info["ota"].get("slot_size", 0) or 0)
        if slot_size > 0 and image_size > slot_size:
            return (
                False,
                413,
                "Firmware ({} B) exceeds OTA slot ({} B)".format(image_size, slot_size),
            )
        return (True, 200, "ok")

    def render_overlay(self, cv):
        """Render the full-screen OTA progress overlay onto `cv`."""
        if cv is None or not getattr(cv, "present", False):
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
            bar_x = 12
            bar_w = max(40, c.width - 24)
            bar_y = max(56, c.height // 2 - 4)
            c.progress_bar(bar_x, bar_y, bar_w, 12, pct, theme.CYAN)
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
        if self.busy:
            raise RuntimeError("OTA update already in progress")
        ok, _code, msg = self.validate_target(board_id=board_id, image_size=int(image_size or 0))
        if not ok:
            raise ValueError(msg)

        res = sys_ota.begin(int(image_size or 0), sha256)
        self.busy = True
        self.stage = "flashing"
        self.progress_pct = 0
        self.written_bytes = 0
        self.total_bytes = int(image_size or 0)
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
        pct = (
            min(99, (total_written * 100) // self.total_bytes)
            if self.total_bytes > 0
            else 0
        )
        self.progress_pct = pct
        if cv is not None and (
            total_written - self._last_draw_bytes >= 32768 or pct - self._last_draw_pct >= 5
        ):
            self._last_draw_bytes = total_written
            self._last_draw_pct = pct
            kb = total_written // 1024
            self.draw_progress(cv, "LAN OTA", "{} KB".format(kb), pct)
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
            self.busy = False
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
            url = "https://github.com/{}/releases/latest/download/manifest.json".format(
                target_repo
            )
            return _http_get_json(url)

        releases_url = "https://api.github.com/repos/{}/releases?per_page=10".format(target_repo)
        releases = _http_get_json(releases_url)
        for rel in releases:
            if rel.get("draft"):
                continue
            for asset in rel.get("assets", ()):
                if asset.get("name") == "manifest.json":
                    manifest = _http_get_json(asset["browser_download_url"])
                    if ch == "dev" or manifest.get("channel") in (ch, "stable"):
                        return manifest
        raise RuntimeError("No matching {} release manifest found".format(ch))

    def check_github_update(self, repo=None, channel=None):
        """Fetch the release manifest and check whether a newer firmware exists."""
        manifest = self.fetch_manifest(repo=repo, channel=channel)
        return select_release_from_manifest(manifest, repo=repo)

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
        if self.busy:
            raise RuntimeError("OTA update already in progress")
        ok, _code, msg = self.validate_target(board_id=board_id, image_size=int(image_size or 0))
        if not ok:
            raise ValueError(msg)
        sha = str(sha256 or "").strip().lower()
        if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
            raise ValueError("sha256 must be a 64-char hex string")
        if not hasattr(sys_ota, "stage_push"):
            raise RuntimeError("sys_ota.stage_push() unavailable on legacy dual-OTA firmware")

        res = sys_ota.stage_push(sha, str(token), int(image_size or 0), int(port or 8266), False)
        self.busy = True
        self.stage = "rebooting"
        self.progress_pct = 15
        self.target_version = str(version or "")
        self.last_error = ""
        self.draw_progress(cv, "Recovery OTA", "Rebooting to ota_1...", 15)
        return res

    def stage_pull(self, url, sha256, image_size=0, version="", cv=None, sig=""):
        """Stage an HTTPS/HTTP Pull OTA in `pylot_ota` NVS and arm Recovery (`ota_1`)."""
        if self.busy:
            raise RuntimeError("OTA update already in progress")
        sha = str(sha256 or "").strip().lower()
        if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
            raise ValueError("sha256 must be a 64-char hex string")
        if not hasattr(sys_ota, "stage_pull"):
            raise RuntimeError("sys_ota.stage_pull() unavailable on legacy dual-OTA firmware")

        sig_clean = str(sig or "").strip().lower()
        if sig_clean:
            try:
                res = sys_ota.stage_pull(str(url), sha, int(image_size or 0), False, sig_clean)
            except TypeError:
                res = sys_ota.stage_pull(str(url), sha, int(image_size or 0), False)
        else:
            res = sys_ota.stage_pull(str(url), sha, int(image_size or 0), False)
        self.busy = True
        self.stage = "rebooting"
        self.progress_pct = 15
        self.target_version = str(version or "")
        self.last_error = ""
        self.draw_progress(cv, "Recovery OTA", "Rebooting to ota_1...", 15)
        return res

    def update_recovery(self, url, sha256, cv=None):
        """Update the `ota_1` Recovery firmware in-place without switching boot partition."""
        if self.busy:
            raise RuntimeError("OTA update already in progress")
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

        if self.busy:
            raise RuntimeError("OTA update already in progress")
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

    def update_from_github(self, force=False, cv=None, repo=None, channel=None):
        """Check GitHub Releases and install the board's `*-ota.bin` if newer (or forced)."""
        rel = self.check_github_update(repo=repo, channel=channel)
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
        if hasattr(asyncio, "sleep_ms"):
            await asyncio.sleep_ms(delay_ms)
        else:
            await asyncio.sleep(delay_ms / 1000.0)
        if callable(reboot_fn):
            reboot_fn()
            return
        import machine  # type: ignore

        machine.reset()


ota_mgr = OtaManager()
