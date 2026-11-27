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

#include "ogs-sbi.h"
#include "tls-profile.h"
#ifdef OPEN5GS_QKDN_SBI
#include "qkdn-client.h"
#endif

#include "curl/curl.h"

#include <openssl/ssl.h>
#include <openssl/err.h>
#include <openssl/crypto.h>
#include <openssl/evp.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>

#ifdef OPEN5GS_QKDN_SBI
#define QKD_CLIENT_WORKERS 2
#define QKD_CLIENT_QUEUE_SIZE 64
#define QKD_PSK_IDENTITY_MAX OGS_SBI_QKD_IDENTITY_MAX
#define QKD_PSK_KEY_SIZE OGS_SBI_QKD_KEY_SIZE
#endif

/* OPEN5GS_SBI_CONN_MAX_AGE_S: maximum age (seconds since creation) at which
 * libcurl may still reuse an SBI connection; 0 or unset = no limit. Applies
 * to every TLS profile so that all compared profiles re-handshake alike. */
static long sbi_conn_max_age_s;

typedef struct sockinfo_s {
    ogs_lnode_t lnode;              /* in sockinfo_list */
    ogs_poll_t *poll;
    curl_socket_t sockfd;
    int action;
    CURL *easy;
    ogs_sbi_client_t *client;
} sockinfo_t;

typedef struct connection_s {
    ogs_lnode_t lnode;

    void *data;

    char *method;

    int num_of_header;
    char **headers;
    struct curl_slist *header_list;
    struct curl_slist *resolve_list;

    char *content;

    char *memory;
    size_t size;
    bool memory_overflow;

    char *location;
    char *producer_id;

    ogs_timer_t *timer;
    CURL *easy;

    char error[CURL_ERROR_SIZE];

    ogs_sbi_client_t *client;
    ogs_sbi_client_cb_f client_cb;
    bool in_multi;
    ogs_time_t start_time;          /* monotonic, for timeout/trace logs */
#ifdef OPEN5GS_QKDN_SBI
    bool qkd_target;        /* request to a QKDN-mapped SBI peer */
    bool qkd_waiting;       /* reuse mode: held until a key is prefetched */
    /* Fresh-per-request mode (OPEN5GS_QKDN_FRESH_PER_REQUEST=1) */
    bool qkd_key_pending;
    bool qkd_key_done;
    bool qkd_key_success;
    bool qkd_cancelled;
    char qkd_identity[QKD_PSK_IDENTITY_MAX];
    unsigned char qkd_key[QKD_PSK_KEY_SIZE];
#endif
} connection_t;

/* OPEN5GS_SBI_TRACE=1: one INFO line per request send/completion
 * ([SBI-TRACE], diagnostics only; off by default and in formal runs).
 * local_port identifies the TCP connection and matches the server-side
 * peer_port of the same request. */
static bool sbi_trace;

static double sbi_elapsed_ms(ogs_time_t start)
{
    return start ? (double)(ogs_get_monotonic_time() - start) / 1000.0 : -1;
}

static long sbi_easy_info_long(CURL *easy, CURLINFO info)
{
    long value = -1;
    if (!easy || curl_easy_getinfo(easy, info, &value) != CURLE_OK)
        return -1;
    return value;
}

static OGS_POOL(client_pool, ogs_sbi_client_t);
static OGS_POOL(sockinfo_pool, sockinfo_t);
/* Every live sockinfo_t of every client (see client_run_buffered_input). */
static OGS_LIST(sockinfo_list);

/* A completed request slower than this is logged as a warning, also in
 * formal runs, so that such outliers can be counted per run. */
#define SBI_SLOW_RESPONSE_MS 1000.0
static OGS_POOL(connection_pool, connection_t);

static size_t write_cb(void *contents, size_t size, size_t nmemb, void *data);
static size_t header_cb(void *ptr, size_t size, size_t nmemb, void *data);
static int sock_cb(CURL *e, curl_socket_t s, int what, void *cbp, void *sockp);
static int multi_timer_cb(CURLM *multi, long timeout_ms, void *cbp);
static void multi_timer_expired(void *data);

static connection_t *connection_add(
        ogs_sbi_client_t *client, ogs_sbi_client_cb_f client_cb,
        ogs_sbi_request_t *request, void *data);
static void connection_remove(connection_t *conn);
static void connection_free(connection_t *conn);
static void connection_remove_all(ogs_sbi_client_t *client);
static void connection_timer_expired(void *data);

#ifdef OPEN5GS_QKDN_SBI
static ogs_sbi_qkd_psk_provider_f qkd_psk_provider;
static ogs_queue_t *qkd_client_queue;
static ogs_thread_t *qkd_client_threads[QKD_CLIENT_WORKERS];
static ogs_thread_mutex_t qkd_client_mutex;
static ogs_thread_cond_t qkd_client_cond;
static ogs_socket_t qkd_notify_fd[2] = { INVALID_SOCKET, INVALID_SOCKET };
static ogs_poll_t *qkd_notify_poll;

/* Connection-reuse mode (default): one QKDN key per new TLS connection,
 * prefetched per peer. Fresh mode (OPEN5GS_QKDN_FRESH_PER_REQUEST=1):
 * the original behaviour, one fresh connection and key per SBI request. */
static bool qkd_reuse_mode = true;
/* Per-SSL copy of the key taken from the peer slot (reuse mode). */
static int qkd_ssl_ex_index = -1;
/* A prefetched key is offered only while its grant has at least this many
 * seconds left (OPEN5GS_QKDN_KEY_MIN_REMAINING_S); the margin covers the
 * handshake and the peer's dec_keys lookup. */
static double qkd_min_remaining_s = 5.0;
/* Lifetime assumed when the KME reports no grant expiry
 * (OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S); below the KME's ~30 s minimum. */
static double qkd_assumed_lifetime_s = 25.0;
static bool qkd_expiry_missing_logged = false;
/* SSL_CTX -> connection_t of the request that owns it (fresh mode). */
static int qkd_ctx_conn_index = -1;

typedef struct qkd_job_s {
    connection_t *conn;         /* fresh mode: key for this request */
    ogs_sbi_client_t *client;   /* reuse mode: refill this peer's slot */
} qkd_job_t;

typedef struct qkd_ssl_psk_s {
    char identity[QKD_PSK_IDENTITY_MAX];
    unsigned char key[QKD_PSK_KEY_SIZE];
} qkd_ssl_psk_t;

static void qkd_client_worker(void *data);
static void qkd_client_completion_handler(
        short when, ogs_socket_t fd, void *data);

static void qkd_ssl_psk_free(void *parent, void *ptr, CRYPTO_EX_DATA *ad,
        int idx, long argl, void *argp)
{
    (void)parent; (void)ad; (void)idx; (void)argl; (void)argp;
    if (ptr) {
        OPENSSL_cleanse(ptr, sizeof(qkd_ssl_psk_t));
        OPENSSL_free(ptr);
    }
}

/* SHA-256(identity)[:12 bytes] as hex; the KME audit log uses the same
 * value (identity = "<local SAE>|<key_ID>"). Returns false on failure. */
static bool qkd_fingerprint(const char *identity, char fingerprint[25])
{
    unsigned char digest[EVP_MAX_MD_SIZE];
    unsigned int digest_len = 0;
    bool ok = false;
    size_t i;

    if (EVP_Digest(identity, strlen(identity), digest, &digest_len,
                EVP_sha256(), NULL) == 1 && digest_len >= 12) {
        for (i = 0; i < 12; i++)
            snprintf(fingerprint + i * 2, 25 - i * 2, "%02x", digest[i]);
        ok = true;
    }
    OPENSSL_cleanse(digest, sizeof(digest));
    return ok;
}

static void qkd_log_fingerprint(const char *what, const char *identity)
{
    char fingerprint[25];

    if (qkd_fingerprint(identity, fingerprint))
        ogs_info("[QKDN-PSK] %s fingerprint=%s", what, fingerprint);
}

static double qkd_now(void)
{
    return (double)ogs_time_now() / (double)OGS_USEC_PER_SEC;
}

/* Slot purge callback; called with qkd_client_mutex held. */
static void qkd_log_discard(const ogs_sbi_qkd_slot_entry_t *entry,
        double remaining, void *arg)
{
    ogs_sbi_client_t *client = arg;
    char fingerprint[25];

    if (qkd_fingerprint(entry->identity, fingerprint))
        ogs_warn("[QKDN-PSK] SBI client discarded expiring prefetched key "
                "fingerprint=%s remaining_s=%.3f peer=%s", fingerprint,
                remaining, client && client->fqdn ? client->fqdn : "unknown");
}

/* Must be called with qkd_client_mutex held. */
static int qkd_client_purge_locked(ogs_sbi_client_t *client)
{
    return ogs_sbi_qkd_slots_purge(&client->qkd.slots, qkd_now(),
            qkd_min_remaining_s, qkd_log_discard, client);
}

static SSL_SESSION *qkd_psk_session(SSL *ssl, const unsigned char *key)
{
    static const unsigned char aes256_gcm_sha384[] = { 0x13, 0x02 };
    const SSL_CIPHER *cipher = SSL_CIPHER_find(ssl, aes256_gcm_sha384);
    SSL_SESSION *new_session = SSL_SESSION_new();

    if (!cipher || !new_session ||
            SSL_SESSION_set1_master_key(new_session, key,
                QKD_PSK_KEY_SIZE) != 1 ||
            SSL_SESSION_set_cipher(new_session, cipher) != 1 ||
            SSL_SESSION_set_protocol_version(new_session, TLS1_3_VERSION) != 1) {
        SSL_SESSION_free(new_session);
        return NULL;
    }
    return new_session;
}

/* A QKD SBI peer must authenticate with the QKDN PSK. If the server falls
 * back to a certificate handshake (e.g. its dec_keys lookup failed), the
 * client refuses it instead of accepting an unauthenticated connection
 * (CURLOPT_SSL_VERIFYPEER is off for PSK peers). PSK handshakes carry no
 * certificate, so this callback is never reached for them. */
