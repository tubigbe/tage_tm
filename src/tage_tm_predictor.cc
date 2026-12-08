/* ============================================================================
 * tage_tm_predictor.cc -- single-architecture P3c_sweet7b__sel_m2 predictor.
 *
 * Owns: the TM core, the asymmetric local-history tables, the selector and the
 * train-time snapshot map.  Everything here is a straight-line specialisation
 * of the frozen Round-3 multi-variant predictor down to variant 0 / selector
 * "sel_m2"; no numeric behaviour was retuned.
 * ========================================================================== */

#include <cassert>
#include <cstdio>
#include <cstring>

#include "tage_tm_predictor.h"

/* IMLI thermometer thresholds of the frozen P3c_sweet7b feature spec. */
static const uint8_t kImliThr[TM_IMLI_THERM_BITS] = {1, 2, 4};

static inline uint32_t width_mask(int bits) {
    if (bits <= 0) return 0u;
    if (bits >= 32) return 0xFFFFFFFFu;
    return (1u << bits) - 1u;
}

/* -------------------------------------------------------------- lifecycle --- */

void TageTMPredictor::init() {
    lh_wide.assign((size_t)TM_LH_WIDE_ENTRIES, 0u);
    lh_deep.assign((size_t)TM_LH_DEEP_ENTRIES, 0u);
    tm_rng_init(&rng, TM_RNG_SEED);
    tm_init(&tm);

    right = wrong = hard_right = hard_wrong = trained = skipped = 0;
    tage_right = tage_wrong = resolved_total = 0;
    for (int g = 0; g < SEL_NG; g++) { tage_n_g[g] = 0; tage_wrong_g[g] = 0; }
    prediction_snapshots.clear();

    const uint64_t ta_bytes = tm_ta_bytes_packed();
    const uint64_t lh_bytes =
        (((uint64_t)TM_LH_WIDE_ENTRIES * (uint64_t)TM_LH_WIDE_BITS)
       + ((uint64_t)TM_LH_DEEP_ENTRIES * (uint64_t)TM_LH_DEEP_BITS) + 7u) / 8u;
    const uint64_t sel_bytes = selector.bytes();
    const uint64_t tm_side = ta_bytes + lh_bytes + sel_bytes + (uint64_t)TM_REG_BYTES;
    const uint64_t total = tm_side + (uint64_t)TAGE_FRONTEND_BYTES;

    std::printf("TAGE_TM_CFG mode=%s in=%d cl=%d ns=%d thr=%d s=%.2f seed=%llu "
                "ta_bits=%d lh_wide=%d lh_deep=%d\n",
                TAGE_TM_MODE_NAME, (int)TM_NUM_INPUTS, (int)TM_NUM_CLAUSES,
                (int)TM_NUM_STATES, (int)TM_THRESHOLD, TM_S,
                (unsigned long long)TM_RNG_SEED, tm_ta_bits(),
                (int)TM_LH_WIDE_ENTRIES, (int)TM_LH_DEEP_ENTRIES);
    std::printf("TAGE_TM_SIZE mode=%s ta_bytes_packed=%llu lh_bytes=%llu "
                "sel_bytes=%llu reg_bytes=%u tm_side_bytes=%llu tage_bytes=%u "
                "total_bytes=%llu\n",
                TAGE_TM_MODE_NAME, (unsigned long long)ta_bytes,
                (unsigned long long)lh_bytes, (unsigned long long)sel_bytes,
                (unsigned)TM_REG_BYTES, (unsigned long long)tm_side,
                (unsigned)TAGE_FRONTEND_BYTES, (unsigned long long)total);

    const double lit = lit_mean();
    std::printf("TAGE_TM_INIT mode=%s clauses=%d inputs=%d n_wide=%d n_deep=%d "
                "lit_mean=%.3f\n",
                TAGE_TM_MODE_NAME, (int)TM_NUM_CLAUSES, (int)TM_NUM_INPUTS,
                (int)TM_LH_WIDE_ENTRIES, (int)TM_LH_DEEP_ENTRIES, lit);
}

/* ------------------------------------------------------- feature assembly --- */

