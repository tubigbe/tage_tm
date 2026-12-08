/* ============================================================================
 * tm.cc -- Tsetlin Machine core, frozen P3c_sweet7b geometry (single build).
 *
 * The learning rule, the empty-clause asymmetry and the RNG draw order are
 * exactly the frozen Round-3 ones:
 *   - tm_eval_clause(): at prediction time an empty clause does NOT vote, at
 *     training time it DOES count as firing (out_false[] below).
 *   - tm_update(): one p_clause_fb gates both directions, drawn once per
 *     clause c = 0..63 (<= p_clause_fb); Type-I then draws once per literal
 *     i = 0..39, positive orientation (2*i) before negative (2*i+1).
 *   - Type-II feedback draws no random numbers.
 * Any reordering here changes every later random number and therefore every
 * result, so do not "clean up" the loops.
 * ========================================================================== */

#include <cstdio>
#include <cstdlib>
#include <cstring>

#include "tm.h"

/* ------------------------------------------------------------------- RNG --- */

void tm_rng_init(tm_rng_t *rng, uint64_t seed) {
    uint64_t x = seed * 0x9E3779B97F4A7C15ull + 0x2545F4914F6CDD1Dull;
    if (x == 0ull) x = 0x9E3779B97F4A7C15ull;
    rng->xs = x;
}

double tm_rand_01(tm_rng_t *rng) {
    uint64_t x = rng->xs;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    rng->xs = x;
    return (double)(x >> 11) * (1.0 / 9007199254740992.0);
}

/* ------------------------------------------------------------ allocation --- */

void tm_init(tm_t *tm) {
    const size_t n = (size_t)TM_NUM_CLAUSES * (size_t)TM_NUM_INPUTS * 2u;
    tm->aut = (uint8_t *)malloc(n);
    if (tm->aut == NULL) {
        std::fprintf(stderr, "tm_init: out of memory (%zu bytes)\n", n);
        std::exit(1);
    }
    /* all automata start at NS (= 64), i.e. the clause set starts empty */
    std::memset(tm->aut, (int)TM_NUM_STATES, n);
}

void tm_free(tm_t *tm) {
    if (tm->aut) { std::free(tm->aut); tm->aut = NULL; }
}

/* ---------------------------------------------------------------- voting --- */

/* interleaved layout: a[2i] = positive literal i, a[2i+1] = negative literal i
 * A literal is "included" when its automaton state exceeds the state budget. */
static inline bool tm_eval_clause(const tm_t *tm, int ci, const uint8_t *in,
                                  bool predict) {
    const uint8_t *a = tm->aut + (size_t)ci * (size_t)TM_NUM_INPUTS * 2u;
    bool has = false;
    for (int i = 0; i < TM_NUM_INPUTS; i++) {
        const bool incp = (a[2 * i] > TM_NUM_STATES);
        const bool incn = (a[2 * i + 1] > TM_NUM_STATES);
        if (incp || incn) has = true;
        if ((incp && in[i] == 0) || (incn && in[i] == 1)) return false;
    }
    /* inference: an empty clause stays silent; training: it counts as firing */
    if (predict && !has) return false;
    return true;
}

int tm_vote_ex(const tm_t *tm, const uint8_t *in, int *pos, int *neg) {
    const int half = TM_NUM_CLAUSES / 2;
    int p = 0, n = 0;
    for (int c = 0; c < TM_NUM_CLAUSES; c++) {
        if (!tm_eval_clause(tm, c, in, true)) continue;
        if (c < half) p++; else n++;
    }
    if (pos) *pos = p;
    if (neg) *neg = n;
    return p - n;
}

int tm_vote(const tm_t *tm, const uint8_t *in) {
    return tm_vote_ex(tm, in, NULL, NULL);
}

int tm_predict(const tm_t *tm, const uint8_t *in) {
    return (tm_vote(tm, in) >= 0) ? 1 : 0;
}

/* -------------------------------------------------------------- feedback --- */

