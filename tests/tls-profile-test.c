#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include "../open5gs-pqc-mldsa-src/lib/sbi/tls-profile.h"
int main(void) {
    const char *groups, *signatures;
    unsetenv("OGS_TLS_PROFILE");
    assert(ogs_tls_profile(&groups, &signatures));
    assert(!strcmp(groups, "X25519MLKEM768"));
    assert(!strcmp(signatures, "mldsa65"));
    setenv("OGS_TLS_PROFILE", "classical", 1);
    assert(ogs_tls_profile(&groups, &signatures));
    assert(!strcmp(groups, "X25519"));
    assert(!strcmp(signatures, "rsa_pss_rsae_sha256"));
    setenv("OGS_TLS_PROFILE", "pqc", 1);
    assert(ogs_tls_profile(&groups, &signatures));
    assert(!strcmp(groups, "X25519MLKEM768"));
    setenv("OGS_TLS_PROFILE", "typo", 1);
    assert(!ogs_tls_profile(&groups, &signatures));
    setenv("OGS_TLS_PROFILE", "", 1);
    assert(!ogs_tls_profile(&groups, &signatures));
    return 0;
}
