# Shared CMake setup included by every PylotOS board's mpconfigboard.cmake

get_filename_component(PYLOTOS_ROOT "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)

if(NOT PYLOTOS_VERSION)
    set(PYLOTOS_VERSION "0.1.0-dev")
endif()

# Resolve active board directory (works with both tools/build.py and standalone idf.py)
if(DEFINED MICROPY_BOARD_DIR AND EXISTS "${MICROPY_BOARD_DIR}/board.json")
    set(_PYLOT_BOARD_DIR "${MICROPY_BOARD_DIR}")
elseif(DEFINED MICROPY_BOARD AND EXISTS "${PYLOTOS_ROOT}/boards/${MICROPY_BOARD}/board.json")
    set(_PYLOT_BOARD_DIR "${PYLOTOS_ROOT}/boards/${MICROPY_BOARD}")
else()
    get_filename_component(_PYLOT_BOARD_DIR "${CMAKE_PARENT_LIST_FILE}" DIRECTORY)
endif()

set(_PYLOT_BOARD_JSON_PATH "${_PYLOT_BOARD_DIR}/board.json")
set(_PYLOT_BOARD_INIT_PATH "${_PYLOT_BOARD_DIR}/board_init.c")
if(EXISTS "${_PYLOT_BOARD_JSON_PATH}" AND EXISTS "${_PYLOT_BOARD_INIT_PATH}")
    set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS
        "${_PYLOT_BOARD_JSON_PATH}" "${_PYLOT_BOARD_INIT_PATH}"
    )
endif()

# Parse flash_mb from board.json (CMake >= 3.19 native JSON)
if(NOT DEFINED PYLOTOS_FLASH_MB)
    set(PYLOTOS_FLASH_MB 4)
    if(EXISTS "${_PYLOT_BOARD_JSON_PATH}")
        file(READ "${_PYLOT_BOARD_JSON_PATH}" _PYLOT_BOARD_JSON)
        string(JSON PYLOTOS_FLASH_MB ERROR_VARIABLE _PYLOT_JSON_ERR GET "${_PYLOT_BOARD_JSON}" flash_mb)
        if(_PYLOT_JSON_ERR)
            set(PYLOTOS_FLASH_MB 4)
        endif()
    endif()
endif()

