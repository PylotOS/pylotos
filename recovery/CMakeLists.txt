cmake_minimum_required(VERSION 3.16)

# Only compile the exact dependency closure of `main` (skips spiffs, fatfs, wifi_provisioning, etc.)
set(COMPONENTS main esptool_py)

include($ENV{IDF_PATH}/tools/cmake/project.cmake)

# Pin project version when passed by tools/build.py (-DPYLOTOS_VERSION=...)
if(DEFINED PYLOTOS_VERSION AND NOT "${PYLOTOS_VERSION}" STREQUAL "")
    set(PROJECT_VER "${PYLOTOS_VERSION}")
else()
    set(PROJECT_VER "0.1.0-rec")
endif()

project(pylotos_recovery)
