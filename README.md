# tage_tm

A hybrid conditional branch direction predictor combining a **Pure-TAGE frontend** with a **Tsetlin Machine (TM) corrector** (`P3c_sweet7b__sel_m2`), integrated into the official CBP2025 out-of-order simulator in true closed-loop mode.

---

## 1. Usage

### Requirements
- Linux x86-64, `g++` (C++17), `GNU Make`, `zlib` development headers (`-lz`), `python3`

### Build
```bash
make -j$(nproc)      # Build the closed-loop simulator -> ./cbp
make clean           # Remove build/, ./cbp, and lib/ build artifacts
```

### Run a Single Trace
Place CBP2025 `.gz` traces under `training_traces/<category>/` (or point to any path) and run:
```bash
./cbp -E 1000000 training_traces/int/int_0_trace.gz
```
The simulator prints native CBP2025 `CondDirect` MPKI (Full Simulation and 50 Perc), IPC, and internal Pure-TAGE / TM / Selector counters.

### Batch Evaluation & Summary
```bash
# Run all 105 official traces (also supports t6 / v13 / h6; resumable)
python3 scripts/run_suite.py --suite full105 --jobs 10 \
    --trace-dir ./training_traces \
    --out-dir results/closed_loop_full105

# Parse logs into per_trace.csv, by_category.csv, summary.json, and Markdown tables
python3 scripts/summarize_results.py --suite full105 \
    --run-dir results/closed_loop_full105 \
    --report docs/FULL105_RESULTS.md
```

---

## 2. Architecture

TAGE-TM pairs a **7.10 KiB Pure-TAGE frontend** with a **15.4 KiB asymmetric-local-history global Tsetlin Machine corrector** and a **4,096 × 4-bit regime-aware Selector**. The final MUX prediction is returned directly to the CBP2025 simulator to drive realistic out-of-order execution and misprediction recovery.

```mermaid
flowchart LR
    PC["Branch PC"] --> TAGE["Pure-TAGE Frontend (7.10 KiB)<br/>SC & Loop Predictor OFF"]
    TAGE -->|"tage_pred, coarse[G0..G6],<br/>hard=(conf_level<3),<br/>BWHIST / IMLI / GHIST"| GATE{"hard == true ?<br/>(~8.7% branches)"}
    GATE -->|"No (~91.3%)"| MUX["Final MUX"]
    GATE -->|"Yes"| FEAT["40-bit Feature Builder<br/>PC8 + LH_asym8 + BW12 + IMLI4 + GH8"]
    FEAT --> TM["Global TM (4,480 B)<br/>C=64, NS=64 (7b), T=12, S=10"]
    TM -->|"vote, margin, tm_dir"| SEL["Selector (4K×4b = 2,048 B)<br/>margin>=2 && ctr>=thr[coarse]"]
    TAGE -->|"tage_pred"| MUX
    TM -->|"tm_dir"| MUX
    SEL -->|"override"| MUX
    MUX -->|"final_pred"| SIM["CBP2025 Simulator"]
```

- **Pure-TAGE Frontend** (`src/cbp2016_tage_sc_l_8kb.h`): CBP2016 8 KB TAGE-SC-L backbone with both the Statistical Corrector and Loop Predictor disabled; exposes read-only `BWHIST`, `IMLIcount`, `GHIST`, and confidence group `G0..G6`.
- **40-bit Feature Vector & Asymmetric Local History** (`src/tage_tm_predictor.cc`):
  - `PC[9:2]` (8b) + `LH8` (8b) + `BWHIST[11:0]` (12b) + `IMLI >= {1,2,4}` & `IMLI & 1` (4b) + `GHIST[7:0]` (8b).
  - Local history splits into a compact wide table `lh_wide` (`1,024 × 8b`) and an alias-resistant deep table `lh_deep` (`32,768 × 2b`), concatenated as `LH8 = {wide[7:2], deep[1:0]}` to protect the 2 newest bits from PC collisions.
