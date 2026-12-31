#include "board.h"
#include "esp_eth.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_mac.h"
#include "esp_netif.h"
#include "esp_ota_ops.h"

static esp_netif_t *net;
static esp_eth_handle_t eth;
static char hostname[24];
static const char *TAG = "ethernet";

static void link_event(void *ctx, esp_event_base_t base, int32_t id, void *data)
{
    if (id == ETHERNET_EVENT_DISCONNECTED) {
        ESP_LOGW(TAG, "Link down");
        return;
    }
    if (id != ETHERNET_EVENT_CONNECTED) {
        return;
    }

    eth_speed_t speed;
    eth_duplex_t duplex;
    ESP_ERROR_CHECK(esp_eth_ioctl(eth, ETH_CMD_G_SPEED, &speed));
    ESP_ERROR_CHECK(esp_eth_ioctl(eth, ETH_CMD_G_DUPLEX_MODE, &duplex));
    ESP_LOGI(TAG, "Link up %d Mbps %s duplex, waiting for DHCP",
             speed == ETH_SPEED_100M ? 100 : 10, duplex == ETH_DUPLEX_FULL ? "full" : "half");
}

static void got_ip(void *ctx, esp_event_base_t base, int32_t id, void *data)
{
    // Only accept an update once the management interface is reachable.
    const esp_netif_ip_info_t *ip = &((ip_event_got_ip_t *)data)->ip_info;
    ESP_LOGI(TAG, "%s http://" IPSTR "/status mask=" IPSTR " gateway=" IPSTR,
             hostname, IP2STR(&ip->ip), IP2STR(&ip->netmask), IP2STR(&ip->gw));
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
        state == ESP_OTA_IMG_PENDING_VERIFY) {
        ESP_ERROR_CHECK(esp_ota_mark_app_valid_cancel_rollback());
        ESP_LOGI("ota", "DHCP OK, confirmed %s", esp_ota_get_running_partition()->label);
    }
}

void network_mac(char out[18])
{
    uint8_t mac[6];
    ESP_ERROR_CHECK(esp_eth_ioctl(eth, ETH_CMD_G_MAC_ADDR, mac));
    snprintf(out, 18, MACSTR, MAC2STR(mac));
}

void network_info(cJSON *root)
{
    esp_netif_ip_info_t ip = {0};
    esp_netif_dns_info_t dns = {0};
    char buf[24];
    esp_netif_get_ip_info(net, &ip);
    esp_netif_get_dns_info(net, ESP_NETIF_DNS_MAIN, &dns);

    cJSON_AddStringToObject(root, "hostname", hostname);
    network_mac(buf);
    cJSON_AddStringToObject(root, "mac", buf);
    cJSON_AddStringToObject(root, "ip", esp_ip4addr_ntoa(&ip.ip, buf, sizeof(buf)));
    cJSON_AddStringToObject(root, "mask", esp_ip4addr_ntoa(&ip.netmask, buf, sizeof(buf)));
    cJSON_AddStringToObject(root, "gateway", esp_ip4addr_ntoa(&ip.gw, buf, sizeof(buf)));
    cJSON_AddStringToObject(root, "dns", esp_ip4addr_ntoa(&dns.ip.u_addr.ip4, buf, sizeof(buf)));
    if (!esp_netif_is_netif_up(net)) {
        return;
    }

    eth_speed_t speed;
    eth_duplex_t duplex;
    if (esp_eth_ioctl(eth, ETH_CMD_G_SPEED, &speed) == ESP_OK &&
        esp_eth_ioctl(eth, ETH_CMD_G_DUPLEX_MODE, &duplex) == ESP_OK) {
        cJSON_AddNumberToObject(root, "mbps", speed == ETH_SPEED_100M ? 100 : 10);
        cJSON_AddStringToObject(root, "duplex", duplex == ETH_DUPLEX_FULL ? "full" : "half");
    }
}

void network_start(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());

    // Waveshare uses the P4 default RMII pins and GPIO51 for PHY reset.
    eth_esp32_emac_config_t pins = ETH_ESP32_EMAC_DEFAULT_CONFIG();
    eth_mac_config_t mac_cfg = ETH_MAC_DEFAULT_CONFIG();
    eth_phy_config_t phy_cfg = ETH_PHY_DEFAULT_CONFIG();
    phy_cfg.reset_gpio_num = 51;
    esp_eth_mac_t *mac = esp_eth_mac_new_esp32(&pins, &mac_cfg);
    esp_eth_phy_t *phy = esp_eth_phy_new_ip101(&phy_cfg);
    esp_eth_config_t cfg = ETH_DEFAULT_CONFIG(mac, phy);
    ESP_ERROR_CHECK(esp_eth_driver_install(&cfg, &eth));

    uint8_t addr[6];
    ESP_ERROR_CHECK(esp_eth_ioctl(eth, ETH_CMD_G_MAC_ADDR, addr));
    snprintf(hostname, sizeof(hostname), "p4-%02x%02x%02x", addr[3], addr[4], addr[5]);
    esp_netif_config_t config = ESP_NETIF_DEFAULT_ETH();
    net = esp_netif_new(&config);
    ESP_ERROR_CHECK(esp_netif_attach(net, esp_eth_new_netif_glue(eth)));
    ESP_ERROR_CHECK(esp_netif_set_hostname(net, hostname));
    ESP_ERROR_CHECK(esp_event_handler_register(ETH_EVENT, ESP_EVENT_ANY_ID, link_event, NULL));
    ESP_ERROR_CHECK(esp_event_handler_register(IP_EVENT, IP_EVENT_ETH_GOT_IP, got_ip, NULL));
    ESP_ERROR_CHECK(esp_eth_start(eth));
}