void TageTMPredictor::assemble_input(uint64_t pc, const TageRegime &r,
                                     uint8_t *out) const {
    int w = 0;

    /* [0..7] PC[9:2] */
    for (int i = 0; i < TM_PC_INPUT_BITS; i++) {
        out[w++] = (uint8_t)((pc >> (uint64_t)(i + 2)) & 1ull);
    }

    /* [8..15] LH8, ASYM_PROTECTED: newest deep bits low, wide bits above */
    {
        const uint32_t iw = (uint32_t)((pc >> 2) & (uint64_t)(TM_LH_WIDE_ENTRIES - 1));
        const uint32_t id = (uint32_t)((pc >> 2) & (uint64_t)(TM_LH_DEEP_ENTRIES - 1));
        const uint32_t wide = lh_wide[iw];
        const uint32_t deep = lh_deep[id];
        const uint32_t dmask = width_mask(TM_LH_DEEP_BITS);
        uint32_t word = (deep & dmask)
                      | ((wide >> (uint32_t)TM_LH_DEEP_BITS) << (uint32_t)TM_LH_DEEP_BITS);
        word &= width_mask(TM_LH_INPUT_BITS);
        for (int i = 0; i < TM_LH_INPUT_BITS; i++) {
            out[w++] = (uint8_t)((word >> i) & 1u);
        }
    }

    /* [16..27] BWHIST[11:0] */
    for (int i = 0; i < TM_BW_INPUT_BITS; i++) {
        out[w++] = (uint8_t)((r.bwhist >> (uint64_t)i) & 1ull);
    }

    /* [28..30] IMLI >= {1,2,4} */
    for (int i = 0; i < TM_IMLI_THERM_BITS; i++) {
        out[w++] = (r.imli >= (uint64_t)kImliThr[i]) ? 1u : 0u;
    }
    /* [31] IMLI & 1 */
    out[w++] = (uint8_t)(r.imli & 1ull);

    /* [32..39] GHIST[7:0] */
    for (int i = 0; i < TM_GHIST_INPUT_BITS; i++) {
        out[w++] = (uint8_t)((r.ghist >> (uint64_t)i) & 1ull);
    }

    assert(w == TM_NUM_INPUTS);
}

void TageTMPredictor::build_ctx(const snapshot_t &s, SelCtx &c) const {
    c.vote = s.vote;
    c.margin = (uint8_t)(s.vote >= 0 ? s.vote : -s.vote);
    c.coarse = tage_regime_coarse(s.regime);
    c.hard = s.hard;
    c.tage_pred = s.regime.tage_pred;
    c.pc = s.pc;
}

/* ------------------------------------------------------------- prediction --- */

bool TageTMPredictor::predict(uint64_t prediction_id, uint64_t pc,
                              const TageRegime &regime) {
    snapshot_t snap;
    snap.pc = pc;
    snap.regime = regime;
    snap.hard = tage_regime_is_hard(regime);
    snap.vote = 0;
    snap.pos = 0;
    snap.neg = 0;

    if (snap.hard) {
        assemble_input(pc, regime, snap.in);
        int pp = 0, nn = 0;
        snap.vote = (int16_t)tm_vote_ex(&tm, snap.in, &pp, &nn);
        snap.pos = (uint8_t)pp;
        snap.neg = (uint8_t)nn;
    } else {
        /* non-hard branch: the TM stays silent and is not trained */
        std::memset(snap.in, 0, TM_NUM_INPUTS);
    }

    SelCtx c;
    build_ctx(snap, c);
    snap.sel_override = selector.decide(c);
    const bool final_pred = snap.sel_override ? selector.tm_dir(c)
                                              : regime.tage_pred;

    prediction_snapshots[prediction_id] = snap;
    return final_pred;
}

/* ------------------------------------------------------------- resolution --- */

void TageTMPredictor::resolved_update(uint64_t prediction_id,
                                      bool resolve_direction) {
    auto it = prediction_snapshots.find(prediction_id);
    if (it == prediction_snapshots.end()) return;
    const snapshot_t &snap = it->second;

    /* 1. Pure-TAGE scoring (snapshot-aligned) + per-coarse-group baseline */
    const bool tage_ok = (snap.regime.tage_pred == resolve_direction);
    if (tage_ok) tage_right++; else tage_wrong++;
    resolved_total++;
    {
        int g = (int)tage_regime_coarse(snap.regime);
        if (g < 0 || g >= SEL_NG) g = 0;
        tage_n_g[g]++;
        if (!tage_ok) tage_wrong_g[g]++;
    }

    /* 2. selector: score THEN learn (causal order) */
    {
        SelCtx c;
        build_ctx(snap, c);
        selector.score(c, resolve_direction, snap.sel_override);
        selector.learn(c, resolve_direction);
    }

    /* 3. TM scoring + training (hard regimes only) */
    if (snap.hard) {
        const bool ok = ((snap.vote >= 0) == resolve_direction);
        if (ok) right++; else wrong++;
        if (ok) hard_right++; else hard_wrong++;
        tm_update(&tm, snap.in, resolve_direction, &rng);
        trained++;
    } else {
        skipped++;
    }

    /* 4. roll every causal history forward (AFTER scoring and training) */
    roll_histories(snap.pc, resolve_direction ? 1u : 0u);

    /* 5. retire the snapshot */
    prediction_snapshots.erase(it);
}

