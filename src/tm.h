#pragma once

/* ============================================================================
 * tm.h -- Tsetlin Machine core, frozen P3c_sweet7b geometry (single build).
 *
 * Round-3 frozen semantics (see docs/ARCHITECTURE.md):
 *   40 inputs, 64 clauses (32 positive + 32 negative), 64 states per automaton
 *   (state domain [1,128], all initialised to 64), vote dead-zone half width
 *   T = 12, specificity S = 10.0, xorshift64 RNG seeded with 7.
 *
 * Only the Round-3 "mode 1" xorshift64 stream survives in this tree: the
 * multi-variant experiment code (mt19937 / xorshift64* streams, banked TMs,
 * RUN features, TAGE-context inputs) is gone.  The learning rule itself is
 * byte-for-byte the frozen one: Granmo Type-I / Type-II feedback with
 * q* = 1/S and the exact same RNG draw order.
 * ========================================================================== */

#include <cstdint>

#define TM_NUM_INPUTS    40
#define TM_NUM_CLAUSES   64    /* 32 positive + 32 negative              */
#define TM_NUM_STATES    64    /* automata live in [1, 2*TM_NUM_STATES]  */
#define TM_THRESHOLD     12    /* vote dead-zone half width T            */
#define TM_S             10.0  /* p_inc = (S-1)/S, p_dec = 1/S           */
#define TM_RNG_SEED      7ull

/* Automata are stored one byte each in this software model; the hardware
 * ledger charges ceil(log2(2*NS)) = 7 bits per automaton (see the size line
 * printed at startup and docs/ARCHITECTURE.md). */
typedef struct {
    uint8_t *aut;   /* TM_NUM_CLAUSES * TM_NUM_INPUTS * 2 bytes            */
} tm_t;

/* FeatTask xorshift64 stream (R3 mode 1). */
typedef struct {
    uint64_t xs;
} tm_rng_t;

/* x = seed * 0x9E3779B97F4A7C15 + 0x2545F4914F6CDD1D  (0 -> 0x9E37...)  */
void   tm_rng_init(tm_rng_t *rng, uint64_t seed);
/* step: x^=x<<13; x^=x>>7; x^=x<<17; return (x>>11) * 2^-53            */
double tm_rand_01(tm_rng_t *rng);

void tm_init(tm_t *tm);
void tm_free(tm_t *tm);

/* vote = (#firing positive clauses) - (#firing negative clauses) */
int tm_vote_ex(const tm_t *tm, const uint8_t *in, int *pos, int *neg);
int tm_vote(const tm_t *tm, const uint8_t *in);
int tm_predict(const tm_t *tm, const uint8_t *in);

/* One resolved branch's Type-I / Type-II feedback (RNG draw order preserved). */
void tm_update(tm_t *tm, const uint8_t *in, bool taken, tm_rng_t *rng);

/* Hardware width of one automaton: ceil(log2(2 * TM_NUM_STATES)) = 7 bits. */
static inline int tm_ta_bits(void) {
    int v = 2 * TM_NUM_STATES, bits = 0;
    while ((1 << bits) < v) bits++;
    return bits;
}

/* Packed hardware size of the whole automata array, in bytes. */
static inline uint64_t tm_ta_bytes_packed(void) {
    const uint64_t n = (uint64_t)TM_NUM_CLAUSES * (uint64_t)TM_NUM_INPUTS * 2u;
    return (n * (uint64_t)tm_ta_bits() + 7u) / 8u;
}
