/*
 * TLS 1.3 external-PSK smoke test using OpenSSL's public PSK callbacks.
 *
 * The test intentionally uses PSK authentication without certificates. It
 * models the independent QKD profile described in the project architecture;
 * it does not contact QKDN and never prints the test key.
 */
#include <openssl/err.h>
#include <openssl/ssl.h>

#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define TEST_ID "qkd-smoke-identity"
#define TEST_CIPHER "TLS_AES_256_GCM_SHA384"

static const unsigned char test_psk[32] = {
    0x6d,0x6c,0x64,0x73,0x61,0x2d,0x71,0x6b,
    0x64,0x2d,0x73,0x6d,0x6f,0x6b,0x65,0x2d,
    0x70,0x73,0x6b,0x2d,0x6f,0x6e,0x65,0x2d,
    0x74,0x69,0x6d,0x65,0x2d,0x6f,0x6e,0x6c
};

typedef struct side_s {
    SSL_CTX *ctx;
    int fd;
    int server;
    int result;
    int ssl_error;
    int resumed;
    char version[32];
    char group[64];
    char cipher[64];
} side_t;

static int mismatch_scenario;
/* psk-ke: PSK-only key establishment (no (EC)DHE key share), as used by
 * the QKD-only profile; success/mismatch use psk_dhe_ke with the group. */
static int psk_ke_scenario;

static SSL_SESSION *new_psk_session(SSL *ssl, int server)
{
    static const unsigned char aes256_gcm_sha384[] = { 0x13, 0x02 };
    unsigned char key[sizeof(test_psk)];
    const SSL_CIPHER *cipher;
    SSL_SESSION *session;

    memcpy(key, test_psk, sizeof(key));
    if (server && mismatch_scenario)
        key[0] ^= 0xff;

    cipher = SSL_CIPHER_find(ssl, aes256_gcm_sha384);
    session = SSL_SESSION_new();
    if (!cipher || !session ||
            SSL_SESSION_set1_master_key(session, key, sizeof(key)) != 1 ||
            SSL_SESSION_set_cipher(session, cipher) != 1 ||
            SSL_SESSION_set_protocol_version(session, TLS1_3_VERSION) != 1) {
        SSL_SESSION_free(session);
        session = NULL;
    }
    OPENSSL_cleanse(key, sizeof(key));
    return session;
}

static int client_use_psk(SSL *ssl, const EVP_MD *md,
        const unsigned char **identity, size_t *identity_len,
        SSL_SESSION **session)
{
    if (md && EVP_MD_get_type(md) != NID_sha384)
        return 0;

    *identity = (const unsigned char *)TEST_ID;
    *identity_len = sizeof(TEST_ID) - 1;
    *session = new_psk_session(ssl, 0);
    if (!*session)
        return 0;
    return 1;
}

static int server_find_psk(SSL *ssl, const unsigned char *identity,
        size_t identity_len, SSL_SESSION **session)
{
    if (!identity || identity_len != sizeof(TEST_ID) - 1 ||
            CRYPTO_memcmp(identity, TEST_ID, sizeof(TEST_ID) - 1) != 0)
        return 0;

    *session = new_psk_session(ssl, 1);
    return *session != NULL;
}

static void *handshake(void *arg)
{
    side_t *side = arg;
    SSL *ssl = SSL_new(side->ctx);
    int group_id;

    if (!ssl || SSL_set_fd(ssl, side->fd) != 1) {
        side->result = -1;
        SSL_free(ssl);
        return NULL;
    }

    side->result = side->server ? SSL_accept(ssl) : SSL_connect(ssl);
    if (side->result == 1) {
        const char *version = SSL_get_version(ssl);
        const char *cipher = SSL_get_cipher_name(ssl);
        const char *group_name = NULL;

        side->resumed = SSL_session_reused(ssl);
        group_id = SSL_get_negotiated_group(ssl);
        if (group_id != NID_undef)
            group_name = SSL_group_to_name(ssl, group_id);
        if (version)
            snprintf(side->version, sizeof(side->version), "%s", version);
        if (cipher)
            snprintf(side->cipher, sizeof(side->cipher), "%s", cipher);
        if (group_name)
            snprintf(side->group, sizeof(side->group), "%s", group_name);
    } else {
        side->ssl_error = SSL_get_error(ssl, side->result);
        fprintf(stderr, "%s TLS handshake failed: result=%d SSL_get_error=%d\n",
                side->server ? "server" : "client", side->result,
                side->ssl_error);
        ERR_print_errors_fp(stderr);
    }

    SSL_free(ssl);
    return NULL;
}