void TageTMPredictor::roll_histories(uint64_t pc, uint8_t d) {
    const uint32_t iw = (uint32_t)((pc >> 2) & (uint64_t)(TM_LH_WIDE_ENTRIES - 1));
    lh_wide[iw] = ((lh_wide[iw] << 1) | d) & width_mask(TM_LH_WIDE_BITS);
    const uint32_t id = (uint32_t)((pc >> 2) & (uint64_t)(TM_LH_DEEP_ENTRIES - 1));
    lh_deep[id] = ((lh_deep[id] << 1) | d) & width_mask(TM_LH_DEEP_BITS);
}

/* ------------------------------------------------------------- reporting --- */

double TageTMPredictor::lit_mean() const {
    uint64_t lit_total = 0;
    for (int c = 0; c < TM_NUM_CLAUSES; c++) {
        const uint8_t *a = tm.aut + (size_t)c * (size_t)TM_NUM_INPUTS * 2u;
        for (int i = 0; i < TM_NUM_INPUTS; i++) {
            if (a[2 * i] > TM_NUM_STATES) lit_total++;
            if (a[2 * i + 1] > TM_NUM_STATES) lit_total++;
        }
    }
    return (double)lit_total / (double)TM_NUM_CLAUSES;
}

uint64_t TageTMPredictor::identity_max_err() const {
    long long mx = 0;
    /* global: (rescue - hurt) == (pure_wrong - sel_wrong) */
    {
        const long long lhs = (long long)selector.rescue() - (long long)selector.hurt();
        const long long rhs = (long long)tage_wrong - (long long)selector.wrong();
        const long long d = lhs - rhs;
        if (d > mx) mx = d;
        if (-d > mx) mx = -d;
    }
    for (int g = 0; g < SEL_NG; g++) {
        const long long lhs = (long long)selector.rescue_g(g)
                            - (long long)selector.hurt_g(g);
        const long long rhs = (long long)tage_wrong_g[g]
                            - (long long)selector.wrong_g(g);
        const long long d = lhs - rhs;
        if (d > mx) mx = d;
        if (-d > mx) mx = -d;
    }
    return (uint64_t)mx;
}

void TageTMPredictor::print_stats(uint64_t total_instrs) {
    const double tm_mpki = total_instrs
        ? (1000.0 * (double)wrong / (double)total_instrs) : 0.0;
    const double tm_acc = (right + wrong)
        ? (100.0 * (double)right / (double)(right + wrong)) : 0.0;
    const double tm_hacc = (hard_right + hard_wrong)
        ? (100.0 * (double)hard_right / (double)(hard_right + hard_wrong)) : 0.0;

    std::printf("PureTAGE wrong=%llu right=%llu acc=%.4f mpki=%.6f\n",
                (unsigned long long)tage_wrong,
                (unsigned long long)tage_right,
                (tage_right + tage_wrong)
                    ? (100.0 * (double)tage_right
                       / (double)(tage_right + tage_wrong)) : 0.0,
                total_instrs
                    ? (1000.0 * (double)tage_wrong / (double)total_instrs) : 0.0);

    std::printf("TM right=%llu wrong=%llu acc=%.4f mpki=%.6f hard_right=%llu "
                "hard_wrong=%llu hard_acc=%.4f trained=%llu skipped=%llu "
                "lit_mean=%.3f\n",
                (unsigned long long)right, (unsigned long long)wrong,
                tm_acc, tm_mpki,
                (unsigned long long)hard_right, (unsigned long long)hard_wrong,
                tm_hacc,
                (unsigned long long)trained, (unsigned long long)skipped,
                lit_mean());

    selector.report();

    for (int g = 0; g < SEL_NG; g++) {
        std::printf("TGBASE g=%d n=%llu wrong=%llu\n", g,
                    (unsigned long long)tage_n_g[g],
                    (unsigned long long)tage_wrong_g[g]);
    }

    std::printf("TAGE_TM_END mode=%s resolved=%llu instr=%llu "
                "unresolved_snapshots=%llu identity_max_err=%llu\n",
                TAGE_TM_MODE_NAME,
                (unsigned long long)resolved_total,
                (unsigned long long)total_instrs,
                (unsigned long long)prediction_snapshots.size(),
                (unsigned long long)identity_max_err());
}
