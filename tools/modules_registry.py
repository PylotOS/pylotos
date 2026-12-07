#!/usr/bin/env python3
"""Central PylotOS firmware module registry, profile resolver, and build generators.

Provides a single source of truth for:
1. All 32 selectable C/Python firmware modules and 3 protected core modules
   (`core_hal`, `sys_ota`, `core_os`) that always remain compiled into `ota_0`.
2. Named build presets (`default`, `minimal`, `vision_camera`, `headless_iot`,
   `industrial`, `full`) and SoC/Flash/PSRAM/dependency validation.
3. Self-describing firmware binary metadata parsing (`@@PYLOT_FW_META_V1:{...}`).
4. JSON and TOML build configuration load/save helpers.
5. Incremental-build-friendly CMake fragment (`pylotos_modules.cmake`) and
   frozen MicroPython manifest (`manifest.generated.py`) generators.
6. Serializable module catalog export for `tools/build_site.py` Web Flasher UI.
"""

from __future__ import annotations

import hashlib
import json
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

CORE_MODULES: tuple[str, ...] = ("core_hal", "sys_ota", "core_os")
FW_META_MARKER: bytes = b"@@PYLOT_FW_META_V1:"

BASE_CORE_KB_BY_CHIP: dict[str, int] = {
    "esp32": 1120,
    "esp32s3": 1160,
    "esp32c3": 1060,
    "esp32c6": 1140,
}

CATEGORIES: tuple[dict[str, str], ...] = (
    {"id": "ui_media", "title": "UI & Media"},
    {"id": "web_net", "title": "Web & Networking"},
    {"id": "wireless", "title": "Wireless & IoT"},
    {"id": "storage_sensors", "title": "Storage & Sensors"},
    {"id": "wired_industrial", "title": "Wired & Industrial"},
    {"id": "coproc_ai", "title": "Coprocessor & Edge AI"},
)


@dataclass(frozen=True)
class ModuleSpec:
    """Declarative metadata and build-system bindings for one selectable module."""

    id: str
    title: str
    category: str
    description: str
    est_flash_kb: int
    default_policy: str = "all"  # "all" | "xtensa" | "none"
    allowed_chips: tuple[str, ...] = ()
    min_flash_mb: int = 0
    min_psram_mb: int = 0
    recommended_psram_mb: int = 0
    depends_on: tuple[str, ...] = ()
    requires_any: tuple[str, ...] = ()
    cmake_var: str = ""
    legacy_defines: tuple[str, ...] = ()
    idf_components: tuple[str, ...] = ()
    sdkconfig_overlays: tuple[str, ...] = ()
    c_sources: tuple[str, ...] = ()
    frozen_entries: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.cmake_var:
            object.__setattr__(self, "cmake_var", f"PYLOTOS_MOD_{self.id.upper()}")