/* Type-I feedback, RNG draw order: i ascending, positive orientation first. */
static void tm_fb_type1(tm_t *tm, int ci, const uint8_t *in, bool cev,
                        tm_rng_t *rng) {
    const int nst2 = 2 * TM_NUM_STATES;
    const double p_inc = (TM_S - 1.0) / TM_S;
    const double p_dec = 1.0 / TM_S;
    uint8_t *a = tm->aut + (size_t)ci * (size_t)TM_NUM_INPUTS * 2u;

    for (int i = 0; i < TM_NUM_INPUTS; i++) {
        const bool pos_matches = (in[i] == 1);
        int v = (int)a[2 * i];
        if (cev) {
            if (pos_matches) { if (tm_rand_01(rng) < p_inc) v++; }
            else             { if (tm_rand_01(rng) < p_dec) v--; }
        } else {
            if (tm_rand_01(rng) < p_dec) v--;
        }
        if (v < 1) v = 1; else if (v > nst2) v = nst2;
        a[2 * i] = (uint8_t)v;

        const bool neg_matches = (in[i] == 0);
        v = (int)a[2 * i + 1];
        if (cev) {
            if (neg_matches) { if (tm_rand_01(rng) < p_inc) v++; }
            else             { if (tm_rand_01(rng) < p_dec) v--; }
        } else {
            if (tm_rand_01(rng) < p_dec) v--;
        }
        if (v < 1) v = 1; else if (v > nst2) v = nst2;
        a[2 * i + 1] = (uint8_t)v;
    }
}

/* Type-II feedback (no RNG). */
static void tm_fb_type2(tm_t *tm, int ci, const uint8_t *in, bool cev) {
    if (!cev) return;
    const int nst2 = 2 * TM_NUM_STATES;
    uint8_t *a = tm->aut + (size_t)ci * (size_t)TM_NUM_INPUTS * 2u;
    for (int i = 0; i < TM_NUM_INPUTS; i++) {
        if (in[i] == 0 && a[2 * i] <= TM_NUM_STATES) {
            int v = (int)a[2 * i] + 1;
            if (v > nst2) v = nst2;
            a[2 * i] = (uint8_t)v;
        }
        if (in[i] == 1 && a[2 * i + 1] <= TM_NUM_STATES) {
            int v = (int)a[2 * i + 1] + 1;
            if (v > nst2) v = nst2;
            a[2 * i + 1] = (uint8_t)v;
        }
    }
}

void tm_update(tm_t *tm, const uint8_t *in, bool taken, tm_rng_t *rng) {
    const int half = TM_NUM_CLAUSES / 2;
    const int target = taken ? 1 : -1;

    /* training-time clause outputs: the empty clause counts as firing here */
    bool out_false[TM_NUM_CLAUSES];
    int pos = 0, neg = 0;
    for (int c = 0; c < TM_NUM_CLAUSES; c++) {
        const uint8_t *a = tm->aut + (size_t)c * (size_t)TM_NUM_INPUTS * 2u;
        bool has = false;
        bool ok = true;
        for (int i = 0; i < TM_NUM_INPUTS; i++) {
            const bool incp = (a[2 * i] > TM_NUM_STATES);
            const bool incn = (a[2 * i + 1] > TM_NUM_STATES);
            if (incp || incn) has = true;
            if ((incp && in[i] == 0) || (incn && in[i] == 1)) { ok = false; break; }
        }
        out_false[c] = ok;
        if (ok && has) { if (c < half) pos++; else neg++; }
    }
    const int vote = pos - neg;

    const double thr = (double)TM_THRESHOLD;
    double p_clause_fb = (double)(TM_THRESHOLD - target * vote) / (2.0 * thr);
    if (p_clause_fb < 0.0) p_clause_fb = 0.0;
    else if (p_clause_fb > 1.0) p_clause_fb = 1.0;

    for (int c = 0; c < TM_NUM_CLAUSES; c++) {
        const bool clause_output = out_false[c];
        const bool is_pos = (c < half);
        if (tm_rand_01(rng) <= p_clause_fb) {
            if (taken) {
                if (is_pos) tm_fb_type1(tm, c, in, clause_output, rng);
                else        tm_fb_type2(tm, c, in, clause_output);
            } else {
                if (is_pos) tm_fb_type2(tm, c, in, clause_output);
                else        tm_fb_type1(tm, c, in, clause_output, rng);
            }
        }
    }
}
