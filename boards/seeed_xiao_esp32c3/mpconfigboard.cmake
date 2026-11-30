# PylotOS board profile for Seeed Studio XIAO ESP32C3 (RISC-V, 4 MiB Flash, Dual-OTA)

include(boards/mpconfigboard_esp32c3_common.cmake)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
