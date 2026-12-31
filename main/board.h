#pragma once

#include <stdbool.h>
#include "cJSON.h"

void network_start(void);
void network_mac(char out[18]);
void network_info(cJSON *root);
void control_start(void);
char *diagnostics(void);
bool database_start(void);
void database_info(cJSON *root);
const char *database_query(const char *statement, bool *success);
#ifdef P4_SQL_BATCH
const char *database_query_limited(const char *statement, bool *success, size_t room);
#endif
