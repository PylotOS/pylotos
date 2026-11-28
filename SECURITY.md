# Security Policy

## Security Architecture

PylotOS is designed with defense-in-depth for connected ESP32 devices:

1. **OTA Transport & Integrity:**
   - All firmware updates use HTTPS with full certificate verification via ESP-IDF's `esp_crt_bundle` (no disabled TLS verification).
   - Every OTA binary is verified against its expected SHA-256 digest before switching the boot partition.
   - Hardware rollback (`CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y`) ensures failed or unconfirmed boots revert automatically to the previous working partition.
2. **Zero Hardcoded Secrets:**
   - Wi-Fi credentials and optional GitHub tokens are never compiled into firmware binaries. They reside exclusively in the device's `nvs` partition (`sys_cfg` namespace).
3. **Cloud-Free LAN Dev Bridge:**
   - The local WebSocket developer bridge is disabled by default in production mode.
   - When enabled, authentication requires an ephemeral 6-digit PIN generated via hardware RNG (`esp_random()`) with brute-force backoff.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.
Instead, use GitHub's **Private Vulnerability Reporting** ("Security" tab -> "Report a vulnerability") on `PylotOS/pylotos`. We aim to acknowledge reports within 72 hours.
