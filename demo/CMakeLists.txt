cmake_minimum_required(VERSION 3.20)
project(DeviceDemo LANGUAGES CXX)

add_library(core STATIC core.cpp)
target_compile_features(core PUBLIC cxx_std_17)
if(DEVICE_PRODUCT STREQUAL "trail")
    target_compile_definitions(core PRIVATE TRAIL_MODE=1)
endif()

add_executable(device main.cpp)
target_link_libraries(device PRIVATE core)
