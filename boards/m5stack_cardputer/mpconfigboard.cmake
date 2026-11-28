# PylotOS board profile for M5Stack Cardputer v1.0 / v1.1 (ESP32-S3FN8, 8 MiB Flash)

include(boards/mpconfigboard_esp32s3_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