static SSL_CTX *new_context(int server, const char *group)
{
    SSL_CTX *ctx = SSL_CTX_new(server ? TLS_server_method() : TLS_client_method());

    if (!ctx)
        return NULL;
    if (SSL_CTX_set_min_proto_version(ctx, TLS1_3_VERSION) != 1 ||
            SSL_CTX_set_max_proto_version(ctx, TLS1_3_VERSION) != 1 ||
            SSL_CTX_set_ciphersuites(ctx, TEST_CIPHER) != 1 ||
            SSL_CTX_set1_groups_list(ctx, group) != 1) {
        fprintf(stderr, "%s TLS context setup failed for group %s\n",
                server ? "server" : "client", group);
        SSL_CTX_free(ctx);
        return NULL;
    }

    if (psk_ke_scenario) {
        SSL_CTX_set_options(ctx, SSL_OP_ALLOW_NO_DHE_KEX);
#ifdef SSL_OP_PREFER_NO_DHE_KEX
        if (server)
            SSL_CTX_set_options(ctx, SSL_OP_PREFER_NO_DHE_KEX);
#endif
    }

    if (server)
        SSL_CTX_set_psk_find_session_callback(ctx, server_find_psk);
    else
        SSL_CTX_set_psk_use_session_callback(ctx, client_use_psk);
    return ctx;
}

int main(int argc, char **argv)
{
    int fds[2], expect_success;
    const char *group;
    pthread_t client_thread, server_thread;
    side_t client = {0}, server = {0};
    int ok;

    if (argc < 2 || argc > 3 ||
            (strcmp(argv[1], "success") != 0 &&
             strcmp(argv[1], "mismatch") != 0 &&
             strcmp(argv[1], "psk-ke") != 0)) {
        fprintf(stderr, "usage: %s success|mismatch|psk-ke [tls-group]\n",
                argv[0]);
        return 2;
    }
    mismatch_scenario = strcmp(argv[1], "mismatch") == 0;
    psk_ke_scenario = strcmp(argv[1], "psk-ke") == 0;
#ifndef SSL_OP_PREFER_NO_DHE_KEX
    if (psk_ke_scenario) {
        printf("SKIP: psk-ke needs SSL_OP_PREFER_NO_DHE_KEX (OpenSSL >= 3.3)\n");
        return 77;
    }
#endif
    expect_success = !mismatch_scenario;
    group = argc == 3 ? argv[2] : "X25519MLKEM768";

    if (OPENSSL_init_ssl(0, NULL) != 1) {
        fprintf(stderr, "FAIL: OpenSSL initialization\n");
        return 1;
    }
    client.ctx = new_context(0, group);
    server.ctx = new_context(1, group);
    if (!client.ctx || !server.ctx) {
        fprintf(stderr, "FAIL: TLS context setup\n");
        SSL_CTX_free(client.ctx);
        SSL_CTX_free(server.ctx);
        return 1;
    }
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, fds) != 0) {
        perror("socketpair");
        SSL_CTX_free(client.ctx);
        SSL_CTX_free(server.ctx);
        return 1;
    }

    client.fd = fds[0];
    server.fd = fds[1];
    server.server = 1;
    if (pthread_create(&server_thread, NULL, handshake, &server) != 0 ||
            pthread_create(&client_thread, NULL, handshake, &client) != 0) {
        fprintf(stderr, "FAIL: could not start handshake threads\n");
        close(fds[0]);
        close(fds[1]);
        SSL_CTX_free(client.ctx);
        SSL_CTX_free(server.ctx);
        return 1;
    }
    pthread_join(client_thread, NULL);
    pthread_join(server_thread, NULL);
    close(fds[0]);
    close(fds[1]);

    ok = expect_success ?
        (client.result == 1 && server.result == 1 &&
         client.resumed && server.resumed &&
         strcmp(client.version, "TLSv1.3") == 0 &&
         strcmp(server.version, "TLSv1.3") == 0 &&
         (psk_ke_scenario ?
            (client.group[0] == '\0' && server.group[0] == '\0') :
            (strcmp(client.group, group) == 0 &&
             strcmp(server.group, group) == 0)) &&
         strcmp(client.cipher, TEST_CIPHER) == 0) :
        (client.result != 1 || server.result != 1);

    if (ok && expect_success)
        printf("PASS: TLS 1.3 external PSK, mode=%s, group=%s, cipher=%s, "
                "PSK authentication active\n",
                psk_ke_scenario ? "psk_ke" : "psk_dhe_ke",
                client.group[0] ? client.group : "none", client.cipher);
    else if (ok)
        printf("PASS: mismatched external PSK did not complete a TLS handshake\n");
    else
        fprintf(stderr, "FAIL: expected %s handshake result; client=%d "
                "server=%d, client_group=%s server_group=%s\n",
                expect_success ? "successful" : "failed", client.result,
                server.result, client.group, server.group);

    SSL_CTX_free(client.ctx);
    SSL_CTX_free(server.ctx);
    return ok ? 0 : 1;
}
