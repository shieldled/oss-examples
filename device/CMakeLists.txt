# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
#
# sled_device, the program of the "Build a device" tutorial:
#   cmake -S . -B build -DSHIELDNET_DIR=<libshieldnet checkout> && cmake --build build
cmake_minimum_required(VERSION 3.16)
project(sled_device C)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

set(SHIELDNET_DIR "" CACHE PATH "libshieldnet checkout (v1.1.0)")
if(NOT EXISTS "${SHIELDNET_DIR}/shieldnet.cmake")
    message(FATAL_ERROR "set -DSHIELDNET_DIR to a libshieldnet checkout")
endif()
include(${SHIELDNET_DIR}/shieldnet.cmake)   # the source lists: SHIELDNET_SOURCES and so on

find_package(PkgConfig REQUIRED)
pkg_check_modules(SODIUM REQUIRED IMPORTED_TARGET libsodium>=1.0.19)
find_package(Threads REQUIRED)

# A device compiles both roles' sources, the vendored KCP and LZ4, and one OS port.
add_executable(sled_device
    sled_device.c
    ${SHIELDNET_SOURCES}
    ${SHIELDNET_VENDOR_SOURCES}
    ${SHIELDNET_PORT_POSIX_SOURCES}
)
target_include_directories(sled_device PRIVATE ${SHIELDNET_INCLUDE_DIRS} ${SHIELDNET_DIR}/examples)
target_link_libraries(sled_device PRIVATE PkgConfig::SODIUM Threads::Threads)
set_source_files_properties(sled_device.c PROPERTIES COMPILE_OPTIONS "-Wall;-Wextra")
