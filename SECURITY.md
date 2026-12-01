# Security Policy

## Security Architecture

PylotOS is designed with defense-in-depth across ESP-IDF `v5.5.6` (mitigating ESP-TEE `CVE-2026-45328`), MicroPython `v1.29.0`, and pure-C HAL/network services:

1. **Unified Hybrid Asymmetric Recovery-OTA (`asym-v1`) & ECDSA-P256 Signing:**
   - All HTTPS firmware downloads verify TLS certificates via ESP-IDF's `esp_crt_bundle` (Main OS) or pinned root CAs (Recovery `ota_1`).
   - Every staged firmware image requires a mandatory 64-char SHA-256 digest and ESP-IDF app header validation (`0xE9` + `0xABCD5432`) **before** erasing `ota_0`.
   - `tools/sign_release.py` supports detached ECDSA-P256 (`secp256r1`, domain-separated `"pylotos-ota-v1:" + sha256`) release manifest signatures (`ota_sig`, `recovery.<chip>.sig`), verified natively in `sys_ota` and `recovery/` whenever `PYLOTOS_OTA_PUBKEY_PEM` is embedded at build time.
   - Hardware rollback (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y`) and health-gated `sys_ota.confirm_boot()` ensure unconfirmed boots automatically revert to `ota_1` and self-heal from Last-Known-Good (LKG).
2. **Opt-In Hardware Security Profiles (`tools/build.py --security-profile`):**
   - `hmac_nvs` — Hardware HMAC-based NVS encryption (`nvs_keys @ 0x12000`, `4 KiB`).
   - `prod` — Secure Boot v2 + Flash Encryption + NVS Encryption + Anti-Rollback (production eFuse provisioning).
   - `virtual_efuse` — Safe Virtual eFuse simulation in flash for CI/dev testing without burning physical eFuses.
   - `tee_c6` — ESP32-C6 ESP-TEE hardware isolation overlay (requires ESP-IDF `>= v5.5.6`).
   - Reproducible builds (`CONFIG_APP_REPRODUCIBLE_BUILD=y`) are enabled by default across all boards.
3. **Zero Hardcoded Secrets & NVS Namespaces:**
   - Credentials are never compiled into firmware binaries. They reside exclusively in the device's `nvs` partition (`0x9000`, `24 KiB`) across three namespaces:
     - `pylotos` — Unified JSON configuration (Wi-Fi credentials, `admin_pass`/`ota_key`, optional `gh_token`, ACME DNS tokens).
     - `pylotos_tls` — Locally generated or Let's Encrypt ACME v2 TLS private keys and certificates.
     - `pylot_ota` — Asymmetric Recovery-OTA staging metadata, one-time push token, and LKG recovery pointer.
4. **Authenticated Remote Management & Runtime Policy Gate:**
   - Core 0 `sys_web` serves the App WebServer (`:80`/`:443` with TLS/ACME v2), Device Control Center Admin (`:8080`/`:8443`), and native SSHv2 (`:22`, password + Ed25519/RSA public-key auth).
   - `:8266` LAN OTA & Developer API uses single-use nonce + SHA-256 challenge-response (zero plaintext passwords on the wire) or physical on-device `ConfirmDialog` approval.
   - `pylotos.policy` enforces non-overridable `DENY` rules on remote reads of protected credential keys across both `:8266` (`lan_ota.py`) and `:8080`/`:8443` (`web_service.py`).
5. **Post-Mortem Flash ELF Core Dump (`coredump @ 0x13000`, `52 KiB`):**
   - Crash summaries are inspectable via `hal.coredump_info()`, `pylot> coredump`, and Diagnostics UI; raw ELF extraction (`GET :8266/api/diag/coredump?raw=1`) and erasure (`POST /api/diag/coredump/erase`) require an authenticated dev session token.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.
Instead, use GitHub's **Private Vulnerability Reporting** ("Security" tab -> "Report a vulnerability") on `PylotOS/pylotos`. We aim to acknowledge reports within 72 hours.
