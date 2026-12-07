add_library(usermod_pylotos_hal INTERFACE)

target_sources(usermod_pylotos_hal INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_hal.c
    ${CMAKE_CURRENT_LIST_DIR}/mod_hal_wireless.c
    ${CMAKE_CURRENT_LIST_DIR}/mod_hal_wired.c
    ${CMAKE_CURRENT_LIST_DIR}/mod_hal_icd.c
)

if(IDF_TARGET STREQUAL "esp32c3" OR IDF_TARGET STREQUAL "esp32c6" OR IDF_TARGET STREQUAL "esp32c2" OR IDF_TARGET STREQUAL "esp32h2" OR IDF_TARGET STREQUAL "esp32p4")
    set(_PYLOT_CD_PORT_INC "$ENV{IDF_PATH}/components/espcoredump/include/port/riscv")
else()
    set(_PYLOT_CD_PORT_INC "$ENV{IDF_PATH}/components/espcoredump/include/port/xtensa")
endif()

target_include_directories(usermod_pylotos_hal INTERFACE
    ${CMAKE_BINARY_DIR}
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/../../drivers/include
    $ENV{IDF_PATH}/components/esp_pm/include
    $ENV{IDF_PATH}/components/espcoredump/include
    $ENV{IDF_PATH}/components/esp_coex/include
    $ENV{IDF_PATH}/components/esp_wifi/include
    $ENV{IDF_PATH}/components/esp_eth/include
    $ENV{IDF_PATH}/components/esp_driver_rmt/include
    $ENV{IDF_PATH}/components/esp_driver_uart/include
    $ENV{IDF_PATH}/components/esp_driver_twai/include
    ${_PYLOT_CD_PORT_INC}
)
if(PYLOTOS_HAS_SPI_LCD)
    target_include_directories(usermod_pylotos_hal INTERFACE
        $ENV{IDF_PATH}/components/esp_lcd/include
    )
endif()
if(PYLOTOS_HAS_I2S_AUDIO)
    target_include_directories(usermod_pylotos_hal INTERFACE
        $ENV{IDF_PATH}/components/esp_driver_i2s/include
    )
endif()

if(ESP_PLATFORM)
    target_link_libraries(usermod_pylotos_hal INTERFACE
        $<LINK_ONLY:idf::esp_pm>
        $<LINK_ONLY:idf::espcoredump>
        $<LINK_ONLY:idf::esp_coex>
        $<LINK_ONLY:idf::esp_driver_uart>
    )
    if(PYLOTOS_HAS_SPI_LCD AND (NOT DEFINED PYLOTOS_MOD_DISPLAY_UI OR PYLOTOS_MOD_DISPLAY_UI))
        target_link_libraries(usermod_pylotos_hal INTERFACE $<LINK_ONLY:idf::esp_lcd>)
    endif()
    if(PYLOTOS_HAS_I2S_AUDIO)
        target_link_libraries(usermod_pylotos_hal INTERFACE $<LINK_ONLY:idf::esp_driver_i2s>)
    endif()
    if(NOT DEFINED PYLOTOS_MOD_IR OR PYLOTOS_MOD_IR)
        target_link_libraries(usermod_pylotos_hal INTERFACE $<LINK_ONLY:idf::esp_driver_rmt>)
    endif()
    if(PYLOTOS_ENABLE_CAN)
        target_link_libraries(usermod_pylotos_hal INTERFACE $<LINK_ONLY:idf::esp_driver_twai>)
    endif()
    if(PYLOTOS_ENABLE_W5500 OR PYLOTOS_ENABLE_RMII)
        target_link_libraries(usermod_pylotos_hal INTERFACE $<LINK_ONLY:idf::esp_eth>)
    endif()
    if(PYLOTOS_ENABLE_ULP)
        target_link_libraries(usermod_pylotos_hal INTERFACE $<LINK_ONLY:idf::ulp>)
    endif()
    if(PYLOTOS_WIRELESS_PROFILE STREQUAL "802154" OR PYLOTOS_WIRELESS_PROFILE STREQUAL "thread" OR PYLOTOS_WIRELESS_PROFILE STREQUAL "zigbee")
        target_link_libraries(usermod_pylotos_hal INTERFACE $<LINK_ONLY:idf::ieee802154>)
    endif()
endif()

target_link_libraries(usermod INTERFACE usermod_pylotos_hal)
