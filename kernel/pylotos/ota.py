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


VALID_CHANNELS = ("stable", "beta", "devel", "custom")
CHANNEL_MANIFEST_BASE = "https://pylotos.org/channels"


def normalize_channel(channel):
    """Normalize channel name (`dev` -> `devel`) and validate against supported channels."""
    raw = str(channel or "stable").strip().lower()
    if raw == "dev":
        raw = "devel"
    if raw not in VALID_CHANNELS:
        raise ValueError(
            "Invalid OTA channel {!r}; expected stable, beta, devel, or custom".format(channel)
        )
    return raw


def sanitize_branch(branch):
    """Validate a custom OTA branch name (`feat/asym-ota`), rejecting traversal."""
    raw = str(branch or "").strip()
    if not raw or len(raw) > 64:
        raise ValueError("OTA branch must be 1..64 characters")
    if raw.startswith("/") or raw.endswith("/") or "//" in raw or ".." in raw:
        raise ValueError("Invalid OTA branch name: {!r}".format(branch))
    for seg in raw.split("/"):
        if not seg or seg == ".":
            raise ValueError("Invalid OTA branch segment in {!r}".format(branch))
        for ch in seg:
            if not (("0" <= ch <= "9") or ("a" <= ch <= "z") or ("A" <= ch <= "Z") or (ch in "._-")):
                raise ValueError("Invalid character {!r} in OTA branch {!r}".format(ch, branch))
    return raw


def branch_to_tag(branch):
    """Map sanitized branch `feat/asym-ota` -> `preview-feat--asym-ota` release tag."""
    return "preview-" + sanitize_branch(branch).replace("/", "--")


def extract_commit(version):
    """Extract short commit SHA suffix after `+` (e.g. `2026.12.0.dev0+a1b2c3d` -> `a1b2c3d`)."""
    s = str(version or "").strip()
    if "+" in s:
        return s.split("+", 1)[1].strip()[:12]
    if ".ci." in s or "-ci." in s:
        parts = s.split(".")
        if len(parts) >= 4:
            return parts[-1].strip()[:12]
    return ""


def parse_calver(version):
    """Parse CalVer (`YYYY.M.P`, `YYYY.M.0bN`, `YYYY.M.0.devYYYYMMDD`) or legacy SemVer."""
    s = str(version or "").strip()
    if not s:
        raise ValueError("Empty version string")
    if "+" in s:
        s = s.split("+", 1)[0]
    legacy_v = False
    if s.startswith("v") or s.startswith("V"):
        legacy_v = True
        s = s[1:]
    if "-" in s:
        core, pre = s.split("-", 1)
        parts = core.split(".")
        if len(parts) != 3 or not (parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit()):
            raise ValueError("Invalid version: {!r}".format(version))
        rank = 1 if "beta" in pre.lower() else 0
        pnum = 0
        digits = ""
        for ch in pre:
            if ch.isdigit():
                digits += ch
            elif digits:
                break
        if digits:
            pnum = int(digits)
        return (int(parts[0]), int(parts[1]), int(parts[2]), rank, pnum)

    dev_num = None
    beta_num = None
    if ".dev" in s:
        core, dpart = s.split(".dev", 1)
        if not dpart.isdigit():
            raise ValueError("Invalid devel version: {!r}".format(version))
        dev_num = int(dpart)
    else:
        core = s
        b_idx = core.find("b")
        if b_idx > 0:
            bpart = core[b_idx + 1 :]
            if not bpart.isdigit():
                raise ValueError("Invalid beta version: {!r}".format(version))
            beta_num = int(bpart)
            core = core[:b_idx]

    parts = core.split(".")
    if len(parts) != 3 or not (parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit()):
        raise ValueError("Invalid version: {!r}".format(version))
    y, m, pat = int(parts[0]), int(parts[1]), int(parts[2])
    if y >= 2000:
        if legacy_v or (len(parts[1]) > 1 and parts[1][0] == "0") or m < 1 or m > 12:
            raise ValueError("Invalid CalVer month/prefix: {!r}".format(version))
    if dev_num is not None:
        return (y, m, pat, 0, dev_num)
    if beta_num is not None:
        return (y, m, pat, 1, beta_num)
    return (y, m, pat, 2, 0)


