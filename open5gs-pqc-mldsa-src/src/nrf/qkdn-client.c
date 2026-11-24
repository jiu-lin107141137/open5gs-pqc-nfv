/*
 * Copyright (C) 2026 Open5GS PQC pilot contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * NRF-side ETSI 014 dec_keys client. The caller must invoke this from a
 * bounded worker, never from the SBI pollset or TLS callback thread.
 */

#include "context.h"
#include "qkdn-client.h"

#include "../../lib/sbi/openapi/external/cJSON.h"

#include <curl/curl.h>
#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <openssl/ssl.h>

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#define QKDN_KEY_RESPONSE_MAX 65536
#define QKDN_KEY_TIMEOUT_MS 3000L

typedef struct qkdn_response_s {
    char *data;
    size_t length;
    size_t capacity;
} qkdn_response_t;

static size_t append_response(char *data, size_t size, size_t count,
        void *userdata)
{
    qkdn_response_t *response = userdata;
    size_t amount = size * count;
    size_t capacity;
    char *grown;

    if (amount > QKDN_KEY_RESPONSE_MAX - response->length)
        return 0;
    if (response->length + amount + 1 > response->capacity) {
        capacity = response->capacity ? response->capacity : 1024;
        while (capacity < response->length + amount + 1)
            capacity *= 2;
        grown = realloc(response->data, capacity);
        if (!grown)
            return 0;
        response->data = grown;
        response->capacity = capacity;
    }
    memcpy(response->data + response->length, data, amount);
    response->length += amount;
    response->data[response->length] = '\0';
    return amount;
}

static CURLcode configure_qkdn_tls(CURL *curl, void *sslctx, void *userdata)
{
    SSL_CTX *ctx = sslctx;
    const char *groups = getenv("OPEN5GS_QKDN_TLS_GROUP");
    const char *sigalgs = getenv("OPEN5GS_QKDN_TLS_SIGALGS");
    (void)curl;
    (void)userdata;

    if (!groups || !groups[0]) groups = "X25519MLKEM768";
    if (strcmp(groups, "default") != 0 &&
            SSL_CTX_set1_groups_list(ctx, groups) != 1)
        return CURLE_SSL_CONNECT_ERROR;
    if (!sigalgs || !sigalgs[0]) sigalgs = "mldsa65";
    if (strcmp(sigalgs, "default") != 0 &&
            SSL_CTX_set1_sigalgs_list(ctx, sigalgs) != 1)
        return CURLE_SSL_CONNECT_ERROR;
    return CURLE_OK;
}

static int key_id_valid(const char *key_id)
{
    size_t i;
    if (!key_id || strlen(key_id) != 36)
        return 0;
    for (i = 0; i < 36; i++) {
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (key_id[i] != '-') return 0;
        } else if (!isxdigit((unsigned char)key_id[i])) {
            return 0;
        }
    }
    return 1;
}

static int identity_paths(const char *pki_dir, const char *sae_id,
        char *cert_path, size_t cert_size, char *key_path, size_t key_size)
{
    char manifest_path[1024];
    char *contents = NULL;
    long length;
    FILE *manifest = NULL;
    cJSON *json = NULL, *identity = NULL;
    const char *stem;
    size_t i;
    int rv = OGS_ERROR;

    if (snprintf(manifest_path, sizeof(manifest_path), "%s/identities.json",
                pki_dir) >= (int)sizeof(manifest_path))
        return OGS_ERROR;
    manifest = fopen(manifest_path, "rb");
    if (!manifest)
        goto done;
    if (fseek(manifest, 0, SEEK_END) != 0)
        goto done;
    length = ftell(manifest);
    if (length <= 0 || length > 65536 || fseek(manifest, 0, SEEK_SET) != 0)
        goto done;
    contents = ogs_malloc((size_t)length + 1);
    if (!contents)
        goto done;
    if (fread(contents, 1, (size_t)length, manifest) != (size_t)length)
        goto done;
    contents[length] = '\0';

    json = cJSON_Parse(contents);
    if (!json)
        goto done;
    identity = cJSON_GetObjectItemCaseSensitive(json, sae_id);
    if (!cJSON_IsString(identity) || !identity->valuestring ||
            !identity->valuestring[0])
        goto done;
    stem = identity->valuestring;
    for (i = 0; stem[i]; i++)
        if (!isalnum((unsigned char)stem[i]) && stem[i] != '-' && stem[i] != '_')
            goto done;
    if (snprintf(cert_path, cert_size, "%s/%s.crt", pki_dir, stem) >=
            (int)cert_size ||
        snprintf(key_path, key_size, "%s/%s.key", pki_dir, stem) >=
            (int)key_size)
        goto done;
    rv = OGS_OK;

done:
    if (json) cJSON_Delete(json);
    if (contents) ogs_free(contents);
    if (manifest) fclose(manifest);
    return rv;
}

