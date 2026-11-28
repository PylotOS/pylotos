# Shared CMake setup included by every PylotOS board's mpconfigboard.cmake

get_filename_component(PYLOTOS_ROOT "${CMAKE_CURRENT_LIST_DIR}/../.." ABSOLUTE)

if(NOT PYLOTOS_VERSION)
    set(PYLOTOS_VERSION "0.1.0-dev")
endif()

# Register additional ESP-IDF components required by PylotOS C modules
# during ESP-IDF's early component-discovery phase.
list(APPEND IDF_COMPONENTS
    esp_https_ota
    esp_http_client
)

# Apply common PylotOS sdkconfig defaults (Dual-OTA rollback, TLS CRT bundle, HTTPS)
list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.common
)

# Expose PylotOS version macro and drivers/include to board and C module sources
list(APPEND MICROPY_DEF_BOARD
    PYLOTOS_VERSION="${PYLOTOS_VERSION}"
)

list(APPEND MICROPY_INC_CORE
    ${PYLOTOS_ROOT}/drivers/include
)
