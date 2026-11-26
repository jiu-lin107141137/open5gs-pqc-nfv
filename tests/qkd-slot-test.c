/* Prefetched QKD key slot: expiry ordering and purge (fake clock).
 *
 *   gcc -Wall -Wextra -Werror tests/qkd-slot-test.c -o /tmp/qs && /tmp/qs
 *
 * Scenario from the 2026-11-26 formal run: the KME hands out grants with only
 * ~30 s left, the SBI client reconnects after 60 s (connection max age) and
 * must not offer an expired grant.
 */
#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <string.h>
#include "../open5gs-pqc-mldsa-src/lib/sbi/qkd-slot.h"

static int discarded;
static double last_remaining;

static void on_discard(const ogs_sbi_qkd_slot_entry_t *e, double remaining, void *arg)
{
    (void)arg;
    assert(e->identity[0]);         /* seen before wiping */
    discarded++;
    last_remaining = remaining;
}

static ogs_sbi_qkd_slot_entry_t entry(const char *id, double expires)
{
    ogs_sbi_qkd_slot_entry_t e;
    memset(&e, 0, sizeof(e));
    snprintf(e.identity, sizeof(e.identity), "%s", id);
    memset(e.key, id[0], sizeof(e.key));
    e.expires = expires;
    return e;
}

static int wiped(const ogs_sbi_qkd_slot_entry_t *e)
{
    const unsigned char *p = (const void *)e;
    size_t i;
    for (i = 0; i < sizeof(*e); i++)
        if (p[i]) return 0;
    return 1;
}

int main(void)
{
    ogs_sbi_qkd_slots_t s;
    ogs_sbi_qkd_slot_entry_t a, b, c, out;
    const double t0 = 1795000000.0, min = 5.0;

    /* 1. Grants with ~30 s left, reconnect after 60 s: both are discarded,
     *    nothing is offered, and the caller must refill and wait. */
    memset(&s, 0, sizeof(s));
    a = entry("nrf|a", t0 + 30);
    b = entry("nrf|b", t0 + 31);
    assert(ogs_sbi_qkd_slots_insert(&s, &a) == 0);
    assert(ogs_sbi_qkd_slots_insert(&s, &b) == 0);
    c = entry("nrf|c", t0 + 99);
    assert(ogs_sbi_qkd_slots_insert(&s, &c) == -1);         /* full */
    discarded = 0;
    assert(ogs_sbi_qkd_slots_take(&s, t0 + 60, min, on_discard, NULL, &out) == -1);
    assert(discarded == 2 && s.ready == 0);
    assert(fabs(last_remaining - (-29.0)) < 1e-9);
    assert(wiped(&s.entry[0]) && wiped(&s.entry[1]));

    /* 2. Earliest expiry is used first regardless of arrival order (no LIFO). */
    memset(&s, 0, sizeof(s));
    a = entry("nrf|late", t0 + 600);
    b = entry("nrf|early", t0 + 300);
    ogs_sbi_qkd_slots_insert(&s, &a);
    ogs_sbi_qkd_slots_insert(&s, &b);
    assert(ogs_sbi_qkd_slots_take(&s, t0, min, NULL, NULL, &out) == 0);
    assert(!strcmp(out.identity, "nrf|early") && s.ready == 1);
    assert(!strcmp(s.entry[0].identity, "nrf|late") && wiped(&s.entry[1]));

    /* 3. Equal expiry keeps FIFO order. */
    memset(&s, 0, sizeof(s));
    a = entry("nrf|first", t0 + 300);
    b = entry("nrf|second", t0 + 300);
    ogs_sbi_qkd_slots_insert(&s, &a);
    ogs_sbi_qkd_slots_insert(&s, &b);
    ogs_sbi_qkd_slots_take(&s, t0, min, NULL, NULL, &out);
    assert(!strcmp(out.identity, "nrf|first"));

    /* 4. An idle key that ages past the minimum is skipped, the next one is
     *    used; the boundary (exactly min seconds left) is still usable. */
    memset(&s, 0, sizeof(s));
    a = entry("nrf|idle", t0 + 10);
    b = entry("nrf|fresh", t0 + 400);
    ogs_sbi_qkd_slots_insert(&s, &a);
    ogs_sbi_qkd_slots_insert(&s, &b);
    discarded = 0;
    assert(ogs_sbi_qkd_slots_take(&s, t0 + 5.000001, min, on_discard, NULL, &out) == 0);
    assert(discarded == 1 && !strcmp(out.identity, "nrf|fresh") && s.ready == 0);
    memset(&s, 0, sizeof(s));
    a = entry("nrf|edge", t0 + 10);
    ogs_sbi_qkd_slots_insert(&s, &a);
    assert(ogs_sbi_qkd_slots_take(&s, t0 + 5, min, NULL, NULL, &out) == 0);

    /* 5. Purge keeps order of survivors and compacts. */
    memset(&s, 0, sizeof(s));
    a = entry("nrf|gone", t0 + 1);
    b = entry("nrf|kept", t0 + 100);
    ogs_sbi_qkd_slots_insert(&s, &a);
    ogs_sbi_qkd_slots_insert(&s, &b);
    assert(ogs_sbi_qkd_slots_purge(&s, t0, min, NULL, NULL) == 1);
    assert(s.ready == 1 && !strcmp(s.entry[0].identity, "nrf|kept") && wiped(&s.entry[1]));

    /* 6. NaN expiry is never usable. */
    memset(&s, 0, sizeof(s));
    a = entry("nrf|nan", NAN);
    ogs_sbi_qkd_slots_insert(&s, &a);
    assert(ogs_sbi_qkd_slots_take(&s, t0, min, NULL, NULL, &out) == -1);

    puts("qkd-slot-test PASS");
    return 0;
}