SELECTABLE_MODULES: dict[str, ModuleSpec] = {
    spec.id: spec
    for spec in (
        # --- UI & Media ---
        ModuleSpec(
            id="display_ui",
            title="Display & pylotos.ui",
            category="ui_media",
            description="SPI/I2C LCD/OLED DMA driver, boot splash, and frozen pylotos.ui toolkit",
            est_flash_kb=95,
            default_policy="all",
            idf_components=("esp_lcd",),
            c_sources=("drivers/display/panel_mipi_spi.c", "drivers/display/boot_splash.c"),
            frozen_entries=(
                'package("pylotos/ui", base_path="../libs/pylotos-sdk/src")',
                'module("pylotos/apps/launcher.py", base_path=".")',
                'module("pylotos/apps/settings.py", base_path=".")',
                'module("pylotos/apps/diagnostics.py", base_path=".")',
            ),
        ),
        ModuleSpec(
            id="lvgl",
            title="LVGL Graphics Engine",
            category="ui_media",
            description="Opt-in LVGL C-HAL profile (requires >= 4 MiB PSRAM and Display UI)",
            est_flash_kb=320,
            default_policy="none",
            min_psram_mb=4,
            depends_on=("display_ui",),
            legacy_defines=("PYLOTOS_ENABLE_LVGL",),
            sdkconfig_overlays=("sdkconfig.lvgl",),
        ),
        ModuleSpec(
            id="audio_stream",
            title="Full-Duplex I2S Audio",
            category="ui_media",
            description="Core 0 DMA full-duplex I2S TX/RX audio subsystem",
            est_flash_kb=35,
            default_policy="xtensa",
            legacy_defines=("PYLOTOS_ENABLE_AUDIO_STREAM",),
            idf_components=("esp_driver_i2s",),
        ),
        ModuleSpec(
            id="camera",
            title="Camera C-HAL Slot",
            category="ui_media",
            description="DVP/CSI camera HAL slot (HAL_CAP_CAMERA + sdkconfig.camera; ESP32/S3)",
            est_flash_kb=180,
            default_policy="none",
            allowed_chips=("esp32", "esp32s3"),
            recommended_psram_mb=4,
            legacy_defines=("PYLOTOS_ENABLE_CAMERA",),
            sdkconfig_overlays=("sdkconfig.camera",),
        ),
        # --- Web & Networking ---
        ModuleSpec(
            id="web_ui",
            title="Web Dashboard (:80/:443)",
            category="web_net",
            description="Core 0 native C HTTP/HTTPS App Dashboard + embedded webui_assets.h",
            est_flash_kb=85,
            default_policy="all",
            idf_components=("esp_http_server", "esp_https_server"),
        ),
        ModuleSpec(
            id="web_admin",
            title="Web Control Center (:8080/:8443)",
            category="web_net",
            description="Core 0 native C Admin Web UI + embedded admin_assets.h",
            est_flash_kb=95,
            default_policy="all",
            idf_components=("esp_http_server", "esp_https_server"),
        ),
        ModuleSpec(
            id="acme",
            title="Let's Encrypt ACME v2",
            category="web_net",
            description="Automatic HTTP-01 / DNS-01 TLS certificate renewal client",
            est_flash_kb=35,
            default_policy="all",
            requires_any=("web_ui", "web_admin"),
        ),
        ModuleSpec(
            id="sshd",
            title="Native C SSHv2 Server (:22)",
            category="web_net",
            description="Core 0 SSHv2 server with PTY resize and Core 1 TTY/TUI bridge",
            est_flash_kb=45,
            default_policy="all",
        ),
        ModuleSpec(
            id="tui",
            title="ANSI Admin TUI",
            category="web_net",
            description="Windowed mc/menuconfig-style Control Center TUI over USB/SSH",
            est_flash_kb=22,
            default_policy="all",
            frozen_entries=('module("pylotos/tui.py", base_path=".")',),
        ),
        ModuleSpec(
            id="mdns",
            title="Native mDNS (<host>.local)",
            category="web_net",
            description="espressif__mdns advertisement (_pylotos._tcp, _http._tcp, _ssh._tcp)",
            est_flash_kb=28,
            default_policy="all",
            frozen_entries=('module("pylotos/mdns.py", base_path=".")',),
        ),
        ModuleSpec(
            id="improv",
            title="Improv Wi-Fi & Captive DNS",
            category="web_net",
            description="First-boot Captive Portal DNS hijack and Improv Serial/BLE provisioning",
            est_flash_kb=18,
            default_policy="all",
            frozen_entries=(
                'module("pylotos/improv.py", base_path=".")',
                'module("pylotos/captive_dns.py", base_path=".")',
            ),
        ),
        ModuleSpec(
            id="git_sync",
            title="GitHub Auto-Pull Sync",
            category="web_net",
            description="Autonomous device-side GitHub repository sync for /apps",
            est_flash_kb=16,
            default_policy="all",
            frozen_entries=('module("pylotos/git_sync.py", base_path=".")',),
        ),
        ModuleSpec(
            id="wireguard",
            title="WireGuard VPN",
            category="web_net",
            description="Opt-in Curve25519 + ChaCha20-Poly1305 WireGuard VPN tunnel support",
            est_flash_kb=30,
            default_policy="none",
            legacy_defines=("PYLOTOS_ENABLE_WIREGUARD",),
            sdkconfig_overlays=("sdkconfig.wireguard",),
        ),
        ModuleSpec(
            id="modem_ppp",
            title="Cellular esp_modem PPPoS",
            category="web_net",
            description="Opt-in cellular AT modem + lwIP PPP-over-Serial WAN failover",
            est_flash_kb=45,
            default_policy="none",
            legacy_defines=("PYLOTOS_ENABLE_MODEM",),
            sdkconfig_overlays=("sdkconfig.modem_ppp",),
        ),
        # --- Wireless & IoT ---
        ModuleSpec(
            id="ble_dfu",
            title="BLE DFU Field OTA",
            category="wireless",
            description="Secondary NimBLE GATT firmware update transport (pylotos.ble_dfu)",
            est_flash_kb=14,
            default_policy="all",
            frozen_entries=('module("pylotos/ble_dfu.py", base_path=".")',),
        ),
        ModuleSpec(
            id="ir",
            title="Hardware RMT Infrared",
            category="wireless",
            description="RMT v2 carrier-modulated infrared TX/RX driver (hal.ir)",
            est_flash_kb=18,
            default_policy="all",
            legacy_defines=("PYLOTOS_ENABLE_IR",),
            idf_components=("esp_driver_rmt",),
            c_sources=("drivers/wireless/hal_ir_rmt.c",),
        ),
        ModuleSpec(
            id="rf_sx1262",
            title="LoRa SX1262 Sub-GHz",
            category="wireless",
            description="SX1262 shared-SPI LoRa radio + EU868/US915 ISM duty-cycle enforcer",
            est_flash_kb=22,
            default_policy="xtensa",
            legacy_defines=("PYLOTOS_ENABLE_RF_SX1262",),
            c_sources=("drivers/wireless/hal_rf_sx1262.c",),
        ),
        ModuleSpec(
            id="rf_cc1101",
            title="CC1101 Sub-GHz Transceiver",
            category="wireless",
            description="TI CC1101 OOK/FSK Sub-GHz transceiver C-HAL driver",
            est_flash_kb=14,
            default_policy="xtensa",
            legacy_defines=("PYLOTOS_ENABLE_RF_CC1101",),
            c_sources=("drivers/wireless/hal_rf_cc1101.c",),
        ),
        ModuleSpec(
            id="nfc",
            title="13.56 MHz NFC / RFID",
            category="wireless",
            description="WS1850S / MFRC522 / PN532 NFC reader C-HAL driver (hal.nfc)",
            est_flash_kb=16,
            default_policy="xtensa",
            legacy_defines=("PYLOTOS_ENABLE_NFC",),
            c_sources=("drivers/wireless/hal_nfc_mfrc522.c",),
        ),
        ModuleSpec(
            id="gnss",
            title="GNSS NMEA / UBX Parser",
            category="wireless",
            description="Zero-copy NMEA-0183 / UBX-NAV-PVT GPS/GNSS driver (hal.gnss)",
            est_flash_kb=10,
            default_policy="xtensa",
            legacy_defines=("PYLOTOS_ENABLE_GNSS",),
            c_sources=("drivers/wireless/hal_gnss.c",),
        ),
        ModuleSpec(
            id="ieee802154",
            title="IEEE 802.15.4 / Thread / Zigbee",
            category="wireless",
            description="Native ESP32-C6 802.15.4 raw MAC / Thread / Zigbee radio stack",
            est_flash_kb=65,
            default_policy="none",
            allowed_chips=("esp32c6",),
            idf_components=("ieee802154",),
            sdkconfig_overlays=("sdkconfig.c6_802154",),
            c_sources=("drivers/wireless/hal_802154.c",),
        ),
        ModuleSpec(
            id="mqtt_ha",
            title="Async MQTT & Home Assistant",
            category="wireless",
            description="Async MQTT 3.1.1 client + Home Assistant Auto-Discovery (pylotos.mqtt_ha)",
            est_flash_kb=15,
            default_policy="all",
            frozen_entries=('module("pylotos/mqtt_ha.py", base_path=".")',),
        ),
        # --- Storage & Sensors ---
        ModuleSpec(
            id="sdcard",
            title="microSD FAT Storage (/sd)",
            category="storage_sensors",
            description="Mutex-safe sdspi/sdmmc block driver, /sd mount, and /sd/apps discovery",
            est_flash_kb=35,
            default_policy="all",
            idf_components=("sdmmc",),
            c_sources=("drivers/storage/hal_sdcard.c",),
            frozen_entries=('module("pylotos/storage.py", base_path=".")',),
        ),
        ModuleSpec(
            id="sensors",
            title="6-Axis IMU & Hardware RTC",
            category="storage_sensors",
            description="BMI270 / MPU6886 / QMI8658 IMU (pylotos.sensors) & BM8563 RTC (pylotos.rtc)",
            est_flash_kb=14,
            default_policy="all",
            frozen_entries=(
                'module("pylotos/sensors.py", base_path=".")',
                'module("pylotos/rtc.py", base_path=".")',
            ),
        ),
        ModuleSpec(
            id="overlays",
            title="Hardware Overlays & SDK Helpers",
            category="storage_sensors",
            description="Declarative overlays (pylotos.overlays) + wireless/wired SDK modules",
            est_flash_kb=12,
            default_policy="all",
            frozen_entries=(
                'module("pylotos/overlays.py", base_path=".")',
                'module("pylotos/wireless.py", base_path="../libs/pylotos-sdk/src")',
                'module("pylotos/wired.py", base_path="../libs/pylotos-sdk/src")',
            ),
        ),
        ModuleSpec(
            id="icd",
            title="Remote ICD & HW Inspector",
            category="web_net",
            description="Cooperative on-device MicroPython debugger & live GPIO/I2C/task hardware inspector",
            est_flash_kb=8,
            default_policy="all",
            frozen_entries=('module("pylotos/icd.py", base_path=".")',),
        ),
        # --- Wired & Industrial ---
        ModuleSpec(
            id="rs485",
            title="RS-485 DE/RE UART",
            category="wired_industrial",
            description="Hardware DE/RE half-duplex RS-485 / DMX512 driver (hal.rs485)",
            est_flash_kb=12,
            default_policy="xtensa",
            legacy_defines=("PYLOTOS_ENABLE_RS485",),
            c_sources=("drivers/wired/hal_rs485.c",),
        ),
        ModuleSpec(
            id="modbus",
            title="Modbus RTU / TCP",
            category="wired_industrial",
            description="Industrial Modbus RTU CRC-16 and Modbus TCP MBAP protocol stack",
            est_flash_kb=12,
            default_policy="all",
            frozen_entries=('module("pylotos/modbus.py", base_path=".")',),
        ),
        ModuleSpec(
            id="can",
            title="CAN 2.0A/B (TWAI) Bus",
            category="wired_industrial",
            description="Industrial TWAI / CAN bus C-HAL driver with hardware acceptance filters",
            est_flash_kb=24,
            default_policy="none",
            legacy_defines=("PYLOTOS_ENABLE_CAN",),
            idf_components=("esp_driver_twai",),
            c_sources=("drivers/bus/hal_can_twai.c", "drivers/wired/hal_can_bus.c"),
        ),
        ModuleSpec(
            id="eth_w5500",
            title="W5500 SPI Ethernet",
            category="wired_industrial",
            description="Opt-in W5500 SPI Ethernet MAC/PHY driver + multi-NIC failover",
            est_flash_kb=38,
            default_policy="none",
            legacy_defines=("PYLOTOS_ENABLE_W5500",),
            idf_components=("esp_eth",),
            sdkconfig_overlays=("sdkconfig.w5500",),
        ),
        ModuleSpec(
            id="eth_rmii",
            title="ESP32 Native RMII Ethernet",
            category="wired_industrial",
            description="Classic ESP32 EMAC RMII Ethernet (LAN8720 / IP101; ESP32 only)",
            est_flash_kb=36,
            default_policy="none",
            allowed_chips=("esp32",),
            legacy_defines=("PYLOTOS_ENABLE_RMII",),
            idf_components=("esp_eth",),
            sdkconfig_overlays=("sdkconfig.rmii_eth",),
        ),
        # --- Coprocessor & Edge AI ---
        ModuleSpec(
            id="ulp",
            title="ULP-RISC-V / LP-Core",
            category="coproc_ai",
            description="Ultra-low-power coprocessor loader & shared memory (ESP32-S3 / C6)",
            est_flash_kb=28,
            default_policy="none",
            allowed_chips=("esp32s3", "esp32c6"),
            legacy_defines=("PYLOTOS_ENABLE_ULP",),
            idf_components=("ulp",),
            sdkconfig_overlays=("sdkconfig.ulp",),
        ),
        ModuleSpec(
            id="edge_ai",
            title="Edge AI / INT8 SIMD",
            category="coproc_ai",
            description="ESP32-S3 Edge AI profile (ulab/ESP-NN/DL/SR; requires >= 8 MiB Flash)",
            est_flash_kb=240,
            default_policy="none",
            allowed_chips=("esp32s3",),
            min_flash_mb=8,
            legacy_defines=("PYLOTOS_ENABLE_EDGE_AI",),
            sdkconfig_overlays=("sdkconfig.edge_ai",),
        ),
    )
}