# Single-source-of-truth hardware capability derivation from boards/<board>/board_init.c
if(EXISTS "${_PYLOT_BOARD_INIT_PATH}")
    file(READ "${_PYLOT_BOARD_INIT_PATH}" _PYLOT_INIT_SRC)

    macro(_pylot_derive_cap VAR NEEDLE)
        if(NOT DEFINED ${VAR})
            string(FIND "${_PYLOT_INIT_SRC}" "${NEEDLE}" _pylot_idx)
            if(_pylot_idx GREATER -1)
                set(${VAR} 1)
            else()
                set(${VAR} 0)
            endif()
        endif()
    endmacro()

    macro(_pylot_derive_regex VAR PATTERN)
        if(NOT DEFINED ${VAR})
            if(_PYLOT_INIT_SRC MATCHES "${PATTERN}")
                set(${VAR} 1)
            else()
                set(${VAR} 0)
            endif()
        endif()
    endmacro()

    _pylot_derive_cap(PYLOTOS_HAS_DISPLAY      "hal_panel_bind(")
    _pylot_derive_cap(PYLOTOS_HAS_OLED         "HAL_PANEL_SSD1306_I2C")
    _pylot_derive_cap(PYLOTOS_PANEL_ST7789V2   "HAL_PANEL_ST7789V2")
    _pylot_derive_cap(PYLOTOS_PANEL_ILI9342C   "HAL_PANEL_ILI9342C")
    _pylot_derive_cap(PYLOTOS_PANEL_ILI9341    "HAL_PANEL_ILI9341")
    _pylot_derive_cap(PYLOTOS_PANEL_GC9107     "HAL_PANEL_GC9107")
    _pylot_derive_cap(PYLOTOS_PANEL_GC9A01     "HAL_PANEL_GC9A01")
    _pylot_derive_cap(PYLOTOS_HAS_AXP192       "HAL_AXP_VAR_CORE2")
    _pylot_derive_cap(PYLOTOS_HAS_AXP_PMIC     "HAL_PWR_AXP_AUTODETECT")
    _pylot_derive_cap(PYLOTOS_HAS_POWER_DRIVER "hal_power_bind(")
    _pylot_derive_cap(PYLOTOS_HAS_SDCARD       "HAL_CAP_SDCARD")
    _pylot_derive_cap(PYLOTOS_HAS_I2S_AUDIO    "HAL_AUDIO_I2S_")
    _pylot_derive_cap(PYLOTOS_HAS_BUZZER       "HAL_AUDIO_PWM_BUZZER")
    _pylot_derive_cap(PYLOTOS_HAS_KBD_TCA8418  "HAL_KBD_TCA8418")
    _pylot_derive_cap(PYLOTOS_HAS_KBD_74HC138  "HAL_KBD_74HC138")
    _pylot_derive_cap(PYLOTOS_HAS_KBD_TDECK    "HAL_KBD_TDECK_I2C")
    _pylot_derive_cap(PYLOTOS_HAS_TOUCH        "HAL_CAP_TOUCH")
    _pylot_derive_cap(PYLOTOS_HAS_TOUCH_XPT2046 "HAL_TOUCH_XPT2046")
    _pylot_derive_cap(PYLOTOS_HAS_TOUCH_GT911  "HAL_TOUCH_GT911")
    _pylot_derive_regex(PYLOTOS_HAS_ENCODER    "\\.enc_a_gpio[ \t]*=[ \t]*[^- \t]")
    _pylot_derive_regex(PYLOTOS_HAS_TRACKBALL  "\\.trackball_enabled[ \t]*=[ \t]*true")

    if(NOT DEFINED PYLOTOS_HAS_SPI_LCD)
        if(PYLOTOS_HAS_DISPLAY AND NOT PYLOTOS_HAS_OLED)
            set(PYLOTOS_HAS_SPI_LCD 1)
        else()
            set(PYLOTOS_HAS_SPI_LCD 0)
        endif()
    endif()
    if(NOT DEFINED PYLOTOS_HAS_AXP2101)
        if(PYLOTOS_HAS_AXP_PMIC)
            set(PYLOTOS_HAS_AXP2101 1)
        else()
            set(PYLOTOS_HAS_AXP2101 0)
        endif()
    endif()
    if(NOT DEFINED PYLOTOS_HAS_AUDIO)
        if(PYLOTOS_HAS_I2S_AUDIO OR PYLOTOS_HAS_BUZZER)
            set(PYLOTOS_HAS_AUDIO 1)
        else()
            set(PYLOTOS_HAS_AUDIO 0)
        endif()
    endif()
    if(NOT DEFINED PYLOTOS_HAS_TOUCH_FT_CST)
        if(PYLOTOS_HAS_TOUCH AND NOT PYLOTOS_HAS_TOUCH_XPT2046 AND NOT PYLOTOS_HAS_TOUCH_GT911)
            set(PYLOTOS_HAS_TOUCH_FT_CST 1)
        else()
            set(PYLOTOS_HAS_TOUCH_FT_CST 0)
        endif()
    endif()
else()
    foreach(_f DISPLAY OLED SPI_LCD AXP192 AXP2101 AXP_PMIC POWER_DRIVER SDCARD
               I2S_AUDIO BUZZER AUDIO KBD_TCA8418 KBD_74HC138 KBD_TDECK
               TOUCH TOUCH_XPT2046 TOUCH_GT911 TOUCH_FT_CST ENCODER TRACKBALL)
        if(NOT DEFINED PYLOTOS_HAS_${_f})
            set(PYLOTOS_HAS_${_f} 1)
        endif()
    endforeach()
    foreach(_p ST7789V2 ILI9342C ILI9341 GC9107 GC9A01)
        if(NOT DEFINED PYLOTOS_PANEL_${_p})
            set(PYLOTOS_PANEL_${_p} 1)
        endif()
    endforeach()
endif()

# Include auto-generated modular build configuration when invoked via `tools/build.py`
if(DEFINED PYLOTOS_MODULES_CMAKE AND EXISTS "${PYLOTOS_MODULES_CMAKE}")
    include("${PYLOTOS_MODULES_CMAKE}")
endif()

