/*
 * Copyright (C) 2019-2023 by Sukchan Lee <acetcom@gmail.com>
 *
 * This file is part of Open5GS.
 *
 * This program is free software: you can redistribute it and/or modify
 * it under the terms of the GNU Affero General Public License as published by
 * the Free Software Foundation, either version 3 of the License, or
 * (at your option) any later version.
 *
 * This program is distributed in the hope that it will be useful,
 * but WITHOUT ANY WARRANTY; without even the implied warranty of
 * MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 * GNU General Public License for more details.
 *
 * You should have received a copy of the GNU General Public License
 * along with this program.  If not, see <https://www.gnu.org/licenses/>.
 */

#include "sbi-path.h"

#ifdef OPEN5GS_QKDN_SBI
#include "qkdn-client.h"
#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>

static int nrf_qkdn_psk_server_callback(
        SSL *ssl, const unsigned char *identity, size_t identity_len,
        SSL_SESSION **session)
{
    nrf_qkdn_key_t qkd_key = {0};
    static const unsigned char aes128_gcm_sha256[] = { 0x13, 0x01 };
    const SSL_CIPHER *cipher = NULL;
    SSL_SESSION *new_session = NULL;
    char key_id[NRF_QKDN_KEY_ID_MAX];
    int rv;

    if (!ssl || !identity || !session) {
        ogs_error("[QKDN-PSK] NRF PSK callback received invalid arguments");
        return 0;
    }
    ogs_info("[QKDN-PSK] NRF PSK callback invoked [identity length=%zu]",
            identity_len);
    if (identity_len != 36) {
        ogs_error("[QKDN-PSK] NRF rejected PSK identity [length=%zu]",
                identity_len);
        return 0;
    }

    memcpy(key_id, identity, identity_len);
    key_id[identity_len] = '\0';
    rv = nrf_qkdn_key_retrieve(key_id, &qkd_key);
    if (rv != OGS_OK) {
        nrf_qkdn_key_clear(&qkd_key);
        return 0;
    }

    {
        unsigned char digest[EVP_MAX_MD_SIZE];
        unsigned int digest_len = 0;
        char fingerprint[25];
        size_t i;

        if (EVP_Digest(key_id, strlen(key_id), digest, &digest_len,
                    EVP_sha256(), NULL) == 1 && digest_len >= 12) {
            for (i = 0; i < 12; i++)
                snprintf(fingerprint + i * 2,
                        sizeof(fingerprint) - i * 2, "%02x", digest[i]);
            ogs_info("[QKDN-PSK] NRF grant identity fingerprint=%s",
                    fingerprint);
        }
        OPENSSL_cleanse(digest, sizeof(digest));
    }

    cipher = SSL_CIPHER_find(ssl, aes128_gcm_sha256);
    new_session = SSL_SESSION_new();
    if (!cipher || !new_session ||
            SSL_SESSION_set1_master_key(new_session, qkd_key.bytes,
                NRF_QKDN_KEY_SIZE) != 1 ||
            SSL_SESSION_set_cipher(new_session, cipher) != 1 ||
            SSL_SESSION_set_protocol_version(new_session, TLS1_3_VERSION) != 1) {
        ogs_error("[QKDN-PSK] NRF could not construct TLS 1.3 PSK session");
        SSL_SESSION_free(new_session);
        nrf_qkdn_key_clear(&qkd_key);
        OPENSSL_cleanse(key_id, sizeof(key_id));
        return 0;
    }
    *session = new_session;
    nrf_qkdn_key_clear(&qkd_key);
    OPENSSL_cleanse(key_id, sizeof(key_id));
    return 1;
}
#endif

static int client_notify_cb(
        int status, ogs_sbi_response_t *response, void *data);

int nrf_sbi_open(void)
{
    ogs_sbi_nf_instance_t *nf_instance = NULL;
    ogs_sbi_nf_service_t *service = NULL;
#ifdef OPEN5GS_QKDN_SBI
    ogs_sbi_server_t *server = NULL;
#endif

    /* Initialize SELF NF instance */
    nf_instance = ogs_sbi_self()->nf_instance;
    ogs_assert(nf_instance);

    /* Build NF instance information. */
    ogs_sbi_nf_instance_build_default(nf_instance);

    if (ogs_sbi_nf_service_is_available(OGS_SBI_SERVICE_NAME_NNRF_NFM)) {
        service = ogs_sbi_nf_service_build_default(
                nf_instance, OGS_SBI_SERVICE_NAME_NNRF_NFM);
        ogs_assert(service);
        ogs_sbi_nf_service_add_version(
                service, OGS_SBI_API_V1, OGS_SBI_API_V1_0_0, NULL);
    }

    if (ogs_sbi_nf_service_is_available(OGS_SBI_SERVICE_NAME_NNRF_DISC)) {
        service = ogs_sbi_nf_service_build_default(
                nf_instance, OGS_SBI_SERVICE_NAME_NNRF_DISC);
        ogs_assert(service);
        ogs_sbi_nf_service_add_version(
                service, OGS_SBI_API_V1, OGS_SBI_API_V1_0_0, NULL);
    }

#ifdef OPEN5GS_QKDN_SBI
    if (getenv("NRF_QKDN_DEC_KEYS_URL")) {
        ogs_list_for_each(&ogs_sbi_self()->server_list, server) {
            if (server->scheme == OpenAPI_uri_scheme_https) {
                server->tls13_psk_server_cb = nrf_qkdn_psk_server_callback;
                ogs_info("[QKDN-PSK] NRF enabled external PSK callback "
                        "on HTTPS SBI server");
            }
        }
    }
#endif

    if (ogs_sbi_server_start_all(ogs_sbi_server_handler) != OGS_OK)
        return OGS_ERROR;

    return OGS_OK;
}