@dataclass(frozen=True)
class ProfileSpec:
    """Named build preset definition."""

    id: str
    title: str
    description: str
    modules: tuple[str, ...] | None = None  # None = computed dynamically (default / full)


BUILD_PROFILES: dict[str, ProfileSpec] = {
    "default": ProfileSpec(
        id="default",
        title="Default (Standard Release)",
        description="Standard PylotOS module set matching official release images per SoC.",
    ),
    "minimal": ProfileSpec(
        id="minimal",
        title="Minimal Core + mDNS",
        description="Protected core + mDNS only (~350-450 KiB saved in ota_0; requires ota_key for LAN OTA).",
        modules=("mdns",),
    ),
    "vision_camera": ProfileSpec(
        id="vision_camera",
        title="Vision / Camera",
        description="Camera HAL slot + Display UI + Web UI + microSD + mDNS + Improv; drops unused radios/SSH/TUI.",
        modules=("camera", "display_ui", "web_ui", "sdcard", "mdns", "improv"),
    ),
    "headless_iot": ProfileSpec(
        id="headless_iot",
        title="Headless IoT Gateway",
        description="mDNS + MQTT/HA + Modbus + Sensors + Overlays + SSHd + Improv (no Display UI or Web UI).",
        modules=("mdns", "mqtt_ha", "modbus", "sensors", "overlays", "sshd", "improv"),
    ),
    "industrial": ProfileSpec(
        id="industrial",
        title="Industrial Fieldbus",
        description="CAN/TWAI + RS-485 + Modbus + W5500 Ethernet + MQTT + SSHd + Web Admin + TUI + Overlays + mDNS.",
        modules=(
            "can",
            "rs485",
            "modbus",
            "eth_w5500",
            "mqtt_ha",
            "sshd",
            "web_admin",
            "tui",
            "overlays",
            "mdns",
        ),
    ),
    "full": ProfileSpec(
        id="full",
        title="Full Compatible Suite",
        description="Enable every module compatible with the target board SoC, Flash, and PSRAM.",
    ),
}