static int qkd_reject_certificate_cb(int preverify_ok, X509_STORE_CTX *store)
{
    (void)preverify_ok;
    (void)store;
    ogs_error("[QKDN-PSK] Certificate handshake refused for QKD SBI peer");
    return 0;
}

/* Must be called with qkd_client_mutex held. */
static void qkd_client_refill_locked(ogs_sbi_client_t *client)
{
    while (client->qkd.slots.ready + client->qkd.fetching <
            OGS_SBI_QKD_SLOT_DEPTH) {
        qkd_job_t *job = calloc(1, sizeof(*job));
        if (!job) {
            ogs_error("[QKDN-PSK] No memory for key prefetch job");
            return;
        }
        job->client = client;
        if (ogs_queue_trypush(qkd_client_queue, job) != OGS_OK) {
            free(job);
            ogs_warn("[QKDN-PSK] Key worker queue is full; prefetch deferred");
            return;
        }
        client->qkd.fetching++;
    }
}

/* Fresh mode: the key was fetched for this request's connection. */
static int qkd_tls_client_callback(
        SSL *ssl, const EVP_MD *md, const unsigned char **identity,
        size_t *identity_len, SSL_SESSION **session)
{
    SSL_CTX *ctx = NULL;
    connection_t *conn = NULL;
    size_t identity_size;
    SSL_SESSION *new_session = NULL;

    /* OpenSSL calls this once with md == NULL to offer an external PSK.
     * If the server selects it, OpenSSL may call again with the digest. */
    if (!ssl || (md && EVP_MD_get_type(md) != NID_sha384) || !identity ||
            !identity_len || !session)
        return 0;
    ctx = SSL_get_SSL_CTX(ssl);
    if (!ctx)
        return 0;
    conn = SSL_CTX_get_ex_data(ctx, qkd_ctx_conn_index);
    if (!conn || !conn->qkd_key_success)
        return 0;
    identity_size = strnlen(conn->qkd_identity,
            sizeof(conn->qkd_identity));
    if (!identity_size || identity_size >= sizeof(conn->qkd_identity))
        return 0;

    new_session = qkd_psk_session(ssl, conn->qkd_key);
    if (!new_session)
        return 0;

    *identity = (const unsigned char *)conn->qkd_identity;
    *identity_len = identity_size;
    *session = new_session;
    return 1;
}

/* Reuse mode: take one prefetched key for this new TLS connection. The key
 * is kept with the SSL object until the handshake completes. */
static int qkd_tls_client_reuse_callback(
        SSL *ssl, const EVP_MD *md, const unsigned char **identity,
        size_t *identity_len, SSL_SESSION **session)
{
    SSL_CTX *ctx = NULL;
    ogs_sbi_client_t *client = NULL;
    qkd_ssl_psk_t *psk = NULL;
    SSL_SESSION *new_session = NULL;
    size_t identity_size;
    bool taken = false;
    ogs_sbi_qkd_slot_entry_t entry;
    double remaining = 0;

    if (!ssl || (md && EVP_MD_get_type(md) != NID_sha384) || !identity ||
            !identity_len || !session)
        return 0;

    psk = SSL_get_ex_data(ssl, qkd_ssl_ex_index);
    if (!psk) {
        if (md)
            return 0;   /* a key is only taken on the initial offer */
        ctx = SSL_get_SSL_CTX(ssl);
        client = ctx ? SSL_CTX_get_app_data(ctx) : NULL;
        if (!client)
            return 0;
        psk = OPENSSL_zalloc(sizeof(*psk));
        if (!psk)
            return 0;

        /* Earliest-expiring key that still has qkd_min_remaining_s left;
         * keys closer to expiry are wiped (the peer would reject them). */
        ogs_thread_mutex_lock(&qkd_client_mutex);
        {
            double now = qkd_now();
            if (ogs_sbi_qkd_slots_take(&client->qkd.slots, now,
                        qkd_min_remaining_s, qkd_log_discard, client,
                        &entry) == 0) {
                memcpy(psk->identity, entry.identity, sizeof(psk->identity));
                memcpy(psk->key, entry.key, sizeof(psk->key));
                remaining = entry.expires - now;
                OPENSSL_cleanse(&entry, sizeof(entry));
                taken = true;
            }
        }
        qkd_client_refill_locked(client);
        ogs_thread_mutex_unlock(&qkd_client_mutex);

        if (!taken) {
            OPENSSL_free(psk);
            ogs_error("[QKDN-PSK] No prefetched QKD key for new connection "
                    "to %s; the handshake will be refused",
                    client->fqdn ? client->fqdn : "unknown");
            return 0;
        }
        if (SSL_set_ex_data(ssl, qkd_ssl_ex_index, psk) != 1) {
            qkd_ssl_psk_free(NULL, psk, NULL, 0, 0, NULL);
            return 0;
        }
        {
            char fingerprint[25];
            if (qkd_fingerprint(psk->identity, fingerprint))
                ogs_info("[QKDN-PSK] SBI client connection key identity "
                        "fingerprint=%s remaining_s=%.3f", fingerprint,
                        remaining);
        }
    }

    identity_size = strnlen(psk->identity, sizeof(psk->identity));
    if (!identity_size || identity_size >= sizeof(psk->identity))
        return 0;
    new_session = qkd_psk_session(ssl, psk->key);
    if (!new_session)
        return 0;

    *identity = (const unsigned char *)psk->identity;
    *identity_len = identity_size;
    *session = new_session;
    return 1;
}

static void qkd_client_worker(void *data)
{
    qkd_job_t *job = NULL;
    connection_t *conn = NULL;
    ogs_sbi_client_t *client = NULL;
    int rv;
    char notify = 1;
    (void)data;

    for (;;) {
        rv = ogs_queue_pop(qkd_client_queue, (void **)&job);
        if (rv == OGS_DONE)
            break;
        if (rv != OGS_OK)
            continue;

        conn = job->conn;
        client = job->client;
        free(job);

        if (conn) {
            double expires = 0;

            /* Fresh mode uses the key immediately; expiry is not needed. */
            rv = qkd_psk_provider ? qkd_psk_provider(
                    conn->client->fqdn,
                    conn->qkd_identity, sizeof(conn->qkd_identity),
                    conn->qkd_key, sizeof(conn->qkd_key), &expires) :
                OGS_ERROR;
            if (rv == OGS_OK)
                qkd_log_fingerprint("SBI client grant identity",
                        conn->qkd_identity);
            ogs_thread_mutex_lock(&qkd_client_mutex);
            conn->qkd_key_success = rv == OGS_OK;
            conn->qkd_key_pending = false;
            conn->qkd_key_done = true;
            ogs_thread_cond_broadcast(&qkd_client_cond);
            ogs_thread_mutex_unlock(&qkd_client_mutex);
        } else if (client) {
            ogs_sbi_qkd_slot_entry_t entry;
            double expires = 0, now;
            const char *source = "kme";
            bool warn_missing = false;
            char fingerprint[25];

            memset(&entry, 0, sizeof(entry));
            /* client->fqdn is immutable while fetching > 0: client removal
             * waits for this job before freeing the client. */
            rv = qkd_psk_provider ? qkd_psk_provider(client->fqdn,
                    entry.identity, sizeof(entry.identity),
                    entry.key, sizeof(entry.key), &expires) : OGS_ERROR;
            now = qkd_now();
            /* Unknown or implausible (> 1 day ahead) expiry: assume a short
             * lifetime instead of trusting it. */
            if (rv == OGS_OK && !(expires > 0 && expires < now + 86400)) {
                expires = now + qkd_assumed_lifetime_s;
                source = "assumed";
                ogs_thread_mutex_lock(&qkd_client_mutex);
                warn_missing = !qkd_expiry_missing_logged;
                qkd_expiry_missing_logged = true;
                ogs_thread_mutex_unlock(&qkd_client_mutex);
                if (warn_missing)
                    ogs_warn("[QKDN-PSK] KME reported no grant expiry; "
                            "assuming %.0f s per key",
                            qkd_assumed_lifetime_s);
            }
            entry.expires = expires;
            if (rv == OGS_OK &&
                    qkd_fingerprint(entry.identity, fingerprint))
                ogs_info("[QKDN-PSK] SBI client prefetched key identity "
                        "fingerprint=%s remaining_s=%.3f expiry=%s",
                        fingerprint, expires - now, source);
            ogs_thread_mutex_lock(&qkd_client_mutex);
            if (rv == OGS_OK) {
                /* Make room by dropping expiring keys; a fresh key that
                 * still finds the slot full is discarded. */
                qkd_client_purge_locked(client);
                if (ogs_sbi_qkd_slots_insert(&client->qkd.slots, &entry) != 0)
                    ogs_warn("[QKDN-PSK] Prefetch slot full; key discarded");
            } else {
                client->qkd.failed = true;
            }
            client->qkd.fetching--;
            client->qkd.done = true;
            ogs_thread_cond_broadcast(&qkd_client_cond);
            ogs_thread_mutex_unlock(&qkd_client_mutex);
            OPENSSL_cleanse(&entry, sizeof(entry));
        }
        (void)ogs_send(qkd_notify_fd[1], &notify, sizeof(notify), 0);
    }
}

static void qkd_add_to_multi(ogs_sbi_client_t *client, connection_t *conn)
{
    CURLMcode code = curl_multi_add_handle(client->multi, conn->easy);
    if (code != CURLM_OK) {
        ogs_error("Could not add QKD SBI request to libcurl: %s",
                curl_multi_strerror(code));
        conn->client_cb(OGS_ERROR, NULL, conn->data);
        connection_remove(conn);
    } else {
        conn->in_multi = true;
    }
}