# Default module flags when invoking `idf.py` directly without `tools/build.py`
if(NOT DEFINED PYLOTOS_MOD_DISPLAY_UI)
    set(PYLOTOS_MOD_DISPLAY_UI 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_SDCARD)
    set(PYLOTOS_MOD_SDCARD 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_WEB_UI)
    set(PYLOTOS_MOD_WEB_UI 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_WEB_ADMIN)
    set(PYLOTOS_MOD_WEB_ADMIN 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_ACME)
    set(PYLOTOS_MOD_ACME 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_SSHD)
    set(PYLOTOS_MOD_SSHD 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_MDNS)
    set(PYLOTOS_MOD_MDNS 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_IR)
    set(PYLOTOS_MOD_IR 1)
endif()
if(NOT DEFINED PYLOTOS_MOD_CAMERA)
    set(PYLOTOS_MOD_CAMERA 0)
endif()

# Register additional ESP-IDF components required by PylotOS C drivers & modules
# during ESP-IDF's early component-discovery phase.
list(APPEND IDF_COMPONENTS
    esp_https_ota
    esp_http_client
    http_parser
    esp-tls
    esp_adc
    nvs_flash
    esp_pm
    espcoredump
    esp_driver_uart
    esp_coex
)
if(PYLOTOS_MOD_WEB_UI OR PYLOTOS_MOD_WEB_ADMIN)
    list(APPEND IDF_COMPONENTS esp_http_server esp_https_server)
endif()
if(PYLOTOS_HAS_SPI_LCD AND PYLOTOS_MOD_DISPLAY_UI)
    list(APPEND IDF_COMPONENTS esp_lcd)
endif()
if(PYLOTOS_HAS_SDCARD AND PYLOTOS_MOD_SDCARD)
    list(APPEND IDF_COMPONENTS sdmmc)
endif()
if(PYLOTOS_HAS_I2S_AUDIO)
    list(APPEND IDF_COMPONENTS esp_driver_i2s)
endif()
if(PYLOTOS_MOD_IR)
    list(APPEND IDF_COMPONENTS esp_driver_rmt)
endif()

# Apply common PylotOS sdkconfig defaults (Asym-OTA rollback, TLS CRT bundle, HTTPS, Core Dump)
list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.common
)

# Drop unused Berkeley DB btree (~40-45 KiB) by default (allow -DMICROPY_PY_BTREE=ON opt-in)
if(NOT DEFINED MICROPY_PY_BTREE)
    set(MICROPY_PY_BTREE OFF)
endif()

# Apply chip-agnostic 4 MiB slimming to ALL 14 four-MiB boards (ESP32, C3, C6, S3)
if(PYLOTOS_FLASH_MB LESS_EQUAL 4)
    list(APPEND SDKCONFIG_DEFAULTS
        ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.4mb_slim
    )
    if(NOT DEFINED MICROPY_FROZEN_MANIFEST OR MICROPY_FROZEN_MANIFEST STREQUAL "${PYLOTOS_ROOT}/kernel/manifest.py")
        set(MICROPY_FROZEN_MANIFEST "${PYLOTOS_ROOT}/kernel/manifest_4mb.py" CACHE FILEPATH "" FORCE)
    endif()
endif()

# Feature dead-stripping: keep 4 MiB / 0 PSRAM RISC-V targets lean while enabling full
# onboard + runtime-attach wireless/audio drivers on 8-16 MiB Xtensa targets.
if(IDF_TARGET STREQUAL "esp32c6")
    list(APPEND SDKCONFIG_DEFAULTS
        ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.c6_4mb_nimble
    )
    set(_PYLOT_DEF_XTENSA 0)
elseif(IDF_TARGET STREQUAL "esp32c3")
    set(_PYLOT_DEF_XTENSA 0)
else()
    set(_PYLOT_DEF_XTENSA 1)
endif()

if(NOT DEFINED PYLOTOS_MOD_RF_SX1262)
    set(PYLOTOS_MOD_RF_SX1262 ${_PYLOT_DEF_XTENSA})
endif()
if(NOT DEFINED PYLOTOS_MOD_RF_CC1101)
    set(PYLOTOS_MOD_RF_CC1101 ${_PYLOT_DEF_XTENSA})
endif()
if(NOT DEFINED PYLOTOS_MOD_NFC)
    set(PYLOTOS_MOD_NFC ${_PYLOT_DEF_XTENSA})