PROTECTED_FROZEN_CORE: tuple[str, ...] = (
    'include("$(PORT_DIR)/boards/manifest.py")',
    'module("pylotos/__init__.py", base_path=".")',
    'module("pylotos/_compat.py", base_path=".")',
    'module("pylotos/os.py", base_path=".")',
    'module("pylotos/config.py", base_path=".")',
    'module("pylotos/post.py", base_path=".")',
    'module("pylotos/ota.py", base_path=".")',
    'module("pylotos/lan_ota.py", base_path=".")',
    'module("pylotos/telnet_srv.py", base_path=".")',
    'module("pylotos/wifi.py", base_path=".")',
    'module("pylotos/policy.py", base_path=".")',
    'module("pylotos/events.py", base_path=".")',
    'module("pylotos/services.py", base_path=".")',
    'module("pylotos/app_store.py", base_path=".")',
    'module("pylotos/app_config.py", base_path=".")',
    'module("pylotos/tty.py", base_path=".")',
    'module("pylotos/admin.py", base_path=".")',
    'module("pylotos/bus.py", base_path=".")',
    'module("pylotos/apps/__init__.py", base_path=".")',
    'module("pylotos/apps/app_runner.py", base_path=".")',
    'module("main.py", base_path=".")',
)


@dataclass
class ResolvedBuildConfig:
    """Validated module selection, build flags, size estimates, and warnings."""

    board_id: str
    chip: str
    flash_mb: int
    psram_mb: int
    profile: str
    variant_slug: str
    enabled_modules: tuple[str, ...]
    disabled_modules: tuple[str, ...]
    warnings: tuple[str, ...] = ()
    estimated_ota_bytes: int = 0
    ota0_size: int = 0
    ota0_limit: int = 0
    legacy_flags: dict[str, object] = field(default_factory=dict)

    def has(self, module_id: str) -> bool:
        """Return True when `module_id` is enabled (or part of the protected core)."""
        return module_id in CORE_MODULES or module_id in self.enabled_modules


