add_library(usermod_pylotos_hal INTERFACE)

target_sources(usermod_pylotos_hal INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_hal.c
)

target_include_directories(usermod_pylotos_hal INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
    ${CMAKE_CURRENT_LIST_DIR}/../../drivers/include
)

target_link_libraries(usermod INTERFACE usermod_pylotos_hal)