static void qkd_client_completion_handler(
        short when, ogs_socket_t fd, void *data)
{
    char buf[128];
    ssize_t n;
    ogs_sbi_client_t *client = NULL;
    connection_t *conn = NULL, *next_conn = NULL;
    bool done, success, cancelled, slot_failed;
    int slot_ready, slot_fetching;

    ogs_assert(when == OGS_POLLIN);
    (void)data;
    do {
        n = ogs_recv(fd, buf, sizeof(buf), 0);
    } while (n > 0);

    ogs_list_for_each(&ogs_sbi_self()->client_list, client) {
        ogs_thread_mutex_lock(&qkd_client_mutex);
        if (qkd_client_purge_locked(client) > 0)
            qkd_client_refill_locked(client);
        slot_ready = client->qkd.slots.ready;
        slot_fetching = client->qkd.fetching;
        slot_failed = client->qkd.failed;
        client->qkd.done = false;
        client->qkd.failed = false;
        ogs_thread_mutex_unlock(&qkd_client_mutex);

        ogs_list_for_each_safe(&client->connection_list, next_conn, conn) {
            if (conn->qkd_waiting) {
                if (slot_ready > 0) {
                    conn->qkd_waiting = false;
                    qkd_add_to_multi(client, conn);
                } else if (slot_failed && slot_fetching == 0) {
                    ogs_error("[QKDN-PSK] QKDN key prefetch failed for %s",
                            client->fqdn ? client->fqdn : "unknown");
                    conn->qkd_waiting = false;
                    conn->client_cb(OGS_ERROR, NULL, conn->data);
                    connection_remove(conn);
                }
                continue;
            }

            ogs_thread_mutex_lock(&qkd_client_mutex);
            done = conn->qkd_key_done;
            success = conn->qkd_key_success;
            cancelled = conn->qkd_cancelled;
            conn->qkd_key_done = false;
            ogs_thread_mutex_unlock(&qkd_client_mutex);
            if (!done)
                continue;
            if (cancelled || !success) {
                if (!cancelled)
                    ogs_error("QKDN key allocation failed for SBI TLS");
                if (!cancelled)
                    conn->client_cb(OGS_ERROR, NULL, conn->data);
                connection_remove(conn);
                continue;
            }
            qkd_add_to_multi(client, conn);
        }
    }
}
#endif

void ogs_sbi_client_init(int num_of_sockinfo_pool, int num_of_connection_pool)
{
    int i;

    curl_global_init(CURL_GLOBAL_DEFAULT);

    {
        const char *trace = getenv("OPEN5GS_SBI_TRACE");
        sbi_trace = trace && strcmp(trace, "1") == 0;
        if (sbi_trace)
            ogs_info("[SBI-TRACE] client request tracing enabled");
    }

    ogs_list_init(&ogs_sbi_self()->client_list);
    ogs_pool_init(&client_pool, ogs_app()->pool.nf);

    ogs_pool_init(&sockinfo_pool, num_of_sockinfo_pool);
    ogs_pool_init(&connection_pool, num_of_connection_pool);

    {
        const char *value = getenv("OPEN5GS_SBI_CONN_MAX_AGE_S");
        sbi_conn_max_age_s = 0;
        if (value && value[0]) {
            char *end = NULL;
            long age = strtol(value, &end, 10);
            if (!end || *end || age < 0) {
                ogs_fatal("Invalid OPEN5GS_SBI_CONN_MAX_AGE_S '%s'", value);
                ogs_assert_if_reached();
            }
            sbi_conn_max_age_s = age;
        }
#if !CURL_AT_LEAST_VERSION(7,80,0)
        if (sbi_conn_max_age_s) {
            ogs_fatal("OPEN5GS_SBI_CONN_MAX_AGE_S needs libcurl >= 7.80.0");
            ogs_assert_if_reached();
        }
#endif
        ogs_info("[SBI-TLS] Client connection max age: %ld s (0 = unlimited)",
                sbi_conn_max_age_s);
    }

#ifdef OPEN5GS_QKDN_SBI
    {
        const char *fresh = getenv("OPEN5GS_QKDN_FRESH_PER_REQUEST");
        const char *value;
        char *end = NULL;
        double parsed;

        qkd_reuse_mode = !(fresh && strcmp(fresh, "1") == 0);
        value = getenv("OPEN5GS_QKDN_KEY_MIN_REMAINING_S");
        if (value && value[0]) {
            parsed = strtod(value, &end);
            ogs_assert(end && *end == '\0' && parsed >= 0 && parsed < 3600);
            qkd_min_remaining_s = parsed;
        }
        value = getenv("OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S");
        if (value && value[0]) {
            end = NULL;
            parsed = strtod(value, &end);
            ogs_assert(end && *end == '\0' && parsed > 0 && parsed < 3600);
            qkd_assumed_lifetime_s = parsed;
        }
        if (qkd_reuse_mode)
            ogs_info("[QKDN-PSK] Prefetched key policy: min_remaining_s=%.1f "
                    "assumed_lifetime_s=%.1f order=earliest-expiry-first",
                    qkd_min_remaining_s, qkd_assumed_lifetime_s);
    }
    qkd_ssl_ex_index = SSL_get_ex_new_index(
            0, NULL, NULL, NULL, qkd_ssl_psk_free);
    ogs_assert(qkd_ssl_ex_index >= 0);
    qkd_ctx_conn_index = SSL_CTX_get_ex_new_index(0, NULL, NULL, NULL, NULL);
    ogs_assert(qkd_ctx_conn_index >= 0);

    ogs_thread_mutex_init(&qkd_client_mutex);
    ogs_thread_cond_init(&qkd_client_cond);
    qkd_client_queue = ogs_queue_create(QKD_CLIENT_QUEUE_SIZE);
    ogs_assert(qkd_client_queue);
    ogs_assert(ogs_socketpair(AF_SOCKPAIR, SOCK_STREAM, 0,
                qkd_notify_fd) == OGS_OK);
    ogs_assert(ogs_nonblocking(qkd_notify_fd[0]) == OGS_OK);
    ogs_assert(ogs_nonblocking(qkd_notify_fd[1]) == OGS_OK);
    qkd_notify_poll = ogs_pollset_add(ogs_app()->pollset, OGS_POLLIN,
            qkd_notify_fd[0], qkd_client_completion_handler, NULL);
    ogs_assert(qkd_notify_poll);
    for (i = 0; i < QKD_CLIENT_WORKERS; i++) {
        qkd_client_threads[i] = ogs_thread_create(qkd_client_worker, NULL);
        ogs_assert(qkd_client_threads[i]);
    }
#endif

}
void ogs_sbi_client_final(void)
{
    int i;

    ogs_sbi_client_remove_all();

#ifdef OPEN5GS_QKDN_SBI
    ogs_queue_term(qkd_client_queue);
    for (i = 0; i < QKD_CLIENT_WORKERS; i++) {
        if (qkd_client_threads[i]) {
            ogs_thread_destroy(qkd_client_threads[i]);
            qkd_client_threads[i] = NULL;
        }
    }
    ogs_queue_destroy(qkd_client_queue);
    qkd_client_queue = NULL;
    if (qkd_notify_poll) {
        ogs_pollset_remove(qkd_notify_poll);
        qkd_notify_poll = NULL;
    }
    if (qkd_notify_fd[0] != INVALID_SOCKET) {
        ogs_closesocket(qkd_notify_fd[0]);
        qkd_notify_fd[0] = INVALID_SOCKET;
    }
    if (qkd_notify_fd[1] != INVALID_SOCKET) {
        ogs_closesocket(qkd_notify_fd[1]);
        qkd_notify_fd[1] = INVALID_SOCKET;
    }
    ogs_thread_cond_destroy(&qkd_client_cond);
    ogs_thread_mutex_destroy(&qkd_client_mutex);
#endif

    ogs_pool_final(&client_pool);
    ogs_pool_final(&sockinfo_pool);
    ogs_pool_final(&connection_pool);

    curl_global_cleanup();
}

#ifdef OPEN5GS_QKDN_SBI
void ogs_sbi_client_set_qkd_psk_provider(
        ogs_sbi_qkd_psk_provider_f provider)
{
    const char *profile = getenv("OGS_TLS_PROFILE");

    /* An explicit classical/pqc profile never uses QKDN PSKs, even if
     * QKDN variables are present in the environment. */
    if (provider && profile && !ogs_tls_profile_is_qkd()) {
        ogs_warn("[QKDN-PSK] OGS_TLS_PROFILE=%s: QKDN PSK provider disabled",
                profile);
        return;
    }
    qkd_psk_provider = provider;
    if (provider)
        ogs_info("[QKDN-PSK] SBI client QKDN PSK enabled, mode=%s",
                qkd_reuse_mode ?
                    "connection-reuse" : "fresh-connection-per-request");
}
#endif

