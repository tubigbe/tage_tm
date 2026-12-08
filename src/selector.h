#pragma once

/* ============================================================================
 * selector.h -- the one frozen selector of this architecture:
 *               "P3c_sweet7b__sel_m2"
 *
 * 4096-entry table of 4-bit signed saturating counters [-8,+7] (2,048 B),
 * min_margin = 2, per-coarse-group thresholds thr[7] = {0,99,1,1,1,2,99}.
 * thr[g] >= 99 means "never override TAGE inside coarse group g".
 *
 * Frozen algebra (must not change):
 *   index = hash(PC>>2, coarse+1, TAGE direction) >> (32-12)
 *   the counter moves ONLY on TM/TAGE direction disagreements inside the hard
 *   regimes (+1 if the TM was right, -1 if it was wrong);
 *   the selector overrides TAGE with the TM iff
 *       |vote| >= min_margin AND counter >= thr[coarse].
 *
 * score() counts only *genuine* flips (did_override && tm_dir != tage_dir),
 * which is what makes the per-trace and per-group identities
 *     (rescue - hurt) == (pure_wrong - sel_wrong)
 * hold exactly.
 * ========================================================================== */

#include <cstdint>
#include <cstdio>
#include <vector>

#define SEL_NG          7
#define SEL_THR_OFF     99
#define SEL_NAME        "P3c_sweet7b__sel_m2"
#define SEL_N_LOG2      12      /* 4096 entries                        */
#define SEL_MIN_MARGIN  2
#define SEL_LO          (-8)
#define SEL_HI          7

/* One prediction-time view of the TM. */
struct SelCtx {
    int16_t  vote;      /* TM vote (pos - neg), 0 when the TM did not vote  */
    uint8_t  margin;    /* |vote|                                            */
    int8_t   coarse;    /* 0..6 regime bucket                                */
    bool     hard;      /* conf_level < 3 (the only regime that votes/learns)*/
    bool     tage_pred; /* Pure-TAGE direction at predict time               */
    uint64_t pc;
};

class Selector {
  public:
    Selector() : ctr_((size_t)1u << SEL_N_LOG2, 0) {}

    static const char *name() { return SEL_NAME; }
    uint32_t entries() const { return (uint32_t)1u << SEL_N_LOG2; }
    uint32_t counter_bits() const { return 4; }
    uint64_t bytes() const { return (uint64_t)entries() * 4u / 8u; }

    bool tm_dir(const SelCtx &c) const { return c.vote >= 0; }

    /* Would the selector override TAGE at this branch? */
    bool decide(const SelCtx &c) const {
        if (!c.hard) return false;
        const int g = (int)c.coarse;
        const uint8_t th = kThr[(g < 0 || g >= SEL_NG) ? 0 : g];
        if (th >= SEL_THR_OFF) return false;
        if ((int)c.margin < SEL_MIN_MARGIN) return false;
        return ctr_[index(c)] >= (int)th;
    }

    /* Causal order: score() is called before learn() on the same branch. */
    void learn(const SelCtx &c, bool resolve) {
        if (!c.hard) return;
        const bool tm_ok = ((c.vote >= 0) == resolve);
        const bool tage_ok = (c.tage_pred == resolve);
        if (tm_ok != tage_ok) {
            int8_t &v = ctr_[index(c)];
            if (tm_ok) { if (v < SEL_HI) ++v; }
            else       { if (v > SEL_LO) --v; }
        }
    }

    void score(const SelCtx &c, bool resolve, bool did_override) {
        ++n_;
        const bool tm_d = tm_dir(c);
        const bool tage_d = c.tage_pred;
        const bool tm_ok = (tm_d == resolve);
        const bool tage_ok = (tage_d == resolve);
        const bool genuine = did_override && (tm_d != tage_d);
        int g = (int)c.coarse;
        if (g < 0 || g >= SEL_NG) g = 0;
        ++n_g_[g];
        if (did_override) ++ovr_;
        if (genuine) {
            ++gen_;
            ++gen_g_[g];
            if (tm_ok && !tage_ok)      { ++rescue_; ++rescue_g_[g]; }
            else if (tage_ok && !tm_ok) { ++hurt_;   ++hurt_g_[g];   }
            if (!tm_ok) { ++wrong_; ++wrong_g_[g]; }
        } else if (!tage_ok) {
            ++wrong_;
            ++wrong_g_[g];
        }
    }

