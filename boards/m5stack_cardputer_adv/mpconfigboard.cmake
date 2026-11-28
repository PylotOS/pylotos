# PylotOS board profile for M5Stack Cardputer ADV (ESP32-S3FN8, 8 MiB Flash, no PSRAM)

include(boards/mpconfigboard_esp32s3_common.cmake)
# Cardputer ADV (ESP32-S3FN8) has no external PSRAM
list(REMOVE_ITEM SDKCONFIG_DEFAULTS boards/sdkconfig.spiram_quad)

# Shared PylotOS components, version defines, and common sdkconfig defaults
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

# Board-specific 8 MiB Dual-OTA and no-PSRAM overrides
list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

# Compile board descriptor & runtime hardware init into MicroPython
list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