def is_module_compatible(spec: ModuleSpec, board_meta: dict) -> tuple[bool, str]:
    """Check whether `spec` satisfies `board_meta` chip, flash, and PSRAM constraints."""
    chip = str(board_meta.get("chip", "")).lower()
    flash_mb = int(board_meta.get("flash_mb", 4) or 4)
    psram_mb = int(board_meta.get("psram_mb", 0) or 0)

    if spec.allowed_chips and chip not in spec.allowed_chips:
        allowed_txt = "/".join(c.upper() for c in spec.allowed_chips)
        if spec.id == "eth_rmii":
            return (
                False,
                f"Module 'eth_rmii' (--enable-rmii) requires classic ESP32 native EMAC; "
                f"board {board_meta.get('board_id', '')!r} is {chip!r} (use --enable-w5500 for SPI Ethernet on S3/C3/C6)",
            )
        if spec.id == "ieee802154":
            return (
                False,
                f"Module 'ieee802154' requires ESP32-C6 IEEE 802.15.4 radio; "
                f"board {board_meta.get('board_id', '')!r} is {chip!r}",
            )
        if spec.id == "ulp":
            return (
                False,
                f"Module 'ulp' (--enable-ulp) requires ESP32-S3 (ULP-RISC-V) or ESP32-C6 (LP-Core); got {chip!r}",
            )
        if spec.id == "edge_ai":
            return (
                False,
                f"Module 'edge_ai' (--enable-edge-ai) requires ESP32-S3 with >= {spec.min_flash_mb} MiB Flash; "
                f"board is {chip}/{flash_mb} MiB",
            )
        return (False, f"Module '{spec.id}' requires {allowed_txt}; board is {chip!r}")

    if spec.min_flash_mb > 0 and flash_mb < spec.min_flash_mb:
        if spec.id == "edge_ai":
            return (
                False,
                f"Module 'edge_ai' (--enable-edge-ai) requires ESP32-S3 with >= {spec.min_flash_mb} MiB Flash; "
                f"board is {chip}/{flash_mb} MiB",
            )
        return (
            False,
            f"Module '{spec.id}' requires >= {spec.min_flash_mb} MiB Flash; board has {flash_mb} MiB",
        )

    if spec.min_psram_mb > 0 and psram_mb < spec.min_psram_mb:
        if spec.id == "lvgl":
            return (
                False,
                f"Module 'lvgl' (--enable-lvgl) requires >= {spec.min_psram_mb} MiB PSRAM; "
                f"board {board_meta.get('board_id', '')!r} has {psram_mb} MiB PSRAM (use dirty-band Canvas instead)",
            )
        return (
            False,
            f"Module '{spec.id}' requires >= {spec.min_psram_mb} MiB PSRAM; board has {psram_mb} MiB",
        )

    return (True, "")


def default_modules_for_board(board_meta: dict) -> set[str]:
    """Return the exact backward-compatible default module set for `board_meta`."""
    chip = str(board_meta.get("chip", "")).lower()
    is_xtensa = chip not in ("esp32c3", "esp32c6")
    out: set[str] = set()
    for mod_id, spec in SELECTABLE_MODULES.items():
        if spec.default_policy == "all":
            out.add(mod_id)
        elif spec.default_policy == "xtensa" and is_xtensa:
            out.add(mod_id)
    return out


def _profile_base_modules(profile: str, board_meta: dict) -> set[str]:
    if profile not in BUILD_PROFILES:
        raise ValueError(
            f"Unknown build profile {profile!r}; choose from {', '.join(BUILD_PROFILES)}"
        )
    if profile == "default":
        return default_modules_for_board(board_meta)
    if profile == "full":
        return {
            mod_id
            for mod_id, spec in SELECTABLE_MODULES.items()
            if is_module_compatible(spec, board_meta)[0]
        }
    preset = BUILD_PROFILES[profile]
    return set(preset.modules or ())


def _parse_module_tokens(module_specs: str | Iterable[str] | None) -> list[str]:
    if module_specs is None:
        return []
    if isinstance(module_specs, str):
        raw_tokens = [t.strip() for t in module_specs.split(",")]
    else:
        raw_tokens = [str(t).strip() for t in module_specs]
    return [t for t in raw_tokens if t]


def estimate_ota_bytes(chip: str, enabled_modules: Iterable[str]) -> int:
    """Estimate `*-ota.bin` byte size from SoC base core size plus enabled modules."""
    base_kb = BASE_CORE_KB_BY_CHIP.get(chip.lower(), 1160)
    mod_kb = sum(
        SELECTABLE_MODULES[m].est_flash_kb for m in enabled_modules if m in SELECTABLE_MODULES
    )
    return (base_kb + mod_kb) * 1024