endif()
if(NOT DEFINED PYLOTOS_MOD_GNSS)
    set(PYLOTOS_MOD_GNSS ${_PYLOT_DEF_XTENSA})
endif()
if(NOT DEFINED PYLOTOS_MOD_AUDIO_STREAM)
    set(PYLOTOS_MOD_AUDIO_STREAM ${_PYLOT_DEF_XTENSA})
endif()

list(APPEND MICROPY_DEF_BOARD
    PYLOTOS_ENABLE_IR=${PYLOTOS_MOD_IR}
    PYLOTOS_ENABLE_RF_SX1262=${PYLOTOS_MOD_RF_SX1262}
    PYLOTOS_ENABLE_RF_CC1101=${PYLOTOS_MOD_RF_CC1101}
    PYLOTOS_ENABLE_NFC=${PYLOTOS_MOD_NFC}
    PYLOTOS_ENABLE_GNSS=${PYLOTOS_MOD_GNSS}
    PYLOTOS_ENABLE_AUDIO_STREAM=${PYLOTOS_MOD_AUDIO_STREAM}
    PYLOTOS_MOD_DISPLAY_UI=${PYLOTOS_MOD_DISPLAY_UI}
    PYLOTOS_MOD_SDCARD=${PYLOTOS_MOD_SDCARD}
    PYLOTOS_MOD_WEB_UI=${PYLOTOS_MOD_WEB_UI}
    PYLOTOS_MOD_WEB_ADMIN=${PYLOTOS_MOD_WEB_ADMIN}
    PYLOTOS_MOD_ACME=${PYLOTOS_MOD_ACME}
    PYLOTOS_MOD_SSHD=${PYLOTOS_MOD_SSHD}
    PYLOTOS_MOD_MDNS=${PYLOTOS_MOD_MDNS}
    PYLOTOS_MOD_CAMERA=${PYLOTOS_MOD_CAMERA}
)

if(DEFINED PYLOTOS_SECURITY_PROFILE AND NOT "${PYLOTOS_SECURITY_PROFILE}" STREQUAL "")
    list(APPEND SDKCONFIG_DEFAULTS
        ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.security_${PYLOTOS_SECURITY_PROFILE}
    )
endif()

if(PYLOTOS_DEBUG_SANITIZERS)
    list(APPEND SDKCONFIG_DEFAULTS
        ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.debug_sanitizers
    )
endif()

if(PYLOTOS_ENABLE_LVGL)
    list(APPEND SDKCONFIG_DEFAULTS
        ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.lvgl
    )
    list(APPEND MICROPY_DEF_BOARD
        PYLOTOS_ENABLE_LVGL=1
    )
endif()

# Phase 4 Opt-in Profiles (zero flash cost when omitted!)
if(DEFINED PYLOTOS_USB_MODE AND PYLOTOS_USB_MODE STREQUAL "cdc_msc_hid")
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.usb_cdc_msc_hid)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_USB_MODE_TINYUSB=1)
elseif(DEFINED PYLOTOS_USB_MODE AND PYLOTOS_USB_MODE STREQUAL "host")
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.usb_host)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_USB_MODE_HOST=1)
elseif(DEFINED PYLOTOS_USB_MODE AND PYLOTOS_USB_MODE STREQUAL "ncm")
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.usb_ncm)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_USB_MODE_NCM=1)
endif()

if(DEFINED PYLOTOS_WIRELESS_PROFILE AND NOT "${PYLOTOS_WIRELESS_PROFILE}" STREQUAL "")
    if(PYLOTOS_WIRELESS_PROFILE STREQUAL "802154" OR PYLOTOS_WIRELESS_PROFILE STREQUAL "thread" OR PYLOTOS_WIRELESS_PROFILE STREQUAL "zigbee")
        list(APPEND IDF_COMPONENTS ieee802154)
        list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.c6_802154)
    endif()
endif()

if(PYLOTOS_ENABLE_ULP)
    list(APPEND IDF_COMPONENTS ulp)
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.ulp)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_ULP=1)
endif()

if(PYLOTOS_ENABLE_MODEM)
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.modem_ppp)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_MODEM=1)
endif()

