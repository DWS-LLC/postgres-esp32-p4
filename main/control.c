#include <sys/param.h>
#include <string.h>
#include "board.h"
#ifndef P4_RECOVERY
#include "p4pg.h"
#endif
#include "esp_app_desc.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_random.h"
#include "esp_system.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "mbedtls/base64.h"
#include "mbedtls/pk.h"
#include "mbedtls/sha256.h"

enum { SHA_BYTES = 32, NONCE_BYTES = 16, CHUNK_BYTES = 4096 };
static const char UPDATE[] = "/update";
static const char REBOOT[] = "/reboot";
#ifndef P4_RECOVERY
static const char SQL[] = "/sql";
#ifdef P4_SQL_BATCH
#include "esp_heap_caps.h"
#include "esp_timer.h"
#include "full/include/batch.h"
#include "lwip/sockets.h"
static const char BATCH[] = "/batch";
#endif
static const char RECOVER[] = "/recover";
#endif
static char local_mac[18];
static char nonce[2 * NONCE_BYTES + 1];
static mbedtls_pk_context key;
extern const unsigned char public_key[] asm("_binary_control_pem_start");

static void hex(char *out, const uint8_t *data, size_t len)
{
    for (size_t i = 0; i < len; ++i) {
        snprintf(out + 2 * i, 3, "%02x", data[i]);
    }
}

static void rotate_nonce(void)
{
    uint8_t bytes[NONCE_BYTES];
    esp_fill_random(bytes, sizeof(bytes));
    hex(nonce, bytes, sizeof(bytes));
}

static esp_err_t challenge(httpd_req_t *req)
{
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    return httpd_resp_sendstr(req, nonce);
}

static esp_err_t status(httpd_req_t *req)
{
    char *json = diagnostics();
    if (!json) {
        return httpd_resp_send_500(req);
    }
    httpd_resp_set_type(req, "application/json");
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
    esp_err_t result = httpd_resp_sendstr(req, json);
    cJSON_free(json);
    return result;
}

// Sign the exact operation and image digest before allowing any flash writes.
static bool authorized(httpd_req_t *req, const char *path, const char *digest)
{
    char encoded[128];
    uint8_t sig[80], hash[SHA_BYTES];
    size_t len;
    if (httpd_req_get_hdr_value_str(req, "X-Signature", encoded, sizeof(encoded)) != ESP_OK ||
        mbedtls_base64_decode(sig, sizeof(sig), &len, (uint8_t *)encoded, strlen(encoded))) {
        return false;
    }

    char message[160];
    int n = snprintf(message, sizeof(message), "%s\n%s\n%s\n%zu\n%s", local_mac, nonce, path,
                     req->content_len, digest);
    if (n < 0 || n >= sizeof(message) || mbedtls_sha256((uint8_t *)message, n, hash, 0) ||
        mbedtls_pk_verify(&key, MBEDTLS_MD_SHA256, hash, sizeof(hash), sig, len)) {
        return false;
    }

    rotate_nonce();
    return true;
}

static esp_err_t reject(httpd_req_t *req, httpd_err_code_t code, const char *msg)
{
    httpd_resp_send_err(req, code, msg);
    return ESP_FAIL;
}

static esp_err_t restart(httpd_req_t *req)
{
    httpd_resp_sendstr(req, "restarting\n");
    vTaskDelay(pdMS_TO_TICKS(250));
    esp_restart();
}

static esp_err_t reboot(httpd_req_t *req)
{
    if (req->content_len || !authorized(req, REBOOT, "")) {
        return reject(req, HTTPD_403_FORBIDDEN, "Invalid signature");
    }
    return restart(req);
}

#ifndef P4_RECOVERY
// Only select a recognized recovery build. IDF validates the image itself.
static esp_err_t recover(httpd_req_t *req)
{
    if (req->content_len || !authorized(req, RECOVER, "")) {
        return reject(req, HTTPD_403_FORBIDDEN, "Invalid signature");
    }
    const esp_partition_t *spare = esp_ota_get_next_update_partition(NULL);
    esp_app_desc_t desc;
    if (!spare || strcmp(spare->label, "ota_1") ||
        esp_ota_get_partition_description(spare, &desc) != ESP_OK ||
        strcmp(desc.project_name, "dwsespp4") ||
        (strcmp(desc.version, "p4-recovery-1") && strcmp(desc.version, "3.0.0")) ||
        esp_ota_set_boot_partition(spare) != ESP_OK) {
        return reject(req, HTTPD_400_BAD_REQUEST, "No valid recovery image");
    }
    return restart(req);
}