ogs_sbi_client_t *ogs_sbi_client_add(
        OpenAPI_uri_scheme_e scheme,
        char *fqdn, uint16_t fqdn_port,
        ogs_sockaddr_t *addr, ogs_sockaddr_t *addr6)
{
    ogs_sbi_client_t *client = NULL;
    CURLM *multi = NULL;

    ogs_assert(scheme);
    ogs_assert(fqdn || addr || addr6);

    ogs_pool_alloc(&client_pool, &client);
    if (!client) {
        ogs_error("No memory in client_pool");
        return NULL;
    }
    memset(client, 0, sizeof(ogs_sbi_client_t));

    client->scheme = scheme;

    client->insecure_skip_verify =
        ogs_sbi_self()->tls.client.insecure_skip_verify;
    if (ogs_sbi_self()->tls.client.cacert)
        client->cacert = ogs_strdup(ogs_sbi_self()->tls.client.cacert);

    if (ogs_sbi_self()->tls.client.private_key)
        client->private_key =
            ogs_strdup(ogs_sbi_self()->tls.client.private_key);
    if (ogs_sbi_self()->tls.client.cert)
        client->cert = ogs_strdup(ogs_sbi_self()->tls.client.cert);
    if (ogs_sbi_self()->tls.client.sslkeylog)
        client->sslkeylog =
            ogs_strdup(ogs_sbi_self()->tls.client.sslkeylog);

    if (ogs_sbi_self()->local_if)
       client->local_if = ogs_strdup(ogs_sbi_self()->local_if);

    ogs_debug("ogs_sbi_client_add [%s]", OpenAPI_uri_scheme_ToString(scheme));
    OGS_OBJECT_REF(client);

    if (fqdn)
        ogs_assert((client->fqdn = ogs_strdup(fqdn)));
    client->fqdn_port = fqdn_port;
    if (addr)
        ogs_assert(OGS_OK == ogs_copyaddrinfo(&client->addr, addr));
    if (addr6)
        ogs_assert(OGS_OK == ogs_copyaddrinfo(&client->addr6, addr6));

    client->t_curl = ogs_timer_add(
            ogs_app()->timer_mgr, multi_timer_expired, client);
    if (!client->t_curl) {
        ogs_error("ogs_timer_add() failed");
        ogs_pool_free(&client_pool, client);
        return NULL;
    }

    multi = client->multi = curl_multi_init();
    ogs_assert(multi);
    curl_multi_setopt(multi, CURLMOPT_SOCKETFUNCTION, sock_cb);
    curl_multi_setopt(multi, CURLMOPT_SOCKETDATA, client);
    curl_multi_setopt(multi, CURLMOPT_TIMERFUNCTION, multi_timer_cb);
    curl_multi_setopt(multi, CURLMOPT_TIMERDATA, client);
#if CURL_AT_LEAST_VERSION(7,67,0)
    curl_multi_setopt(multi, CURLMOPT_MAX_CONCURRENT_STREAMS,
                        ogs_app()->pool.stream);
#endif

    ogs_list_init(&client->connection_list);

    ogs_list_add(&ogs_sbi_self()->client_list, client);

    ogs_debug("CLEINT added with Ref [%d]", client->reference_count);

    return client;
}

void ogs_sbi_client_remove(ogs_sbi_client_t *client)
{
    char buf[OGS_ADDRSTRLEN];

    ogs_assert(client);

    ogs_debug("CLEINT UnRef [%d]", client->reference_count);
    if (client->fqdn)
        ogs_debug("- fqdn [%s:%d]", client->fqdn, client->fqdn_port);
    if (client->resolve)
        ogs_debug("- resolve [%s]", client->resolve);
    if (client->addr)
        ogs_debug("- addr [%s:%d]",
                OGS_ADDR(client->addr, buf), OGS_PORT(client->addr));
    if (client->addr6)
        ogs_debug("- addr6 [%s:%d]",
                OGS_ADDR(client->addr6, buf), OGS_PORT(client->addr6));

    /* ogs_sbi_client_t is always created with reference context */
    if (OGS_OBJECT_IS_REF(client)) {
        OGS_OBJECT_UNREF(client);
        return;
    }

    ogs_debug("CLEINT removed [%d]", client->reference_count);

    ogs_list_remove(&ogs_sbi_self()->client_list, client);

    connection_remove_all(client);

#ifdef OPEN5GS_QKDN_SBI
    /* Prefetch jobs reference this client; wait for them before freeing. */
    ogs_thread_mutex_lock(&qkd_client_mutex);
    while (client->qkd.fetching > 0)
        ogs_thread_cond_wait(&qkd_client_cond, &qkd_client_mutex);
    OPENSSL_cleanse(&client->qkd, sizeof(client->qkd));
    ogs_thread_mutex_unlock(&qkd_client_mutex);
#endif

    ogs_assert(client->t_curl);
    ogs_timer_delete(client->t_curl);
    client->t_curl = NULL;

    ogs_assert(client->multi);
    curl_multi_cleanup(client->multi);

    if (client->cacert)
        ogs_free(client->cacert);
    if (client->private_key)
        ogs_free(client->private_key);
    if (client->cert)
        ogs_free(client->cert);
    if (client->sslkeylog)
        ogs_free(client->sslkeylog);
    if (client->local_if)
        ogs_free(client->local_if);

    if (client->fqdn)
        ogs_free(client->fqdn);
    if (client->resolve)
        ogs_free(client->resolve);

    if (client->addr)
        ogs_freeaddrinfo(client->addr);
    if (client->addr6)
        ogs_freeaddrinfo(client->addr6);

    ogs_pool_free(&client_pool, client);
}

void ogs_sbi_client_remove_all(void)
{
    ogs_sbi_client_t *client = NULL, *next_client = NULL;

    ogs_list_for_each_safe(&ogs_sbi_self()->client_list, next_client, client)
        ogs_sbi_client_remove(client);
}

ogs_sbi_client_t *ogs_sbi_client_find(
        OpenAPI_uri_scheme_e scheme,
        char *fqdn, uint16_t fqdn_port,
        ogs_sockaddr_t *addr, ogs_sockaddr_t *addr6)
{
    ogs_sbi_client_t *client = NULL;

    ogs_assert(scheme);

    ogs_list_for_each(&ogs_sbi_self()->client_list, client) {
        if (client->scheme != scheme)
            continue;

        if (fqdn) {
            if (!client->fqdn)
                continue;
            if (strcmp(client->fqdn, fqdn) != 0)
                continue;

            if (fqdn_port) {
                if (!client->fqdn_port)
                    continue;
                if (client->fqdn_port != fqdn_port)
                    continue;
            }
        }
        if (addr) {
            if (!client->addr)
                continue;
            if (ogs_sockaddr_is_equal(client->addr, addr) == false)
                continue;
        }
        if (addr6) {
            if (!client->addr6)
                continue;
            if (ogs_sockaddr_is_equal(client->addr6, addr6) == false)
                continue;
        }

        break;
    }

    return client;
}

void ogs_sbi_client_stop(ogs_sbi_client_t *client)
{
    connection_t *conn = NULL;

    ogs_assert(client);

    ogs_list_for_each(&client->connection_list, conn) {
#ifdef OPEN5GS_QKDN_SBI
        ogs_thread_mutex_lock(&qkd_client_mutex);
        if (conn->qkd_key_pending || conn->qkd_key_done)
            conn->qkd_cancelled = true;
        ogs_thread_mutex_unlock(&qkd_client_mutex);
        /* A held request must not be started after its callback ran. */
        conn->qkd_waiting = false;
#endif
        ogs_assert(conn->client_cb);
        conn->client_cb(OGS_DONE, NULL, conn->data);
    }
}

void ogs_sbi_client_stop_all(void)
{
    ogs_sbi_client_t *client = NULL;

    ogs_list_for_each(&ogs_sbi_self()->client_list, client)
        ogs_sbi_client_stop(client);
}

#define mycase(code) \
  case code: s = OGS_STRINGIFY(code)

static void mcode_or_die(const char *where, CURLMcode code)
{
    if(CURLM_OK != code) {
        const char *s;
        switch(code) {
            mycase(CURLM_BAD_HANDLE); break;
            mycase(CURLM_BAD_EASY_HANDLE); break;
            mycase(CURLM_OUT_OF_MEMORY); break;
            mycase(CURLM_INTERNAL_ERROR); break;
            mycase(CURLM_UNKNOWN_OPTION); break;
            mycase(CURLM_LAST); break;
            default: s = "CURLM_unknown"; break;
            mycase(CURLM_BAD_SOCKET);
            ogs_error("ERROR: %s returns %s", where, s);
            /* ignore this error */
            return;
        }
        ogs_fatal("ERROR: %s returns %s", where, s);
        ogs_assert_if_reached();
    }
}

static char *add_params_to_uri(CURL *easy, char *uri, ogs_hash_t *params)
{
    ogs_hash_index_t *hi;
    int has_params = 0;
    const char *fp = "?", *np = "&";

    ogs_assert(easy);
    ogs_assert(uri);
    ogs_assert(params);
    ogs_assert(ogs_hash_count(params));

    has_params = (strchr(uri, '?') != NULL);

    for (hi = ogs_hash_first(params); hi; hi = ogs_hash_next(hi)) {
        const char *key = NULL;
        char *key_esc = NULL;
        char *val = NULL;
        char *val_esc = NULL;

        key = ogs_hash_this_key(hi);
        ogs_assert(key);
        val = ogs_hash_this_val(hi);
        ogs_assert(val);

        key_esc = curl_easy_escape(easy, key, 0);
        ogs_assert(key_esc);
        val_esc = curl_easy_escape(easy, val, 0);
        ogs_assert(val_esc);

        if (!has_params) {
            uri = ogs_mstrcatf(uri, "%s%s=%s", fp, key_esc, val_esc);
            ogs_expect(uri);
            has_params = 1;
        } else {
            uri = ogs_mstrcatf(uri, "%s%s=%s", np, key_esc, val_esc);
            ogs_expect(uri);
        }

        curl_free(val_esc);
        curl_free(key_esc);
    }

    return uri;
}