def channel_from_version(version):
    """Infer channel (`devel` | `beta` | `stable`) from a CalVer/legacy version string."""
    try:
        rank = parse_calver(version)[3]
        return ("devel", "beta", "stable")[rank]
    except ValueError:
        return "stable"


def compare_versions(a, b):
    """Compare two versions numerically (`-1` if `a < b`, `0` if eq, `1` if `a > b`)."""
    _ota_c = globals().get("sys_ota")
    cmp_fn = getattr(_ota_c, "compare_versions", None) if _ota_c is not None else None
    if cmp_fn is not None:
        try:
            return int(cmp_fn(str(a), str(b)))
        except Exception:
            pass
    ka = parse_calver(a)
    kb = parse_calver(b)
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    return 0


def parse_semver(version):
    """Parse a SemVer/CalVer string into `(major_or_year, minor_or_month, patch, pre)`."""
    clean = str(version or "").strip()
    if clean.startswith("v"):
        clean = clean[1:]
    if "+" in clean:
        clean = clean.split("+", 1)[0]
    if "-" in clean:
        core, pre = clean.split("-", 1)
    elif ".dev" in clean:
        core, dpart = clean.split(".dev", 1)
        pre = "dev." + dpart
    elif "b" in clean:
        idx = clean.find("b")
        core, pre = clean[:idx], "beta." + clean[idx + 1 :]
    else:
        core, pre = clean, ""
    parts = core.split(".")
    if len(parts) != 3 or not (parts[0].isdigit() and parts[1].isdigit() and parts[2].isdigit()):
        raise ValueError("Invalid semantic version: {!r}".format(version))
    return (int(parts[0]), int(parts[1]), int(parts[2]), pre)


