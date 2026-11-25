#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include "../open5gs-pqc-mldsa-src/lib/sbi/tls-profile.h"

static void expect(const char *profile, const char *g, const char *s, int qkd)
{
    const char *groups = NULL, *signatures = NULL;
    setenv("OGS_TLS_PROFILE", profile, 1);
    assert(ogs_tls_profile(&groups, &signatures));
    assert(!strcmp(groups, g));
    assert(!strcmp(signatures, s));
    assert(ogs_tls_profile_is_qkd() == qkd);
    assert(ogs_tls_profile_psk_ke_only() == !strcmp(profile, "qkd"));
}

int main(void) {
    const char *groups, *signatures;

    /* Unset profile and unset legacy variables: the PQC profile. */
    unsetenv("OGS_TLS_PROFILE");
    unsetenv("OPEN5GS_TLS_GROUP");
    unsetenv("OPEN5GS_TLS_SIGALGS");
    assert(ogs_tls_profile(&groups, &signatures));
    assert(!strcmp(groups, "X25519MLKEM768"));
    assert(!strcmp(signatures, "mldsa65"));
    assert(!ogs_tls_profile_is_qkd());
    assert(!ogs_tls_profile_psk_ke_only());

    expect("classical", "X25519", "rsa_pss_rsae_sha256", 0);
    expect("pqc", "X25519MLKEM768", "mldsa65", 0);
    expect("qkd", "X25519", "ecdsa_secp256r1_sha256", 1);
    expect("pqc-qkd", "X25519MLKEM768", "mldsa65", 1);

    /* Typos and empty values are rejected, never a fallback. */
    setenv("OGS_TLS_PROFILE", "typo", 1);
    assert(!ogs_tls_profile(&groups, &signatures));
    assert(!ogs_tls_profile_is_qkd());
    setenv("OGS_TLS_PROFILE", "", 1);
    assert(!ogs_tls_profile(&groups, &signatures));

    /* OGS_TLS_PROFILE wins over the QKDN-branch variables. */
    setenv("OPEN5GS_TLS_GROUP", "X25519", 1);
    setenv("OPEN5GS_TLS_SIGALGS", "ecdsa_secp256r1_sha256", 1);
    expect("pqc", "X25519MLKEM768", "mldsa65", 0);

    /* Without OGS_TLS_PROFILE the QKDN-branch variables apply. */
    unsetenv("OGS_TLS_PROFILE");
    assert(ogs_tls_profile(&groups, &signatures));
    assert(!strcmp(groups, "X25519"));
    assert(!strcmp(signatures, "ecdsa_secp256r1_sha256"));
    setenv("OPEN5GS_TLS_GROUP", "default", 1);
    setenv("OPEN5GS_TLS_SIGALGS", "default", 1);
    assert(ogs_tls_profile(&groups, &signatures));
    assert(groups == NULL && signatures == NULL);
    setenv("OPEN5GS_TLS_GROUP", "", 1);
    unsetenv("OPEN5GS_TLS_SIGALGS");
    assert(ogs_tls_profile(&groups, &signatures));
    assert(!strcmp(groups, "X25519MLKEM768"));
    assert(!strcmp(signatures, "mldsa65"));
    return 0;
}
