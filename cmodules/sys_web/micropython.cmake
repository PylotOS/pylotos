add_library(usermod_pylotos_web INTERFACE)

target_sources(usermod_pylotos_web INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_sys_web.c
    ${CMAKE_CURRENT_LIST_DIR}/web_server.c
    ${CMAKE_CURRENT_LIST_DIR}/acme_client.c
)

target_include_directories(usermod_pylotos_web INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    $ENV{IDF_PATH}/components/esp_http_server/include
    $ENV{IDF_PATH}/components/esp_https_server/include
    $ENV{IDF_PATH}/components/esp_http_client/include
    $ENV{IDF_PATH}/components/http_parser
    $ENV{IDF_PATH}/components/esp-tls
    $ENV{IDF_PATH}/components/esp-tls/esp-tls-crypto
    $ENV{IDF_PATH}/components/mbedtls/mbedtls/include
    $ENV{IDF_PATH}/components/nvs_flash/include
)

if(ESP_PLATFORM)
    target_link_libraries(usermod_pylotos_web INTERFACE
        $<LINK_ONLY:idf::esp_http_server>
        $<LINK_ONLY:idf::esp_https_server>
        $<LINK_ONLY:idf::esp_http_client>
        $<LINK_ONLY:idf::http_parser>
        $<LINK_ONLY:idf::esp-tls>
        $<LINK_ONLY:idf::mbedtls>
        $<LINK_ONLY:idf::nvs_flash>
    )
endif()

target_link_libraries(usermod INTERFACE usermod_pylotos_web)
