/*
 * Copyright (C) 2026 Open5GS PQC pilot contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

#ifndef AMF_QKDN_CLIENT_H
#define AMF_QKDN_CLIENT_H

#include <stddef.h>
#include <stdint.h>

#define AMF_QKDN_KEY_ID_MAX 64
#define AMF_QKDN_KEY_SIZE 32

typedef struct amf_qkdn_key_s {
    char key_id[AMF_QKDN_KEY_ID_MAX];
    uint8_t bytes[AMF_QKDN_KEY_SIZE];
} amf_qkdn_key_t;

int amf_qkdn_status_check(void);
/* These calls consume one-time ETSI 014 key grants. Never retry on failure. */
int amf_qkdn_key_allocate(amf_qkdn_key_t *key);
int amf_qkdn_key_retrieve(const char *key_id, amf_qkdn_key_t *key);
void amf_qkdn_key_clear(amf_qkdn_key_t *key);

#endif /* AMF_QKDN_CLIENT_H */
