/*
 * Copyright (C) 2026 Open5GS PQC pilot contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Generic ETSI GS QKD 014 key client for SBI external-PSK TLS.
 */

#include "ogs-sbi.h"
#include "qkdn-client.h"

#ifdef OPEN5GS_QKDN_SBI
#include "openapi/external/cJSON.h"

#include <curl/curl.h>
#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <openssl/ssl.h>

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#define QKDN_KEY_SIZE 32
#define QKDN_KEY_ID_SIZE 37
#define QKDN_SAE_ID_SIZE 65
#define QKDN_IDENTITY_SIZE (QKDN_SAE_ID_SIZE + QKDN_KEY_ID_SIZE + 1)
#define QKDN_RESPONSE_MAX 65536
#define QKDN_TIMEOUT_MS 3000L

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

    if (amount > QKDN_RESPONSE_MAX - response->length)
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

static int valid_sae_id(const char *sae_id)
{
    size_t i, length;

    if (!sae_id || !(length = strlen(sae_id)) || length >= QKDN_SAE_ID_SIZE)
        return 0;
    for (i = 0; i < length; i++)
        if (!isalnum((unsigned char)sae_id[i]) && sae_id[i] != '-' &&
                sae_id[i] != '_')
            return 0;
    return 1;
}

static int valid_key_id(const char *key_id)
{
    size_t i;

    if (!key_id || strlen(key_id) != 36)
        return 0;
    for (i = 0; i < 36; i++) {
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (key_id[i] != '-')
                return 0;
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
        if (!isalnum((unsigned char)stem[i]) && stem[i] != '-' &&
                stem[i] != '_')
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

int ogs_sbi_qkd_peer_for_target(const char *target,
        char *peer_sae, size_t peer_sae_size)
{
    const char *map_path = getenv("OPEN5GS_QKDN_PEER_MAP");
    char *contents = NULL;
    long length;
    FILE *map = NULL;
    cJSON *json = NULL, *item = NULL;
    int rv = OGS_ERROR;

    if (!target || !target[0] || !peer_sae || !peer_sae_size ||
            !map_path || !map_path[0])
        return OGS_ERROR;
    map = fopen(map_path, "rb");
    if (!map || fseek(map, 0, SEEK_END) != 0)
        goto done;
    length = ftell(map);
    if (length <= 0 || length > 65536 || fseek(map, 0, SEEK_SET) != 0)
        goto done;
    contents = ogs_malloc((size_t)length + 1);
    if (!contents || fread(contents, 1, (size_t)length, map) !=
            (size_t)length)
        goto done;
    contents[length] = '\0';
    json = cJSON_Parse(contents);
    if (!cJSON_IsObject(json))
        goto done;
    item = cJSON_GetObjectItemCaseSensitive(json, target);
    if (!cJSON_IsString(item) || !valid_sae_id(item->valuestring) ||
            strlen(item->valuestring) >= peer_sae_size)
        goto done;
    strcpy(peer_sae, item->valuestring);
    rv = OGS_OK;

done:
    if (json) cJSON_Delete(json);
    if (contents) ogs_free(contents);
    if (map) fclose(map);
    return rv;
}

static CURLcode configure_qkdn_tls(CURL *curl, void *sslctx, void *userdata)
{
    SSL_CTX *ctx = sslctx;
    const char *groups = getenv("OPEN5GS_QKDN_TLS_GROUP");
    const char *sigalgs = getenv("OPEN5GS_QKDN_TLS_SIGALGS");
    (void)curl;
    (void)userdata;

    if (!ctx)
        return CURLE_SSL_CONNECT_ERROR;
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

static int request_key(const char *peer_sae, const char *key_id,
        unsigned char *key_bytes, char *returned_key_id,
        size_t returned_key_id_size, double *expires)
{
    const char *base_url = getenv("OPEN5GS_QKDN_KEYS_URL");
    const char *pki_dir = getenv("OPEN5GS_QKDN_PKI_DIR");
    const char *local_sae = getenv("OPEN5GS_QKDN_SAE_ID");
    const char *resolve = getenv("OPEN5GS_QKDN_RESOLVE");
    char url[2048], ca_path[1024], cert_path[1024], private_key[1024];
    char payload[160];
    qkdn_response_t response = {0};
    struct curl_slist *headers = NULL, *resolve_list = NULL;
    CURL *curl = NULL;
    CURLcode result = CURLE_OK;
    cJSON *root = NULL, *keys = NULL, *entry = NULL, *id = NULL, *encoded = NULL;
    cJSON *extension = NULL, *expiry = NULL;
    unsigned char decoded[QKDN_KEY_SIZE + 4];
    int decoded_length, decoded_size, padding, rv = OGS_ERROR;
    long status = 0;

    if (expires)
        *expires = 0;
    if (!valid_sae_id(peer_sae) || !base_url || !base_url[0] ||
            !pki_dir || !pki_dir[0] || !valid_sae_id(local_sae))
        return OGS_ERROR;
    if (snprintf(url, sizeof(url), "%s/%s/%s", base_url, peer_sae,
                key_id ? "dec_keys" : "enc_keys") >= (int)sizeof(url) ||
        snprintf(ca_path, sizeof(ca_path), "%s/ca.crt", pki_dir) >=
                (int)sizeof(ca_path) ||
        identity_paths(pki_dir, local_sae, cert_path, sizeof(cert_path),
                private_key, sizeof(private_key)) != OGS_OK)
        goto done;
    if (key_id) {
        if (!valid_key_id(key_id) ||
                snprintf(payload, sizeof(payload),
                    "{\"key_IDs\":[{\"key_ID\":\"%s\"}]}", key_id) >=
                    (int)sizeof(payload))
            goto done;
    } else {
        strcpy(payload, "{\"number\":1,\"size\":256}");
    }

    curl = curl_easy_init();
    if (!curl) goto done;
    headers = curl_slist_append(headers, "Content-Type: application/json");
    if (!headers) goto done;
#define QKDN_SETOPT(option, value) do { \
    result = curl_easy_setopt(curl, option, value); \
    if (result != CURLE_OK) { \
        ogs_error("Could not configure QKDN HTTPS request: %s", \
                curl_easy_strerror(result)); \
        goto done; \
    } \
} while (0)
    if (resolve && resolve[0]) {
        resolve_list = curl_slist_append(resolve_list, resolve);
        if (!resolve_list) goto done;
        QKDN_SETOPT(CURLOPT_RESOLVE, resolve_list);
    }
    QKDN_SETOPT(CURLOPT_URL, url);
    QKDN_SETOPT(CURLOPT_POST, 1L);
    QKDN_SETOPT(CURLOPT_HTTPHEADER, headers);
    QKDN_SETOPT(CURLOPT_POSTFIELDS, payload);
    QKDN_SETOPT(CURLOPT_POSTFIELDSIZE, (long)strlen(payload));
    QKDN_SETOPT(CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_1_1);
    QKDN_SETOPT(CURLOPT_NOSIGNAL, 1L);
    QKDN_SETOPT(CURLOPT_CONNECTTIMEOUT_MS, 1000L);
    QKDN_SETOPT(CURLOPT_TIMEOUT_MS, QKDN_TIMEOUT_MS);
    QKDN_SETOPT(CURLOPT_SSLVERSION,
            CURL_SSLVERSION_TLSv1_3 | CURL_SSLVERSION_MAX_TLSv1_3);
    QKDN_SETOPT(CURLOPT_SSL_VERIFYPEER, 1L);
    QKDN_SETOPT(CURLOPT_SSL_VERIFYHOST, 2L);
    QKDN_SETOPT(CURLOPT_CAINFO, ca_path);
    QKDN_SETOPT(CURLOPT_SSLCERT, cert_path);
    QKDN_SETOPT(CURLOPT_SSLKEY, private_key);
    QKDN_SETOPT(CURLOPT_SSL_CTX_FUNCTION, configure_qkdn_tls);
    QKDN_SETOPT(CURLOPT_WRITEFUNCTION, append_response);
    QKDN_SETOPT(CURLOPT_WRITEDATA, &response);
#undef QKDN_SETOPT
    result = curl_easy_perform(curl);
    if (result != CURLE_OK) {
        ogs_error("QKDN key request failed: %s", curl_easy_strerror(result));
        goto done;
    }
    curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &status);
    if (status != 200) {
        ogs_error("QKDN key request returned HTTP %ld", status);
        goto done;
    }
    if (!response.data || !response.length)
        goto done;
    root = cJSON_ParseWithLength(response.data, response.length);
    if (!cJSON_IsObject(root)) goto done;
    keys = cJSON_GetObjectItemCaseSensitive(root, "keys");
    if (!cJSON_IsArray(keys) || cJSON_GetArraySize(keys) != 1)
        goto done;
    entry = cJSON_GetArrayItem(keys, 0);
    if (!cJSON_IsObject(entry))
        goto done;
    id = cJSON_GetObjectItemCaseSensitive(entry, "key_ID");
    encoded = cJSON_GetObjectItemCaseSensitive(entry, "key");
    if (!cJSON_IsString(id) || (key_id &&
                strcasecmp(id->valuestring, key_id) != 0) ||
            !valid_key_id(id->valuestring) ||
            !cJSON_IsString(encoded) || !encoded->valuestring ||
            strlen(encoded->valuestring) != 44 ||
            encoded->valuestring[43] != '=')
        goto done;
    decoded_length = EVP_DecodeBlock(decoded,
            (const unsigned char *)encoded->valuestring, 44);
    if (decoded_length < 0) goto done;
    padding = encoded->valuestring[43] == '=';
    decoded_size = decoded_length;
    if (decoded_length == QKDN_KEY_SIZE + padding)
        decoded_size -= padding;
    if (decoded_size != QKDN_KEY_SIZE) goto done;
    memcpy(key_bytes, decoded, QKDN_KEY_SIZE);
    /* Optional grant expiry (UNIX seconds) from key_ID_extension.expires;
     * absent from KMEs that predate it, in which case *expires stays 0. */
    extension = cJSON_GetObjectItemCaseSensitive(entry, "key_ID_extension");
    if (expires && cJSON_IsObject(extension)) {
        expiry = cJSON_GetObjectItemCaseSensitive(extension, "expires");
        /* Plain range check: the build uses -ffast-math, so isfinite()
         * may be folded away. 1e11 s is far beyond any real expiry. */
        if (cJSON_IsNumber(expiry) && expiry->valuedouble > 0 &&
                expiry->valuedouble < 1e11)
            *expires = expiry->valuedouble;
    }
    if (returned_key_id) {
        if (strlen(id->valuestring) + 1 > returned_key_id_size)
            goto done;
        strcpy(returned_key_id, id->valuestring);
    }
    rv = OGS_OK;

done:
    if (rv != OGS_OK && status == 200)
        ogs_error("QKDN key API returned an invalid key response");
    OPENSSL_cleanse(decoded, sizeof(decoded));
    if (response.data) {
        OPENSSL_cleanse(response.data, response.capacity);
        free(response.data);
    }
    if (root) {
        if (cJSON_IsString(encoded) && encoded->valuestring)
            OPENSSL_cleanse(encoded->valuestring, strlen(encoded->valuestring));
        cJSON_Delete(root);
    }
    if (headers) curl_slist_free_all(headers);
    if (resolve_list) curl_slist_free_all(resolve_list);
    if (curl) curl_easy_cleanup(curl);
    return rv;
}

int ogs_sbi_qkd_psk_provider(const char *target,
        char *identity, size_t identity_size,
        unsigned char *key, size_t key_size, double *expires)
{
    char peer_sae[QKDN_SAE_ID_SIZE], local_sae[QKDN_SAE_ID_SIZE] = {0};
    char key_id[QKDN_KEY_ID_SIZE] = {0};
    const char *configured_local = getenv("OPEN5GS_QKDN_SAE_ID");

    if (!identity || !key || key_size != QKDN_KEY_SIZE ||
            !configured_local || !valid_sae_id(configured_local) ||
            ogs_sbi_qkd_peer_for_target(target, peer_sae,
                sizeof(peer_sae)) != OGS_OK)
        return OGS_ERROR;
    strcpy(local_sae, configured_local);
    if (request_key(peer_sae, NULL, key, key_id, sizeof(key_id),
                expires) != OGS_OK)
        goto done;
    if (snprintf(identity, identity_size, "%s|%s", local_sae, key_id) >=
            (int)identity_size) {
        OPENSSL_cleanse(key, key_size);
        goto done;
    }
    OPENSSL_cleanse(local_sae, sizeof(local_sae));
    OPENSSL_cleanse(peer_sae, sizeof(peer_sae));
    OPENSSL_cleanse(key_id, sizeof(key_id));
    return OGS_OK;

done:
    OPENSSL_cleanse(local_sae, sizeof(local_sae));
    OPENSSL_cleanse(peer_sae, sizeof(peer_sae));
    OPENSSL_cleanse(key_id, sizeof(key_id));
    return OGS_ERROR;
}

int ogs_sbi_qkd_psk_server_callback(
        SSL *ssl, const unsigned char *identity, size_t identity_len,
        SSL_SESSION **session)
{
    static const unsigned char aes256_gcm_sha384[] = { 0x13, 0x02 };
    char encoded_identity[QKDN_IDENTITY_SIZE] = {0};
    unsigned char key[QKDN_KEY_SIZE] = {0};
    char *separator = NULL;
    char *peer_sae = encoded_identity;
    char *key_id = NULL;
    const SSL_CIPHER *cipher = NULL;
    SSL_SESSION *new_session = NULL;
    const char *local_sae = getenv("OPEN5GS_QKDN_SAE_ID");
    int rv = 0;

    if (!ssl || !identity || !session || !identity_len ||
            identity_len >= sizeof(encoded_identity) ||
            !valid_sae_id(local_sae))
        return 0;
    memcpy(encoded_identity, identity, identity_len);
    separator = strchr(encoded_identity, '|');
    if (!separator || strchr(separator + 1, '|'))
        goto done;
    *separator = '\0';
    key_id = separator + 1;
    if (!valid_sae_id(peer_sae) || !valid_key_id(key_id) ||
            request_key(peer_sae, key_id, key, NULL, 0, NULL) != OGS_OK)
        goto done;

    cipher = SSL_CIPHER_find(ssl, aes256_gcm_sha384);
    new_session = SSL_SESSION_new();
    if (!cipher || !new_session ||
            SSL_SESSION_set1_master_key(new_session, key, sizeof(key)) != 1 ||
            SSL_SESSION_set_cipher(new_session, cipher) != 1 ||
            SSL_SESSION_set_protocol_version(new_session, TLS1_3_VERSION) != 1)
        goto done;
    *session = new_session;
    new_session = NULL;
    rv = 1;

done:
    SSL_SESSION_free(new_session);
    OPENSSL_cleanse(key, sizeof(key));
    OPENSSL_cleanse(encoded_identity, sizeof(encoded_identity));
    return rv;
}
#endif
