# tage_tm

基于 **Pure-TAGE 前端 + Tsetlin Machine (TM) 纠错器** 的混合条件分支方向预测器（架构 `P3c_sweet7b__sel_m2`），直接集成于官方 CBP2025 乱序仿真器并运行在真闭环模式。

---

## 1. 如何使用

### 环境依赖
- Linux x86-64、`g++`（支持 C++17）、`GNU Make`、`zlib` 开发包（`-lz`）、`python3`

### 编译
```bash
make -j$(nproc)      # 编译默认真闭环仿真器 -> ./cbp
make clean           # 清理 build/、./cbp 及 lib/ 中间产物
```

### 运行单条 Trace
将 CBP2025 官方 `.gz` trace 放在 `training_traces/<category>/`（或指定任意路径）后执行：
```bash
./cbp -E 1000000 training_traces/int/int_0_trace.gz
```
仿真结束会输出 CBP2025 原生 `CondDirect` MPKI（Full Simulation 与 50 Perc）、IPC 以及内部 Pure-TAGE / TM / Selector 统计。

### 批量运行与汇总
```bash
# 运行全部 105 条官方 trace（也支持 t6 / v13 / h6；支持断点续跑）
python3 scripts/run_suite.py --suite full105 --jobs 10 \
    --trace-dir ./training_traces \
    --out-dir results/closed_loop_full105

# 解析日志并生成 per_trace.csv / by_category.csv / summary.json / Markdown 汇总
python3 scripts/summarize_results.py --suite full105 \
    --run-dir results/closed_loop_full105 \
    --report docs/FULL105_RESULTS.md
```

---

## 2. 项目架构

整机由 **7.10 KiB Pure-TAGE 前端** + **15.4 KiB 非对称局部历史全局 TM 纠错器** + **4,096 × 4-bit 置信度分组 Selector** 组成，预测结果直接返回给 CBP2025 模拟器驱动真实乱序执行：

```mermaid
flowchart LR
    PC["Branch PC"] --> TAGE["Pure-TAGE 前端 (7.10 KiB)<br/>SC & Loop Predictor 关闭"]
    TAGE -->|"tage_pred, coarse[G0..G6],<br/>hard=(conf_level<3),<br/>BWHIST / IMLI / GHIST"| GATE{"hard == true ?<br/>(~8.7% 分支)"}
    GATE -->|"No (~91.3%)"| MUX["最终 MUX"]
    GATE -->|"Yes"| FEAT["40-bit 特征拼装<br/>PC8 + LH_asym8 + BW12 + IMLI4 + GH8"]
    FEAT --> TM["全局 TM (4,480 B)<br/>C=64, NS=64 (7b), T=12, S=10"]
    TM -->|"vote, margin, tm_dir"| SEL["Selector (4K×4b = 2,048 B)<br/>margin>=2 && ctr>=thr[coarse]"]
    TAGE -->|"tage_pred"| MUX
    TM -->|"tm_dir"| MUX
    SEL -->|"override"| MUX
    MUX -->|"final_pred"| SIM["CBP2025 模拟器"]
```

- **Pure-TAGE 前端**（`src/cbp2016_tage_sc_l_8kb.h`）：沿用 CBP2016 8 KB TAGE-SC-L 的 TAGE 主干，关闭 Statistical Corrector 与 Loop Predictor，同时只读共享 `BWHIST`、`IMLIcount`、`GHIST` 及置信度分组 `G0..G6`。
- **40-bit 特征与非对称局部历史**（`src/tage_tm_predictor.cc`）：
  - `PC[9:2]`（8b）+ `LH8`（8b）+ `BWHIST[11:0]`（12b）+ `IMLI >= {1,2,4}` & `IMLI & 1`（4b）+ `GHIST[7:0]`（8b）；
  - 局部历史由小宽表 `lh_wide`（`1,024 × 8b`）与大深表 `lh_deep`（`32,768 × 2b`）组成，按 `LH8 = {wide[7:2], deep[1:0]}` 保护最新 2 位免受 PC 冲突。
