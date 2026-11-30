idf_component_register(
    SRCS "recovery_main.c"
    INCLUDE_DIRS "." "../../cmodules/sys_ota/include"
    EMBED_TXTFILES "certs/github_roots.pem"
    REQUIRES
        app_update
        esp_http_client
        esp_wifi
        esp_netif
        esp_event
        nvs_flash
        mbedtls
        lwip
        esp_timer
        esp_system
)