if(PYLOTOS_ENABLE_CAN)
    list(APPEND IDF_COMPONENTS esp_driver_twai)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_CAN=1)
endif()

if(PYLOTOS_ENABLE_RS485)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_RS485=1)
elseif(NOT (IDF_TARGET STREQUAL "esp32c6" OR IDF_TARGET STREQUAL "esp32c3"))
    # Enabled by default on 8-16 MiB Xtensa targets; opt-in on 4 MiB RISC-V targets
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_RS485=1)
endif()

if(PYLOTOS_ENABLE_EDGE_AI)
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.edge_ai)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_EDGE_AI=1)
endif()

if(PYLOTOS_ENABLE_W5500)
    list(APPEND IDF_COMPONENTS esp_eth)
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.w5500)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_W5500=1)
endif()

if(PYLOTOS_ENABLE_RMII)
    list(APPEND IDF_COMPONENTS esp_eth)
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.rmii_eth)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_RMII=1)
endif()

if(PYLOTOS_ENABLE_WIREGUARD)
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.wireguard)
endif()

if(PYLOTOS_ENABLE_CAMERA OR PYLOTOS_MOD_CAMERA)
    list(APPEND SDKCONFIG_DEFAULTS ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.camera)
    list(APPEND MICROPY_DEF_BOARD PYLOTOS_ENABLE_CAMERA=1)
endif()

# Expose PylotOS version macro, derived hardware capability flags, metadata header, and drivers/include
list(APPEND MICROPY_DEF_BOARD
    PYLOTOS_VERSION="${PYLOTOS_VERSION}"
    PYLOTOS_HAS_DISPLAY=${PYLOTOS_HAS_DISPLAY}
    PYLOTOS_HAS_OLED=${PYLOTOS_HAS_OLED}
    PYLOTOS_HAS_SPI_LCD=${PYLOTOS_HAS_SPI_LCD}
    PYLOTOS_PANEL_ST7789V2=${PYLOTOS_PANEL_ST7789V2}
    PYLOTOS_PANEL_ILI9342C=${PYLOTOS_PANEL_ILI9342C}
    PYLOTOS_PANEL_ILI9341=${PYLOTOS_PANEL_ILI9341}
    PYLOTOS_PANEL_GC9107=${PYLOTOS_PANEL_GC9107}
    PYLOTOS_PANEL_GC9A01=${PYLOTOS_PANEL_GC9A01}
    PYLOTOS_HAS_AXP192=${PYLOTOS_HAS_AXP192}
    PYLOTOS_HAS_AXP2101=${PYLOTOS_HAS_AXP2101}
    PYLOTOS_HAS_AXP_PMIC=${PYLOTOS_HAS_AXP_PMIC}
    PYLOTOS_HAS_POWER_DRIVER=${PYLOTOS_HAS_POWER_DRIVER}
    PYLOTOS_HAS_SDCARD=${PYLOTOS_HAS_SDCARD}
    PYLOTOS_HAS_I2S_AUDIO=${PYLOTOS_HAS_I2S_AUDIO}
    PYLOTOS_HAS_BUZZER=${PYLOTOS_HAS_BUZZER}
    PYLOTOS_HAS_AUDIO=${PYLOTOS_HAS_AUDIO}
    PYLOTOS_HAS_KBD_TCA8418=${PYLOTOS_HAS_KBD_TCA8418}
    PYLOTOS_HAS_KBD_74HC138=${PYLOTOS_HAS_KBD_74HC138}
    PYLOTOS_HAS_KBD_TDECK=${PYLOTOS_HAS_KBD_TDECK}
    PYLOTOS_HAS_TOUCH=${PYLOTOS_HAS_TOUCH}
    PYLOTOS_HAS_TOUCH_XPT2046=${PYLOTOS_HAS_TOUCH_XPT2046}
    PYLOTOS_HAS_TOUCH_GT911=${PYLOTOS_HAS_TOUCH_GT911}
    PYLOTOS_HAS_TOUCH_FT_CST=${PYLOTOS_HAS_TOUCH_FT_CST}
    PYLOTOS_HAS_ENCODER=${PYLOTOS_HAS_ENCODER}
    PYLOTOS_HAS_TRACKBALL=${PYLOTOS_HAS_TRACKBALL}
)
if(NOT PYLOTOS_HAS_SDCARD)
    list(APPEND MICROPY_DEF_BOARD
        MICROPY_PY_MACHINE_SDCARD=0
        MICROPY_HW_ENABLE_SDCARD=0
    )
