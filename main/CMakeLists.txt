idf_component_register(SRCS "main.c" "control.c" "network.c"
    PRIV_REQUIRES pg esp_eth esp_netif esp_http_server app_update esp_psram esp_timer mbedtls spi_flash json
    EMBED_TXTFILES control.pem)
if(P4_RECOVERY)
    target_compile_definitions(${COMPONENT_LIB} PRIVATE P4_RECOVERY=1)
elseif(NOT P4_FULL)
    target_sources(${COMPONENT_LIB} PRIVATE "database.c")
else()
    target_compile_definitions(${COMPONENT_LIB} PRIVATE P4_SQL_BATCH=1)
endif()
