add_library(usermod_pylotos_hal INTERFACE)

target_sources(usermod_pylotos_hal INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_hal.c
)

target_include_directories(usermod_pylotos_hal INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/../../drivers/include
    $ENV{IDF_PATH}/components/esp_lcd/include
)

if(ESP_PLATFORM)
    target_link_libraries(usermod_pylotos_hal INTERFACE
        $<LINK_ONLY:idf::esp_lcd>
    )
endif()

target_link_libraries(usermod INTERFACE usermod_pylotos_hal)
