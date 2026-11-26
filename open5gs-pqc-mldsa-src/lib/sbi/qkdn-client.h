/*
 * Copyright (C) 2026 Open5GS PQC pilot contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */

#ifndef OGS_SBI_QKDN_CLIENT_H
#define OGS_SBI_QKDN_CLIENT_H

#include "server.h"

#ifdef OPEN5GS_QKDN_SBI
int ogs_sbi_qkd_peer_for_target(const char *target,
        char *peer_sae, size_t peer_sae_size);
int ogs_sbi_qkd_psk_provider(const char *target,
        char *identity, size_t identity_size,
        unsigned char *key, size_t key_size, double *expires);
int ogs_sbi_qkd_psk_server_callback(
        SSL *ssl, const unsigned char *identity, size_t identity_len,
        SSL_SESSION **session);
#endif

#endif /* OGS_SBI_QKDN_CLIENT_H */
