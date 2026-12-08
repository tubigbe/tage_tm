#pragma once

/* ============================================================================
 * tage_tm_predictor.h -- the single P3c_sweet7b__sel_m2 architecture.
 *
 * One Pure-TAGE front end (cbp2016_tage_sc_l_8kb.h, SC and LOOPPREDICTOR
 * disabled) + one TM + one selector.  The TM is a *shadow* observer: it is
 * scored on every resolved branch and trained only in the hard regimes
 * (conf_level < 3), never on non-hard branches.
 *
 * Feature vector, 40 bits, fixed order (index -> field):
 *   [0..7]   PC[9:2]
 *   [8..15]  LH8   (ASYM_PROTECTED: ((deep & 3) | ((wide >> 2) << 2)) & 0xFF)
 *   [16..27] BWHIST[11:0]
 *   [28..30] IMLI >= {1,2,4}
 *   [31]     IMLI & 1
 *   [32..39] GHIST[7:0]
 *
 * Causal order inside resolved_update():
 *   score -> selector.learn -> (if hard) tm_update -> roll_histories -> erase
 * ========================================================================== */

#include <cstdint>
#include <unordered_map>
#include <vector>

#include "tm.h"
#include "tage_regime.h"
#include "selector.h"

/* Frozen P3c_sweet7b feature geometry (do not retune). */
#define TM_PC_INPUT_BITS    8
#define TM_LH_INPUT_BITS    8
#define TM_LH_WIDE_ENTRIES  1024
#define TM_LH_WIDE_BITS     8
#define TM_LH_DEEP_ENTRIES  32768
#define TM_LH_DEEP_BITS     2
#define TM_BW_INPUT_BITS    12
#define TM_IMLI_THERM_BITS  3
#define TM_IMLI_PARITY      1
#define TM_GHIST_INPUT_BITS 8

#ifndef TAGE_TM_CLOSED_LOOP
#define TAGE_TM_CLOSED_LOOP 1
#endif

#if TAGE_TM_CLOSED_LOOP
#define TAGE_TM_MODE_NAME "closed_loop"
#else
#define TAGE_TM_MODE_NAME "shadow"
#endif

/* Round-3 area ledger, bytes (see docs/ARCHITECTURE.md). */
#define TAGE_FRONTEND_BYTES 7271u   /* Pure-TAGE (SC/LOOPPREDICTOR off) */
#define TM_REG_BYTES        3u      /* misc per-TM registers            */

class TageTMPredictor {
  public:
    void init();

    /* Runs one prediction.  Returns the final (post-selector) direction. */
    bool predict(uint64_t prediction_id, uint64_t pc, const TageRegime &regime);

    void resolved_update(uint64_t prediction_id, bool resolve_direction);
    void print_stats(uint64_t total_instrs);

  private:
    struct snapshot_t {
        uint64_t   pc;
        TageRegime regime;
        bool       hard;        /* conf_level < 3                          */
        int16_t    vote;        /* 0 when the TM did not vote              */
        uint8_t    pos, neg;
        uint8_t    in[TM_NUM_INPUTS];
        bool       sel_override;
    };

    void     assemble_input(uint64_t pc, const TageRegime &r, uint8_t *out) const;
    void     build_ctx(const snapshot_t &s, SelCtx &c) const;
    void     roll_histories(uint64_t pc, uint8_t d);
    double   lit_mean() const;
    uint64_t identity_max_err() const;

    tm_t          tm;
    tm_rng_t      rng;
    std::vector<uint32_t> lh_wide;   /* 1024  x 8b  (LH_ASYM wide)    */
    std::vector<uint32_t> lh_deep;   /* 32768 x 2b  (LH_ASYM deep)    */
    Selector      selector;
    std::unordered_map<uint64_t, snapshot_t> prediction_snapshots;

    uint64_t right, wrong, hard_right, hard_wrong, trained, skipped;
    uint64_t tage_right, tage_wrong, resolved_total;
    uint64_t tage_n_g[SEL_NG], tage_wrong_g[SEL_NG];
};
