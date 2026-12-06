# PylotOS 3-Channel Release Train & CalVer Policy

PylotOS uses a **3-channel Git promotion model** (`devel` → `beta` → `stable`) and **Monthly CalVer (`YYYY.M.P`)** versioning.

## 1. Branch Topology

| Branch | Role | Allowed Sources | Merge Strategy |
| :--- | :--- | :--- | :--- |
| **`devel`** *(Default)* | Daily integration for the upcoming monthly release | `feat/*`, `fix/*`, `docs/*`, `ci/*`, back-merge | Short-lived PRs: **Squash & Merge** (Conventional Commits) |
| **`beta`** | Pre-release feature freeze & public testing | `devel`, cherry-picked `fix/*`, `hotfix/*` back-merge | Promotion: **Fast-Forward or Merge Commit** (*no squash*) |
| **`stable`** | Hardware-verified production releases | `beta` or `hotfix/*` only | Promotion: **Fast-Forward or Merge Commit** (*no squash*) |
| **`hotfix/*`** | Urgent `stable` fixes (boot, OTA, security) | Branched from `stable` | Merge to `stable`, then mandatory back-merge to `beta` & `devel` |

## 2. CalVer (`YYYY.M.P`) Versioning

Single source of truth: root `VERSION` file (no leading zero in month, no `v` tag prefix, max 31 chars for ESP-IDF `PROJECT_VER`).

| Channel | Format | Example | Git Tag / Release |
| :--- | :--- | :--- | :--- |
| **`stable`** | `YYYY.M.P` | `2026.12.0`, `2026.12.1` | `2026.12.0` (`Latest`) |
| **`beta`** | `YYYY.M.0bN` | `2026.12.0b0`, `2026.12.0b1` | `2026.12.0b0` (Pre-release) |
| **`devel`** | `YYYY.M.0.devYYYYMMDD` | `2027.1.0.dev20261206` | Rolling `devel` Pre-release |

Numeric comparison key across C (`cmodules/sys_ota/include/pylot_ota_nvs.h`), Python (`tools/calver.py`, `kernel/pylotos/ota.py`), and Web Flasher:
`(year, month, patch, channel_rank, pre_num)` where `devel=0`, `beta=1`, `stable=2`.

## 3. Channel Manifests & Device Switching

- Static manifests: `https://pylotos.org/channels/{stable,beta,devel}.json`
- CLI: `ota channel` / `ota channel <stable|beta|devel>` + `ota check` / `ota update`
- Cross-channel switching allows downgrades (e.g. `devel` → `stable`) while preserving `lkg_url`/`lkg_sha` in `pylot_ota` NVS until health-gated boot confirmation.
- **Anti-Rollback Rule:** `CONFIG_BOOTLOADER_APP_SECURE_VER` must **never** be incremented on `devel` or `beta` (enforced by CI).

## 4. Mandatory HIL Verification Before `stable` Promotion

1. Flash `beta` via Web Flasher → verify `ota channel` reports `beta` and CalVer `YYYY.M.0bN`.
2. Switch `stable` → `devel` via `ota channel devel` + `ota update` (two-stage `ota_1` Recovery).
3. Downgrade `devel` → `stable` via `ota channel stable` + `ota update`.
4. Verify automatic LKG rollback when a broken `devel` image crashes before `confirm_boot()`.