/* Diagnostic callback for completed PQC TLS handshakes */
static void pqc_tls_info_callback(const SSL *ssl, int where, int ret)
{
    const char *group;

    (void)ret;

    if (!(where & SSL_CB_HANDSHAKE_DONE))
        return;

#ifdef OPEN5GS_QKDN_SBI
    {
        int group_id = SSL_get_negotiated_group((SSL *)ssl);
        /* psk_ke negotiates no (EC)DHE group at all. */
        group = group_id ? SSL_group_to_name((SSL *)ssl, group_id) : "none";
    }
#else
    group = SSL_get0_group_name(ssl);
#endif

    {
        const char *peer = SSL_get_servername(ssl, TLSEXT_NAMETYPE_host_name);
        int psk = SSL_session_reused((SSL *)ssl);
        int no_group = group && strcmp(group, "none") == 0;
        const char *kex = psk ? (no_group ? "psk_ke" : "psk_dhe_ke") : "dhe";

        /* PSK=yes: the handshake was authenticated by an external PSK
         * (TLS 1.3 reports it as a resumed session). KEX is the TLS 1.3
         * key exchange mode. Fields are appended after Cipher= so existing
         * parsers of TLS/Group/Cipher still work. */
        ogs_info("[SBI-TLS] Handshake completed: "
                 "TLS=%s, Group=%s, Cipher=%s, PSK=%s, Peer=%s, KEX=%s",
                 SSL_get_version(ssl),
                 group ? group : "unknown",
                 SSL_get_cipher_name(ssl),
                 psk ? "yes" : "no",
                 peer ? peer : "unknown", kex);
        if (psk && !no_group && ogs_tls_profile_psk_ke_only())
            ogs_error("[QKDN-PSK] OGS_TLS_PROFILE=qkd expects psk_ke but "
                    "%s negotiated group %s", peer ? peer : "peer",
                    group ? group : "unknown");
    }

#ifdef OPEN5GS_QKDN_SBI
    {
        SSL_CTX *ctx = SSL_get_SSL_CTX(ssl);
        connection_t *conn = ctx ?
            SSL_CTX_get_ex_data(ctx, qkd_ctx_conn_index) : NULL;

        /* Fresh mode: wipe the per-request key once it has been used. */
        if (conn && conn->qkd_key_success) {
            OPENSSL_cleanse(conn->qkd_key, sizeof(conn->qkd_key));
            OPENSSL_cleanse(conn->qkd_identity, sizeof(conn->qkd_identity));
            conn->qkd_key_success = false;
        }
        /* The request that opened this connection may finish before the
         * connection is closed; never keep its pointer past the handshake. */
        if (ctx && conn)
            SSL_CTX_set_ex_data(ctx, qkd_ctx_conn_index, NULL);

        /* Reuse mode: wipe the connection key once the handshake is done. */
        if (qkd_ssl_ex_index >= 0 &&
                SSL_get_ex_data(ssl, qkd_ssl_ex_index)) {
            qkd_ssl_psk_free(NULL, SSL_get_ex_data(ssl, qkd_ssl_ex_index),
                    NULL, 0, 0, NULL);
            SSL_set_ex_data((SSL *)ssl, qkd_ssl_ex_index, NULL);
        }
    }
#endif
}

/* User-defined SSL_CTX callback function */
static CURLcode sslctx_callback(CURL *curl, void *sslctx, void *userdata)
{
    SSL_CTX *ctx = (SSL_CTX *)sslctx;
    connection_t *conn = userdata;
    ogs_sbi_client_t *client = conn ? conn->client : NULL;
    const char *groups = NULL, *signatures = NULL;

    ogs_assert(ctx);
    ogs_assert(client);

    if (!ogs_tls_profile(&groups, &signatures)) {
        ogs_error("Invalid OGS_TLS_PROFILE: "
                "expected classical, pqc, qkd or pqc-qkd");
        return CURLE_SSL_CONNECT_ERROR;
    }
    if (SSL_CTX_set_ciphersuites(ctx, "TLS_AES_256_GCM_SHA384") != 1) {
        ogs_error("Failed to configure TLS 1.3 cipher suite");
        return CURLE_SSL_CONNECT_ERROR;
    }
    if (groups && SSL_CTX_set1_groups_list(ctx, groups) != 1) {
        ogs_error("Failed to configure TLS group '%s': %s", groups,
                  ERR_error_string(ERR_get_error(), NULL));
        return CURLE_SSL_CONNECT_ERROR;
    }

    if (signatures && SSL_CTX_set1_sigalgs_list(ctx, signatures) != 1) {
        ogs_error("Failed to configure TLS signature algorithms '%s': %s",
                  signatures, ERR_error_string(ERR_get_error(), NULL));
        return CURLE_SSL_CONNECT_ERROR;
    }

    SSL_CTX_set_info_callback(ctx, pqc_tls_info_callback);

#ifdef OPEN5GS_QKDN_SBI
    if (conn->qkd_target) {
        /* PSK only: a certificate-based fallback is refused. */
        SSL_CTX_set_verify(ctx, SSL_VERIFY_PEER, qkd_reject_certificate_cb);
        /* QKD-only profile: offer psk_ke (the server prefers it). */
        if (ogs_tls_profile_psk_ke_only())
            SSL_CTX_set_options(ctx, SSL_OP_ALLOW_NO_DHE_KEX);

        if (qkd_reuse_mode) {
            /* Every connection of this client takes keys from client->qkd;
             * the client outlives the connections in its multi handle. */
            SSL_CTX_set_psk_use_session_callback(
                    ctx, qkd_tls_client_reuse_callback);
            SSL_CTX_set_app_data(ctx, client);
            return CURLE_OK;
        }
        if (conn->qkd_key_success) {
            SSL_CTX_set_psk_use_session_callback(
                    ctx, qkd_tls_client_callback);
            /* This SSL_CTX belongs to this one curl easy handle. */
            SSL_CTX_set_ex_data(ctx, qkd_ctx_conn_index, conn);
            return CURLE_OK;
        }
        ogs_error("[QKDN-PSK] No QKD key for fresh SBI connection");
        return CURLE_SSL_CONNECT_ERROR;
    }
#endif

    if (client->sslkeylog) {
        SSL_CTX_set_app_data(ctx, client->sslkeylog);
        SSL_CTX_set_keylog_callback(ctx, ogs_sbi_keylog_callback);
    }

    return CURLE_OK;
//    SSL_CTX *ctx = (SSL_CTX *)sslctx;
//    ogs_sbi_client_t *client = userdata;
//
//    ogs_assert(ctx);
//    ogs_assert(userdata);
//
//    /* Ensure app data is set for SSL objects */
//    SSL_CTX_set_app_data(ctx, client->sslkeylog);

//#if OPENSSL_VERSION_NUMBER >= 0x10101000L
//    /* Set the SSL Key Log callback */
//    SSL_CTX_set_keylog_callback(ctx, ogs_sbi_keylog_callback);
//#endif
//
//    return CURLE_OK;
}


