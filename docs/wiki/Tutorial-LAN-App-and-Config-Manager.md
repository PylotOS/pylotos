# Tutorial: LAN App Manager, Per-Device Configs & Git Auto-Pull

PylotOS preserves the LittleFS `/apps` user partition across Dual-OTA operating system updates, and provides a browser-native **LAN Fleet App & Config Studio** at **[https://pylotos.org/apps/](https://pylotos.org/apps/)** (no desktop CLI required).

---

## 1. Architecture: Shared Code, Per-Device Config

When running the same MicroPython application across multiple M5Stack boards, store configuration separately from Python code using `pylotos.app_config`:

```python
import hal
from pylotos import app_config

# Automatically loads & deep-merges /apps/<app>.json over defaults
cfg = app_config.load({
    "node": "pylot-node",
    "role": "sensor",
    "interval_ms": 2000,
})

TELEMETRY = {"node": cfg["node"], "ticks": 0}

def on_ping(arg=None):
    hal.beep(1046, 50, 40)
    return {"node": cfg["node"], "arg": arg}

ACTIONS = {"ping": on_ping}
```

> Both `APP_CONFIG` and `app_config` are injected automatically when launched via PylotOS (`AppRunnerScreen`), and `from pylotos import app_config` also works directly from the REPL or unit tests.

---

## 2. 3-Layer Per-Device Config Engine (`pylotos.org/apps/`)

In the Studio (**Base Config (.json)** + **Per-Device Overrides** tabs):

1. **Shared Base Config:** Define common JSON keys and template variables (`{{hostname}}`, `{{ip}}`, `{{mac}}`, `{{board_id}}`, `{{index1}}`), including typed blocks such as `{"$int": "{{index1}}"}`.
2. **Per-Device Overrides:** Override specific keys per board (for example, calibration offsets or node roles) and use **Pull Live Configs** to inspect `/apps/<app>.json` directly from each board.
3. **4 Deploy Modes:**
   - **Code + Merge Config** *(default)*: uploads `.py`, keeps `.bak` backup of previous `.py`, and deep-merges config onto existing device overrides.
   - **Code Only**: updates Python logic while keeping each device's `/apps/<app>.json` untouched.
   - **Config Only**: updates and optionally restarts apps without touching `.py` files.
   - **Code + Overwrite Config**: replaces `/apps/<app>.json` completely.

---

## 3. GitHub Source & Live Watchers (`Watch Git` & `Watch IDE`)

Open the **GitHub Repo** tab in [pylotos.org/apps/](https://pylotos.org/apps/):

- **Public & Private Repos:** Paste `owner/repo` or any GitHub URL (including `/tree/<branch>/<subfolder>`). For private repositories, enter a browser Personal Access Token (`github_pat_...`); it is sent only to `api.github.com` and never leaves your browser unless you explicitly opt in to Device NVS storage below.
- **Branch / Tag / Commit Selection:** Pick an exact branch, tag, or historical commit SHA, preview commit drift (`@sha7` badges) across your fleet, and click **Select Outdated Commit**.
- **Watch Git Branch (ETag Auto-Deploy):** Polls the branch head using conditional `If-None-Match` (`304 Not Modified` uses zero API quota) and automatically parallel-deploys new commits when you `git push`.
- **Watch Folder (IDE):** In Chrome/Edge, link any local project folder to live-reload and deploy `.py` files across selected boards every time you press `Ctrl+S`.

---

## 4. Autonomous On-Device Git Auto-Pull (`git_sync`)

Headless or field-deployed boards can also pull GitHub updates **on their own** directly over verified TLS (`sys_ota.http_get` with ESP-IDF's Mozilla root CA bundle), even when your PC browser is closed:

1. In the **Autonomous Device Git Auto-Pull** panel (or via USB `pylot> apps git ...`), enable Auto-Pull, choose **Pull on Boot** and/or a poll interval (`60s`–`3600s`).
2. For private repositories, tick **Store PAT in Device NVS (Write-Only)**. PylotOS stores `gh_token` in encrypted/protected NVS (`SECRET_KEYS` / `HARD_DENIED_KEYS`): it is **masked as `********`** in `config`, hard-denied by `pylotos.policy` over LAN, and exposed only as `"has_token": true` on `/api/apps/git/status`.
3. **Automatic 5s Crash-Rollback & `G0` Safe-Boot:** Before overwriting an app, PylotOS saves `.bak`. If a newly pulled commit raises an uncaught exception within 5 seconds of startup, PylotOS automatically restores the previous `.bak` file. Hold `G0` / `BtnA` during boot to skip auto-started apps (`boot_mode="app"`) and enter the launcher.

---

## 5. USB `pylot>` CLI Reference (`apps`)

```text
pylot> apps                               # List installed /apps, [RUN,BOOT,CFG,BAK], LittleFS space
pylot> apps run fleet_demo                # Start app on device
pylot> apps stop                          # Cooperatively stop running app
pylot> apps config fleet_demo {"interval_ms": 1000}
pylot> apps rollback fleet_demo           # Restore previous .bak copy
pylot> apps autostart fleet_demo          # Auto-run on boot (hold G0 to bypass)
pylot> apps git set owner/repo main apps/sensor
pylot> apps git token github_pat_...      # Save write-only NVS token (or `clear`)
pylot> apps git enable                    # Enable boot/periodic HTTPS Git pull
pylot> apps git sync force                # Trigger immediate TLS pull now
```
