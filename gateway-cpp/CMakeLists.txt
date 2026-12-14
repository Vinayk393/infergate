cmake_minimum_required(VERSION 3.20)
project(infergate_gateway VERSION 0.1.0 LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

option(INFERGATE_ENABLE_ASAN "Enable AddressSanitizer and UndefinedBehaviorSanitizer" OFF)
option(INFERGATE_ENABLE_TSAN "Enable ThreadSanitizer" OFF)
option(INFERGATE_BUILD_TESTS "Build unit tests" ON)

if(INFERGATE_ENABLE_ASAN AND INFERGATE_ENABLE_TSAN)
    message(FATAL_ERROR "Cannot enable both ASan and TSan simultaneously")
endif()

include(FetchContent)

FetchContent_Declare(
    httplib
    GIT_REPOSITORY https://github.com/yhirose/cpp-httplib.git
    GIT_TAG v0.18.3
    GIT_SHALLOW TRUE
)

FetchContent_Declare(
    nlohmann_json
    GIT_REPOSITORY https://github.com/nlohmann/json.git
    GIT_TAG v3.11.3
    GIT_SHALLOW TRUE
)

set(HTTPLIB_COMPILE OFF CACHE BOOL "" FORCE)
set(HTTPLIB_INSTALL OFF CACHE BOOL "" FORCE)
set(JSON_BuildTests OFF CACHE BOOL "" FORCE)

FetchContent_MakeAvailable(httplib nlohmann_json)

add_library(infergate_core STATIC
    src/gateway.cpp
)

target_include_directories(infergate_core PUBLIC
    ${CMAKE_CURRENT_SOURCE_DIR}/include
)

target_link_libraries(infergate_core PUBLIC
    httplib::httplib
    nlohmann_json::nlohmann_json
)

find_package(Threads REQUIRED)
target_link_libraries(infergate_core PUBLIC Threads::Threads)

target_compile_options(infergate_core PRIVATE
    -Wall -Wextra -Wpedantic
)

if(INFERGATE_ENABLE_ASAN)
    target_compile_options(infergate_core PUBLIC -fsanitize=address,undefined -fno-omit-frame-pointer -g)
    target_link_options(infergate_core PUBLIC -fsanitize=address,undefined)
endif()

if(INFERGATE_ENABLE_TSAN)
    target_compile_options(infergate_core PUBLIC -fsanitize=thread -fno-omit-frame-pointer -g)
    target_link_options(infergate_core PUBLIC -fsanitize=thread)
endif()

add_executable(infergate_gateway
    src/main.cpp
)
target_link_libraries(infergate_gateway PRIVATE infergate_core)

if(INFERGATE_BUILD_TESTS)
    enable_testing()
    FetchContent_Declare(
        googletest
        GIT_REPOSITORY https://github.com/google/googletest.git
        GIT_TAG v1.15.2
        GIT_SHALLOW TRUE
    )
    set(gtest_force_shared_crt ON CACHE BOOL "" FORCE)
    FetchContent_MakeAvailable(googletest)

    add_executable(infergate_tests
        tests/test_gateway.cpp
    )
    target_link_libraries(infergate_tests PRIVATE
        infergate_core
        GTest::gtest_main
    )
    include(GoogleTest)
    gtest_discover_tests(infergate_tests DISCOVERY_MODE PRE_TEST)
endif()
