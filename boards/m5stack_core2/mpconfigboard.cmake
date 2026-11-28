# PylotOS board profile for M5Stack Core2 (v1.0 & v1.1)

include(boards/mpconfigboard_esp32_common.cmake)

# Enable original-ESP32 PSRAM configuration and workarounds
list(APPEND SDKCONFIG_DEFAULTS
    boards/sdkconfig.spiram_esp32
)

# Shared PylotOS components, version defines, and common sdkconfig defaults
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

# Board-specific 16 MiB Dual-OTA & PSRAM settings
list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

# Compile board descriptor & runtime hardware init into MicroPython
list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