static esp_err_t query(httpd_req_t *req)
{
#ifdef P4_SQL_BATCH
    static char statement[BATCH_MAX + 1];
    bool batch = req->user_ctx != NULL;
    size_t max_len = batch ? BATCH_MAX : PG_SQL_MAX;
    const char *path = batch ? BATCH : SQL;
#else
    static char statement[PG_SQL_MAX + 1];
    size_t max_len = PG_SQL_MAX;
    const char *path = SQL;
#endif
    char digest[2 * SHA_BYTES + 1], actual[2 * SHA_BYTES + 1];
    uint8_t hash[SHA_BYTES];
    if (httpd_req_get_hdr_value_str(req, "X-SHA256", digest, sizeof(digest)) != ESP_OK ||
        strlen(digest) != sizeof(digest) - 1 || !authorized(req, path, digest)) {
        return reject(req, HTTPD_403_FORBIDDEN, "Invalid signature");
    }
    if (!req->content_len || req->content_len > max_len) {
        return reject(req, HTTPD_400_BAD_REQUEST, "Invalid SQL length");
    }
    size_t received = 0;
    while (received < req->content_len) {
        int n = httpd_req_recv(req, statement + received, req->content_len - received);
        if (n <= 0) {
            return ESP_FAIL;
        }
        received += n;
    }
    statement[received] = 0;
    if (memchr(statement, 0, received) || mbedtls_sha256((uint8_t *)statement, received, hash, 0)) {
        return reject(req, HTTPD_400_BAD_REQUEST, "Invalid SQL body");
    }
    hex(actual, hash, sizeof(hash));
    if (strcmp(digest, actual)) {
        return reject(req, HTTPD_400_BAD_REQUEST, "SQL digest mismatch");
    }
    bool success;
    const char *result;
#ifdef P4_SQL_BATCH
    char *buffer = NULL;
    if (batch) {
        buffer = heap_caps_malloc(BATCH_REPLY, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
        if (!buffer) {
            return httpd_resp_send_500(req);
        }
        success = p4_batch(statement, received, buffer, database_query_limited, esp_timer_get_time);
        result = buffer;
    } else
#endif
    {
        result = database_query(statement, &success);
    }
    httpd_resp_set_hdr(req, "Cache-Control", "no-store");
#ifdef P4_SQL_BATCH
    // The challenge already rotated after verification. Expose it exactly as
    // GET /challenge does, saving a round trip for the next signed request.
    if (success) {
        httpd_resp_set_hdr(req, "X-Next-Challenge", nonce);
    }
#endif
    if (!success) {
        httpd_resp_set_status(req, "400 Bad Request");
        httpd_resp_set_type(req, "text/plain");
    } else {
        httpd_resp_set_type(req, "application/json");
    }
    esp_err_t sent = httpd_resp_sendstr(req, result);
#ifdef P4_SQL_BATCH
    heap_caps_free(buffer);
#endif
    return sent;
}

#endif

static esp_err_t stream_image(httpd_req_t *req, esp_ota_handle_t handle, const char *expected)
{
    // HTTPD dispatches on a single task. Keep the buffer off its stack.
    static uint8_t chunk[CHUNK_BYTES];
    mbedtls_sha256_context sha;
    mbedtls_sha256_init(&sha);
    int error = mbedtls_sha256_starts(&sha, 0);
    size_t left = req->content_len;
    while (!error && left) {
        int n = httpd_req_recv(req, (char *)chunk, MIN(left, sizeof(chunk)));
        if (n <= 0) {
            error = ESP_FAIL;
            break;
        }
        left -= n;
        error = mbedtls_sha256_update(&sha, chunk, n) || esp_ota_write(handle, chunk, n);
    }

    uint8_t digest[SHA_BYTES];
    error = error || mbedtls_sha256_finish(&sha, digest);
    mbedtls_sha256_free(&sha);
    if (error) {
        return ESP_FAIL;
    }
    char actual[2 * SHA_BYTES + 1];
    hex(actual, digest, sizeof(digest));
    return strcmp(actual, expected) == 0 ? ESP_OK : ESP_FAIL;
}

static esp_err_t update(httpd_req_t *req)
{
    char digest[2 * SHA_BYTES + 1];
    if (httpd_req_get_hdr_value_str(req, "X-SHA256", digest, sizeof(digest)) != ESP_OK ||
        strlen(digest) != sizeof(digest) - 1 || !authorized(req, UPDATE, digest)) {
        return reject(req, HTTPD_403_FORBIDDEN, "Invalid signature");
    }

    const esp_partition_t *next = esp_ota_get_next_update_partition(NULL);
    esp_ota_img_states_t state;
    if (esp_ota_get_state_partition(esp_ota_get_running_partition(), &state) == ESP_OK &&
        state == ESP_OTA_IMG_PENDING_VERIFY) {
        return reject(req, HTTPD_403_FORBIDDEN, "Pending confirmation");
    }
    // Never erase the recovery slot, even for a validly signed request.
    if (next &&
        (next->subtype != ESP_PARTITION_SUBTYPE_APP_OTA_0 || strcmp(next->label, "ota_0"))) {
        return reject(req, HTTPD_403_FORBIDDEN, "Recovery slot protected");
    }
    if (!next || !req->content_len || req->content_len > next->size) {
        return reject(req, HTTPD_400_BAD_REQUEST, "Invalid image size");
    }
    esp_ota_handle_t handle;
    if (esp_ota_begin(next, req->content_len, &handle) != ESP_OK) {
        return httpd_resp_send_500(req);
    }
    if (stream_image(req, handle, digest) != ESP_OK) {
        esp_ota_abort(handle);
        return reject(req, HTTPD_400_BAD_REQUEST, "Transfer or digest failed");
    }
    if (esp_ota_end(handle) != ESP_OK || esp_ota_set_boot_partition(next) != ESP_OK) {
        return reject(req, HTTPD_400_BAD_REQUEST, "Invalid application");
    }
    ESP_LOGI("ota", "Booting %s", next->label);
    return restart(req);
}

#ifdef P4_SQL_BATCH
static esp_err_t no_delay(httpd_handle_t server, int fd)
{
    int enabled = 1;
    // HTTPD sends headers and the SQL body separately.
    setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &enabled, sizeof(enabled));
    return ESP_OK;
}
#endif