def resolve_modules(
    board_meta: dict,
    profile: str = "default",
    module_specs: str | Iterable[str] | None = None,
    legacy_flags: dict[str, object] | None = None,
    ota0_size: int = 0,
    app_headroom_bytes: int = 0x8000,
) -> ResolvedBuildConfig:
    """Resolve, validate, and normalize a module set for `board_meta`.

    Supports both delta syntax (`+camera,-nfc,-sshd`) layered on `profile` and
    explicit module lists (`camera,display_ui,sdcard`), plus legacy `build.py`
    CLI flags (`enable_lvgl`, `enable_can`, `wireless_profile`, etc.).
    """
    board_id = str(board_meta.get("board_id", ""))
    chip = str(board_meta.get("chip", "")).lower()
    flash_mb = int(board_meta.get("flash_mb", 4) or 4)
    psram_mb = int(board_meta.get("psram_mb", 0) or 0)
    flags = dict(legacy_flags or {})

    # Preserve exact legacy USB OTG validation guard
    usb_mode = str(flags.get("usb_mode") or "jtag")
    if usb_mode in ("cdc_msc_hid", "host", "ncm") and chip != "esp32s3":
        raise ValueError(
            f"--usb-mode {usb_mode!r} requires ESP32-S3 USB OTG; board {board_id!r} is {chip!r}"
        )

    tokens = _parse_module_tokens(module_specs)
    explicit_additions: set[str] = set()
    explicit_removals: set[str] = set()
    warnings: list[str] = []

    if tokens:
        delta_flags = [t[0] in ("+", "-") for t in tokens]
        if any(delta_flags) and not all(delta_flags):
            raise ValueError(
                "Cannot mix +/- delta tokens with bare module names in --modules; "
                "use either '+mod1,-mod2' or 'mod1,mod2'"
            )
        if all(delta_flags):
            selected = _profile_base_modules(profile, board_meta)
            for tok in tokens:
                op, name = tok[0], tok[1:].strip()
                if name in CORE_MODULES:
                    if op == "-":
                        raise ValueError(f"Protected core module {name!r} cannot be disabled")
                    continue
                if name not in SELECTABLE_MODULES:
                    raise ValueError(f"Unknown firmware module: {name!r}")
                if op == "+":
                    selected.add(name)
                    explicit_additions.add(name)
                else:
                    selected.discard(name)
                    explicit_removals.add(name)
        else:
            selected = set()
            for name in tokens:
                if name in CORE_MODULES:
                    continue
                if name not in SELECTABLE_MODULES:
                    raise ValueError(f"Unknown firmware module: {name!r}")
                selected.add(name)
                explicit_additions.add(name)
    else:
        selected = _profile_base_modules(profile, board_meta)

    # Apply legacy CLI flags cleanly as module overrides
    legacy_flag_map = {
        "enable_lvgl": "lvgl",
        "enable_ulp": "ulp",
        "enable_modem": "modem_ppp",
        "enable_can": "can",
        "enable_rs485": "rs485",
        "enable_edge_ai": "edge_ai",
        "enable_w5500": "eth_w5500",
        "enable_rmii": "eth_rmii",
        "enable_wireguard": "wireguard",
    }
    for flag_key, mod_id in legacy_flag_map.items():
        if flags.get(flag_key):
            selected.add(mod_id)
            explicit_additions.add(mod_id)

    wprof = flags.get("wireless_profile")
    if wprof in ("802154", "thread", "zigbee"):
        selected.add("ieee802154")
        explicit_additions.add("ieee802154")

    # Resolve dependencies
    changed = True
    while changed:
        changed = False
        for mod_id in sorted(selected):
            spec = SELECTABLE_MODULES[mod_id]
            for dep in spec.depends_on:
                if dep in explicit_removals:
                    raise ValueError(
                        f"Module {mod_id!r} requires {dep!r}, which was explicitly disabled"
                    )
                if dep not in selected:
                    selected.add(dep)
                    warnings.append(f"Auto-enabled {dep!r} (required by {mod_id!r})")
                    changed = True

    # Handle `requires_any` (e.g., acme requires web_ui or web_admin)
    for mod_id in sorted(list(selected)):
        spec = SELECTABLE_MODULES[mod_id]
        if spec.requires_any and not any(req in selected for req in spec.requires_any):
            if mod_id in explicit_additions:
                fallback_req = spec.requires_any[0]
                selected.add(fallback_req)
                warnings.append(
                    f"Auto-enabled {fallback_req!r} (required by {mod_id!r})"
                )
            else:
                selected.discard(mod_id)
                warnings.append(
                    f"Auto-disabled {mod_id!r} because none of {spec.requires_any} are enabled"
                )

    # Validate hardware compatibility for every enabled module
    for mod_id in sorted(selected):
        spec = SELECTABLE_MODULES[mod_id]
        ok, err_msg = is_module_compatible(spec, board_meta)
        if not ok:
            raise ValueError(err_msg)
        if spec.recommended_psram_mb > 0 and psram_mb < spec.recommended_psram_mb:
            warnings.append(
                f"Module {mod_id!r} works best with >= {spec.recommended_psram_mb} MiB PSRAM "
                f"(board {board_id!r} has {psram_mb} MiB PSRAM)"
            )

    if "display_ui" not in selected:
        warnings.append(
            "display_ui is disabled: configuring `ota_key` / `admin_pass` in NVS is REQUIRED "
            "for LAN OTA updates (ConfirmDialog cannot be shown without a display)."
        )

    ordered_enabled = tuple(m for m in SELECTABLE_MODULES if m in selected)
    ordered_disabled = tuple(m for m in SELECTABLE_MODULES if m not in selected)

    # Compute canonical variant slug for artifact naming and manifest.json variants
    base_for_profile = _profile_base_modules(profile, board_meta)
    has_legacy_overrides = any(bool(flags.get(k)) for k in legacy_flag_map) or bool(wprof)
    if set(ordered_enabled) == base_for_profile and not has_legacy_overrides:
        variant_slug = profile
    else:
        digest = hashlib.sha256(",".join(ordered_enabled).encode("utf-8")).hexdigest()[:6]
        variant_slug = f"{profile}-{digest}"

    est_bytes = estimate_ota_bytes(chip, ordered_enabled)
    ota0_limit = max(0, ota0_size - app_headroom_bytes) if ota0_size > 0 else 0
    if ota0_limit > 0 and est_bytes > ota0_limit:
        warnings.append(
            f"Estimated ota_0 size ({est_bytes:,} B) is near/above limit ({ota0_limit:,} B)"
        )

    return ResolvedBuildConfig(
        board_id=board_id,
        chip=chip,
        flash_mb=flash_mb,
        psram_mb=psram_mb,
        profile=profile,
        variant_slug=variant_slug,
        enabled_modules=ordered_enabled,
        disabled_modules=ordered_disabled,
        warnings=tuple(warnings),
        estimated_ota_bytes=est_bytes,
        ota0_size=ota0_size,
        ota0_limit=ota0_limit,
        legacy_flags=flags,
    )


