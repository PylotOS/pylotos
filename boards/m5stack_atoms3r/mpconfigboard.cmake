# PylotOS board profile for M5Stack AtomS3R (ESP32-S3, 8 MiB Flash, 8 MiB Octal PSRAM)

include(boards/mpconfigboard_esp32s3_common.cmake)

# AtomS3R uses Octal-SPI (OPI) PSRAM instead of Quad-SPI
list(APPEND SDKCONFIG_DEFAULTS
    boards/sdkconfig.240mhz
    boards/sdkconfig.spiram_oct
)

include(${CMAKE_CURRENT_LIST_DIR}/../common/pylotos_common.cmake)

list(APPEND SDKCONFIG_DEFAULTS
    ${CMAKE_CURRENT_LIST_DIR}/sdkconfig.board
)

list(APPEND MICROPY_SOURCE_BOARD
    ${CMAKE_CURRENT_LIST_DIR}/board_init.c
)
