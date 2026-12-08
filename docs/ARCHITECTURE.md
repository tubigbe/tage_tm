# Architecture: `P3c_sweet7b__sel_m2`

Single-architecture extraction of the Round-3 frozen predictor
`r3_stage4_m2_p4b_105` (arm variant 0, selector `sel_m2`) onto the official
CBP2025 simulator. All multi-variant experiment machinery was removed; the
numeric behaviour is unchanged (proved by the shadow T6 bit-exact gate).

*   **Pure-TAGE front end** - the CBP2016 8 KB TAGE-SC-L from
    `src/cbp2016_tage_sc_l_8kb.h` with SC and LOOPPREDICTOR disabled
    (7,271 B). It is the only predictor the simulator scores in shadow mode.
*   **Tsetlin Machine** - 64 clauses (32 positive + 32 negative) over a 40-bit
    feature vector, trained **only** in the hard regimes (`conf_level < 3`).
*   **Selector** - 4,096 x 4-bit signed counters, regime-aware thresholds,
    `min_margin = 2`.

## 1. Hardware table ledger - 23,018 B

| Block | Geometry | Bits | Bytes |
| --- | --- | ---: | ---: |
| Pure-TAGE front end | CBP2016 TAGE-SC-L, SC + LOOPPREDICTOR off | 58,168 | 7,271 |
| TM automata | 64 clauses x 40 inputs x 2 literals x 7 b | 35,840 | 4,480 |
| LH wide table (`lh_wide`) | 1,024 entries x 8 b | 8,192 | 1,024 |
| LH deep table (`lh_deep`) | 32,768 entries x 2 b | 65,536 | 8,192 |
| Selector counters | 4,096 entries x 4 b (signed [-8,+7]) | 16,384 | 2,048 |
| TM control / registers | misc | 24 | 3 |
| **TM side subtotal** | | **125,976** | **15,747** |
| **Total** | | **184,144** | **23,018** |

Per-automaton hardware width is `ceil(log2(2 * TM_NUM_STATES)) = 7` bits
(state domain `[1, 128]`); the software model stores one byte per automaton
(5,120 B unpacked) and prints the packed figure at startup:

```
TAGE_TM_SIZE mode=... ta_bytes_packed=4480 lh_bytes=9216 sel_bytes=2048 \
             reg_bytes=3 tm_side_bytes=15747 tage_bytes=7271 total_bytes=23018
```

AREA ACCOUNTING WARNING: if the `lh_deep` table were indexed without the PC
mask (32,768 entries is 32x the wide table), the array would dominate area;
here it is indexed with `(pc >> 2) & 32767` exactly like the frozen source.

## 2. Feature vector - 40 bits, fixed order

| Bits | Field |
| --- | --- |
| `[0..7]` | PC[9:2] |
| `[8..15]` | LH8 - asymmetric local history, `ASYM_PROTECTED` concat |
| `[16..27]` | BWHIST[11:0] - backward-taken global history |
| `[28..30]` | IMLI >= {1, 2, 4} (thermometer) |
| `[31]` | IMLI & 1 (parity) |
| `[32..39]` | GHIST[7:0] - global history |

Local history is a two-layer asymmetric table:

```
iw = (pc >> 2) & 1023      wide = lh_wide[iw]     (8 b)
id = (pc >> 2) & 32767     deep = lh_deep[id]     (2 b)
LH8 = ((deep & 3) | ((wide >> 2) << 2)) & 0xFF   (ASYM_PROTECTED)
```

The two newest bits come from the deep table (many more entries, fewer high-PC
collisions), the remaining six from the wide table. Both tables roll forward by
one resolved direction after scoring and training.

## 3. Prediction flow (per conditional branch)

1.  `cbp2016_tage_sc_l_8kb.predict()` -> Pure-TAGE direction + regime
    (`tage_pred`, `alt_disagree`, `hit_tier`, `conf_level`, `u_zero`,
    `bwhist`, `imli`, `ghist`).
2.  `hard = (conf_level < 3)`.
3.  If hard: assemble the 40-bit vector and run `tm_vote_ex()` (one pass over
    64 clauses x 40 inputs). If not hard: the TM stays silent (zero vote) and is
    never trained.
4.  Selector decides whether to override:
    `override = hard && |vote| >= min_margin && ctr[index] >= thr[coarse]`,
    with `index = hash(pc>>2, coarse+1, tage_pred) >> (32-12)`.
5.  Snapshot `{pc, regime, hard, vote, pos, neg, in[40], override}` is stored
    keyed by the unique instruction id.
6.  Returned direction: `closed_loop` -> selector's final decision, `shadow` ->
    Pure-TAGE. The returned value is **the only** difference between the two
    builds.

## 4. Update flow (strictly serial, causal order)

`resolved_update(prediction_id, resolve)`:

1.  **Pure-TAGE score** (snapshot-aligned): global and per-coarse-group
    (G0..G6) right/wrong counters.
2.  **Selector score** - counts `n`, overrides, genuine flips, rescue, hurt,
    wrong; per group too. `score()` runs **before** `learn()`.
3.  **Selector learn** - move the counter only on a TM/TAGE *disagreement*
    (+1 if the TM was right, -1 if it was wrong), hard regimes only.
4.  **TM score + train** - hard regimes only: `tm_update()` with Type-I /
    Type-II feedback and the frozen RNG draw order.