def extract_firmware_meta(data: bytes) -> dict | None:
    """Extract and parse embedded `@@PYLOT_FW_META_V1:{...}` JSON from a firmware binary."""
    if not data:
        return None
    idx = data.find(FW_META_MARKER)
    if idx < 0:
        return None
    start = idx + len(FW_META_MARKER)
    end_nl = data.find(b"\n", start, start + 2048)
    end_nul = data.find(b"\x00", start, start + 2048)
    candidates = [p for p in (end_nl, end_nul) if p >= 0]
    end = min(candidates) if candidates else min(len(data), start + 2048)
    raw = data[start:end].decode("utf-8", errors="replace").strip()
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    mods = parsed.get("modules")
    if isinstance(mods, list):
        parsed["modules"] = [str(m).strip() for m in mods if str(m).strip()]
    return parsed


def load_build_config(path: Path) -> dict:
    """Load a saved `.json` or `.toml` PylotOS build configuration file."""
    if not path.is_file():
        raise FileNotFoundError(f"Build configuration file not found: {path}")
    suffix = path.suffix.lower()
    if suffix == ".toml":
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Build configuration in {path} must be a JSON/TOML object")
    return data


def _toml_val(val: object) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, (list, tuple)):
        items = ", ".join(json.dumps(str(v)) for v in val)
        return f"[{items}]"
    return json.dumps(str(val))


def save_build_config(path: Path, config: dict) -> None:
    """Persist a PylotOS build configuration dictionary to `.json` or `.toml`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".toml":
        lines: list[str] = ["# PylotOS modular firmware build configuration"]
        for key, val in config.items():
            if val is None or isinstance(val, dict):
                continue
            lines.append(f"{key} = {_toml_val(val)}")
        for key, val in config.items():
            if isinstance(val, dict):
                lines.append("")
                lines.append(f"[{key}]")
                for sub_k, sub_v in val.items():
                    if sub_v is not None:
                        lines.append(f"{sub_k} = {_toml_val(sub_v)}")
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")


def write_if_changed(path: Path, content: str) -> bool:
    """Write `content` to `path` only if changed, preserving mtime for Ninja incremental builds."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        return False
    path.write_text(content, encoding="utf-8")
    return True


def _c_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def render_fw_meta_header(resolved: ResolvedBuildConfig, version: str) -> str:
    """Generate `pylotos_fw_meta.h` embedding exact JSON metadata without CMake quote issues."""
    payload = json.dumps(
        {
            "board_id": resolved.board_id,
            "chip": resolved.chip,
            "version": version,
            "profile": resolved.profile,
            "variant": resolved.variant_slug,
            "modules": list(resolved.enabled_modules),
        },
        separators=(",", ":"),
    )
    escaped_payload = _c_escape(payload)
    lines: list[str] = [
        "/* Auto-generated by tools/modules_registry.py — DO NOT EDIT BY HAND */",
        "#pragma once",
        f'#define PYLOTOS_BUILD_PROFILE "{_c_escape(resolved.profile)}"',
        f'#define PYLOTOS_VARIANT_SLUG "{_c_escape(resolved.variant_slug)}"',
        f'#define PYLOTOS_BOARD_ID_STR "{_c_escape(resolved.board_id)}"',
        f'#define PYLOTOS_CHIP_STR "{_c_escape(resolved.chip)}"',
        f'#define PYLOTOS_MODULES_CSV "{",".join(resolved.enabled_modules)}"',
        f'#define PYLOTOS_FW_META_JSON "{escaped_payload}"',
        "",
    ]
    return "\n".join(lines)


def render_cmake_fragment(resolved: ResolvedBuildConfig, board_meta: dict, version: str) -> str:
    """Generate `pylotos_modules.cmake` consumed by `boards/common/pylotos_common.cmake`."""
    lines: list[str] = [
        "# Auto-generated by tools/modules_registry.py — DO NOT EDIT BY HAND",
        f'set(PYLOTOS_BUILD_PROFILE "{_c_escape(resolved.profile)}")',
        f'set(PYLOTOS_VARIANT_SLUG "{_c_escape(resolved.variant_slug)}")',
        f'set(PYLOTOS_BOARD_ID_STR "{_c_escape(resolved.board_id)}")',
        f'set(PYLOTOS_CHIP_STR "{_c_escape(resolved.chip)}")',
        f'set(PYLOTOS_MODULES_CSV "{",".join(resolved.enabled_modules)}")',
    ]

    for mod_id, spec in SELECTABLE_MODULES.items():
        val = "1" if resolved.has(mod_id) else "0"
        lines.append(f"set({spec.cmake_var} {val})")

    # Map module switches onto legacy CMake / preprocessor flags
    if resolved.has("lvgl"):
        lines.append("set(PYLOTOS_ENABLE_LVGL ON)")
    if resolved.has("ulp"):
        lines.append("set(PYLOTOS_ENABLE_ULP ON)")
    if resolved.has("modem_ppp"):
        lines.append("set(PYLOTOS_ENABLE_MODEM ON)")
    if resolved.has("can"):
        lines.append("set(PYLOTOS_ENABLE_CAN ON)")
    if resolved.has("rs485"):
        lines.append("set(PYLOTOS_ENABLE_RS485 ON)")
    if resolved.has("edge_ai"):
        lines.append("set(PYLOTOS_ENABLE_EDGE_AI ON)")
    if resolved.has("eth_w5500"):
        lines.append("set(PYLOTOS_ENABLE_W5500 ON)")
    if resolved.has("eth_rmii"):
        lines.append("set(PYLOTOS_ENABLE_RMII ON)")
    if resolved.has("wireguard"):
        lines.append("set(PYLOTOS_ENABLE_WIREGUARD ON)")
    if resolved.has("camera"):
        lines.append("set(PYLOTOS_ENABLE_CAMERA ON)")
    if resolved.has("ieee802154") and not resolved.legacy_flags.get("wireless_profile"):
        lines.append('set(PYLOTOS_WIRELESS_PROFILE "802154")')

    return "\n".join(lines) + "\n"