endif()
if(NOT PYLOTOS_HAS_I2S_AUDIO)
    list(APPEND MICROPY_DEF_BOARD
        MICROPY_PY_MACHINE_I2S=0
    )
endif()

list(APPEND MICROPY_INC_CORE
    ${CMAKE_BINARY_DIR}
    ${PYLOTOS_ROOT}/drivers/include
    $ENV{IDF_PATH}/components/esp_coex/include
    $ENV{IDF_PATH}/components/esp_wifi/include
    $ENV{IDF_PATH}/components/esp_eth/include
    $ENV{IDF_PATH}/components/esp_driver_rmt/include
    $ENV{IDF_PATH}/components/esp_driver_uart/include
)
if(PYLOTOS_HAS_SPI_LCD)
    list(APPEND MICROPY_INC_CORE $ENV{IDF_PATH}/components/esp_lcd/include)
endif()
if(PYLOTOS_HAS_I2S_AUDIO)
    list(APPEND MICROPY_INC_CORE $ENV{IDF_PATH}/components/esp_driver_i2s/include)
endif()

# Compile reusable pure-C PylotOS hardware drivers conditionally based on board capabilities
list(APPEND MICROPY_SOURCE_BOARD
    ${PYLOTOS_ROOT}/drivers/bus/hal_bus.c
    ${PYLOTOS_ROOT}/drivers/input/hal_input.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_wireless_core.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_ir_rmt.c
    ${PYLOTOS_ROOT}/drivers/wired/hal_net_wired.c
)
if(PYLOTOS_HAS_POWER_DRIVER)
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/pmic/hal_power.c)
endif()
if(PYLOTOS_HAS_AXP192)
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/pmic/axp192.c)
endif()
if(PYLOTOS_HAS_AXP2101)
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/pmic/axp2101.c)
endif()
if(PYLOTOS_HAS_DISPLAY)
    list(APPEND MICROPY_SOURCE_BOARD
        ${PYLOTOS_ROOT}/drivers/display/panel_mipi_spi.c
        ${PYLOTOS_ROOT}/drivers/display/boot_splash.c
    )
endif()
if(PYLOTOS_HAS_AUDIO)
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/audio/hal_tone.c)
endif()
if(PYLOTOS_HAS_SDCARD)
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/storage/hal_sdcard.c)
endif()
if(PYLOTOS_ENABLE_ULP)
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/ulp/hal_ulp.c)
endif()
if(PYLOTOS_ENABLE_CAN OR PYLOTOS_ENABLE_CAN_SPI)
    list(APPEND MICROPY_SOURCE_BOARD
        ${PYLOTOS_ROOT}/drivers/bus/hal_can_twai.c
        ${PYLOTOS_ROOT}/drivers/wired/hal_can_bus.c
    )
endif()
if(PYLOTOS_ENABLE_RS485 OR NOT (IDF_TARGET STREQUAL "esp32c6" OR IDF_TARGET STREQUAL "esp32c3"))
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/wired/hal_rs485.c)
endif()
if(NOT (IDF_TARGET STREQUAL "esp32c6" OR IDF_TARGET STREQUAL "esp32c3"))
    list(APPEND MICROPY_SOURCE_BOARD
        ${PYLOTOS_ROOT}/drivers/wireless/hal_rf_sx1262.c
        ${PYLOTOS_ROOT}/drivers/wireless/hal_rf_cc1101.c
        ${PYLOTOS_ROOT}/drivers/wireless/hal_nfc_mfrc522.c
        ${PYLOTOS_ROOT}/drivers/wireless/hal_gnss.c
    )
endif()
if(DEFINED PYLOTOS_WIRELESS_PROFILE AND (PYLOTOS_WIRELESS_PROFILE STREQUAL "802154" OR PYLOTOS_WIRELESS_PROFILE STREQUAL "thread" OR PYLOTOS_WIRELESS_PROFILE STREQUAL "zigbee"))
    list(APPEND MICROPY_SOURCE_BOARD ${PYLOTOS_ROOT}/drivers/wireless/hal_802154.c)
endif()