static int parse_key_response(const qkdn_response_t *response,
        const char *expected_key_id, nrf_qkdn_key_t *key)
{
    cJSON *root = NULL, *keys = NULL, *item = NULL, *id = NULL, *encoded = NULL;
    unsigned char decoded[NRF_QKDN_KEY_SIZE + 4];
    int decoded_length, decoded_size, padding, rv = OGS_ERROR;

    if (!response->data || !response->length)
        return OGS_ERROR;
    root = cJSON_ParseWithLength(response->data, response->length);
    if (!cJSON_IsObject(root))
        goto done;
    keys = cJSON_GetObjectItemCaseSensitive(root, "keys");
    if (!cJSON_IsArray(keys) || cJSON_GetArraySize(keys) != 1)
        goto done;
    item = cJSON_GetArrayItem(keys, 0);
    if (!cJSON_IsObject(item))
        goto done;
    id = cJSON_GetObjectItemCaseSensitive(item, "key_ID");
    encoded = cJSON_GetObjectItemCaseSensitive(item, "key");
    if (!cJSON_IsString(id) || !key_id_valid(id->valuestring) ||
            strcasecmp(id->valuestring, expected_key_id) != 0 ||
            !cJSON_IsString(encoded) || !encoded->valuestring ||
            strlen(encoded->valuestring) != 44 ||
            encoded->valuestring[42] == '=' ||
            encoded->valuestring[43] != '=')
        goto done;
    decoded_length = EVP_DecodeBlock(decoded,
            (const unsigned char *)encoded->valuestring, 44);
    if (decoded_length < 0)
        goto done;
    padding = encoded->valuestring[43] == '=';
    /* EVP_DecodeBlock includes padding in its return value. Remove the
     * single Base64 padding byte, then require exactly 32 decoded bytes. */
    decoded_size = decoded_length;
    if (decoded_length == NRF_QKDN_KEY_SIZE + padding)
        decoded_size -= padding;
    if (decoded_size != NRF_QKDN_KEY_SIZE)
        goto done;
    memcpy(key->key_id, id->valuestring, 37);
    memcpy(key->bytes, decoded, NRF_QKDN_KEY_SIZE);
    rv = OGS_OK;
done:
    OPENSSL_cleanse(decoded, sizeof(decoded));
    if (cJSON_IsString(encoded) && encoded->valuestring)
        OPENSSL_cleanse(encoded->valuestring, strlen(encoded->valuestring));
    if (root) cJSON_Delete(root);
    return rv;
}

