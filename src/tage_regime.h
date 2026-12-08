#pragma once

#include <cstdint>

/* ============================================================================
 * tage_regime.h -- Pure-TAGE regime + SC-orthogonal history snapshot
 *                  (2026-11-24; carried into 2026-11-29 R1 attribution lab)
 *
 * Disjoint 34-state regime indexing (0..33):
 *   0       : BIM_WEAK   (HitBank == 0, BIM in {1, 2})
 *   1       : BIM_STRONG (HitBank == 0, BIM in {0, 3})
 *   2 .. 17 : SHORT      (1 <= HitBank < BORN)
 *   18 .. 33: LONG       (HitBank >= BORN)
 *
 * 2026-11-29: `ghist` added (predict-time active_hist.GHIST) for the A5b
 * per-PC global-history counterfactual.  Read-only: it never feeds Pure-TAGE.
 * ========================================================================== */

#define TAGE_NUM_REGIMES 34

struct TageRegime {
    bool     tage_pred;     /* Pure-TAGE direction (scoring only, never an input) */
    bool     alt_disagree;  /* LongestMatchPred != alttaken */
    uint8_t  hit_tier;      /* 0: bimodal, 1: short tagged, 2: long tagged */
    uint8_t  conf_level;    /* 0: Low(|2c+1|=1), 1: MidLow(3), 2: Med(5), 3: High(7) */
    bool     u_zero;        /* HitBank > 0 && u == 0 */
    uint64_t bwhist;        /* predict-time active_hist.BWHIST */
    uint64_t imli;          /* predict-time active_hist.IMLIcount */
    uint64_t ghist;         /* predict-time active_hist.GHIST (A5b only) */
};

static inline uint8_t tage_regime_id(const TageRegime &r) {
    if (r.hit_tier == 0) {
        return (r.conf_level >= 3) ? 1u : 0u;
    }
    const uint8_t base = (r.hit_tier == 1) ? 2u : 18u;
    const uint8_t conf = (r.conf_level > 3) ? 3u : r.conf_level;
    return (uint8_t)(base + (conf << 2) + (r.u_zero ? 2u : 0u) + (r.alt_disagree ? 1u : 0u));
}

/* True hard-regime training gate: excludes G1 (BIM_STRONG) and G5/G6 (TAG_HIGH). */
static inline bool tage_regime_is_hard(const TageRegime &r) {
    return (r.conf_level < 3);
}

/* |2c+1| recovered from the 4-level confidence bucket: {1,3,5,7} */
static inline uint8_t tage_regime_conf_mag(const TageRegime &r) {
    return (uint8_t)(2u * (uint32_t)r.conf_level + 1u);
}

/* Coarse 7-group mapping (same partition as exp1_ortho_tm):
 *   0 G0 BIM_WEAK | 1 G1 BIM_STRONG | 2 G2 TAG_LOW_DIS | 3 G3 TAG_LOW_AGR
 *   4 G4a TAG_MID_DIS | 5 G4b TAG_MID_AGR | 6 G5 TAG_HIGH                */
static inline int8_t tage_regime_coarse(const TageRegime &r) {
    if (r.hit_tier == 0) return (r.conf_level >= 3) ? 1 : 0;
    const uint8_t conf = (r.conf_level > 3) ? 3u : r.conf_level;
    if (conf == 0) return r.alt_disagree ? 2 : 3;
    if (conf <= 2) return r.alt_disagree ? 4 : 5;
    return 6;
}