static connection_t *connection_add(
        ogs_sbi_client_t *client, ogs_sbi_client_cb_f client_cb,
        ogs_sbi_request_t *request, void *data)
{
    ogs_hash_index_t *hi;
    int i;
    connection_t *conn = NULL;
    CURLMcode rc;

    ogs_assert(client);
    ogs_assert(client_cb);
    ogs_assert(request);
    ogs_assert(request->h.method);

    ogs_pool_alloc(&connection_pool, &conn);
    if (!conn) {
        ogs_error("ogs_pool_alloc() failed");
        return NULL;
    }
    memset(conn, 0, sizeof(connection_t));

    conn->client = client;
    conn->client_cb = client_cb;
    conn->data = data;
    conn->start_time = ogs_get_monotonic_time();

    conn->method = ogs_strdup(request->h.method);
    if (!conn->method) {
        ogs_error("conn->method is NULL");
        connection_free(conn);
        return NULL;
    }

    conn->num_of_header = ogs_hash_count(request->http.headers);
    if (conn->num_of_header) {
        conn->headers = ogs_calloc(conn->num_of_header, sizeof(char *));
        if (!conn->headers) {
            ogs_error("conn->headers is NULL");
            connection_free(conn);
            return NULL;
        }
        for (hi = ogs_hash_first(request->http.headers), i = 0;
                hi && i < conn->num_of_header; hi = ogs_hash_next(hi), i++) {
            const char *key = ogs_hash_this_key(hi);
            char *val = ogs_hash_this_val(hi);

            conn->headers[i] = ogs_msprintf("%s: %s", key, val);
            if (!conn->headers[i]) {
                ogs_error("conn->headers[i=%d] is NULL", i);
                connection_free(conn);
                return NULL;
            }
            conn->header_list = curl_slist_append(
                    conn->header_list, conn->headers[i]);
        }
    }

    conn->timer = ogs_timer_add(
            ogs_app()->timer_mgr, connection_timer_expired, conn);
    if (!conn->timer) {
        ogs_error("conn->timer is NULL");
        connection_free(conn);
        return NULL;
    }

    /* If http response is not received within deadline,
     * Open5GS will discard this request. */
    ogs_timer_start(conn->timer,
            ogs_local_conf()->time.message.sbi.connection_deadline);

    conn->easy = curl_easy_init();
    if (!conn->easy) {
        ogs_error("conn->easy is NULL");
        connection_free(conn);
        return NULL;
    }

    if (ogs_hash_count(request->http.params)) {
        char *uri = add_params_to_uri(conn->easy,
                            request->h.uri, request->http.params);
        if (!uri) {
            ogs_error("add_params_to_uri() failed");
            connection_free(conn);
            return NULL;
        }

        request->h.uri = uri;
    }

    curl_easy_setopt(conn->easy, CURLOPT_BUFFERSIZE, OGS_MAX_SDU_LEN);

    /* HTTPS certificate-related settings */
    if (client->scheme == OpenAPI_uri_scheme_https) {
        CURLcode rc_ssl;

#define CHECK_TLS_OPTION(option, value) do {                         \
    rc_ssl = curl_easy_setopt(conn->easy, option, value);            \
    if (rc_ssl != CURLE_OK) {                                        \
        ogs_error("TLS configuration failed: %s: %s",                \
                #option, curl_easy_strerror(rc_ssl));                \
        connection_free(conn);                                      \
        return NULL;                                                \
    }                                                               \
} while (0)

        /* Enforce TLS 1.3 only */
        CHECK_TLS_OPTION(
                CURLOPT_SSLVERSION,
                CURL_SSLVERSION_TLSv1_3 |
                CURL_SSLVERSION_MAX_TLSv1_3);

        /* Enforce certificate and hostname verification */
        CHECK_TLS_OPTION(CURLOPT_SSL_VERIFYPEER, 1L);
        CHECK_TLS_OPTION(CURLOPT_SSL_VERIFYHOST, 2L);

        /* Require an explicitly configured CA certificate */
        if (!client->cacert || !client->cacert[0]) {
            ogs_error("TLS CA certificate is not configured");
            connection_free(conn);
            return NULL;
        }

        CHECK_TLS_OPTION(CURLOPT_CAINFO, client->cacert);

        /* Configure client credentials if provided */
        if (client->private_key && client->cert) {
            CHECK_TLS_OPTION(CURLOPT_SSLKEY, client->private_key);
            CHECK_TLS_OPTION(CURLOPT_SSLCERT, client->cert);
        }

        /* Enforce PQC TLS settings through the OpenSSL callback */
        CHECK_TLS_OPTION(CURLOPT_SSL_CTX_FUNCTION, sslctx_callback);
        CHECK_TLS_OPTION(CURLOPT_SSL_CTX_DATA, conn);

        /* Same connection policy for every TLS profile: wait for an
         * HTTP/2 connection being set up instead of opening a parallel one,
         * and stop reusing a connection once it is older than the limit. */
        CHECK_TLS_OPTION(CURLOPT_PIPEWAIT, 1L);
#if CURL_AT_LEAST_VERSION(7,80,0)
        if (sbi_conn_max_age_s > 0)
            CHECK_TLS_OPTION(CURLOPT_MAXLIFETIME_CONN, sbi_conn_max_age_s);
#endif

#undef CHECK_TLS_OPTION
    }

    /* Configure HTTP Method */
    if (strcmp(request->h.method, OGS_SBI_HTTP_METHOD_PUT) == 0 ||
        strcmp(request->h.method, OGS_SBI_HTTP_METHOD_PATCH) == 0 ||
        strcmp(request->h.method, OGS_SBI_HTTP_METHOD_DELETE) == 0 ||
        strcmp(request->h.method, OGS_SBI_HTTP_METHOD_POST) == 0) {

        curl_easy_setopt(conn->easy,
                CURLOPT_CUSTOMREQUEST, request->h.method);
        if (request->http.content) {
            conn->content = ogs_memdup(
                    request->http.content, request->http.content_length);
            if (!conn->content) {
                ogs_error("conn->content is NULL");
                connection_free(conn);
                return NULL;
            }
            curl_easy_setopt(conn->easy,
                    CURLOPT_POSTFIELDS, conn->content);
            curl_easy_setopt(conn->easy,
                CURLOPT_POSTFIELDSIZE, request->http.content_length);
#if 1 /* Disable HTTP/1.1 100 Continue : Use "Expect:" in libcurl */
            conn->header_list = curl_slist_append(
                    conn->header_list, "Expect:");
#else
            curl_easy_setopt(conn->easy, CURLOPT_EXPECT_100_TIMEOUT_MS, 0L);
#endif
            ogs_debug("SENDING...[%d]", (int)request->http.content_length);
            if (request->http.content_length)
                ogs_debug("%s", request->http.content);
        }
    }

    curl_easy_setopt(conn->easy, CURLOPT_HTTPHEADER, conn->header_list);

#if 1 /* Use HTTP2 */
    curl_easy_setopt(conn->easy,
            CURLOPT_HTTP_VERSION, CURL_HTTP_VERSION_2_PRIOR_KNOWLEDGE);
#endif

    ogs_list_add(&client->connection_list, conn);

    curl_easy_setopt(conn->easy, CURLOPT_URL, request->h.uri);

    if (client->resolve) {
        conn->resolve_list = curl_slist_append(NULL, client->resolve);
        curl_easy_setopt(conn->easy, CURLOPT_RESOLVE, conn->resolve_list);
    }

    if (client->local_if) {
        curl_easy_setopt(conn->easy, CURLOPT_INTERFACE, client->local_if);
    }

    curl_easy_setopt(conn->easy, CURLOPT_PRIVATE, conn);
    curl_easy_setopt(conn->easy, CURLOPT_WRITEFUNCTION, write_cb);
    curl_easy_setopt(conn->easy, CURLOPT_WRITEDATA, conn);
    curl_easy_setopt(conn->easy, CURLOPT_HEADERFUNCTION, header_cb);
    curl_easy_setopt(conn->easy, CURLOPT_HEADERDATA, conn);
    curl_easy_setopt(conn->easy, CURLOPT_ERRORBUFFER, conn->error);

    ogs_assert(client->multi);
#ifdef OPEN5GS_QKDN_SBI
    {
        char peer_sae[65];
        const char *legacy_target = getenv("AMF_QKDN_PSK_TARGET");
        bool mapped_target = client->fqdn &&
                ogs_sbi_qkd_peer_for_target(client->fqdn, peer_sae,
                    sizeof(peer_sae)) == OGS_OK;
        bool legacy_amf_target = client->fqdn && legacy_target &&
                getenv("AMF_QKDN_ENC_KEYS_URL") &&
                strcmp(client->fqdn, legacy_target) == 0;
        if (client->scheme == OpenAPI_uri_scheme_https && qkd_psk_provider &&
                (mapped_target || legacy_amf_target)) {
            CURLcode qkd_rc = CURLE_OK;

            conn->qkd_target = true;
            if (!qkd_reuse_mode) {
                qkd_rc = curl_easy_setopt(
                        conn->easy, CURLOPT_FRESH_CONNECT, 1L);
                if (qkd_rc == CURLE_OK)
                    qkd_rc = curl_easy_setopt(
                            conn->easy, CURLOPT_FORBID_REUSE, 1L);
            }
            /* No TLS session resumption: every new connection must use a
             * new QKDN key. */
            if (qkd_rc == CURLE_OK)
                qkd_rc = curl_easy_setopt(
                        conn->easy, CURLOPT_SSL_SESSIONID_CACHE, 0L);
            /* A TLS 1.3 external-PSK handshake has no X.509 peer
             * certificate. The QKD PSK authenticates this SBI peer. */
            if (qkd_rc == CURLE_OK)
                qkd_rc = curl_easy_setopt(
                        conn->easy, CURLOPT_SSL_VERIFYPEER, 0L);
            if (qkd_rc == CURLE_OK)
                qkd_rc = curl_easy_setopt(
                        conn->easy, CURLOPT_SSL_VERIFYHOST, 0L);
            if (qkd_rc != CURLE_OK) {
                OPENSSL_cleanse(peer_sae, sizeof(peer_sae));
                ogs_error("Could not isolate QKD SBI TLS connection: %s",
                        curl_easy_strerror(qkd_rc));
                ogs_list_remove(&client->connection_list, conn);
                connection_free(conn);
                return NULL;
            }
            OPENSSL_cleanse(peer_sae, sizeof(peer_sae));

            if (qkd_reuse_mode) {
                int ready;

                /* Hold the request only while this peer has no prefetched
                 * key (first use, or keys just consumed). Requests that
                 * reuse a live connection need no key at all. */
                ogs_thread_mutex_lock(&qkd_client_mutex);
                qkd_client_purge_locked(client);
                ready = client->qkd.slots.ready;
                qkd_client_refill_locked(client);
                ogs_thread_mutex_unlock(&qkd_client_mutex);
                if (ready == 0) {
                    conn->qkd_waiting = true;
                    return conn;
                }
                rc = curl_multi_add_handle(client->multi, conn->easy);
                mcode_or_die("connection_add: curl_multi_add_handle", rc);
                conn->in_multi = true;
                return conn;
            }

            conn->qkd_key_pending = true;
            {
                qkd_job_t *job = calloc(1, sizeof(*job));
                if (job) {
                    job->conn = conn;
                    rc = ogs_queue_trypush(qkd_client_queue, job);
                    if (rc != OGS_OK)
                        free(job);
                } else {
                    rc = OGS_ERROR;
                }
            }
            if (rc != OGS_OK) {
                char notify = 1;

                /* Queue saturation is an asynchronous SBI request failure,
                 * not a connection-construction failure. Keep the connection
                 * in the client list so the normal completion callback can
                 * report OGS_ERROR instead of making callers assert(). */
                ogs_thread_mutex_lock(&qkd_client_mutex);
                conn->qkd_key_pending = false;
                conn->qkd_key_done = true;
                conn->qkd_key_success = false;
                ogs_thread_mutex_unlock(&qkd_client_mutex);
                ogs_warn(
                    "QKDN key worker queue is full; failing SBI request asynchronously");
                (void)ogs_send(qkd_notify_fd[1], &notify, sizeof(notify), 0);
                return conn;
            }
            return conn;
        }
    }
#endif
    rc = curl_multi_add_handle(client->multi, conn->easy);
    mcode_or_die("connection_add: curl_multi_add_handle", rc);
    conn->in_multi = true;

    return conn;
}

static void connection_remove(connection_t *conn)
{
    ogs_sbi_client_t *client = NULL;

    ogs_assert(conn);
    client = conn->client;
    ogs_assert(client);

#ifdef OPEN5GS_QKDN_SBI
    ogs_thread_mutex_lock(&qkd_client_mutex);
    while (conn->qkd_key_pending)
        ogs_thread_cond_wait(&qkd_client_cond, &qkd_client_mutex);
    ogs_thread_mutex_unlock(&qkd_client_mutex);
#endif

    ogs_list_remove(&client->connection_list, conn);

    ogs_assert(client->multi);
    if (conn->in_multi)
        curl_multi_remove_handle(client->multi, conn->easy);

    connection_free(conn);
}

static void connection_free(connection_t *conn)
{
    int i;

    ogs_assert(conn);

    if (conn->content)
        ogs_free(conn->content);

    if (conn->location)
        ogs_free(conn->location);
    if (conn->producer_id)
        ogs_free(conn->producer_id);

    if (conn->memory)
        ogs_free(conn->memory);

#ifdef OPEN5GS_QKDN_SBI
    OPENSSL_cleanse(conn->qkd_key, sizeof(conn->qkd_key));
    OPENSSL_cleanse(conn->qkd_identity, sizeof(conn->qkd_identity));
#endif

    if (conn->easy)
        curl_easy_cleanup(conn->easy);

    if (conn->timer)
        ogs_timer_delete(conn->timer);

    if (conn->num_of_header) {
        for (i = 0; i < conn->num_of_header; i++)
            if (conn->headers[i])
                ogs_free(conn->headers[i]);
        ogs_free(conn->headers);
    }
    curl_slist_free_all(conn->header_list);

    curl_slist_free_all(conn->resolve_list);

    if (conn->method)
        ogs_free(conn->method);

    ogs_pool_free(&connection_pool, conn);
}

