add_library(usermod_pylotos_ota INTERFACE)

target_sources(usermod_pylotos_ota INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}/mod_sys_ota.c
)

target_include_directories(usermod_pylotos_ota INTERFACE
    ${CMAKE_CURRENT_LIST_DIR}
)

target_link_libraries(usermod INTERFACE usermod_pylotos_ota)
