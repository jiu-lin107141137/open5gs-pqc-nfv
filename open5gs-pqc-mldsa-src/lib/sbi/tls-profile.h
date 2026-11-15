/* Shared TLS policy for controlled SBI performance comparisons. */
#ifndef OGS_SBI_TLS_PROFILE_H
#define OGS_SBI_TLS_PROFILE_H
#include <stdlib.h>
#include <string.h>

static int ogs_tls_profile(const char **groups, const char **signatures)
{
    const char *profile = getenv("OGS_TLS_PROFILE");
    if (!profile || strcmp(profile, "pqc") == 0) {
        *groups = "X25519MLKEM768";
        *signatures = "mldsa65";
        return 1;
    }
    if (strcmp(profile, "classical") == 0) {
        *groups = "X25519";
        *signatures = "rsa_pss_rsae_sha256";
        return 1;
    }
    return 0; /* Reject typos and empty values rather than falling back. */
}
#endif
