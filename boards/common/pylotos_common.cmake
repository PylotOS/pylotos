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
)

# Apply common PylotOS sdkconfig defaults (Asym-OTA rollback, TLS CRT bundle, HTTPS, Core Dump)
list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.common
)

if(IDF_TARGET STREQUAL "esp32c6")
    # Drop unused Berkeley DB btree (~45 KiB) so 4 MiB C6 + NimBLE BLE has ample ota_0 headroom
    set(MICROPY_PY_BTREE OFF)
    list(APPEND SDKCONFIG_DEFAULTS
        ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.c6_4mb_nimble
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

# Expose PylotOS version macro and drivers/include to board and C module sources
list(APPEND MICROPY_DEF_BOARD
    PYLOTOS_VERSION="${PYLOTOS_VERSION}"
)

list(APPEND MICROPY_INC_CORE
    ${PYLOTOS_ROOT}/drivers/include
    $ENV{IDF_PATH}/components/esp_lcd/include
)

# Compile reusable pure-C PylotOS hardware drivers once into the main firmware target
list(APPEND MICROPY_SOURCE_BOARD
    ${PYLOTOS_ROOT}/drivers/bus/hal_bus.c
    ${PYLOTOS_ROOT}/drivers/pmic/axp192.c
    ${PYLOTOS_ROOT}/drivers/pmic/axp2101.c
    ${PYLOTOS_ROOT}/drivers/pmic/hal_power.c
    ${PYLOTOS_ROOT}/drivers/display/panel_mipi_spi.c
    ${PYLOTOS_ROOT}/drivers/display/boot_splash.c
    ${PYLOTOS_ROOT}/drivers/input/hal_input.c
    ${PYLOTOS_ROOT}/drivers/audio/hal_tone.c
    ${PYLOTOS_ROOT}/drivers/storage/hal_sdcard.c
)