    void report() const {
        const long long net = (long long)rescue_ - (long long)hurt_;
        const double q = (rescue_ + hurt_)
            ? (double)rescue_ / (double)(rescue_ + hurt_) : 0.0;
        std::printf("SEL name=%s n=%llu ovr=%llu genuine=%llu rescue=%llu "
                    "hurt=%llu wrong=%llu net=%lld qeff=%.6f entries=%u "
                    "cbits=%u min_margin=%u bytes=%llu\n",
                    name(), (unsigned long long)n_, (unsigned long long)ovr_,
                    (unsigned long long)gen_, (unsigned long long)rescue_,
                    (unsigned long long)hurt_, (unsigned long long)wrong_,
                    net, q, entries(), counter_bits(),
                    (unsigned)SEL_MIN_MARGIN, (unsigned long long)bytes());
        for (int g = 0; g < SEL_NG; g++) {
            const long long gnet = (long long)rescue_g_[g] - (long long)hurt_g_[g];
            const double gq = (rescue_g_[g] + hurt_g_[g])
                ? (double)rescue_g_[g] / (double)(rescue_g_[g] + hurt_g_[g]) : 0.0;
            std::printf("SELG g=%d n=%llu genuine=%llu rescue=%llu hurt=%llu "
                        "wrong=%llu net=%lld qeff=%.6f\n",
                        g, (unsigned long long)n_g_[g],
                        (unsigned long long)gen_g_[g],
                        (unsigned long long)rescue_g_[g],
                        (unsigned long long)hurt_g_[g],
                        (unsigned long long)wrong_g_[g], gnet, gq);
        }
    }

    /* accessors used by the per-trace identity check */
    uint64_t n() const { return n_; }
    uint64_t ovr() const { return ovr_; }
    uint64_t genuine() const { return gen_; }
    uint64_t rescue() const { return rescue_; }
    uint64_t hurt() const { return hurt_; }
    uint64_t wrong() const { return wrong_; }
    uint64_t rescue_g(int g) const { return rescue_g_[(g < 0 || g >= SEL_NG) ? 0 : g]; }
    uint64_t hurt_g(int g) const { return hurt_g_[(g < 0 || g >= SEL_NG) ? 0 : g]; }
    uint64_t wrong_g(int g) const { return wrong_g_[(g < 0 || g >= SEL_NG) ? 0 : g]; }

  private:
    /* Frozen hash: PC>>2, then (coarse+1) and the TAGE direction salt. */
    int index(const SelCtx &c) const {
        uint32_t h = (uint32_t)(c.pc >> 2);
        h ^= (uint32_t)(c.coarse + 1) * 0x9E3779B1u;
        h ^= (uint32_t)(c.tage_pred ? 0xC2B2AE35u : 0x27D4EB2Fu);
        h *= 0x9E3779B1u;
        return (int)(h >> (32 - SEL_N_LOG2));
    }

    static constexpr uint8_t kThr[SEL_NG] = {0, 99, 1, 1, 1, 2, 99};

    std::vector<int8_t> ctr_;   /* 4096 x 4-bit signed, held as int8_t */
    uint64_t n_ = 0, ovr_ = 0, gen_ = 0, rescue_ = 0, hurt_ = 0, wrong_ = 0;
    uint64_t n_g_[SEL_NG] = {0}, gen_g_[SEL_NG] = {0}, rescue_g_[SEL_NG] = {0},
             hurt_g_[SEL_NG] = {0}, wrong_g_[SEL_NG] = {0};
};