def is_newer_version(candidate, current):
    """Return True if `candidate` CalVer/SemVer is strictly newer than `current`."""
    return compare_versions(candidate, current) > 0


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
    """Match a schema v1/v2 channel manifest against the running board/chip/slot/modules."""
    if not isinstance(manifest, dict):
        raise ValueError("Unsupported OTA manifest schema")
    sver = manifest.get("schema_version")
    if sver is not None and sver not in (1, 2):
        raise ValueError("Unsupported OTA manifest schema")
    if sver is None and not (manifest.get("version") and isinstance(manifest.get("boards"), dict)):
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
        man_ch = str(manifest.get("channel", "") or "").strip().lower()
        if man_ch == "custom":
            man_br = str(manifest.get("branch", "") or "")
            raise ValueError(
                "BOARD_NOT_IN_PREVIEW: board '{}' not in preview manifest for '{}'".format(
                    board_id, man_br
                )
            )
        raise ValueError("No firmware entry for board '{}'".format(board_id))

    entry = dict(base_entry)
    selected_variant = str(entry.get("build_profile", "default") or "default")
    variants = base_entry.get("variants")
    if cur_profile != "default" and isinstance(variants, dict) and isinstance(variants.get(cur_profile), dict):
        entry.update(variants[cur_profile])
        selected_variant = cur_profile

    entry_chip = str(entry.get("chip") or entry.get("mcu") or "").lower()
    if chip and entry_chip and entry_chip != str(chip).lower():
        raise ValueError("Chip mismatch: manifest has {}, device is {}".format(entry_chip, chip))

    min_ota0 = int(entry.get("min_ota0_size", 0) or 0)
    if slot_size > 0 and min_ota0 > 0 and slot_size < min_ota0:
        raise ValueError(
            "Partition ota_0 ({} B) smaller than required min_ota0_size ({} B); reflash full.bin".format(
                slot_size, min_ota0
            )
        )

    ota_size = int(entry.get("ota_size", entry.get("size", 0)) or 0)
    if slot_size > 0 and ota_size > slot_size:
        raise ValueError("OTA image ({} B) exceeds slot size ({} B)".format(ota_size, slot_size))

    rel_ver = str(manifest.get("version") or manifest.get("release_version") or "0.0.0").lstrip("v")
    min_ver = str(entry.get("min_kernel_version", "0.0.0"))
    try:
        if parse_calver(cur_ver)[:3] < parse_calver(min_ver)[:3]:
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

    target_ch = normalize_channel(manifest.get("channel") or channel_from_version(rel_ver))
    running_ch = channel_from_version(cur_ver)
    nvs_ch = str(ota_st.get("ota_channel", "") or "").strip().lower()
    if nvs_ch == "custom" and (current_version is None or "+" in str(cur_ver)):
        running_ch = "custom"
    cross_channel = target_ch != running_ch
    man_commit = str(manifest.get("commit", "") or "").strip()
    cur_commit = extract_commit(cur_ver)
    try:
        if target_ch == "custom":
            if running_ch != "custom":
                update_avail = True
            elif man_commit and cur_commit:
                update_avail = man_commit != cur_commit
            elif man_commit:
                update_avail = man_commit not in str(cur_ver)
            else:
                update_avail = rel_ver != str(cur_ver).lstrip("v")
        elif cross_channel:
            # RFC v2 §3.1: allow cross-channel switches including downgrades (e.g. devel -> stable)
            update_avail = True
        elif target_ch == "devel" and man_commit and (cur_commit != man_commit and man_commit not in str(cur_ver)):
            update_avail = True
        else:
            update_avail = is_newer_version(rel_ver, cur_ver)
    except ValueError:
        update_avail = rel_ver != str(cur_ver).lstrip("v")

    ota_bin = entry.get("ota_bin", "")
    ota_sha = str(entry.get("ota_sha256") or entry.get("sha256") or "")
    target_repo = repo or cfg.get("ota_repo", "PylotOS/pylotos")
    url = entry.get("ota_url") or _gh_dl_url(target_repo, rel_ver, ota_bin)

    rec_map = manifest.get("recovery") or {}
    rec_entry = rec_map.get(str(chip).lower()) if isinstance(rec_map, dict) else None
    rec_info = None
    if isinstance(rec_entry, dict) and (rec_entry.get("bin") or rec_entry.get("url")):
        rbin = rec_entry.get("bin") or "recovery-{}.bin".format(str(chip).lower())
        rec_info = {
            "bin": rbin,
            "size": int(rec_entry.get("size", 0) or 0),
            "sha256": str(rec_entry.get("sha256", "") or ""),
            "sig": str(rec_entry.get("sig", "") or ""),
            "url": rec_entry.get("url") or _gh_dl_url(target_repo, rel_ver, rbin),
        }

    return {
        "board_id": board_id,
        "chip": chip,
        "current_version": cur_ver,
        "release_version": rel_ver,
        "version": rel_ver,
        "commit": man_commit,
        "running_channel": running_ch,
        "cross_channel": cross_channel,
        "channel": target_ch,
        "ota_schema": man_schema or dev_schema or "legacy",
        "build_profile": selected_variant,
        "modules": list(target_modules) if target_modules is not None else None,
        "module_diff": diff,
        "update_available": update_avail,
        "ota_bin": ota_bin,
        "ota_size": ota_size,
        "ota_sha256": ota_sha,
        "ota_sig": str(entry.get("ota_sig", "") or ""),
        "url": url,
        "recovery": rec_info,
    }


