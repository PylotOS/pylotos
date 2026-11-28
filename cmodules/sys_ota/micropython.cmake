add_library(usermod_pylotos_ota INTERFACE)

target_sources(usermod_pylotos_ota INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_sys_ota.c
)

target_include_directories(usermod_pylotos_ota INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    $ENV{IDF_PATH}/components/esp_https_ota/include
    $ENV{IDF_PATH}/components/esp_http_client/include
)

if(ESP_PLATFORM)
    target_link_libraries(usermod_pylotos_ota INTERFACE
        idf::esp_https_ota
        idf::esp_http_client
    )
endif()

target_link_libraries(usermod INTERFACE usermod_pylotos_ota)
