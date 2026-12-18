# Copyright (c) 2025-2026 BlackShield LDA
# SPDX-License-Identifier: Apache-2.0
#
# stream, the program of the "Write a client in C" tutorial:
#   cmake -S . -B build -DCMAKE_PREFIX_PATH=$HOME/.local && cmake --build build
cmake_minimum_required(VERSION 3.16)
project(stream C)
set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)

find_package(shieldnet-client 1.0 REQUIRED)

add_executable(stream stream.c)
target_link_libraries(stream PRIVATE shieldnet-client::shieldnet-client)
target_compile_options(stream PRIVATE -Wall -Wextra)
