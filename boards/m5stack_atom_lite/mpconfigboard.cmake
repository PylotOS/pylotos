# PylotOS board profile for M5Stack Atom Lite (ESP32-PICO-D4, 4 MiB Flash, Dual-OTA)

include(boards/mpconfigboard_esp32_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
