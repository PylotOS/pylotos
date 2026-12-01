# Shared CMake setup included by every PylotOS board's mpconfigboard.cmake

get_filename_component(PYLOTOS_ROOT "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)

if(NOT PYLOTOS_VERSION)
    set(PYLOTOS_VERSION "0.1.0-dev")
endif()

# Register additional ESP-IDF components required by PylotOS C drivers & modules
# during ESP-IDF's early component-discovery phase.
list(APPEND IDF_COMPONENTS
    esp_https_ota
    esp_http_client
    esp_http_server
    esp_https_server
    http_parser
    esp-tls
    esp_lcd
    esp_adc
    nvs_flash
    sdmmc
    esp_pm
    espcoredump
    esp_driver_rmt
    esp_driver_i2s
    esp_driver_uart
    esp_coex
)

# Apply common PylotOS sdkconfig defaults (Asym-OTA rollback, TLS CRT bundle, HTTPS, Core Dump)
list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.common
)

# Feature dead-stripping: keep 4 MiB / 0 PSRAM RISC-V targets lean while enabling full
# onboard + runtime-attach wireless/audio drivers on 8-16 MiB Xtensa targets.
if(IDF_TARGET STREQUAL "esp32c6")
    # Drop unused Berkeley DB btree (~45 KiB) so 4 MiB C6 + NimBLE BLE has ample ota_0 headroom
    set(MICROPY_PY_BTREE OFF)
    list(APPEND SDKCONFIG_DEFAULTS
        ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.c6_4mb_nimble
    )
    list(APPEND MICROPY_DEF_BOARD
        PYLOTOS_ENABLE_IR=1
        PYLOTOS_ENABLE_RF_SX1262=0
        PYLOTOS_ENABLE_RF_CC1101=0
        PYLOTOS_ENABLE_NFC=0
        PYLOTOS_ENABLE_GNSS=0
        PYLOTOS_ENABLE_AUDIO_STREAM=0
    )
elseif(IDF_TARGET STREQUAL "esp32c3")
    set(MICROPY_PY_BTREE OFF)
    list(APPEND MICROPY_DEF_BOARD
        PYLOTOS_ENABLE_IR=1
        PYLOTOS_ENABLE_RF_SX1262=0
        PYLOTOS_ENABLE_RF_CC1101=0
        PYLOTOS_ENABLE_NFC=0
        PYLOTOS_ENABLE_GNSS=0
        PYLOTOS_ENABLE_AUDIO_STREAM=0
    )
else()
    # ESP32 & ESP32-S3: full Phase 4 wireless C HAL (SX1262, CC1101, WS1850S/MFRC522/PN532, RMT IR, GNSS)
    # plus Core 0 DMA full-duplex I2S audio subsystem.
    list(APPEND MICROPY_DEF_BOARD
        PYLOTOS_ENABLE_IR=1
        PYLOTOS_ENABLE_RF_SX1262=1
        PYLOTOS_ENABLE_RF_CC1101=1
        PYLOTOS_ENABLE_NFC=1
        PYLOTOS_ENABLE_GNSS=1
        PYLOTOS_ENABLE_AUDIO_STREAM=1
    )
endif()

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

# Expose PylotOS version macro and drivers/include to board and C module sources
list(APPEND MICROPY_DEF_BOARD
    PYLOTOS_VERSION="${PYLOTOS_VERSION}"
)

list(APPEND MICROPY_INC_CORE
    ${PYLOTOS_ROOT}/drivers/include
    $ENV{IDF_PATH}/components/esp_lcd/include
    $ENV{IDF_PATH}/components/esp_coex/include
    $ENV{IDF_PATH}/components/esp_wifi/include
    $ENV{IDF_PATH}/components/esp_eth/include
    $ENV{IDF_PATH}/components/esp_driver_rmt/include
    $ENV{IDF_PATH}/components/esp_driver_i2s/include
    $ENV{IDF_PATH}/components/esp_driver_uart/include
)

# Compile reusable pure-C PylotOS hardware drivers once into the main firmware target
list(APPEND MICROPY_SOURCE_BOARD
    ${PYLOTOS_ROOT}/drivers/bus/hal_bus.c
    ${PYLOTOS_ROOT}/drivers/bus/hal_can_twai.c
    ${PYLOTOS_ROOT}/drivers/pmic/axp192.c
    ${PYLOTOS_ROOT}/drivers/pmic/axp2101.c
    ${PYLOTOS_ROOT}/drivers/pmic/hal_power.c
    ${PYLOTOS_ROOT}/drivers/display/panel_mipi_spi.c
    ${PYLOTOS_ROOT}/drivers/display/boot_splash.c
    ${PYLOTOS_ROOT}/drivers/input/hal_input.c
    ${PYLOTOS_ROOT}/drivers/audio/hal_tone.c
    ${PYLOTOS_ROOT}/drivers/storage/hal_sdcard.c
    ${PYLOTOS_ROOT}/drivers/ulp/hal_ulp.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_wireless_core.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_ir_rmt.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_rf_sx1262.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_rf_cc1101.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_nfc_mfrc522.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_gnss.c
    ${PYLOTOS_ROOT}/drivers/wireless/hal_802154.c
    ${PYLOTOS_ROOT}/drivers/wired/hal_net_wired.c
    ${PYLOTOS_ROOT}/drivers/wired/hal_can_bus.c
    ${PYLOTOS_ROOT}/drivers/wired/hal_rs485.c
)
