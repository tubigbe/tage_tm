# tage_tm — 架构 A（`P3c_sweet7b__sel_m2`）独立真闭环 CBP2025 仓库

> 从 Round-3 冻结臂 `r3_stage4_m2_p4b_105`（variant 0，选择器 `sel_m2`）抽出的**单架构**实现，直接跑 CBP2025 官方仿真器的**真闭环（True Closed-Loop）**模式。全部多臂 / 多变体实验脚手架已删除；数值行为由 shadow 构建对冻结 R3 CSV 的 bit-exact 门控保证。

| | |
| --- | --- |
| 预测器 | Pure-TAGE 前端（7.10 KiB）+ TM 纠错侧（15.4 KiB）+ 选择器 |
| 存储账本 | **23,018 B = 22.48 KiB**（`TAGE_TM_SIZE ... total_bytes=23018`） |
| 闭环构建 | `./cbp`（`TAGE_TM_CLOSED_LOOP=1`），仿真器计分 TM+选择器的最终决策 |
| 影子构建 | `./cbp_shadow`（`TAGE_TM_CLOSED_LOOP=0`），仿真器计分 Pure-TAGE，用于 bit-exact 对照 |
| Full-105 真闭环 | **105/105** 完成，G1–G4 门控 **PASS** |

## 1. 存储账本（23,018 B = 22.48 KiB）

| 块 | 几何 | bits | Bytes |
| --- | --- | ---: | ---: |
| Pure-TAGE 前端 | CBP2016 TAGE-SC-L，关闭 SC + LOOPPREDICTOR | 58,168 | 7,271 |
| TM automata | 64 clauses x 40 inputs x 2 literals x 7 b | 35,840 | 4,480 |
| LH wide (`lh_wide`) | 1,024 entries x 8 b | 8,192 | 1,024 |
| LH deep (`lh_deep`) | 32,768 entries x 2 b | 65,536 | 8,192 |
| Selector | 4,096 entries x 4 b（signed [-8,+7]） | 16,384 | 2,048 |
| TM 控制 / 寄存器 | misc | 24 | 3 |
| **合计** | | **184,144** | **23,018** |

启动时打印的自检行：

```
TAGE_TM_SIZE mode=closed_loop ta_bytes_packed=4480 lh_bytes=9216 sel_bytes=2048 \
             reg_bytes=3 tm_side_bytes=15747 tage_bytes=7271 total_bytes=23018
```

## 2. 快速开始

```bash
cd /home/chenyoo/tage_tm

# 真闭环（返回选择器最终决策，仿真器计分它）
make clean && make -j10          # -> ./cbp

# 影子对照（返回 Pure-TAGE，用于对冻结 R3 数值做 bit-exact 回归）
make shadow -j10                 # -> ./cbp_shadow
make clean                       # 同时清理 build/、cbp、cbp_shadow 与 lib/ 对象

# 跑一个套件（t6 / h6 / v13 / full105），支持断点续跑与原子落盘
python3 scripts/run_suite.py --suite full105 --mode closed-loop \
    --jobs 10 --out-dir results/closed_loop_full105

# 核验 + 自动生成零手抄报告
python3 scripts/verify_and_compare.py --mode closed-loop --suite full105 \
    --run-dir results/closed_loop_full105 \
    --report docs/CLOSED_LOOP_FULL105_REPORT.md
```

## 3. Full-105 真闭环实测总表

以下数字**全部**取自同次运行的 `results/closed_loop_full105/summary.json`，单位为 MPKI（越低越好），`50P` 为 CBP2025 官方 50 Perc 口径。

