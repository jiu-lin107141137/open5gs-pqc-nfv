/* Shared TLS policy for controlled SBI performance comparisons.
 *
 * OGS_TLS_PROFILE selects one experimental profile:
 *   classical  X25519          + RSA-PSS certificates
 *   pqc        X25519MLKEM768  + ML-DSA-65 certificates
 *   qkd        QKDN external PSK only, psk_ke (no (EC)DHE; ECDSA P-256
 *                                certificates only for non-PSK paths; X25519
 *                                is still offered in the ClientHello)
 *   pqc-qkd    QKDN external PSK + X25519MLKEM768, psk_dhe_ke (ML-DSA-65 certificates
 *                                are only configured for non-PSK paths)
 * An invalid or empty OGS_TLS_PROFILE is rejected instead of falling back.
 *
 * When OGS_TLS_PROFILE is unset, the QKDN branch variables
 * OPEN5GS_TLS_GROUP / OPEN5GS_TLS_SIGALGS apply (default: the PQC profile;
 * the value "default" leaves the OpenSSL default in place, reported as NULL).
 */
#ifndef OGS_SBI_TLS_PROFILE_H
#define OGS_SBI_TLS_PROFILE_H
#include <stdlib.h>
#include <string.h>

static inline int ogs_tls_profile(const char **groups, const char **signatures)
{
    const char *profile = getenv("OGS_TLS_PROFILE");

    if (profile) {
        if (strcmp(profile, "pqc") == 0 || strcmp(profile, "pqc-qkd") == 0) {
            *groups = "X25519MLKEM768";
            *signatures = "mldsa65";
            return 1;
        }
        if (strcmp(profile, "classical") == 0) {
            *groups = "X25519";
            *signatures = "rsa_pss_rsae_sha256";
            return 1;
        }
        if (strcmp(profile, "qkd") == 0) {
            *groups = "X25519";
            *signatures = "ecdsa_secp256r1_sha256";
            return 1;
        }
        return 0; /* Reject typos and empty values rather than falling back. */
    }

    *groups = getenv("OPEN5GS_TLS_GROUP");
    if (!*groups || !(*groups)[0])
        *groups = "X25519MLKEM768";
    else if (strcmp(*groups, "default") == 0)
        *groups = NULL;

    *signatures = getenv("OPEN5GS_TLS_SIGALGS");
    if (!*signatures || !(*signatures)[0])
        *signatures = "mldsa65";
    else if (strcmp(*signatures, "default") == 0)
        *signatures = NULL;

    return 1;
}

/* True when OGS_TLS_PROFILE explicitly requests a QKDN PSK profile. */
static inline int ogs_tls_profile_is_qkd(void)
{
    const char *profile = getenv("OGS_TLS_PROFILE");
    return profile &&
        (strcmp(profile, "qkd") == 0 || strcmp(profile, "pqc-qkd") == 0);
}

/* True for the QKD-only profile: TLS 1.3 PSK key exchange mode psk_ke
 * (connection keys derived from the QKDN PSK alone, no (EC)DHE). pqc-qkd
 * keeps psk_dhe_ke with X25519MLKEM768. */
static inline int ogs_tls_profile_psk_ke_only(void)
{
    const char *profile = getenv("OGS_TLS_PROFILE");
    return profile && strcmp(profile, "qkd") == 0;
}
#endif
