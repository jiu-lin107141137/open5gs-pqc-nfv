# QKD API failure counter correction (candidate, not deployed)

The formal-series HTTP 400 incident exposed an observability omission in gate
1.2.0: key_request_failures counted only the transport failure log
`QKDN key request failed`, excluding `QKDN key request returned HTTP ...`.
Thus a zero value did not establish that the API succeeded. TLS failure counts
and original NF logs remain the authoritative evidence for the affected runs.

The candidate now counts each transport failure, non-200 HTTP response, or
invalid HTTP-200 key response once. It does not count the subsequent provider
prefetch failure summary again. Existing field names and types are preserved.
Two regressions demonstrate the omission before the fix; all 38 gate12 tests
pass after it. Deployment is deferred until the NF/QKDN lifetime fix and safe
KME audit logging are coordinated with VM B. The installed 1.2.0 runtime and
historical response JSON files have not been modified.

The actual incident diagnosis and original/reconstructed evidence are kept at
`/home/andy/Documents/qkd-incident-http400/`. This counter change does not fix
expired grants or AMF's upstream assertion. Do not resume the matrix using it
as a substitute for the lifetime fix.