def render_frozen_manifest(resolved: ResolvedBuildConfig, repo_root: Path | None = None) -> str:
    """Generate `manifest.generated.py` freezing protected core + enabled Python modules."""
    kernel_dir = (repo_root / "kernel") if repo_root else Path("kernel")
    sdk_src = (repo_root / "libs" / "pylotos-sdk" / "src") if repo_root else Path("libs/pylotos-sdk/src")

    def _rewrite_entry(entry: str) -> str:
        if repo_root is None:
            return entry
        if 'base_path="."' in entry:
            return entry.replace('base_path="."', f'base_path="{kernel_dir.as_posix()}"')
        if 'base_path="../libs/pylotos-sdk/src"' in entry:
            return entry.replace(
                'base_path="../libs/pylotos-sdk/src"', f'base_path="{sdk_src.as_posix()}"'
            )
        return entry

    lines: list[str] = [
        "# Auto-generated by tools/modules_registry.py — DO NOT EDIT BY HAND",
        f"# Profile: {resolved.profile} | Variant: {resolved.variant_slug} | Board: {resolved.board_id}",
        "",
    ]
    for core_entry in PROTECTED_FROZEN_CORE:
        lines.append(_rewrite_entry(core_entry))

    if any(resolved.has(m) for m in ("web_ui", "web_admin", "sshd", "acme")):
        lines.append(_rewrite_entry('module("pylotos/web_service.py", base_path=".")'))

    for mod_id in resolved.enabled_modules:
        spec = SELECTABLE_MODULES[mod_id]
        for entry in spec.frozen_entries:
            lines.append(_rewrite_entry(entry))

    return "\n".join(lines) + "\n"


def export_web_catalog() -> dict:
    """Return a JSON-serializable module and profile catalog for the Web Flasher UI."""
    return {
        "schema_version": 1,
        "core_modules": list(CORE_MODULES),
        "base_core_kb_by_chip": dict(BASE_CORE_KB_BY_CHIP),
        "categories": [dict(c) for c in CATEGORIES],
        "profiles": [
            {
                "id": p.id,
                "title": p.title,
                "description": p.description,
                "modules": list(p.modules) if p.modules is not None else None,
            }
            for p in BUILD_PROFILES.values()
        ],
        "modules": [
            {
                "id": s.id,
                "title": s.title,
                "category": s.category,
                "description": s.description,
                "est_flash_kb": s.est_flash_kb,
                "default_policy": s.default_policy,
                "allowed_chips": list(s.allowed_chips),
                "min_flash_mb": s.min_flash_mb,
                "min_psram_mb": s.min_psram_mb,
                "recommended_psram_mb": s.recommended_psram_mb,
                "depends_on": list(s.depends_on),
                "requires_any": list(s.requires_any),
            }
            for s in SELECTABLE_MODULES.values()
        ],
    }


def format_modules_table(resolved: ResolvedBuildConfig, board_meta: dict) -> str:
    """Render a human-readable summary table of resolved modules and size budget."""
    lines: list[str] = [
        f"Board   : {resolved.board_id} ({board_meta.get('board_name', '')}, {resolved.chip}, "
        f"{resolved.flash_mb} MiB Flash, {resolved.psram_mb} MiB PSRAM)",
        f"Profile : {resolved.profile} (variant: {resolved.variant_slug})",
        f"Core    : {', '.join(CORE_MODULES)} (protected, always included)",
    ]
    if resolved.ota0_limit > 0:
        pct = min(100.0, (resolved.estimated_ota_bytes / resolved.ota0_limit) * 100.0)
        lines.append(
            f"Est Size: ~{resolved.estimated_ota_bytes:,} B / {resolved.ota0_limit:,} B "
            f"ota_0 limit ({pct:.1f}%)"
        )
    else:
        lines.append(f"Est Size: ~{resolved.estimated_ota_bytes:,} B")

    lines.append("")
    lines.append(f"{'STATE':<6} {'MODULE':<16} {'CATEGORY':<18} {'EST KB':>7}  NOTE")
    lines.append("-" * 78)
    for mod_id, spec in SELECTABLE_MODULES.items():
        compat, reason = is_module_compatible(spec, board_meta)
        if not compat:
            state = "N/A"
            note = reason
        elif resolved.has(mod_id):
            state = "[ON]"
            note = spec.title
        else:
            state = "[off]"
            note = spec.title
        lines.append(f"{state:<6} {mod_id:<16} {spec.category:<18} {spec.est_flash_kb:>5}K  {note}")

    if resolved.warnings:
        lines.append("")
        lines.append("Warnings:")
        for w in resolved.warnings:
            lines.append(f"  ! {w}")
    return "\n".join(lines)