static void connection_remove_all(ogs_sbi_client_t *client)
{
    connection_t *conn = NULL, *next_conn = NULL;

    ogs_assert(client);

    ogs_list_for_each_safe(&client->connection_list, next_conn, conn)
        connection_remove(conn);
}

static void connection_timer_expired(void *data)
{
    connection_t *conn = NULL;
    CURLcode res;
    char *effective_url = NULL;

    conn = data;
    ogs_assert(conn);

#ifdef OPEN5GS_QKDN_SBI
    ogs_thread_mutex_lock(&qkd_client_mutex);
    if (conn->qkd_key_pending) {
        conn->qkd_cancelled = true;
        ogs_thread_mutex_unlock(&qkd_client_mutex);
        ogs_assert(conn->client_cb);
        conn->client_cb(OGS_TIMEUP, NULL, conn->data);
        return;
    }
    ogs_thread_mutex_unlock(&qkd_client_mutex);
#endif

    ogs_error("Connection timer expired [METHOD:%s]", conn->method);

    res = curl_easy_getinfo(conn->easy, CURLINFO_EFFECTIVE_URL, &effective_url);
    if ((res == CURLE_OK) && effective_url)
        ogs_error("Effective URL: %s", effective_url);
    else
        ogs_error("curl_easy_getinfo() failed [%s]", curl_easy_strerror(res));
    /* Error path only: where the request was when it timed out.
     * in_multi=0 means it never reached libcurl (e.g. QKD key wait);
     * local_port=0/-1 means no connection was bound yet. */
    ogs_error("Connection timer state: elapsed_ms=%.1f in_multi=%d "
            "qkd_waiting=%d local_port=%ld new_connections=%ld",
            sbi_elapsed_ms(conn->start_time), conn->in_multi ? 1 : 0,
#ifdef OPEN5GS_QKDN_SBI
            conn->qkd_waiting ? 1 : 0,
#else
            0,
#endif
            sbi_easy_info_long(conn->easy, CURLINFO_LOCAL_PORT),
            sbi_easy_info_long(conn->easy, CURLINFO_NUM_CONNECTS));

    ogs_assert(conn->client_cb);
    conn->client_cb(OGS_TIMEUP, NULL, conn->data);

    connection_remove(conn);
}

/* Returns the number of transfers completed in this call. */
static int check_multi_info(ogs_sbi_client_t *client)
{
    CURLM *multi = NULL;
    CURLMsg *resource;
    int pending;
    CURL *easy = NULL;
    CURLcode res;
    connection_t *conn = NULL;
    ogs_sbi_response_t *response = NULL;
    int completed = 0;

    ogs_assert(client);
    multi = client->multi;
    ogs_assert(multi);

    while ((resource = curl_multi_info_read(multi, &pending))) {
        char *url;
        char *content_type = NULL;
        long res_status;
        ogs_assert(resource);

        switch (resource->msg) {
        case CURLMSG_DONE:
            easy = resource->easy_handle;
            ogs_assert(easy);
            completed++;

            curl_easy_getinfo(easy, CURLINFO_PRIVATE, &conn);
            ogs_assert(conn);

            curl_easy_getinfo(easy, CURLINFO_EFFECTIVE_URL, &url);
            curl_easy_getinfo(easy, CURLINFO_RESPONSE_CODE, &res_status);
            curl_easy_getinfo(easy, CURLINFO_CONTENT_TYPE, &content_type);

            res = resource->data.result;
            if (res == CURLE_OK) {
                ogs_log_level_e level = OGS_LOG_DEBUG;

                response = ogs_sbi_response_new();
                ogs_assert(response);

                response->status = res_status;

                ogs_assert(conn->method);
                response->h.method = ogs_strdup(conn->method);
                ogs_assert(response->h.method);

                /* remove https://localhost:8000 */
                response->h.uri = ogs_strdup(url);
                ogs_assert(response->h.uri);

                if (content_type)
                    ogs_sbi_header_set(response->http.headers,
                            OGS_SBI_CONTENT_TYPE, content_type);
                if (conn->location)
                    ogs_sbi_header_set(response->http.headers,
                            OGS_SBI_LOCATION, conn->location);
                if (conn->producer_id)
                    ogs_sbi_header_set(response->http.headers,
                            OGS_SBI_CUSTOM_PRODUCER_ID, conn->producer_id);

                if (conn->memory_overflow == true)
                    level = OGS_LOG_ERROR;

                ogs_log_message(level, 0, "[%d:%s] %s",
                        response->status, response->h.method, response->h.uri);

                if (conn->memory) {
                    response->http.content =
                        ogs_memdup(conn->memory, conn->size + 1);
                    ogs_assert(response->http.content);
                    response->http.content_length = conn->size;
                    ogs_assert(response->http.content_length);
                }

                ogs_log_message(level, 0, "RECEIVED[%d]",
                        (int)response->http.content_length);
                if (response->http.content_length && response->http.content)
                    ogs_log_message(level, 0, "%s", response->http.content);

                if (conn->memory_overflow == true) {
                    ogs_sbi_response_free(response);
                    connection_remove(conn);
                    break;
                }

            } else
                ogs_warn("%s (%d): %s", curl_easy_strerror(res), res, conn->error);

            if (sbi_trace)
                ogs_info("[SBI-TRACE] client done conn=%p method=%s status=%ld "
                        "curl=%d elapsed_ms=%.1f local_port=%ld "
                        "new_connections=%ld uri=%s", (void *)conn,
                        conn->method, res_status, (int)res,
                        sbi_elapsed_ms(conn->start_time),
                        sbi_easy_info_long(easy, CURLINFO_LOCAL_PORT),
                        sbi_easy_info_long(easy, CURLINFO_NUM_CONNECTS),
                        url ? url : "-");

            if (sbi_elapsed_ms(conn->start_time) >= SBI_SLOW_RESPONSE_MS)
                ogs_warn("SBI slow response: elapsed_ms=%.1f method=%s "
                        "status=%ld curl=%d local_port=%ld uri=%s",
                        sbi_elapsed_ms(conn->start_time), conn->method,
                        res_status, (int)res,
                        sbi_easy_info_long(easy, CURLINFO_LOCAL_PORT),
                        url ? url : "-");

            ogs_assert(conn->client_cb);
            if (res == CURLE_OK)
                conn->client_cb(OGS_OK, response, conn->data);
            else
                conn->client_cb(OGS_ERROR, NULL, conn->data);

            connection_remove(conn);
            break;
        default:
            ogs_error("Unknown CURL resource[%d]", resource->msg);
            break;
        }
    }

    return completed;
}

/*
 * Work around a libcurl event-API stall (reproduced with libcurl 8.16.0 and
 * 8.23.0, see docs/QKD-PERFORMANCE-INTEGRATION.md 3.1.3):
 *
 * OpenSSL read-ahead can pull the TLS records of several HTTP/2 responses
 * into its buffer at once. When libcurl runs only the transfer whose own
 * response comes first (e.g. in a timer-driven pass), that transfer stops
 * reading once its stream is closed, and the records of the other streams
 * stay inside OpenSSL. The socket is then empty, so epoll never reports it
 * again, and the other transfer waits until some later request on the same
 * connection makes libcurl read again (observed: 8975 ms, otherwise a
 * client timeout).
 *
 * After every libcurl pass, if a connection of this client still holds
 * buffered TLS input, run this client's input sockets once more. A kick
 * that finds only a partial record is harmless: libcurl reads, gets
 * EAGAIN, and the rest of the record raises a normal socket event.
 */
#define SBI_BUFFERED_INPUT_MAX_PASSES 2
#define SBI_BUFFERED_INPUT_MAX_FDS 16

static uint64_t sbi_buffered_input_releases;

static bool client_has_buffered_tls_input(ogs_sbi_client_t *client)
{
    connection_t *conn = NULL;

    ogs_list_for_each(&client->connection_list, conn) {
        struct curl_tlssessioninfo *info = NULL;

        if (!conn->in_multi || !conn->easy)
            continue;
        if (curl_easy_getinfo(conn->easy, CURLINFO_TLS_SSL_PTR, &info) !=
                CURLE_OK || !info)
            continue;
        if (info->backend != CURLSSLBACKEND_OPENSSL || !info->internals)
            continue;
        if (SSL_has_pending((SSL *)info->internals))
            return true;
    }
    return false;
}

static void client_run_buffered_input(ogs_sbi_client_t *client)
{
    int pass;

    for (pass = 0; pass < SBI_BUFFERED_INPUT_MAX_PASSES; pass++) {
        /* libcurl 8.16.0 does not report the connection socket of a
         * transfer (CURLINFO_ACTIVESOCKET is CURL_SOCKET_BAD), so every
         * input socket of this client is run; there are only a few. */
        curl_socket_t fds[SBI_BUFFERED_INPUT_MAX_FDS];
        sockinfo_t *sockinfo = NULL;
        int n = 0, i, released;

        if (!client_has_buffered_tls_input(client))
            return;

        ogs_list_for_each(&sockinfo_list, sockinfo) {
            if (sockinfo->client == client &&
                (sockinfo->action & CURL_POLL_IN) &&
                n < SBI_BUFFERED_INPUT_MAX_FDS)
                fds[n++] = sockinfo->sockfd;
        }
        if (n == 0)
            return;

        for (i = 0; i < n; i++) {
            CURLMcode rc = curl_multi_socket_action(client->multi, fds[i],
                    CURL_CSELECT_IN, &client->still_running);
            mcode_or_die("client_run_buffered_input: "
                    "curl_multi_socket_action", rc);
        }

        released = check_multi_info(client);
        if (released == 0)
            return;             /* partial record: wait for the socket */

        sbi_buffered_input_releases++;
        ogs_warn("SBI buffered TLS input without socket event: re-ran %d "
                "socket(s), completed %d request(s) [count=%llu]", n,
                released, (unsigned long long)sbi_buffered_input_releases);
    }
}

