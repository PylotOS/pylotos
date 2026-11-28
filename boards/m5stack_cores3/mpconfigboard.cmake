# PylotOS board profile for M5Stack CoreS3 / CoreS3 SE (ESP32-S3, 16 MiB Flash, 8 MiB Quad PSRAM)

include(boards/mpconfigboard_esp32s3_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
