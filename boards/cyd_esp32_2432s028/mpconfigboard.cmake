# PylotOS board profile for Sunton CYD 2.8" (ESP32-2432S028R, 4 MiB Flash, Dual-OTA)

include(boards/mpconfigboard_esp32_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