- **Global TM & Regime-Aware Selector** (`src/tm.cc`, `src/selector.h`):
  - Only low-confidence branches (`conf_level < 3`, `8.70%` mean activation rate) invoke the 64-clause (32 positive + 32 negative) TM vote and Granmo Type-I/II online update.
  - The Selector indexes `4,096 × 4-bit` signed saturating counters `[-8, +7]` via `hash(PC>>2, coarse+1, tage_pred)` and overrides TAGE iff `margin >= 2` and `ctr >= thr[coarse]` (`thr = {0, 99, 1, 1, 1, 2, 99}`).
- **Strict Causal Update**: On branch resolution, Pure-TAGE updates its own tables normally while the corrector executes strictly in order: `score -> selector.learn -> (if hard) tm_update -> roll lh_wide & lh_deep`. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for full details.

---

## 3. Benchmark Results (Area + MPKI)

### 3.1 Storage Budget

| Component | Geometry | Bits | Bytes | Share |
| --- | --- | ---: | ---: | ---: |
| Pure-TAGE frontend | CBP2016 TAGE-SC-L (SC & Loop Predictor off) | 58,168 | 7,271 | 31.6% |
| TM automata array | 64 clauses × 40 inputs × 2 literals × 7-bit | 35,840 | 4,480 | 19.5% |
| Local history wide (`lh_wide`) | 1,024 entries × 8-bit | 8,192 | 1,024 | 4.4% |
| Local history deep (`lh_deep`) | 32,768 entries × 2-bit | 65,536 | 8,192 | 35.6% |
| Selector table | 4,096 entries × 4-bit signed `[-8, +7]` | 16,384 | 2,048 | 8.9% |
| Shared history registers | BWHIST / IMLI / GHIST control bits | 24 | 3 | <0.1% |
| **Total** | **22.48 KiB (2.73× 8.22 KiB TAGE-SC-L)** | **184,144** | **23,018** | **100.0%** |

### 3.2 CBP2025 Full-105 MPKI

Measured in closed-loop mode across all **105** official CBP2025 traces (lower MPKI is better; `50P MPKI` is the official CBP2025 50-percent warmup metric):

| Category | Traces | Pure-TAGE (7.10 KiB) | 8.22 KiB TAGE-SC-L | **TAGE-TM (22.48 KiB)** | 50P MPKI | IPC | Wins vs Pure-TAGE | Wins vs TAGE-SC-L |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `web` | 26 | 5.2869 | 5.1588 | **5.0862** | 4.9575 | 2.4314 | 26/26 | 17/26 |
| `media` | 4 | 1.4849 | 1.3807 | **1.3509** | 1.1871 | 5.7641 | 4/4 | 3/4 |
| `infra` | 16 | 3.4368 | 3.2801 | **3.3015** | 3.1115 | 2.7545 | 16/16 | 4/16 |
| `compress` | 8 | 3.1669 | 2.9830 | **3.0178** | 2.9754 | 4.4832 | 8/8 | 2/8 |
| `int` | 37 | 6.0529 | 5.7623 | **5.8195** | 5.8484 | 3.3815 | 37/37 | 14/37 |
| `fp` | 14 | 4.9015 | 4.5026 | **4.6942** | 4.9457 | 3.9184 | 14/14 | 0/14 |
| **Full-105 Mean** | **105** | **4.9172** | **4.6880** | **4.7205** | **4.6939** | **3.2970** | **105/105** | **40/105** |

- **vs. 7.10 KiB Pure-TAGE**: `-0.1967` MPKI on average (`105/105` wins), closing **85.82%** of the gap to 8.22 KiB TAGE-SC-L.
- Outperforms 8.22 KiB TAGE-SC-L on category averages for both `web` (`5.0862` vs `5.1588`) and `media` (`1.3509` vs `1.3807`), and wins `40/105` individual traces.
- Full per-trace results are available in [`docs/FULL105_RESULTS.md`](docs/FULL105_RESULTS.md) and [`results/closed_loop_full105/per_trace.csv`](results/closed_loop_full105/per_trace.csv).
