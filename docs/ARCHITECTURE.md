# TAGE-TM Architecture Specification (`P3c_sweet7b__sel_m2`)

TAGE-TM is a hybrid conditional branch direction predictor built on the official CBP2025 simulator:

- **Pure-TAGE frontend** (`src/cbp2016_tage_sc_l_8kb.h`, 7,271 B): CBP2016 8 KB TAGE-SC-L with both the Statistical Corrector (`SC`) and `LOOPPREDICTOR` disabled.
- **Global Tsetlin Machine corrector** (`src/tm.h`, `src/tm.cc`, `src/tage_tm_predictor.*`, 15,747 B total with local history and selector): 64 clauses (32 positive + 32 negative) over a 40-bit feature vector, activated and trained only in low-confidence regimes (`conf_level < 3`, ~8.7% of conditional branches).
- **Regime-aware Selector** (`src/selector.h`, 2,048 B): 4,096 × 4-bit signed saturating counters `[-8, +7]` with per-confidence-group thresholds and `min_margin = 2`.

## 1. Storage Budget (23,018 B = 22.48 KiB)

| Component | Geometry | Bits | Bytes | Share |
| --- | --- | ---: | ---: | ---: |
| Pure-TAGE frontend | CBP2016 TAGE-SC-L (SC & Loop Predictor off) | 58,168 | 7,271 | 31.6% |
| TM automata array | 64 clauses × 40 inputs × 2 literals × 7-bit | 35,840 | 4,480 | 19.5% |
| Local history wide (`lh_wide`) | 1,024 entries × 8-bit | 8,192 | 1,024 | 4.4% |
| Local history deep (`lh_deep`) | 32,768 entries × 2-bit | 65,536 | 8,192 | 35.6% |
| Selector table | 4,096 entries × 4-bit signed `[-8, +7]` | 16,384 | 2,048 | 8.9% |
| Shared history registers | BWHIST / IMLI / GHIST control bits | 24 | 3 | <0.1% |
| **TM side subtotal** | | **125,976** | **15,747** | **68.4%** |
| **Total predictor** | **2.73× 8.22 KiB TAGE-SC-L (8,419 B)** | **184,144** | **23,018** | **100.0%** |

Each Tsetlin Automaton spans `[1, 128]` (`TM_NUM_STATES = 64`), requiring `ceil(log2(128)) = 7` bits in hardware (stored as 1 byte per automaton in software for simplicity).

## 2. 40-bit Feature Vector

| Bit Range | Width | Feature | Source |
| --- | ---: | --- | --- |
| `[0..7]` | 8 | `PC[9:2]` | Branch PC |
| `[8..15]` | 8 | `LH8` | Asymmetric 2-layer local history (`ASYM_PROTECTED`) |
| `[16..27]` | 12 | `BWHIST[11:0]` | Backward-taken global history (shared from TAGE) |
| `[28..30]` | 3 | `IMLI >= {1, 2, 4}` | Thermometer encoding of loop counter (shared from TAGE) |
| `[31]` | 1 | `IMLI & 1` | Loop counter parity |
| `[32..39]` | 8 | `GHIST[7:0]` | Global branch history (shared from TAGE) |

### Asymmetric Local History (`LH_asym`)

```text
iw = (pc >> 2) & 1023      wide = lh_wide[iw]   (8-bit)
id = (pc >> 2) & 32767     deep = lh_deep[id]   (2-bit)
LH8 = ((deep & 0x3) | ((wide >> 2) << 2)) & 0xFF
```

The two most recent bits are protected against PC aliasing by the 32K-entry deep table, while bits `[7:2]` come from the compact 1K-entry wide table.

## 3. Prediction Pipeline (`get_cond_dir_prediction`)

1. Query **Pure-TAGE** to obtain `tage_pred`, coarse confidence group `coarse ∈ [G0..G6]`, `hard = (conf_level < 3)`, and read-only shared histories (`bwhist`, `imli`, `ghist`).
2. If `hard == false` (`G1 BIM_STRONG` or `G6 TAG_HIGH`, ~91.3% of branches), bypass TM inference and return `tage_pred` directly.
3. If `hard == true`, assemble the 40-bit feature vector and evaluate all 64 clauses (`pos` from clauses `0..31`, `neg` from clauses `32..63`), producing `vote = pos - neg`, `tm_dir = (vote >= 0)`, and `margin = |vote|`.
4. Query **Selector**:
   - `idx = hash(pc >> 2, coarse + 1, tage_pred) >> 20` (12-bit index)
   - `override = hard && (margin >= 2) && (ctr[idx] >= thr[coarse])`
   - Per-group threshold table: `thr[7] = {0, 99, 1, 1, 1, 2, 99}` (`99` disables override in strong groups `G1`/`G6`).
5. Save the prediction-time context into the in-flight snapshot map keyed by `(seq_no << 4) | piece`, and return `final_pred = override ? tm_dir : tage_pred` to the simulator.

## 4. Causal Update Pipeline (`resolved_update`)

When a conditional branch resolves at execution, Pure-TAGE updates its own tables normally, and the TM side updates strictly in causal order:

1. **Score**: Record Pure-TAGE and Selector accuracy using the saved snapshot.
2. **Selector Learn**: If `hard && (tm_ok != tage_ok)`, update `ctr[idx]` by `+1` (if TM was right, clamped to `+7`) or `-1` (if TAGE was right, clamped to `-8`).
3. **TM Update**: If `hard`, apply Granmo Type-I / Type-II feedback (`T = 12`, `S = 10.0`, `xorshift64` seed `7`) using the snapshot feature vector.
4. **Roll Local Histories**: Shift the true resolved direction into both `lh_wide[iw]` and `lh_deep[id]` for every resolved conditional branch.
5. **Release Snapshot**: Erase the entry from the in-flight snapshot map.

## 5. Build Modes

- `make` builds `./cbp` (`TAGE_TM_CLOSED_LOOP=1`, default): returns the final MUX prediction to the CBP2025 out-of-order simulator.
- `make shadow` builds `./cbp_shadow` (`TAGE_TM_CLOSED_LOOP=0`): returns `tage_pred` to the simulator while still running TM/Selector side scoring for diagnostic comparison.
