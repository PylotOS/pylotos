# PylotOS 3-Channel Release Train, Custom Branch OTA & CalVer Policy (RFC v2)

PylotOS uses a **3-channel Git promotion model** (`devel` → `beta` → `stable`) plus **on-demand custom-branch OTA previews** (`feat/*`, `fix/*`) and **Monthly CalVer (`YYYY.M.P`)** versioning.

## 1. Branch Topology

| Branch | Role | Allowed Sources | Merge Strategy |
| :--- | :--- | :--- | :--- |
| **`devel`** *(Default)* | Daily integration for the upcoming monthly release | `feat/*`, `fix/*`, `docs/*`, `ci/*`, back-merge | Short-lived PRs: **Squash & Merge** (Conventional Commits) |
| **`beta`** | Pre-release feature freeze & public testing | `devel`, cherry-picked `fix/*`, `hotfix/*` back-merge | Promotion: **Fast-Forward or Merge Commit** (*no squash*) |
| **`stable`** | Hardware-verified production releases & `pylotos.org` website source | `beta` or `hotfix/*` only | Promotion: **Fast-Forward or Merge Commit** (*no squash*) |
| **`custom` (`feat/*`, `fix/*`)** | Developer feature branches with optional remote OTA preview | Branched from `devel` | Auto-cleaned on branch delete (`cleanup-preview.yml`) |
| **`channels-data`** *(Orphan)* | Static JSON manifest overlay (`channels/*.json`, `channels/branches/*.json`) | CI `release.yml`, `custom-branch-preview.yml`, `cleanup-preview.yml` | Serialized via `channels-data-publish` concurrency + rebase |
| **`hotfix/*`** | Urgent `stable` fixes (boot, OTA, security) | Branched from `stable` | Merge to `stable`, then mandatory back-merge to `beta` & `devel` |

## 2. CalVer (`YYYY.M.P`) Versioning & Release Cadence

Single source of truth: root `VERSION` file (no leading zero in month, no `v` tag prefix, max 31 chars for ESP-IDF `PROJECT_VER`).

| Channel | Format | Example | Release Type / Tag |
| :--- | :--- | :--- | :--- |
| **`stable`** | `YYYY.M.P` | `2026.12.0`, `2026.12.1` | `2026.12.0` (`Latest`) |
| **`beta`** | `YYYY.M.0bN` | `2026.12.0b0`, `2026.12.0b1` | `2026.12.0b0` (Pre-release) |
| **`devel`** | `YYYY.M.0.devYYYYMMDD` | `2026.12.0.dev20261207` | Rolling **`devel-latest`** Pre-release (**manual `workflow_dispatch`**, no nightly cron) |
| **`custom`** | `YYYY.M.0.dev0+<sha7>` | `2026.12.0.dev0+a1b2c3d` | Rolling **`preview-<slug>`** Pre-release (manual `workflow_dispatch` or `ota-preview` same-repo PR label) |

Numeric comparison key across C (`cmodules/sys_ota/include/pylot_ota_nvs.h`), Python (`tools/calver.py`, `kernel/pylotos/ota.py`), and Web Flasher:
`(year, month, patch, channel_rank, pre_num)` where `devel=0`, `beta=1`, `stable=2`.
In `custom` mode, update eligibility compares `remote.commit != running.commit` so every push or revert installs cleanly without bumping version numbers.

## 3. Channel Manifests & Immutable LKG Anchor

- Static manifests on `pylotos.org`:
  - `https://pylotos.org/channels/{stable,beta,devel}.json`
  - `https://pylotos.org/channels/branches/<branch>.json` (e.g. `channels/branches/feat/asym-ota.json`)
- CLI: `ota channel` / `ota channel <stable|beta|devel>` / `ota branch <name>` + `ota check` / `ota update`.
- **Immutable LKG Anchor Rule (`sys_ota_confirm_boot`):** `lkg_url` / `lkg_sha` in `pylot_ota` NVS are promoted **ONLY** when `ota_channel` is `stable` or `beta` AND `target_url` is `https://...` — never on `devel`, `custom`, or local LAN Push (`target_*` keys are scrubbed after `confirm_boot()`).
- **Anti-Rollback Rule:** `CONFIG_BOOTLOADER_APP_SECURE_VER` must **never** be incremented on `devel`, `beta`, or feature branches (enforced by CI).

## 4. Local Build & USB-less Remote LAN Push Workflow

```powershell
# 1. Inspect WSL2 ESP-IDF v5.5.6 / Docker / native Windows Push readiness
uv run python tools/local_build.py --doctor

# 2. Build locally in WSL2 (ext4 ccache) + run ruff & pytest + push over LAN/VPN (:8266)
uv run python tools/local_build.py --board m5stack_cardputer_adv --verify --push 10.181.47.65 --ota-key <key>

# Or push an already built *-ota.bin directly from native Windows Python:
uv run python tools/ota_push.py --host 10.181.47.65 --bin dist/m5stack_cardputer_adv/pylotos-m5stack_cardputer_adv-*-ota.bin
```

## 5. Mandatory Remote HIL Verification Before `stable` Promotion

1. Flash `stable` via Web Flasher (or verify `ota_channel=stable` + LKG URL).
2. Switch to custom branch preview (`ota branch <feat/...>` + `ota update`) → verify `ota channel` shows `[custom: ...]` and preserved `stable` LKG anchor.
3. Push an updated commit to the preview branch → `ota update` updates via commit SHA difference while `devel` manifest stays untouched.
4. Boot-failure test or branch deletion → verify Recovery restores `stable` `lkg_url` cleanly or `ota check` reports `BRANCH_CLOSED` and `ota channel stable` + `ota update` restores `stable`.