def _http_get_json(url):
    """Fetch JSON over verified-TLS HTTPS (`sys_ota.http_get`, `urequests`, or `urllib`)."""
    if hasattr(sys_ota, "http_get") and str(url).startswith("https://"):
        try:
            import gc

            gc.collect()
        except Exception:
            pass
        try:
            status, body, _etag = sys_ota.http_get(url, _UA, 131072)
        except OSError as exc:
            # On no-PSRAM boards (e.g. Cardputer ADV), pause Core 0 HTTP/SSH briefly for TLS DMA headroom
            code = exc.args[0] if exc.args else None
            if code not in (257, 28674, 0x101, 0x7002):
                raise
            restarted = False
            try:
                import sys_web  # type: ignore

                st = sys_web.status() if hasattr(sys_web, "status") else {}
                if st.get("running") and hasattr(sys_web, "stop"):
                    sys_web.stop()
                    restarted = True
                    try:
                        import gc

                        gc.collect()
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                status, body, _etag = sys_ota.http_get(url, _UA, 131072)
            finally:
                if restarted:
                    try:
                        from pylotos.services import web_service

                        web_service.sync_admin()
                    except Exception:
                        pass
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
            "ota_channel": self.get_channel(),
            "ota_branch": self.get_branch(),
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

    def get_channel(self):
        """Return the active OTA release channel (`stable` | `beta` | `devel` | `custom`)."""
        fn = getattr(sys_ota, "get_channel", None)
        if fn is not None:
            try:
                return normalize_channel(fn())
            except Exception:
                pass
        return normalize_channel(cfg.get("ota_channel", "stable"))

    def set_channel(self, channel):
        """Validate and persist `channel` (`stable` | `beta` | `devel` | `custom`) to NVS."""
        ch = normalize_channel(channel)
        if ch != "custom":
            cfg.update({"ota_channel": ch, "ota_branch": ""}, save=True)
        else:
            cfg.set("ota_channel", ch, save=True)
        fn = getattr(sys_ota, "set_channel", None)
        if fn is not None:
            try:
                fn(ch)
            except Exception:
                pass
        return ch

    def get_branch(self):
        """Return the active custom OTA branch name, or `""` when on a public channel."""
        fn = getattr(sys_ota, "get_branch", None)
        if fn is not None:
            try:
                val = str(fn() or "").strip()
                if val:
                    return val
            except Exception:
                pass
        return str(cfg.get("ota_branch", "") or "").strip()

    def set_branch(self, branch, verify_remote=True, repo=None):
        """Switch the device to a custom preview branch (`feat/asym-ota`) with remote validation."""
        b = sanitize_branch(branch)
        if verify_remote:
            man = self.fetch_manifest(repo=repo, channel="custom", branch=b)
            desc = hal.describe()
            bid = desc.get("board_id", "")
            boards = man.get("boards") if isinstance(man, dict) else {}
            if bid and not isinstance((boards or {}).get(bid), dict):
                raise ValueError(
                    "BOARD_NOT_IN_PREVIEW: board '{}' not in preview manifest for '{}'".format(bid, b)
                )
        cfg.update({"ota_channel": "custom", "ota_branch": b}, save=True)
        fn = getattr(sys_ota, "set_branch", None)
        if fn is not None:
            try:
                fn(b)
            except Exception:
                pass
        return b

    def fetch_manifest(self, repo=None, channel=None, branch=None):
        """Download the static channel/branch manifest (`pylotos.org/channels/...`) with GitHub fallback."""
        target_repo = repo or cfg.get("ota_repo", "PylotOS/pylotos")
        ch = normalize_channel(channel or self.get_channel())
        if ch == "custom":
            b = sanitize_branch(branch or self.get_branch())
            if target_repo == "PylotOS/pylotos":
                try:
                    return _http_get_json("{}/branches/{}.json".format(CHANNEL_MANIFEST_BASE, b))
                except OSError as exc:
                    msg = str(exc)
                    if "HTTP 404" in msg:
                        # Fallback to rolling preview tag manifest before reporting closed
                        try:
                            return _http_get_json(
                                "https://github.com/{}/releases/download/{}/{}.json".format(
                                    target_repo, branch_to_tag(b), "manifest"
                                )
                            )
                        except OSError as exc2:
                            if "HTTP 404" in str(exc2):
                                raise ValueError(
                                    "BRANCH_CLOSED: preview manifest not found for branch '{}'".format(b)
                                ) from exc2
                            raise
                except Exception:
                    pass
            return _http_get_json(
                "https://github.com/{}/releases/download/{}/manifest.json".format(
                    target_repo, branch_to_tag(b)
                )
            )

        if target_repo == "PylotOS/pylotos":
            try:
                return _http_get_json("{}/{}.json".format(CHANNEL_MANIFEST_BASE, ch))
            except Exception:
                pass

        if ch == "stable":
            return _http_get_json("https://github.com/{}/releases/latest/download/manifest.json".format(target_repo))
        if ch == "devel":
            try:
                return _http_get_json("https://github.com/{}/releases/download/devel-latest/devel.json".format(target_repo))
            except Exception:
                pass

        for rel in _http_get_json("https://api.github.com/repos/{}/releases?per_page=10".format(target_repo)):
            if rel.get("draft"):
                continue
            for asset in rel.get("assets", ()):
                if asset.get("name") == "manifest.json":
                    manifest = _http_get_json(asset["browser_download_url"])
                    if ch == "devel" or manifest.get("channel") in (ch, "stable"):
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
