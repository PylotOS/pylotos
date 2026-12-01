add_library(usermod_pylotos_hal INTERFACE)

target_sources(usermod_pylotos_hal INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_hal.c
)

if(IDF_TARGET STREQUAL "esp32c3" OR IDF_TARGET STREQUAL "esp32c6" OR IDF_TARGET STREQUAL "esp32c2" OR IDF_TARGET STREQUAL "esp32h2" OR IDF_TARGET STREQUAL "esp32p4")
    set(_PYLOT_CD_PORT_INC "$ENV{IDF_PATH}/components/espcoredump/include/port/riscv")
else()
    set(_PYLOT_CD_PORT_INC "$ENV{IDF_PATH}/components/espcoredump/include/port/xtensa")
endif()

target_include_directories(usermod_pylotos_hal INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/../../drivers/include
    $ENV{IDF_PATH}/components/esp_lcd/include
    $ENV{IDF_PATH}/components/esp_pm/include
    $ENV{IDF_PATH}/components/espcoredump/include
    ${_PYLOT_CD_PORT_INC}
)

if(ESP_PLATFORM)
    target_link_libraries(usermod_pylotos_hal INTERFACE
        $<LINK_ONLY:idf::esp_lcd>
        $<LINK_ONLY:idf::esp_pm>
        $<LINK_ONLY:idf::espcoredump>
    )
endif()

target_link_libraries(usermod INTERFACE usermod_pylotos_hal)
