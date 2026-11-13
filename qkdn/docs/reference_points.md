# Reference-point matrix

Source: [Y.3802 Amd.1](https://www.itu.int/rec/T-REC-Y.3802-202311-I!Amd1/en), clause 8; Y.3803 §7.3 and amended Figure 2. Boundary descriptions below are project deployment mappings. A logical reference point is not a port. Qx groups Qsync/Qdist; Kx groups Kx-1/Kx-2. The internal KMA–KSA handoff has no additional named reference point here.

| Point | Source | Destination | Purpose | Security boundary | Y.3802 clause | Implementation |
|---|---|---|---|---|---|---|
| Qqc | QKD module | peer module | Quantum observations | module/remote node | 8.1 | internal simulation |
| Qsync | QKD module | peer module | Timing | remote node | 8.1 | TCP/PQC deferred |
| Qdist | QKD module | peer module | Distillation | remote node | 8.1 | TCP/PQC deferred |
| Kq-1 | QKD module | KMA | Key acquisition | module/KM | 8.2 | fixture only; TCP/PQC deferred |
| Kq-2 | module control | KM control | Parameters/control | module/KM | 8.2 | TCP/PQC deferred |
| Kx-1 | KMA | peer KMA | Relay/authentication/synchronization | trusted nodes | 8.2 | TCP/PQC deferred |
| Kx-2 | KSA | peer KSA | Key synchronization/authentication | trusted nodes | 8.2 | TCP/PQC deferred |
| Kx' | local KM | central KM | Central relay | nodes/central service | 8.2 | optional topology; deferred |
| Ck | controller | KM control | KM control | control/KM | 8.3 | TCP/PQC deferred |
| Cq | controller | module control | Module control | control/quantum | 8.3 | TCP/PQC deferred |
| Cops | controller | optical switch/splitter | Optical control | control/optics | 8.3 | not modelled |
| Cqrp | controller | quantum relay point | Quantum relay control | control/quantum | 8.3 | not modelled |
| Cx | controller | peer controller | Control exchange | control domains | 8.3 | single controller; deferred |
| Mq | manager | module control | Module management | management/quantum | 8.4 | TCP/PQC deferred |
| Mops | manager | optical switch/splitter | Optical management | management/optics | 8.4 | not modelled |
| Mqrp | manager | quantum relay point | Relay point management | management/quantum | 8.4 | not modelled |
| Mk | manager | KM control | KM management | management/KM | 8.4 | TCP/PQC deferred |
| Mc | manager | controller | Controller management | management/control | 8.4 | TCP/PQC deferred |
| Mu | QKDN manager | user manager | Management exchange | QKDN/user | 8.4 | TCP/PQC deferred |
| Mx | manager | peer manager | Management exchange | management domains | 8.4 Amd.1 | TCP/PQC deferred |
| Ma | user manager | application | Application management | user domain | 8.5 | outside simulator |
| Ak | application | KSA | Authorized request/supply | key management/key use | 8.6 | HTTPS/PQC deferred |
| Ax | application | peer application | Application protocol | user endpoints | 8.6 | outside simulator |

Future classical adapters use persistent framed asyncio TCP, bounded messages/queues, request IDs, ACKs, deadlines, reconnect and replay-safe operations. Shared PQC gateways map authenticated identities to logical endpoints. All classical intra-host reference points also require TCP. No M1 queue is a transport substitute. Quantum observations alone may remain queues.

## M2 update

Qsync/Qdist semantics are exercised within a local engine through authenticated-message simulation fixtures. They remain unimplemented as actual reference-point TCP/PQC adapters. The matrix transport statuses remain unchanged.

## M3 transport update

The historical matrix records earlier milestone status. [Current adapter coverage](pqc_transport.md) now includes real TCP/PQC Kq-1 acquisition and Qsync/Qdist protocol exchanges. Kq-2/Kx-1/Kx-2 provide status probes only. Their control/synchronization/relay procedures remain deferred. Shared ports carry explicit logical source/destination/reference-point identifiers. No normative wire protocol is asserted for this project JSON schema.
