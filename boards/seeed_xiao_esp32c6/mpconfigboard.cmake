# PylotOS board profile for Seeed Studio XIAO ESP32C6 (RISC-V Wi-Fi 6, 4 MiB Flash, Dual-OTA)

include(boards/mpconfigboard_esp32c6_common.cmake)
# Omit NimBLE (~380 KiB) on 4 MiB Dual-OTA C6 so Wi-Fi 6 + HTTPS OTA + 256 KiB VFS have ample headroom
list(REMOVE_ITEM SDKCONFIG_DEFAULTS boards/sdkconfig.ble)
include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
