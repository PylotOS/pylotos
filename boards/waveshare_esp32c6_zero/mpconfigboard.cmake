# PylotOS board profile for Waveshare ESP32-C6-Zero (RISC-V Wi-Fi 6, 4 MiB Flash, Dual-OTA)

include(boards/mpconfigboard_esp32c6_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