- **全局 TM 与置信度分组 Selector**（`src/tm.cc`、`src/selector.h`）：
  - 仅在低信心分支（`conf_level < 3`）触发 64 子句（32 正 + 32 负）投票与 Granmo Type-I/II 在线训练，平均激活率仅 `8.70%`；
  - Selector 按 `hash(PC>>2, coarse+1, tage_pred)` 索引 `4,096 × 4-bit` 有符号饱和计数器 `[-8, +7]`，仅当 `margin >= 2` 且 `ctr >= thr[coarse]`（`thr = {0, 99, 1, 1, 1, 2, 99}`）时覆写 TAGE。
- **严格因果更新**：分支解析时 Pure-TAGE 照常更新自身表项；纠错侧严格按 `计分 → Selector 更新 → (若 hard) TM 更新 → 滚动更新 lh_wide / lh_deep` 顺序执行。详细规格见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

## 3. 测试数据（面积 + MPKI）

### 3.1 存储面积账本

| 模块 | 结构配置 | Bits | Bytes | 占比 |
| --- | --- | ---: | ---: | ---: |
| Pure-TAGE 前端 | CBP2016 TAGE-SC-L（关闭 SC 与 Loop Predictor） | 58,168 | 7,271 | 31.6% |
| TM 自动机阵列 | 64 clauses × 40 inputs × 2 literals × 7-bit | 35,840 | 4,480 | 19.5% |
| 局部历史宽表 (`lh_wide`) | 1,024 entries × 8-bit | 8,192 | 1,024 | 4.4% |
| 局部历史深表 (`lh_deep`) | 32,768 entries × 2-bit | 65,536 | 8,192 | 35.6% |
| Selector 信任表 | 4,096 entries × 4-bit（signed `[-8, +7]`） | 16,384 | 2,048 | 8.9% |
| 共享历史寄存器余项 | BWHIST / IMLI / GHIST 控制余项 | 24 | 3 | <0.1% |
| **整机合计** | **22.48 KiB（2.73× 8.22 KiB TAGE-SC-L）** | **184,144** | **23,018** | **100.0%** |

### 3.2 CBP2025 Full-105 实测 MPKI

在全部 **105 条** CBP2025 官方 trace 上以真闭环模式测得（MPKI 越低越好，`50P MPKI` 为 CBP2025 官方 50 Perc 口径）：

| 类别 | Trace 数 | Pure-TAGE (7.10 KiB) | 8.22 KiB TAGE-SC-L | **TAGE-TM (22.48 KiB)** | 50P MPKI | IPC | 胜 Pure-TAGE | 胜 TAGE-SC-L |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `web` | 26 | 5.2869 | 5.1588 | **5.0862** | 4.9575 | 2.4314 | 26/26 | 17/26 |
| `media` | 4 | 1.4849 | 1.3807 | **1.3509** | 1.1871 | 5.7641 | 4/4 | 3/4 |
| `infra` | 16 | 3.4368 | 3.2801 | **3.3015** | 3.1115 | 2.7545 | 16/16 | 4/16 |
| `compress` | 8 | 3.1669 | 2.9830 | **3.0178** | 2.9754 | 4.4832 | 8/8 | 2/8 |
| `int` | 37 | 6.0529 | 5.7623 | **5.8195** | 5.8484 | 3.3815 | 37/37 | 14/37 |
| `fp` | 14 | 4.9015 | 4.5026 | **4.6942** | 4.9457 | 3.9184 | 14/14 | 0/14 |
| **Full-105 均值** | **105** | **4.9172** | **4.6880** | **4.7205** | **4.6939** | **3.2970** | **105/105** | **40/105** |

- 相比 7.10 KiB Pure-TAGE 前端：平均降低 **0.1967 MPKI**（105/105 全胜），闭合与 8.22 KiB TAGE-SC-L 差距的 **85.82%**。
- `web`（`5.0862` vs `5.1588`）与 `media`（`1.3509` vs `1.3807`）两大类均值已正面超越 8.22 KiB TAGE-SC-L。
- 全部 105 条逐条明细见 [`docs/FULL105_RESULTS.md`](docs/FULL105_RESULTS.md) 与 [`results/closed_loop_full105/per_trace.csv`](results/closed_loop_full105/per_trace.csv)。
