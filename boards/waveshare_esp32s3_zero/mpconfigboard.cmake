# PylotOS board profile for Waveshare ESP32-S3-Zero (ESP32-S3FH4R2, 4 MiB Flash, 2 MiB Quad PSRAM)

include(boards/mpconfigboard_esp32s3_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
