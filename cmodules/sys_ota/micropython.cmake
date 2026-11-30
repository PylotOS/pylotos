add_library(usermod_pylotos_ota INTERFACE)

target_sources(usermod_pylotos_ota INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_sys_ota.c
)

target_include_directories(usermod_pylotos_ota INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/include
    $ENV{IDF_PATH}/components/esp_https_ota/include
    $ENV{IDF_PATH}/components/esp_http_client/include
    $ENV{IDF_PATH}/components/mbedtls/mbedtls/include
    $ENV{IDF_PATH}/components/app_update/include
    $ENV{IDF_PATH}/components/bootloader_support/include
    $ENV{IDF_PATH}/components/nvs_flash/include
    $ENV{IDF_PATH}/components/spi_flash/include
)

if(ESP_PLATFORM)
    # Use $<LINK_ONLY:...> so MicroPython's py/usermod.cmake QSTR walker does not
    # copy transitive IDF include paths into idf_component_register(INCLUDE_DIRS)
    # (which hits a known ESP-IDF v5.5.2 missing esp32s3 mspi_timing_tuning dir).
    # Headers for esp_https_ota, esp_http_client, and nvs_flash are explicitly added above.
    target_link_libraries(usermod_pylotos_ota INTERFACE
        $<LINK_ONLY:idf::esp_https_ota>
        $<LINK_ONLY:idf::esp_http_client>
        $<LINK_ONLY:idf::mbedtls>
        $<LINK_ONLY:idf::app_update>
        $<LINK_ONLY:idf::nvs_flash>
    )
endif()

target_link_libraries(usermod INTERFACE usermod_pylotos_ota)