int nrf_qkdn_key_retrieve(const char *key_id, nrf_qkdn_key_t *key)
{
    const char *url = getenv("NRF_QKDN_DEC_KEYS_URL");
    const char *pki_dir = getenv("NRF_QKDN_PKI_DIR");
    const char *sae_id = getenv("NRF_QKDN_SAE_ID");
    const char *resolve = getenv("NRF_QKDN_RESOLVE");
    char ca_path[1024], cert_path[1024], cert_key_path[1024];
    char payload[128];
    qkdn_response_t response = {0};
    CURL *curl = NULL;
    struct curl_slist *resolve_list = NULL, *headers = NULL;
    CURLcode result = CURLE_OK;
    long status = 0;
    int invalid_response = 0;
    int rv = OGS_ERROR;

    if (!key)
        return OGS_ERROR;
    nrf_qkdn_key_clear(key);
    if (!key_id_valid(key_id) || !url || !url[0])
        return OGS_ERROR;
    if (!pki_dir || !pki_dir[0]) pki_dir = "/opt/qkdn/sae-b/pki";
    if (!sae_id || !sae_id[0]) sae_id = "SAE-B";
    if (snprintf(ca_path, sizeof(ca_path), "%s/ca.crt", pki_dir) >=
            (int)sizeof(ca_path) ||
        identity_paths(pki_dir, sae_id, cert_path, sizeof(cert_path),
                cert_key_path, sizeof(cert_key_path)) != OGS_OK ||
        snprintf(payload, sizeof(payload),
            "{\"key_IDs\":[{\"key_ID\":\"%s\"}]}", key_id) >=
            (int)sizeof(payload))
        goto done;

    curl = curl_easy_init();
    if (!curl) goto done;
    headers = curl_slist_append(headers, "Content-Type: application/json");
    if (!headers) goto done;
#define NRF_QKDN_SETOPT(option, value) do { \
    result = curl_easy_setopt(curl, option, value); \
    if (result != CURLE_OK) goto done; \
} while (0)
    if (resolve && resolve[0]) {
        resolve_list = curl_slist_append(resolve_list, resolve);
        if (!resolve_list) goto done;
        NRF_QKDN_SETOPT(CURLOPT_RESOLVE, resolve_list);
    }
    NRF_QKDN_SETOPT(CURLOPT_URL, url);
    NRF_QKDN_SETOPT(CURLOPT_POST, 1L);
    NRF_QKDN_SETOPT(CURLOPT_HTTPHEADER, headers);
    NRF_QKDN_SETOPT(CURLOPT_POSTFIELDS, payload);
    NRF_QKDN_SETOPT(CURLOPT_POSTFIELDSIZE, (long)strlen(payload));
    NRF_QKDN_SETOPT(CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_1_1);
    NRF_QKDN_SETOPT(CURLOPT_NOSIGNAL, 1L);
    NRF_QKDN_SETOPT(CURLOPT_CONNECTTIMEOUT_MS, 1000L);
    NRF_QKDN_SETOPT(CURLOPT_TIMEOUT_MS, QKDN_KEY_TIMEOUT_MS);
    NRF_QKDN_SETOPT(CURLOPT_SSLVERSION,
            CURL_SSLVERSION_TLSv1_3 | CURL_SSLVERSION_MAX_TLSv1_3);
    NRF_QKDN_SETOPT(CURLOPT_SSL_VERIFYPEER, 1L);
    NRF_QKDN_SETOPT(CURLOPT_SSL_VERIFYHOST, 2L);
    NRF_QKDN_SETOPT(CURLOPT_CAINFO, ca_path);
    NRF_QKDN_SETOPT(CURLOPT_SSLCERT, cert_path);
    NRF_QKDN_SETOPT(CURLOPT_SSLKEY, cert_key_path);
    NRF_QKDN_SETOPT(CURLOPT_SSL_CTX_FUNCTION, configure_qkdn_tls);
    NRF_QKDN_SETOPT(CURLOPT_WRITEFUNCTION, append_response);
    NRF_QKDN_SETOPT(CURLOPT_WRITEDATA, &response);
    result = curl_easy_perform(curl);
    if (result != CURLE_OK) goto done;
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
    if (status != 200) goto done;
    if (parse_key_response(&response, key_id, key) != OGS_OK) {
        invalid_response = 1;
        goto done;
    }
    rv = OGS_OK;

done:
    if (rv != OGS_OK) {
        nrf_qkdn_key_clear(key);
        if (result != CURLE_OK)
            ogs_error("NRF QKDN dec_keys request failed: %s",
                    curl_easy_strerror(result));
        else if (invalid_response)
            ogs_error("NRF QKDN dec_keys returned an invalid key response");
        else if (status)
            ogs_error("NRF QKDN dec_keys returned HTTP %ld", status);
        else
            ogs_error("NRF QKDN dec_keys request could not be prepared");
    }
    if (response.data) {
        OPENSSL_cleanse(response.data, response.capacity);
        free(response.data);
    }
    if (resolve_list) curl_slist_free_all(resolve_list);
    if (headers) curl_slist_free_all(headers);
    if (curl) curl_easy_cleanup(curl);
#undef NRF_QKDN_SETOPT
    return rv;
}

void nrf_qkdn_key_clear(nrf_qkdn_key_t *key)
{
    if (key) OPENSSL_cleanse(key, sizeof(*key));
}
