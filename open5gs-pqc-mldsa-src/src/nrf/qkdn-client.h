/*
 * Copyright (C) 2026 Open5GS PQC pilot contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

#ifndef NRF_QKDN_CLIENT_H
#define NRF_QKDN_CLIENT_H

#include <stdint.h>

#define NRF_QKDN_KEY_ID_MAX 64
#define NRF_QKDN_KEY_SIZE 32

typedef struct nrf_qkdn_key_s {
    char key_id[NRF_QKDN_KEY_ID_MAX];
    uint8_t bytes[NRF_QKDN_KEY_SIZE];
} nrf_qkdn_key_t;

/* Consumes one ETSI 014 key grant. Never retry this request on failure. */
int nrf_qkdn_key_retrieve(const char *key_id, nrf_qkdn_key_t *key);
void nrf_qkdn_key_clear(nrf_qkdn_key_t *key);

#endif /* NRF_QKDN_CLIENT_H */