void control_start(void)
{
    network_mac(local_mac);
    mbedtls_pk_init(&key);
    ESP_ERROR_CHECK(mbedtls_pk_parse_public_key(&key, public_key, strlen((char *)public_key) + 1));
    rotate_nonce();

    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.stack_size = 12288;
#ifdef P4_SQL_BATCH
    config.core_id = 0;
    config.open_fn = no_delay;
#endif
    config.lru_purge_enable = true;
    httpd_handle_t server;
    ESP_ERROR_CHECK(httpd_start(&server, &config));
    const httpd_uri_t routes[] = {
        {.uri = "/status", .method = HTTP_GET, .handler = status},
        {.uri = "/challenge", .method = HTTP_GET, .handler = challenge},
        {.uri = REBOOT, .method = HTTP_POST, .handler = reboot},
        {.uri = UPDATE, .method = HTTP_POST, .handler = update},
#ifndef P4_RECOVERY
        {.uri = SQL, .method = HTTP_POST, .handler = query},
#ifdef P4_SQL_BATCH
        {.uri = BATCH, .method = HTTP_POST, .handler = query, .user_ctx = (void *)BATCH},
#endif
        {.uri = RECOVER, .method = HTTP_POST, .handler = recover},
#endif
    };
    for (size_t i = 0; i < sizeof(routes) / sizeof(routes[0]); ++i) {
        ESP_ERROR_CHECK(httpd_register_uri_handler(server, &routes[i]));
    }
}
