if(P4_FULL)
    set(full "${CMAKE_CURRENT_LIST_DIR}/../.pg/full")
    idf_component_register(SRCS "full/os/board.c" INCLUDE_DIRS "."
        PRIV_REQUIRES esp_timer esp_hw_support esp_rom esp_driver_tsens json
        EMBED_FILES "${full}/catalog.deflate")
    target_link_libraries(${COMPONENT_LIB} PUBLIC "${full}/libserver.a")
    return()
endif()
set(port "${CMAKE_CURRENT_LIST_DIR}/../.pg/port")
if(NOT EXISTS "${port}/gram.c")
    message(FATAL_ERROR "Run pg/prepare.sh to prepare PostgreSQL 16.13 first")
endif()
file(STRINGS "${CMAKE_CURRENT_LIST_DIR}/sources.txt" sources)
set(backend "")
foreach(src IN LISTS sources)
    get_filename_component(name "${src}" NAME)
    list(APPEND backend "${port}/${name}")
endforeach()
idf_component_register(SRCS "smoke.c" "runtime.c" "engine.c" "bind.c" ${backend}
    INCLUDE_DIRS "." PRIV_REQUIRES esp_timer esp_hw_support esp_rom esp_driver_tsens json PRIV_INCLUDE_DIRS "${port}" "${port}/include")
target_compile_options(${COMPONENT_LIB} PRIVATE -Os -fwrapv -fno-strict-aliasing -fstack-usage)
# Upstream code assumes PG's own warning policy.
set_source_files_properties(${backend} PROPERTIES COMPILE_OPTIONS "-Wno-error;-Wno-unused-function;-Wno-unused-variable")
