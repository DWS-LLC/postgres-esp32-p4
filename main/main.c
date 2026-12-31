#include "board.h"
#include "esp_app_desc.h"
#include "esp_chip_info.h"
#include "esp_flash.h"
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_ota_ops.h"
#include "esp_psram.h"
#include "esp_random.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static uint32_t boot_id;
static bool pending_update(void);

static void heap_info(cJSON *root, const char *name, uint32_t caps)
{
    multi_heap_info_t info;
    heap_caps_get_info(&info, caps);
    cJSON *heap = cJSON_AddObjectToObject(root, name);
    cJSON_AddNumberToObject(heap, "total", heap_caps_get_total_size(caps));
    cJSON_AddNumberToObject(heap, "free", info.total_free_bytes);
    cJSON_AddNumberToObject(heap, "min_free", info.minimum_free_bytes);
    cJSON_AddNumberToObject(heap, "largest", info.largest_free_block);
}

char *diagnostics(void)
{
    esp_chip_info_t chip;
    esp_chip_info(&chip);
    uint32_t flash, jedec;
    ESP_ERROR_CHECK(esp_flash_get_physical_size(NULL, &flash));
    ESP_ERROR_CHECK(esp_flash_read_id(NULL, &jedec));
    uint8_t base[6];
    ESP_ERROR_CHECK(esp_efuse_mac_get_default(base));
    char buf[24];

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "chip", CONFIG_IDF_TARGET);
    snprintf(buf, sizeof(buf), "%d.%d", chip.revision / 100, chip.revision % 100);
    cJSON_AddStringToObject(root, "revision", buf);
    cJSON_AddNumberToObject(root, "cores", chip.cores);
    cJSON_AddNumberToObject(root, "cpu_mhz", CONFIG_ESP_DEFAULT_CPU_FREQ_MHZ);
    snprintf(buf, sizeof(buf), MACSTR, MAC2STR(base));
    cJSON_AddStringToObject(root, "base_mac", buf);
    cJSON_AddStringToObject(root, "idf", esp_get_idf_version());
    cJSON_AddStringToObject(root, "version", esp_app_get_description()->version);
    cJSON_AddStringToObject(root, "slot", esp_ota_get_running_partition()->label);
    cJSON_AddNumberToObject(root, "boot_id", boot_id);
    cJSON_AddNumberToObject(root, "reset_reason", esp_reset_reason());
    cJSON_AddNumberToObject(root, "uptime_s", esp_timer_get_time() / 1000000);
    cJSON_AddNumberToObject(root, "flash_bytes", flash);
    snprintf(buf, sizeof(buf), "0x%06lx", (unsigned long)jedec);
    cJSON_AddStringToObject(root, "flash_id", buf);
    cJSON_AddNumberToObject(root, "psram_bytes", esp_psram_get_size());
    heap_info(root, "internal_heap", MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
    heap_info(root, "psram_heap", MALLOC_CAP_SPIRAM);
    cJSON_AddBoolToObject(root, "pending", pending_update());
    const esp_partition_t *spare = esp_ota_get_next_update_partition(NULL);
    esp_app_desc_t desc;
    if (spare && esp_ota_get_partition_description(spare, &desc) == ESP_OK) {
        cJSON_AddStringToObject(root, "spare_slot", spare->label);
        cJSON_AddStringToObject(root, "spare_version", desc.version);
    }
#ifndef P4_RECOVERY
    database_info(root);
#endif
    network_info(root);
    char *result = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    return result;
}

static bool pending_update(void)
{
    esp_ota_img_states_t state;
    return esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
           state == ESP_OTA_IMG_PENDING_VERIFY;
}

void app_main(void)
{
    puts("  +---------------------------------------+\n"
         "  |  ####   #  #             #####        |\n"
         "  |  #   #  #  #   #     #       #        |\n"
         "  |  ####   #####   #   #    #####        |\n"
         "  |  #         #     # #         #        |\n"
         "  |  #         #      #      #####        |\n"
         "  +---------------------------------------+");
    printf("  DWS ESP32-P4  /  v%s  /  %s\n", esp_app_get_description()->version,
           esp_ota_get_running_partition()->label);

    boot_id = esp_random();
#ifndef P4_RECOVERY
    // DHCP confirms pending images. Run the backend check before enabling
    // Ethernet so a fault here is still covered by bootloader rollback.
    if (!database_start() && pending_update()) {
        ESP_LOGE("ota", "PostgreSQL self-test failed, rolling back");
        esp_ota_mark_app_invalid_rollback_and_reboot();
        esp_restart();
    }
#endif
    network_start();
    char *info = diagnostics();
    if (info) {
        puts(info);
        cJSON_free(info);
    }
    control_start();

    // A disconnected cable on a normal boot must never trigger a rollback.
    if (!pending_update()) {
        return;
    }
    const unsigned dhcp_timeout_ms = 90000;
    vTaskDelay(pdMS_TO_TICKS(dhcp_timeout_ms));
    if (pending_update()) {
        ESP_LOGE("ota", "No DHCP lease after update, rolling back");
        esp_ota_mark_app_invalid_rollback_and_reboot();
    }
}
