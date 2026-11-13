# ETSI GS QKD 014 interface

Reference: [ETSI GS QKD 014 V1.1.1 (2019-02)](https://www.etsi.org/deliver/etsi_gs/QKD/001_099/014/01.01.01_60/gs_QKD014v010101p.pdf),
clauses 5 and 6. This implementation is a bounded, variable-size unicast profile;
it has not received independent conformance certification.

| Resource | Methods | Behavior |
| --- | --- | --- |
| `/api/v1/keys/{slave_SAE_ID}/status` | GET | Advertised KME/SAE identities, pool counts and limits |
| `/api/v1/keys/{slave_SAE_ID}/enc_keys` | GET, POST | Allocate 1–16 fresh keys; default one key, 256 bits |
| `/api/v1/keys/{master_SAE_ID}/dec_keys` | GET, POST | GET retrieves one UUID; POST retrieves 1–16 UUIDs atomically |

GET allocation accepts only `number` and `size`. POST accepts JSON key requests.
Retrieval accepts UUID key identifiers and optional object extension fields.
Invalid schemas are rejected before allocation. Duplicate retrieval IDs are
rejected. Key containers use UUID IDs and base64 key bytes. A batch containing
an unavailable key does not deliver or consume the remaining ready grants.

Capabilities are byte-aligned keys from 128 to 4,096 bits, defaulting to 256 bits,
and `max_SAE_ID_count: 0`. The specification
provides capability fields rather than requiring arbitrary sizes or multicast.
Optional request extensions are validated as arrays of objects and ignored;
unsupported mandatory extensions return the specification's error message.
Non-byte-aligned size requests return its specified size error. Multicast is
explicitly rejected before consuming keys. No undocumented group-key semantics
are introduced.

Requests authenticate SAE identities using the existing PQC mutual TLS certificates
and pins through each node's HAProxy. Only configured reciprocal SAE pairs can
allocate or retrieve. Responses have no-store headers; telemetry excludes keys.
No automatic retrieval retry or reissuance is provided.

## Retrieval error compatibility

Unavailable, expired, consumed or unknown keys now return **HTTP 400**. A known
grant belonging to another SAE pair, or an unauthorized calling pair, returns
**HTTP 401**. Previously the simulation used 401 for all unavailable keys. Tests
for repeat retrieval, recovery and expiry were updated accordingly. Unknown-key
errors keep the existing machine-readable `code` field for current clients;
this field is an implementation addition to the standard error `message`.

Internal QKD generation blocks remain 256 bits. The KM allocates exact byte
ranges across available blocks and fragments. Unused tails are retained under
deterministic child UUIDs at both endpoints, inheriting the original expiry.
The parent is consumed and cleared atomically with child creation; neither the
parent nor an already-used fragment can be allocated again. A batch shares one
contiguous allocation, so two 128-bit outputs use one 256-bit input block.
A 512-bit key concatenates two blocks under one output UUID; two 256-bit keys
have two UUIDs. Batch reservation, consumption and grants remain atomic locally.
Relay consumes exactly twice the requested bit count on its first link (source
material plus pads) and once on later links, retaining unused tails on each link.
Only endpoint grants expose the requested byte length. The relay inventory
window is now bounded at 512 IDs to cover 16 outputs of 4,096 bits.
Old durable plans without `size` retain their original 256-bit interpretation.
All participating nodes and the manager must be updated together for fragment
allocation. New plans carry input bit lengths; old plans preserve their original
whole-block semantics, so earlier discarded material cannot be recovered.
Selection is bounded at 512 input rows per link. Highly fragmented pools may
therefore return unavailable despite having material beyond that window. No
background compaction or defragmentation is implemented. Expiry and conservative
quarantine can still retire material; conservation does not override lifecycle
safety. Combining uses the earliest input expiry.

Direct-link status counts use the default 256-bit key size and exclude keys inside the delivery expiry margin.
Relay-only status reports zero stored end-to-end keys: relay keys are created
on demand; this count is not a prediction of route capacity or availability.
Availability can change after status is read.

## Verify on Docker

Refresh main project bundles before testing the changed API and SAE client:

```bash
sudo docker compose -f dist/qkdn-docker/compose.json down
sudo python3 scripts/update_docker_sources.py
sudo docker compose -f dist/qkdn-docker/compose.json up -d --wait --wait-timeout 180
sudo python3 scripts/test_docker_etsi014.py
```

The test checks status, invalid sizes and batches, GET/POST delivery, matching
containers, mixed missing/valid retrieval atomicity, and one-time retrieval without
printing keys. It also verifies 128-, 264-, 512- and 4,096-bit relay delivery and
exact input/tail conservation at every hop.
It consumes fresh keys and must not run alongside other fault tests.
Docker verification of these API changes is pending. Existing volumes are preserved.
Before running the combined regression, refresh the other selected projects too:
stop each, run `scripts/update_docker_sources.py --deployment dist/PROJECT`, then
start it again. Old bundles still return 401 and are incompatible with updated
retrieval expectations. No image rebuild is required.

Client examples (these print key material, so keep terminal output private):

```bash
sudo docker compose -f dist/qkdn-docker/compose.json run --rm sae-sae-a get --peer-sae SAE-C --method GET --number 2 --size 256
sudo docker compose -f dist/qkdn-docker/compose.json run --rm sae-sae-a get --peer-sae SAE-C --number 1 --size 512
# Retrieval: repeat --key-id for a POST batch; GET accepts exactly one.
```