void nrf_sbi_close(void)
{
    ogs_sbi_client_stop_all();
    ogs_sbi_server_stop_all();
}

bool nrf_nnrf_nfm_send_nf_status_notify(
        ogs_sbi_subscription_data_t *subscription_data,
        OpenAPI_notification_event_type_e event,
        ogs_sbi_nf_instance_t *nf_instance)
{
    bool rc;
    ogs_sbi_request_t *request = NULL;
    ogs_sbi_client_t *client = NULL;

    ogs_assert(subscription_data);
    client = subscription_data->client;
    if (!client) {
        ogs_error("No Client");
        return false;
    }

    request = nrf_nnrf_nfm_build_nf_status_notify(
                subscription_data, event, nf_instance);
    if (!request) {
        ogs_error("nrf_nnrf_nfm_build_nf_status_notify() failed");
        return false;
    }

    rc = ogs_sbi_send_request_to_client(
            client, client_notify_cb, request, NULL);
    ogs_expect(rc == true);

    ogs_sbi_request_free(request);

    return rc;
}

bool nrf_nnrf_nfm_send_nf_status_notify_all(
        OpenAPI_notification_event_type_e event,
        ogs_sbi_nf_instance_t *nf_instance)
{
    bool rc;
    ogs_sbi_subscription_data_t *subscription_data = NULL;

    ogs_assert(nf_instance);

    ogs_list_for_each(
            &ogs_sbi_self()->subscription_data_list, subscription_data) {

        if (subscription_data->req_nf_instance_id &&
            strcmp(subscription_data->req_nf_instance_id, nf_instance->id) == 0)
            continue;

    /* Issue #2630 : The format of subscrCond is invalid. Must be 'oneOf'. */
        if (subscription_data->subscr_cond.nf_type) {

            if (subscription_data->subscr_cond.nf_type != nf_instance->nf_type)
                continue;

        } else if (subscription_data->subscr_cond.service_name) {

            ogs_sbi_nf_service_t *nf_service =
                ogs_sbi_nf_service_find_by_name(nf_instance,
                    subscription_data->subscr_cond.service_name);
            if (nf_service == NULL) continue;

            if (subscription_data->req_nf_type &&
                ogs_sbi_nf_service_is_allowed_nf_type(
                    nf_service, subscription_data->req_nf_type) == false)
                continue;
        } else if (subscription_data->subscr_cond.nf_instance_id) {
            if (strcmp(subscription_data->subscr_cond.nf_instance_id, nf_instance->id) != 0)
                continue;
        }

        if (subscription_data->req_nf_type &&
            ogs_sbi_nf_instance_is_allowed_nf_type(
                nf_instance, subscription_data->req_nf_type) == false)
            continue;

        rc = nrf_nnrf_nfm_send_nf_status_notify(
                subscription_data, event, nf_instance);
        if (rc == false) {
            ogs_error("nrf_nnrf_nfm_send_nf_status_notify() failed");
            return rc;
        }
    }

    return true;
}

static int client_notify_cb(
        int status, ogs_sbi_response_t *response, void *data)
{
    int rv;
    ogs_sbi_message_t message;

    if (status != OGS_OK) {
        ogs_log_message(
                status == OGS_DONE ? OGS_LOG_DEBUG : OGS_LOG_WARN, 0,
                "client_notify_cb() failed [%d]", status);
        return OGS_ERROR;
    }

    ogs_assert(response);

    rv = ogs_sbi_parse_response(&message, response);
    if (rv != OGS_OK) {
        ogs_error("cannot parse HTTP response");
        ogs_sbi_message_free(&message);
        ogs_sbi_response_free(response);
        return OGS_ERROR;
    }

    if (message.res_status != OGS_SBI_HTTP_STATUS_NO_CONTENT)
        ogs_warn("Subscription notification failed [%d]", message.res_status);

    ogs_sbi_message_free(&message);
    ogs_sbi_response_free(response);
    return OGS_OK;
}