| 指标 | 值 |
| --- | ---: |
| `completed_traces` | **105 / 105** |
| `mean_native_mpki`（真闭环 CondDirect） | **4.7205** |
| `mean_50p_mpki`（50 Perc） | **4.6939** |
| `mean_pure_mpki`（闭环内 Pure-TAGE） | 4.9857 |
| `mean_ref_pure_mpki`（R3 冻结 Pure-TAGE） | 4.9172 |
| `mean_ref_shadow_mpki`（R3 Shadow） | 4.7245 |
| `mean_ref_scl_mpki`（8.22 KB TAGE-SC-L） | 4.6880 |
| `mean_ipc` | 3.2970 |
| `mean_hard_rate` | 0.087030 |
| `gap_closure_vs_scl_pct` | 85.81 % |
| `wins_vs_pure` / `wins_vs_pure_r3` / `wins_vs_scl` | 105/105 / 105/105 / 40/105 |
| `cl_minus_shadow_mean` / `cl_minus_shadow_max_abs` | -0.003980 / 0.104650 |
| `identity_max_err` | **0** |
| `native_vs_sel_max_diff` | **0** |
| `branch_count_closure_max_err` | **0** |
| `hist25_matched` | **25 / 25** |
| `hist25_max_abs_misp_diff` | **0** |

六大类明细（`True CL` 为真闭环实测，`R3 Shadow` 为冻结影子基准）：

| 类别 | n | 8.22KB TAGE-SC-L | R3 Shadow | **True CL** | 50P MPKI | IPC | 胜 vs SCL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `web` | 26 | 5.1588 | 5.0859 | **5.0862** | 4.9575 | 2.43 | 17/26 |
| `media` | 4 | 1.3807 | 1.3593 | **1.3510** | 1.1870 | 5.76 | 3/4 |
| `infra` | 16 | 3.2801 | 3.2986 | **3.3015** | 3.1115 | 2.75 | 4/16 |
| `compress` | 8 | 2.9830 | 3.0164 | **3.0178** | 2.9754 | 4.48 | 2/8 |
| `int` | 37 | 5.7623 | 5.8321 | **5.8195** | 5.8484 | 3.38 | 14/37 |
| `fp` | 14 | 4.5026 | 4.6931 | **4.6942** | 4.9457 | 3.92 | 0/14 |

## 4. 门控

| 门控 | 判据 | 实测 | 结论 |
| --- | --- | --- | --- |
| **G1_COMPLETE** | completed == 105 且所有 exit code 0 | 105/105 | **PASS** |
| **G2_IDENTITY** | `identity_max_err == 0` | 0 | **PASS** |
| **G3_NATIVE_ALIGN** | `native_vs_sel_max_diff == 0` 且 `branch_count_closure_max_err == 0` | 0 / 0 | **PASS** |
| **G4_HIST25_BITEXACT** | 25/25 历史闭环 6 项最大差全为 0 | 25/25, max diff 0 | **PASS** |
| **G5_WINS_AND_DRIFT** | 胜场 / 漂移统计可计算（信息性） | drift mean -0.003980 | **PASS** |

最终：`gates.PASS = true`。

## 5. 文档

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) — 架构、特征向量、预测/更新流程、选择器与不变量
- [`docs/CLOSED_LOOP_FULL105_REPORT.md`](docs/CLOSED_LOOP_FULL105_REPORT.md) — Full-105 真闭环完整验证报告（核心结论、G1–G5、6 大类对比、CL vs Shadow 漂移审计、25 条历史 bit-exact 证明、105 条逐条明细）

## 6. 复现性纪律

- 预测器**完全确定性**：同一二进制、同一 trace，重复运行结果 bit-exact。
- 历史 25 条闭环（2026-12-07 归档）在本仓库重跑后 6 项计数器最大绝对差为 **0**，见报告第 5 节。
- shadow 构建对冻结 R3 CSV（`reference/r3_p3c_full105_ref.csv`）逐条 bit-exact：`pure_tage_wrong` / `sel_wrong` / `sel_rescue` / `sel_hurt` / `tmv_trained` 全为 0。
- 105 条官方 trace（约 14 GB）**不入库**：`training_traces` / `sample_traces` 是指向主仓库的符号链接，`*.gz` 在 `.gitignore` 中；`build/`、`cbp`、`cbp_shadow`、`*.o`、`*.a`、`results/*/logs/` 同样不入库。
