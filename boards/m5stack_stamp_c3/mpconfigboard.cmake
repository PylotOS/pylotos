# PylotOS board profile for M5Stack Stamp C3 / C3U (RISC-V ESP32-C3, 4 MiB Flash, Dual-OTA)

include(boards/mpconfigboard_esp32c3_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
