/*
 * Copyright (C) 2026 Open5GS PQC pilot contributors
 * SPDX-License-Identifier: AGPL-3.0-or-later
 *
 * Per-peer slot of prefetched QKDN external PSKs (connection-reuse mode).
 *
 * Each entry carries the grant expiry the KME reported. Entries are kept in
 * ascending expiry order (earliest first; equal expiries stay FIFO) and an
 * entry whose remaining lifetime is below the configured minimum is wiped
 * instead of being offered in a ClientHello: the peer's dec_keys lookup would
 * reject an expired grant (HTTP 400) and the handshake would fail.
 *
 * Header-only and free of Open5GS/OpenSSL dependencies so that
 * tests/qkd-slot-test.c can exercise it with a fake clock. Callers hold the
 * QKD mutex in client.c.
 */

#ifndef OGS_SBI_QKD_SLOT_H
#define OGS_SBI_QKD_SLOT_H

#include <stddef.h>

#define OGS_SBI_QKD_SLOT_DEPTH 2
#define OGS_SBI_QKD_IDENTITY_MAX 128
#define OGS_SBI_QKD_KEY_SIZE 32

typedef struct ogs_sbi_qkd_slot_entry_s {
    char identity[OGS_SBI_QKD_IDENTITY_MAX];
    unsigned char key[OGS_SBI_QKD_KEY_SIZE];
    double expires;                 /* grant expiry, UNIX seconds */
} ogs_sbi_qkd_slot_entry_t;

typedef struct ogs_sbi_qkd_slots_s {
    int ready;                      /* valid entries in entry[0..ready) */
    ogs_sbi_qkd_slot_entry_t entry[OGS_SBI_QKD_SLOT_DEPTH];
} ogs_sbi_qkd_slots_t;

typedef void (*ogs_sbi_qkd_slot_discard_f)(
        const ogs_sbi_qkd_slot_entry_t *entry, double remaining, void *arg);

static inline void ogs_sbi_qkd_slot_wipe(void *ptr, size_t size)
{
    volatile unsigned char *p = ptr;
    while (size--)
        *p++ = 0;
}

/* Wipe every entry with less than min_remaining seconds left at `now`.
 * on_discard (optional) sees the entry before it is wiped. Returns the
 * number of discarded entries; the order of the kept entries is unchanged. */
static inline int ogs_sbi_qkd_slots_purge(ogs_sbi_qkd_slots_t *slots,
        double now, double min_remaining,
        ogs_sbi_qkd_slot_discard_f on_discard, void *arg)
{
    int i, kept = 0, dropped = 0;

    for (i = 0; i < slots->ready; i++) {
        ogs_sbi_qkd_slot_entry_t *entry = &slots->entry[i];
        double remaining = entry->expires - now;

        /* Also rejects NaN when built without -ffast-math; client.c never
         * stores a non-finite expiry. */
        if (!(remaining >= min_remaining)) {
            if (on_discard)
                on_discard(entry, remaining, arg);
            ogs_sbi_qkd_slot_wipe(entry, sizeof(*entry));
            dropped++;
            continue;
        }
        if (kept != i) {
            slots->entry[kept] = *entry;
            ogs_sbi_qkd_slot_wipe(entry, sizeof(*entry));
        }
        kept++;
    }
    slots->ready = kept;
    return dropped;
}

/* Insert keeping ascending expiry order. Returns 0, or -1 when full. */
static inline int ogs_sbi_qkd_slots_insert(ogs_sbi_qkd_slots_t *slots,
        const ogs_sbi_qkd_slot_entry_t *entry)
{
    int i;

    if (slots->ready < 0 || slots->ready >= OGS_SBI_QKD_SLOT_DEPTH)
        return -1;
    i = slots->ready;
    while (i > 0 && slots->entry[i - 1].expires > entry->expires) {
        slots->entry[i] = slots->entry[i - 1];
        i--;
    }
    slots->entry[i] = *entry;
    slots->ready++;
    return 0;
}

/* Purge, then move the earliest-expiring usable entry to *out.
 * Returns 0, or -1 when no usable entry is left (out is untouched). */
static inline int ogs_sbi_qkd_slots_take(ogs_sbi_qkd_slots_t *slots,
        double now, double min_remaining,
        ogs_sbi_qkd_slot_discard_f on_discard, void *arg,
        ogs_sbi_qkd_slot_entry_t *out)
{
    int i;

    ogs_sbi_qkd_slots_purge(slots, now, min_remaining, on_discard, arg);
    if (slots->ready == 0)
        return -1;
    *out = slots->entry[0];
    for (i = 1; i < slots->ready; i++)
        slots->entry[i - 1] = slots->entry[i];
    slots->ready--;
    ogs_sbi_qkd_slot_wipe(&slots->entry[slots->ready],
            sizeof(slots->entry[slots->ready]));
    return 0;
}

#endif /* OGS_SBI_QKD_SLOT_H */
