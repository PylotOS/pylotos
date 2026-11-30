# PylotOS board profile for Generic ESP32-S3 (8 MiB+ Flash, Dual-OTA, universal no-PSRAM boot)

include(boards/mpconfigboard_esp32s3_common.cmake)
list(REMOVE_ITEM SDKCONFIG_DEFAULTS boards/sdkconfig.spiram_quad)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
