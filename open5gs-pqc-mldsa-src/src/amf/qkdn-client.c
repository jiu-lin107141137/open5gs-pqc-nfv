/*
 * Copyright (C) 2026 Open5GS PQC pilot contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Optional startup probe for the local ETSI 014 QKDN endpoint. This performs
 * only GET status; it never allocates or retrieves key material.
 */

#include "context.h"
#include "qkdn-client.h"

#include "../../lib/sbi/openapi/external/cJSON.h"

#include <curl/curl.h>
#include <openssl/crypto.h>
#include <openssl/err.h>
#include <openssl/evp.h>
#include <openssl/ssl.h>

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define QKDN_STATUS_ATTEMPTS 5
#define QKDN_STATUS_TIMEOUT_MS 3000L
#define QKDN_KEY_RESPONSE_MAX 65536

typedef struct qkdn_response_s {
    char *data;
    size_t length;
    size_t capacity;
} qkdn_response_t;

static size_t discard_response(char *data, size_t size, size_t count,
        void *userdata)
{
    (void)data;
    (void)userdata;
    return size * count;
}

static size_t append_response(char *data, size_t size, size_t count,
        void *userdata)
{
    qkdn_response_t *response = userdata;
    size_t amount = size * count;
    char *grown;

    if (amount > QKDN_KEY_RESPONSE_MAX - response->length)
        return 0;
    if (response->length + amount + 1 > response->capacity) {
        size_t capacity = response->capacity ? response->capacity : 1024;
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

/* Keep certificate verification fail-closed while exposing the precise
 * trust/hostname error reported by the TLS backend during the pilot. */
static int qkdn_verify_callback(int preverify_ok, X509_STORE_CTX *store)
{
    if (!preverify_ok) {
        int error = X509_STORE_CTX_get_error(store);
        int depth = X509_STORE_CTX_get_error_depth(store);
        X509 *cert = X509_STORE_CTX_get_current_cert(store);
        char subject[256] = "unknown";

        if (cert)
            X509_NAME_oneline(X509_get_subject_name(cert), subject,
                    sizeof(subject));
        ogs_error("QKDN server certificate verification failed: depth=%d "
                "error=%d (%s) subject=%s", depth, error,
                X509_verify_cert_error_string(error), subject);
    }
    return preverify_ok;
}

static void qkdn_log_tls_error_queue(void)
{
    unsigned long code;
    char message[256];

    while ((code = ERR_get_error()) != 0) {
        ERR_error_string_n(code, message, sizeof(message));
        ogs_error("QKDN TLS backend error: %s", message);
    }
}

static CURLcode configure_qkdn_tls(CURL *curl, void *sslctx, void *userdata)
{
    SSL_CTX *ctx = sslctx;
    const char *groups = getenv("AMF_QKDN_TLS_GROUP");
    const char *sigalgs = getenv("OPEN5GS_QKDN_TLS_SIGALGS");
    int verify_mode;
    (void)curl;
    (void)userdata;

    if (!groups || !groups[0]) groups = getenv("OPEN5GS_QKDN_TLS_GROUP");
    if (!groups || !groups[0]) groups = "X25519MLKEM768";
    if (strcmp(groups, "default") != 0 &&
            SSL_CTX_set1_groups_list(ctx, groups) != 1) {
        ogs_error("QKDN TLS group setup failed: %s",
                ERR_error_string(ERR_get_error(), NULL));
        return CURLE_SSL_CONNECT_ERROR;
    }
    verify_mode = SSL_CTX_get_verify_mode(ctx);
    SSL_CTX_set_verify(ctx, verify_mode, qkdn_verify_callback);
    if (!sigalgs || !sigalgs[0]) sigalgs = "mldsa65";
    if (strcmp(sigalgs, "default") != 0 &&
            SSL_CTX_set1_sigalgs_list(ctx, sigalgs) != 1) {
        ogs_error("QKDN TLS signature setup failed: %s",
                ERR_error_string(ERR_get_error(), NULL));
        return CURLE_SSL_CONNECT_ERROR;
    }
    return CURLE_OK;
}

static int identity_paths(const char *pki_dir, const char *sae_id,
        char *cert_path, size_t cert_size, char *key_path, size_t key_size)
{
    char manifest_path[1024];
    char *contents = NULL;
    long length;
    FILE *manifest = NULL;
    cJSON *json = NULL;
    cJSON *identity = NULL;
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
    for (i = 0; stem[i]; i++) {
        if (!isalnum((unsigned char)stem[i]) && stem[i] != '-' && stem[i] != '_')
            goto done;
    }

    if (snprintf(cert_path, cert_size, "%s/%s.crt", pki_dir, stem) >=
            (int)cert_size ||
        snprintf(key_path, key_size, "%s/%s.key", pki_dir, stem) >=
            (int)key_size)
        goto done;
    rv = OGS_OK;

done:
    if (json)
        cJSON_Delete(json);
    if (contents)
        ogs_free(contents);
    if (manifest)
        fclose(manifest);
    return rv;
}

int amf_qkdn_status_check(void)
{
    const char *url = getenv("AMF_QKDN_STATUS_URL");
    const char *pki_dir = getenv("AMF_QKDN_PKI_DIR");
    const char *sae_id = getenv("AMF_QKDN_SAE_ID");
    const char *resolve = getenv("AMF_QKDN_RESOLVE");
    char ca_path[1024], cert_path[1024], key_path[1024];
    CURL *curl = NULL;
    struct curl_slist *resolve_list = NULL;
    CURLcode result = CURLE_OK;
    char error[CURL_ERROR_SIZE] = {0};
    long status = 0;
    long verify_result = -1;
    int attempt, rv = OGS_ERROR;

    if (!url || !url[0]) {
        ogs_info("QKDN status probe disabled");
        return OGS_OK;
    }
    if (!pki_dir || !pki_dir[0]) pki_dir = "/opt/qkdn/sae-a/pki";
    if (!sae_id || !sae_id[0]) sae_id = "SAE-A";
    if (snprintf(ca_path, sizeof(ca_path), "%s/ca.crt", pki_dir) >=
            (int)sizeof(ca_path) ||
        identity_paths(pki_dir, sae_id, cert_path, sizeof(cert_path),
                key_path, sizeof(key_path)) != OGS_OK) {
        ogs_error("QKDN SAE identity files are unavailable");
        return OGS_ERROR;
    }

    curl = curl_easy_init();
    if (!curl) {
        ogs_error("Could not create QKDN HTTPS client");
        return OGS_ERROR;
    }

#define QKDN_SETOPT(option, value) do { \
    result = curl_easy_setopt(curl, option, value); \
    if (result != CURLE_OK) goto done; \
} while (0)
    if (resolve && resolve[0]) {
        resolve_list = curl_slist_append(resolve_list, resolve);
        if (!resolve_list)
            goto done;
        QKDN_SETOPT(CURLOPT_RESOLVE, resolve_list);
    }

    QKDN_SETOPT(CURLOPT_URL, url);
    QKDN_SETOPT(CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_1_1);
    QKDN_SETOPT(CURLOPT_NOSIGNAL, 1L);
    QKDN_SETOPT(CURLOPT_CONNECTTIMEOUT_MS, 1000L);
    QKDN_SETOPT(CURLOPT_TIMEOUT_MS, QKDN_STATUS_TIMEOUT_MS);
    QKDN_SETOPT(CURLOPT_ERRORBUFFER, error);
    QKDN_SETOPT(CURLOPT_SSLVERSION,
            CURL_SSLVERSION_TLSv1_3 | CURL_SSLVERSION_MAX_TLSv1_3);
    QKDN_SETOPT(CURLOPT_SSL_VERIFYPEER, 1L);
    QKDN_SETOPT(CURLOPT_SSL_VERIFYHOST, 2L);
    QKDN_SETOPT(CURLOPT_CAINFO, ca_path);
    QKDN_SETOPT(CURLOPT_SSLCERT, cert_path);
    QKDN_SETOPT(CURLOPT_SSLKEY, key_path);
    QKDN_SETOPT(CURLOPT_SSL_CTX_FUNCTION, configure_qkdn_tls);
    QKDN_SETOPT(CURLOPT_WRITEFUNCTION, discard_response);
    if (getenv("AMF_QKDN_TLS_DEBUG") &&
            strcmp(getenv("AMF_QKDN_TLS_DEBUG"), "1") == 0)
        QKDN_SETOPT(CURLOPT_VERBOSE, 1L);
#undef QKDN_SETOPT

    for (attempt = 0; attempt < QKDN_STATUS_ATTEMPTS; attempt++) {
        result = curl_easy_perform(curl);
        curl_easy_getinfo(curl, CURLINFO_SSL_VERIFYRESULT, &verify_result);
        if (result != CURLE_OK && getenv("AMF_QKDN_TLS_DEBUG") &&
                strcmp(getenv("AMF_QKDN_TLS_DEBUG"), "1") == 0)
            qkdn_log_tls_error_queue();
        if (result == CURLE_OK)
            curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
        if (result == CURLE_OK && status == 200) {
            rv = OGS_OK;
            break;
        }
        if (result == CURLE_OK && status != 503)
            break;
        if (attempt + 1 < QKDN_STATUS_ATTEMPTS)
            sleep(1);
    }

done:
    if (rv == OGS_OK)
        ogs_info("QKDN KME status probe succeeded [HTTP %ld]", status);
    else if (result != CURLE_OK)
        ogs_error("QKDN KME status probe failed: %s (%s), "
                "TLS verify result=%ld (%s)",
                error[0] ? error : "no TLS detail", curl_easy_strerror(result),
                verify_result,
                verify_result >= 0 ?
                    X509_verify_cert_error_string((long)verify_result) :
                    "unavailable");
    else
        ogs_error("QKDN KME status probe returned HTTP %ld", status);
    if (resolve_list)
        curl_slist_free_all(resolve_list);
    curl_easy_cleanup(curl);
#undef QKDN_SETOPT
    return rv;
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

static int parse_key_response(const qkdn_response_t *response,
        amf_qkdn_key_t *key)
{
    cJSON *root = NULL, *keys = NULL, *item = NULL, *id = NULL, *encoded = NULL;
    unsigned char decoded[AMF_QKDN_KEY_SIZE + 4];
    int decoded_length, decoded_size, padding = 0, rv = OGS_ERROR;

    if (!response->data || !response->length)
        return OGS_ERROR;
    root = cJSON_ParseWithLength(response->data, response->length);
    if (!cJSON_IsObject(root))
        goto done;
    keys = cJSON_GetObjectItemCaseSensitive(root, "keys");
    if (!cJSON_IsArray(keys) || cJSON_GetArraySize(keys) != 1)
        goto done;
    item = cJSON_IsArray(keys) ? cJSON_GetArrayItem(keys, 0) : NULL;
    if (!cJSON_IsObject(item))
        goto done;
    id = cJSON_GetObjectItemCaseSensitive(item, "key_ID");
    encoded = cJSON_GetObjectItemCaseSensitive(item, "key");
    if (!cJSON_IsString(id) || !key_id_valid(id->valuestring) ||
            !cJSON_IsString(encoded) || !encoded->valuestring ||
            strlen(encoded->valuestring) != 44 ||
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
    if (decoded_length == AMF_QKDN_KEY_SIZE + padding)
        decoded_size -= padding;
    if (decoded_size != AMF_QKDN_KEY_SIZE)
        goto done;

    memcpy(key->key_id, id->valuestring, 37);
    memcpy(key->bytes, decoded, AMF_QKDN_KEY_SIZE);
    rv = OGS_OK;
done:
    OPENSSL_cleanse(decoded, sizeof(decoded));
    if (cJSON_IsString(encoded) && encoded->valuestring)
        OPENSSL_cleanse(encoded->valuestring, strlen(encoded->valuestring));
    if (root) cJSON_Delete(root);
    return rv;
}

static int qkdn_key_request(const char *url, const char *payload,
        amf_qkdn_key_t *key)
{
    const char *pki_dir = getenv("AMF_QKDN_PKI_DIR");
    const char *sae_id = getenv("AMF_QKDN_SAE_ID");
    const char *resolve = getenv("AMF_QKDN_RESOLVE");
    char ca_path[1024], cert_path[1024], key_path[1024];
    qkdn_response_t response = {0};
    CURL *curl = NULL;
    struct curl_slist *resolve_list = NULL;
    struct curl_slist *headers = NULL;
    CURLcode result = CURLE_OK;
    char error[CURL_ERROR_SIZE] = {0};
    long status = 0;
    long verify_result = -1;
    int rv = OGS_ERROR;

    if (!url || !url[0] || !key)
        return OGS_ERROR;
    if (!pki_dir || !pki_dir[0]) pki_dir = "/opt/qkdn/sae-a/pki";
    if (!sae_id || !sae_id[0]) sae_id = "SAE-A";
    if (snprintf(ca_path, sizeof(ca_path), "%s/ca.crt", pki_dir) >=
            (int)sizeof(ca_path) ||
        identity_paths(pki_dir, sae_id, cert_path, sizeof(cert_path),
                key_path, sizeof(key_path)) != OGS_OK)
        goto done;

    curl = curl_easy_init();
    if (!curl) goto done;
    headers = curl_slist_append(headers, "Content-Type: application/json");
    if (!headers) goto done;
#define KEY_SETOPT(option, value) do { \
    result = curl_easy_setopt(curl, option, value); \
    if (result != CURLE_OK) goto done; \
} while (0)
    if (resolve && resolve[0]) {
        resolve_list = curl_slist_append(resolve_list, resolve);
        if (!resolve_list) goto done;
        KEY_SETOPT(CURLOPT_RESOLVE, resolve_list);
    }
    KEY_SETOPT(CURLOPT_URL, url);
    KEY_SETOPT(CURLOPT_POST, 1L);
    KEY_SETOPT(CURLOPT_HTTPHEADER, headers);
    KEY_SETOPT(CURLOPT_POSTFIELDS, payload);
    KEY_SETOPT(CURLOPT_POSTFIELDSIZE, (long)strlen(payload));
    KEY_SETOPT(CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_1_1);
    KEY_SETOPT(CURLOPT_NOSIGNAL, 1L);
    KEY_SETOPT(CURLOPT_CONNECTTIMEOUT_MS, 1000L);
    KEY_SETOPT(CURLOPT_TIMEOUT_MS, QKDN_STATUS_TIMEOUT_MS);
    KEY_SETOPT(CURLOPT_ERRORBUFFER, error);
    KEY_SETOPT(CURLOPT_SSLVERSION,
            CURL_SSLVERSION_TLSv1_3 | CURL_SSLVERSION_MAX_TLSv1_3);
    KEY_SETOPT(CURLOPT_SSL_VERIFYPEER, 1L);
    KEY_SETOPT(CURLOPT_SSL_VERIFYHOST, 2L);
    KEY_SETOPT(CURLOPT_CAINFO, ca_path);
    KEY_SETOPT(CURLOPT_SSLCERT, cert_path);
    KEY_SETOPT(CURLOPT_SSLKEY, key_path);
    KEY_SETOPT(CURLOPT_SSL_CTX_FUNCTION, configure_qkdn_tls);
    KEY_SETOPT(CURLOPT_WRITEFUNCTION, append_response);
    KEY_SETOPT(CURLOPT_WRITEDATA, &response);
    result = curl_easy_perform(curl);
    if (result != CURLE_OK) {
        curl_easy_getinfo(curl, CURLINFO_SSL_VERIFYRESULT, &verify_result);
        ogs_error("QKDN key API request failed: %s (%s), "
                "TLS verify result=%ld", error[0] ? error : "no TLS detail",
                curl_easy_strerror(result), verify_result);
        goto done;
    }
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
    if (status != 200) {
        ogs_error("QKDN key API returned HTTP %ld", status);
        goto done;
    }
    if (parse_key_response(&response, key) != OGS_OK) {
        ogs_error("QKDN key API HTTP 200 response was invalid "
                "(body length=%zu)", response.length);
        goto done;
    }
    rv = OGS_OK;
done:
    if (rv != OGS_OK)
        amf_qkdn_key_clear(key);
    if (response.data) {
        OPENSSL_cleanse(response.data, response.capacity);
        free(response.data);
    }
    if (resolve_list) curl_slist_free_all(resolve_list);
    if (headers) curl_slist_free_all(headers);
    if (curl) curl_easy_cleanup(curl);
#undef KEY_SETOPT
    return rv;
}

int amf_qkdn_key_allocate(amf_qkdn_key_t *key)
{
    const char *url = getenv("AMF_QKDN_ENC_KEYS_URL");
    const char *peer = getenv("AMF_QKDN_PEER_SAE");
    char endpoint[2048];
    size_t i;
    if (!key)
        return OGS_ERROR;
    amf_qkdn_key_clear(key);
    if (!url || !url[0] || !peer || !peer[0])
        return OGS_ERROR;
    if (strlen(peer) > 128)
        return OGS_ERROR;
    for (i = 0; peer[i]; i++)
        if (!isalnum((unsigned char)peer[i]) && peer[i] != '-' && peer[i] != '_')
            return OGS_ERROR;
    if (snprintf(endpoint, sizeof(endpoint), "%s/%s/enc_keys", url, peer) >=
            (int)sizeof(endpoint))
        return OGS_ERROR;
    return qkdn_key_request(endpoint, "{\"number\":1,\"size\":256}", key);
}

int amf_qkdn_key_retrieve(const char *key_id, amf_qkdn_key_t *key)
{
    const char *url = getenv("AMF_QKDN_DEC_KEYS_URL");
    char endpoint[2048], payload[128];
    if (!key)
        return OGS_ERROR;
    amf_qkdn_key_clear(key);
    if (!key_id_valid(key_id) || !url || !url[0])
        return OGS_ERROR;
    if (snprintf(endpoint, sizeof(endpoint), "%s", url) >=
            (int)sizeof(endpoint) ||
        snprintf(payload, sizeof(payload),
            "{\"key_IDs\":[{\"key_ID\":\"%s\"}]}", key_id) >=
            (int)sizeof(payload))
        return OGS_ERROR;
    return qkdn_key_request(endpoint, payload, key);
}

void amf_qkdn_key_clear(amf_qkdn_key_t *key)
{
    if (key) OPENSSL_cleanse(key, sizeof(*key));
}