bool ogs_sbi_client_send_request(
        ogs_sbi_client_t *client, ogs_sbi_client_cb_f client_cb,
        ogs_sbi_request_t *request, void *data)
{
    connection_t *conn = NULL;

    ogs_assert(client);
    ogs_assert(request);
    if (request->h.uri == NULL) {
        request->h.uri = ogs_sbi_client_uri(client, &request->h);
        ogs_assert(request->h.method);
        ogs_assert(request->h.uri);
    }
    ogs_debug("[%s] %s", request->h.method, request->h.uri);

    conn = connection_add(client, client_cb, request, data);
    if (!conn) {
        ogs_error("connection_add() failed");
        return false;
    }
    if (sbi_trace)
        ogs_info("[SBI-TRACE] client send conn=%p method=%s in_multi=%d uri=%s",
                (void *)conn, request->h.method, conn->in_multi ? 1 : 0,
                request->h.uri);

    return true;
}

bool ogs_sbi_client_send_via_scp_or_sepp(
        ogs_sbi_client_t *client, ogs_sbi_client_cb_f client_cb,
        ogs_sbi_request_t *request, void *data)
{
    bool rc;

    ogs_assert(request);
    ogs_assert(client);

    if (request->h.uri) {
        /*
         * In case of the communication using SCP or SEPP,
         * If the full URI is already defined,
         * change full URI to SCP or SEPP as below.
         *
         * OLD: http://127.0.0.5:7777/nnrf-nfm/v1/nf-status-notify
         * SCP: https://scp.open5gs.org/nnrf-nfm/v1/nf-status-notify
         * SEPP: https://sepp.open5gs.org/nnrf-nfm/v1/nf-status-notify
         */
        char *apiroot = NULL;
        char *path = NULL;
        char *old = NULL;

        old = request->h.uri;

        apiroot = ogs_sbi_client_apiroot(client);
        ogs_assert(apiroot);

        rc = ogs_sbi_getpath_from_uri(&path, request->h.uri);
        ogs_assert(path);

        request->h.uri = ogs_msprintf("%s/%s", apiroot, path);
        ogs_assert(request->h.method);
        ogs_assert(request->h.uri);
        ogs_debug("[%s] %s", request->h.method, request->h.uri);

        ogs_free(apiroot);
        ogs_free(path);
        ogs_free(old);
    }

    rc = ogs_sbi_client_send_request(client, client_cb, request, data);
    ogs_expect(rc == true);

    return rc;
}

static size_t write_cb(void *contents, size_t size, size_t nmemb, void *data)
{
    size_t realsize = 0;
    connection_t *conn = NULL;
    char *ptr = NULL;

    conn = data;
    ogs_assert(conn);

    realsize = size * nmemb;
    ptr = ogs_realloc(conn->memory, conn->size + realsize + 1);
    if(!ptr) {
        conn->memory_overflow = true;

        ogs_error("Overflow : conn->size[%d], realsize[%d]",
                    (int)conn->size, (int)realsize);
        ogs_log_hexdump(OGS_LOG_ERROR, contents, realsize);

        return 0;
    }

    conn->memory = ptr;
    memcpy(&(conn->memory[conn->size]), contents, realsize);
    conn->size += realsize;
    conn->memory[conn->size] = 0;

    return realsize;
}

static size_t header_cb(void *ptr, size_t size, size_t nmemb, void *data)
{
    connection_t *conn = NULL;

    conn = data;
    ogs_assert(conn);

    if (ogs_strncasecmp(ptr, OGS_SBI_LOCATION, strlen(OGS_SBI_LOCATION)) == 0) {
    /* ptr : "Location: http://xxx/xxx/xxx\r\n"
       We need to truncate "Location" + ": " + "\r\n" in 'ptr' string */
        int len = strlen(ptr) - strlen(OGS_SBI_LOCATION) - 2 - 2;
        if (len) {
            /* Only copy http://xxx/xxx/xxx" from 'ptr' string */
            conn->location = ogs_memdup(
                    (char *)ptr + strlen(OGS_SBI_LOCATION) + 2,
                    len+1);
            ogs_assert(conn->location);
            conn->location[len] = 0;
        }
    } else if (ogs_strncasecmp(ptr,
                OGS_SBI_CUSTOM_PRODUCER_ID,
                strlen(OGS_SBI_CUSTOM_PRODUCER_ID)) == 0) {
    /* ptr : "3gpp-Sbi-Producer-Id: 0cb58eca-4e84-41ed-aa10-9f892634b770\r\n"
       We need to truncate "3gpp-Sbi-Producer-Id" + ": " + "\r\n"
       in 'ptr' string */
        int len = strlen(ptr) - strlen(OGS_SBI_CUSTOM_PRODUCER_ID) - 2 - 2;
        if (len) {
            /* Only copy  0cb58eca-4e84-41ed-aa10-9f892634b770from 'ptr' string */
            conn->producer_id = ogs_memdup(
                    (char *)ptr + strlen(OGS_SBI_CUSTOM_PRODUCER_ID) + 2,
                    len+1);
            ogs_assert(conn->producer_id);
            conn->producer_id[len] = 0;
        }
    }

    return (nmemb*size);
}

static void event_cb(short when, ogs_socket_t fd, void *data)
{
    sockinfo_t *sockinfo = NULL;
    ogs_sbi_client_t *client = NULL;
    CURLM *multi = NULL;

    CURLMcode rc;
    int action = ((when & OGS_POLLIN) ? CURL_CSELECT_IN : 0) |
                    ((when & OGS_POLLOUT) ? CURL_CSELECT_OUT : 0);

    sockinfo = data;
    ogs_assert(sockinfo);
    client = sockinfo->client;
    ogs_assert(client);
    multi = client->multi;
    ogs_assert(multi);

    rc = curl_multi_socket_action(multi, fd, action, &client->still_running);
    mcode_or_die("event_cb: curl_multi_socket_action", rc);

    check_multi_info(client);
    client_run_buffered_input(client);
    if (client->still_running <= 0) {
        ogs_timer_t *timer;

        timer = client->t_curl;
        if (timer)
            ogs_timer_stop(timer);
    }
}

/* Assign information to a sockinfo_t structure */
static void sock_set(sockinfo_t *sockinfo, curl_socket_t s,
        CURL *e, int act, ogs_sbi_client_t *client)
{
    int kind = ((act & CURL_POLL_IN) ? OGS_POLLIN : 0) |
                ((act & CURL_POLL_OUT) ? OGS_POLLOUT : 0);

    if (sockinfo->sockfd)
        ogs_pollset_remove(sockinfo->poll);

    sockinfo->sockfd = s;
    sockinfo->action = act;
    sockinfo->easy = e;

    sockinfo->poll = ogs_pollset_add(
            ogs_app()->pollset, kind, s, event_cb, sockinfo);
    ogs_assert(sockinfo->poll);
}

/* Initialize a new sockinfo_t structure */
static void sock_new(curl_socket_t s,
        CURL *easy, int action, ogs_sbi_client_t *client)
{
    sockinfo_t *sockinfo = NULL;
    CURLM *multi = NULL;

    ogs_assert(client);
    multi = client->multi;
    ogs_assert(multi);

    ogs_pool_alloc(&sockinfo_pool, &sockinfo);
    ogs_assert(sockinfo);
    memset(sockinfo, 0, sizeof(sockinfo_t));

    sockinfo->client = client;
    ogs_list_add(&sockinfo_list, sockinfo);
    sock_set(sockinfo, s, easy, action, client);
    curl_multi_assign(multi, s, sockinfo);
}

/* Clean up the sockinfo_t structure */
static void sock_free(sockinfo_t *sockinfo, ogs_sbi_client_t *client)
{
    ogs_assert(sockinfo);
    ogs_assert(sockinfo->poll);

    ogs_pollset_remove(sockinfo->poll);
    ogs_list_remove(&sockinfo_list, sockinfo);
    ogs_pool_free(&sockinfo_pool, sockinfo);
}

/* CURLMOPT_SOCKETFUNCTION */
static int sock_cb(CURL *e, curl_socket_t s, int what, void *cbp, void *sockp)
{
    ogs_sbi_client_t *client = (ogs_sbi_client_t *)cbp;
    sockinfo_t *sockinfo = (sockinfo_t *) sockp;

    if (what == CURL_POLL_REMOVE) {
        sock_free(sockinfo, client);
    } else {
        if (!sockinfo) {
            sock_new(s, e, what, client);
        } else {
            sock_set(sockinfo, s, e, what, client);
        }
    }
    return 0;
}

static void multi_timer_expired(void *data)
{
    CURLMcode rc;
    ogs_sbi_client_t *client = NULL;
    CURLM *multi = NULL;

    client = data;
    ogs_assert(client);
    multi = client->multi;
    ogs_assert(multi);

    rc = curl_multi_socket_action(
            multi, CURL_SOCKET_TIMEOUT, 0, &client->still_running);
    mcode_or_die("multi_timer_expired: curl_multi_socket_action", rc);
    check_multi_info(client);
    client_run_buffered_input(client);
}

static int multi_timer_cb(CURLM *multi, long timeout_ms, void *cbp)
{
    ogs_sbi_client_t *client = NULL;
    ogs_timer_t *timer = NULL;

    client = cbp;
    ogs_assert(client);
    timer = client->t_curl;
    ogs_assert(timer);

    if (timeout_ms > 0) {
        ogs_timer_start(timer, ogs_time_from_msec(timeout_ms));
    } else if (timeout_ms == 0) {
        /* libcurl wants us to timeout now.
         * The closest we can do is to schedule the timer to fire in 1 us. */
        ogs_timer_start(timer, 1);
    } else {
        ogs_timer_stop(timer);
    }

    return 0;
}