5.  **Roll histories** - `lh_wide` and `lh_deep` shift in the resolved
    direction (after scoring and training, so features stay causal).
6.  **Erase the snapshot.**

## 5. TM core (frozen learning rule)

*   `TM_NUM_INPUTS = 40`, `TM_NUM_CLAUSES = 64` (32 positive + 32 negative),
    `TM_NUM_STATES = 64` (domain `[1, 128]`, initialised to 64).
*   `TM_THRESHOLD = 12` (vote dead-zone half width; alpha = T/(C/2) = 0.375).
*   `TM_S = 10.0` -> `p_inc = (S-1)/S = 0.9`, `p_dec = 1/S = 0.1`.
*   RNG: xorshift64 (13, 7, 17), seeded `x = 7 * 0x9E3779B97F4A7C15 +
    0x2545F4914F6CDD1D`, `rand = (x >> 11) * 2^-53`. This is the frozen
    "mode 1" stream; `mt19937` and `xorshift64*` were removed.
*   Empty-clause asymmetry is preserved: at *prediction* time an empty clause
    does not vote; at *training* time it counts as firing.
*   Feedback draw order is preserved exactly: `c = 0..63` (one draw, compare
    `<= p_clause_fb`), then Type-I literals `i = 0..39` as `2*i` before
    `2*i+1`. Type-II draws no random numbers.

## 6. Selector (`P3c_sweet7b__sel_m2`)

| Field | Value |
| --- | --- |
| counters | 4,096 x 4-bit signed `[-8, +7]`, init 0 |
| `min_margin` | 2 |
| `thr[7]` | `{0, 99, 1, 1, 1, 2, 99}` (>= 99 = never override in that group) |
| index | `h = (pc>>2); h ^= (coarse+1)*0x9E3779B1; h ^= tage_pred ? 0xC2B2AE35 : 0x27D4EB2F; h *= 0x9E3779B1; idx = h >> 20` |

Coarse groups: G0 BIM_WEAK, G1 BIM_STRONG, G2 TAG_LOW_DIS, G3 TAG_LOW_AGR,
G4a TAG_MID_DIS, G4b TAG_MID_AGR, G5 TAG_HIGH. `hard = conf_level < 3`.

## 7. Accounting identities (checked per trace and per group)

```
(rescue - hurt) == (pure_wrong - sel_wrong)          [global]
(rescue_g - hurt_g) == (tage_wrong_g - sel_wrong_g)  [per coarse group g]
```

Both are exact, not approximate: `score()` counts only *genuine* flips
(`override && tm_dir != tage_dir`), and every other branch contributes the same
amount to both sides. The predictor prints `identity_max_err` at the end; it
must be 0.

In **closed-loop** mode there is a second identity, on the simulator side:

```
native "CondDirect" MispBr (Full Simulation) == SEL wrong
```

(It held exactly on the sample traces and on the Round-3 closed-loop reference
set.) In shadow mode the simulator scores Pure-TAGE instead, so this does *not*
hold there by construction.

## 8. Closed loop vs shadow

| | `./cbp` (`TAGE_TM_CLOSED_LOOP=1`) | `./cbp_shadow` (`TAGE_TM_CLOSED_LOOP=0`) |
| --- | --- | --- |
| returned direction | selector's final decision | Pure-TAGE |
| simulator's `CondDirect` | the TM+selector result | Pure-TAGE result |
| TM / selector state | evolves with closed-loop feedback | identical code, but TAGE sees its own `pred_dir`, so trajectories differ slightly |
| use | production predictor, smoke identity | bit-exact comparison against the frozen Round-3 numbers |

Why the two builds are not numerically identical: the simulator feeds the
*returned* prediction back as `pred_dir` into `history_update()`, so closing
the loop changes Pure-TAGE's own state evolution. The shadow build is the one
that must reproduce `reference/r3_p3c_full105_ref.csv` bit for bit.

## 9. Build

```bash
cd /home/chenyoo/tage_tm
make clean && make -j12        # -> ./cbp
make shadow -j12               # -> ./cbp_shadow
```

Objects live in `build/closed_loop/` and `build/shadow/`; header
dependencies are tracked with `-MMD -MP`, so a header edit rebuilds what
depends on it. The simulator core in `lib/` builds itself into
`lib/libcbp.a`.

## 10. Provenance (byte-identical copied artifacts)

| File | sha256 |
| --- | --- |
| `cbp.h` | `8928ca251f9c93a0932572a15d942457ee5200f9b38fe08c3adbf05725e87dc5` |
| `src/cbp2016_tage_sc_l_8kb.h` | `d9fdcfd8f1a401759243d7dc57fb1811e9f34f82bb483cdee70e86de724cafbb` |
| `src/tage_regime.h` | `e3003389ac5284f235d37c7ce7887275904325a21bbe9376657d3d47b09b7304` |

Source of truth for the frozen semantics:
`/home/chenyoo/tm_cbp_sim/experiments/202611281202/20261129_r3_full105/arms/r3_stage4_m2_p4b_105/src/`.
Traces are symlinked, never copied:
`training_traces -> /home/chenyoo/tm_cbp_sim/training_traces`,
`sample_traces -> /home/chenyoo/tm_cbp_sim/sample_traces`.
