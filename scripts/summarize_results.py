#!/usr/bin/env python3
"""Parse CBP2025 simulation logs and produce clean MPKI / IPC summary tables.

Reads <run-dir>/logs/*.log for the requested suite, extracts simulator-native
CondDirect metrics (Full Simulation and 50 Perc) plus predictor stats, merges
baseline MPKI from reference/cbp2025_baselines_105.csv when present, and writes:

    <run-dir>/per_trace.csv
    <run-dir>/by_category.csv
    <run-dir>/summary.json
    <report path>            (optional Markdown report via --report)
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

SUITES = ("t6", "v13", "h6", "full105")
CATEGORIES = ("web", "media", "infra", "compress", "int", "fp")
NUM_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")

STORAGE_LEDGER = {
    "pure_tage_bytes": 7271,
    "tm_automata_bytes_packed": 4480,
    "lh_wide_bytes": 1024,
    "lh_deep_bytes": 8192,
    "selector_bytes": 2048,
    "shared_reg_bytes": 3,
    "tm_side_subtotal_bytes": 15747,
    "total_bytes": 23018,
    "total_kib": round(23018 / 1024.0, 2),
    "scl_8kb_bytes": 8419,
    "ratio_vs_scl_8kb": round(23018 / 8419.0, 2),
}


def norm_trace(name: str) -> str:
    text = (name or "").strip()
    if text.lower().endswith(".gz"):
        text = text[:-3]
    if text.lower().endswith("_trace"):
        text = text[:-6]
    return text


def numbers_in(text: str) -> list[float]:
    return [float(tok.replace(",", "")) for tok in NUM_RE.findall(text)]


def parse_kv(line: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for tok in line.split()[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            if k:
                out[k] = v
    return out


def parse_log(text: str) -> dict:
    data: dict = {
        "instr": None,
        "cycles": None,
        "ipc": None,
        "cond_br": None,
        "misp_br": None,
        "mpki": None,
        "mpki_50p": None,
        "pure_tage_inloop_mpki": None,
        "hard_rate": None,
    }
    lines = text.splitlines()

    for i, line in enumerate(lines):
        if ("BRANCH PREDICTION MEASUREMENTS" in line
                and "Full Simulation" in line
                and "DIRECT CONDITIONAL" not in line):
            for j in range(i + 1, min(i + 16, len(lines))):
                if "CondDirect" in lines[j]:
                    vals = numbers_in(lines[j].split("CondDirect", 1)[1])
                    if len(vals) >= 4:
                        data["cond_br"] = int(round(vals[0]))
                        data["misp_br"] = int(round(vals[1]))
                        data["mpki"] = vals[3]
                    break
            break

    for i, line in enumerate(lines):
        if ("DIRECT CONDITIONAL BRANCH PREDICTION MEASUREMENTS" in line
                and "Full Simulation" in line):
            for j in range(i + 1, min(i + 16, len(lines))):
                row = lines[j].strip()
                if not row or "Instr" in row:
                    continue
                vals = numbers_in(row)
                if len(vals) >= 9:
                    data["instr"] = int(round(vals[0]))
                    data["cycles"] = int(round(vals[1]))
                    data["ipc"] = vals[2]
                break
            break

    for i, line in enumerate(lines):
        if ("DIRECT CONDITIONAL BRANCH PREDICTION MEASUREMENTS" in line
                and "50 Perc instructions" in line):
            for j in range(i + 1, min(i + 16, len(lines))):
                row = lines[j].strip()
                if not row or "Instr" in row:
                    continue
                vals = numbers_in(row)
                if len(vals) >= 9:
                    data["mpki_50p"] = vals[8]
                break
            break

    for raw in lines:
        line = raw.strip()
        if line.startswith("PureTAGE "):
            kv = parse_kv(line)
            if "mpki" in kv:
                data["pure_tage_inloop_mpki"] = float(kv["mpki"])
        elif line.startswith("TM "):
            kv = parse_kv(line)
            if "trained" in kv and "skipped" in kv:
                tr = int(kv["trained"])
                sk = int(kv["skipped"])
                tot = tr + sk
                data["hard_rate"] = (tr / tot) if tot > 0 else 0.0

    return data


def read_runlist(path: Path) -> list[str]:
    names: list[str] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        if s.lower().endswith(".gz"):
            s = s[:-3]
        names.append(s)
    return names


def load_baselines(path: Path) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    if not path.is_file():
        return out
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            key = norm_trace(row["trace"])
            out[key] = {
                "pure_tage_mpki": float(row["pure_tage_mpki"]),
                "tage_sc_l_8kb_mpki": float(row["tage_sc_l_8kb_mpki"]),
            }
    return out


def mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def fmt(val: float | None, digits: int = 4) -> str:
    return "-" if val is None else f"{val:.{digits}f}"


def write_report(path: Path, rows: list[dict], cat_rows: list[dict], summary: dict) -> None:
    lines: list[str] = []
    lines.append("# CBP2025 Full-105 Benchmark Results")
    lines.append("")
    lines.append("## 1. Storage Budget")
    lines.append("")
    lines.append("| Component | Geometry | Bytes | Share |")
    lines.append("| --- | --- | ---: | ---: |")
    lines.append("| Pure-TAGE frontend | CBP2016 TAGE-SC-L (SC & Loop Predictor off) | 7,271 | 31.6% |")
    lines.append("| TM automata array | 64 clauses × 40 inputs × 2 literals × 7-bit | 4,480 | 19.5% |")
    lines.append("| Local history wide (`lh_wide`) | 1,024 entries × 8-bit | 1,024 | 4.4% |")
    lines.append("| Local history deep (`lh_deep`) | 32,768 entries × 2-bit | 8,192 | 35.6% |")
    lines.append("| Selector table | 4,096 entries × 4-bit signed `[-8, +7]` | 2,048 | 8.9% |")
    lines.append("| Shared history registers | BWHIST / IMLI / GHIST control bits | 3 | <0.1% |")
    lines.append("| **Total** | **22.48 KiB (2.73× 8.22 KiB TAGE-SC-L)** | **23,018** | **100.0%** |")
    lines.append("")
    lines.append("## 2. Full-105 Overall & Per-Category MPKI")
    lines.append("")
    lines.append("All MPKI numbers are lower-is-better. `50P MPKI` is the official CBP2025 50-percent warmup metric; `IPC` is from Full Simulation.")
    lines.append("")
    lines.append("| Category | Traces | Pure-TAGE (7.10 KiB) | 8.22 KiB TAGE-SC-L | **TAGE-TM (22.48 KiB)** | 50P MPKI | IPC | Wins vs Pure-TAGE | Wins vs TAGE-SC-L |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for c in cat_rows:
        lines.append(
            f"| `{c['category']}` | {c['n']} | {c['pure_tage_mpki']:.4f} | {c['tage_sc_l_8kb_mpki']:.4f} | "
            f"**{c['tage_tm_mpki']:.4f}** | {c['tage_tm_50p_mpki']:.4f} | {c['ipc']:.4f} | "
            f"{c['wins_vs_pure']}/{c['n']} | {c['wins_vs_scl']}/{c['n']} |"
        )
    lines.append(
        f"| **All** | **{summary['total_traces']}** | **{summary['mean_pure_tage_mpki']:.4f}** | "
        f"**{summary['mean_tage_sc_l_8kb_mpki']:.4f}** | **{summary['mean_tage_tm_mpki']:.4f}** | "
        f"**{summary['mean_tage_tm_50p_mpki']:.4f}** | **{summary['mean_ipc']:.4f}** | "
        f"**{summary['wins_vs_pure']}/{summary['total_traces']}** | **{summary['wins_vs_scl']}/{summary['total_traces']}** |"
    )
    lines.append("")
    lines.append(
        f"- **vs. Pure-TAGE frontend**: `{summary['mean_tage_tm_mpki'] - summary['mean_pure_tage_mpki']:+.4f}` MPKI "
        f"({summary['wins_vs_pure']}/{summary['total_traces']} wins), closing "
        f"**{summary['gap_closure_vs_scl_pct']:.2f}%** of the gap to 8.22 KiB TAGE-SC-L."
    )
    lines.append(
        f"- **Mean low-confidence activation rate (`hard_rate`)**: `{summary['mean_hard_rate'] * 100:.2f}%` "
        "(remaining branches bypass TM inference and training directly)."
    )
    lines.append("")
    lines.append("## 3. All 105 Traces")
    lines.append("")
    lines.append("| # | Trace | Category | Pure-TAGE | 8.22 KiB TAGE-SC-L | **TAGE-TM** | 50P MPKI | IPC | Δ vs Pure | Δ vs SCL |")
    lines.append("| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")

    ordered: list[dict] = []
    for cat in CATEGORIES:
        cat_items = [r for r in rows if r["category"] == cat]
        cat_items.sort(key=lambda x: int(re.search(r"(\d+)$", norm_trace(x["trace"])).group(1))
                       if re.search(r"(\d+)$", norm_trace(x["trace"])) else 0)
        ordered.extend(cat_items)

    for idx, r in enumerate(ordered, 1):
        dp = r["pure_tage_mpki"] - r["tage_tm_mpki"]
        ds = r["tage_sc_l_8kb_mpki"] - r["tage_tm_mpki"]
        lines.append(
            f"| {idx} | `{norm_trace(r['trace'])}` | `{r['category']}` | "
            f"{r['pure_tage_mpki']:.4f} | {r['tage_sc_l_8kb_mpki']:.4f} | **{r['tage_tm_mpki']:.4f}** | "
            f"{r['tage_tm_50p_mpki']:.4f} | {r['ipc']:.4f} | {dp:+.4f} | {ds:+.4f} |"
        )
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description="Summarize CBP2025 TAGE-TM simulation logs.")
    ap.add_argument("--suite", choices=SUITES, default="full105")
    ap.add_argument("--run-dir", required=True, help="Directory containing logs/*.log")
    ap.add_argument("--baselines", default=None, help="Baseline CSV (default: reference/cbp2025_baselines_105.csv)")
    ap.add_argument("--report", default=None, help="Optional Markdown output path")
    args = ap.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    run_dir = Path(args.run_dir)
    if not run_dir.is_absolute():
        run_dir = repo_root / run_dir
    logs_dir = run_dir / "logs"

    runlist = read_runlist(repo_root / "runlists" / f"{args.suite}.txt")
    base_path = Path(args.baselines) if args.baselines else (repo_root / "reference" / "cbp2025_baselines_105.csv")
    baselines = load_baselines(base_path)

    rows: list[dict] = []
    missing: list[str] = []
    for trace in runlist:
        lp = logs_dir / f"{trace}.log"
        if not lp.is_file():
            missing.append(trace)
            continue
        parsed = parse_log(lp.read_text(encoding="utf-8", errors="replace"))
        if parsed["mpki"] is None or parsed["instr"] is None:
            missing.append(trace)
            continue
        key = norm_trace(trace)
        cat = trace.split("_", 1)[0]
        base = baselines.get(key, {})
        pure_mpki = base.get("pure_tage_mpki", parsed["pure_tage_inloop_mpki"])
        scl_mpki = base.get("tage_sc_l_8kb_mpki")
        rows.append({
            "trace": key,
            "category": cat,
            "instr": parsed["instr"],
            "cond_br": parsed["cond_br"],
            "misp_br": parsed["misp_br"],
            "tage_tm_mpki": parsed["mpki"],
            "tage_tm_50p_mpki": parsed["mpki_50p"],
            "ipc": parsed["ipc"],
            "hard_rate": parsed["hard_rate"],
            "pure_tage_mpki": pure_mpki,
            "tage_sc_l_8kb_mpki": scl_mpki,
        })

    if missing:
        print(f"ERROR: missing or incomplete logs ({len(missing)}): {missing[:10]}", file=sys.stderr)
        return 1

    per_trace_fields = [
        "trace", "category", "instr", "cond_br", "misp_br",
        "tage_tm_mpki", "tage_tm_50p_mpki", "ipc", "hard_rate",
        "pure_tage_mpki", "tage_sc_l_8kb_mpki",
    ]
    with open(run_dir / "per_trace.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=per_trace_fields)
        w.writeheader()
        for r in rows:
            w.writerow({
                k: (f"{r[k]:.6f}" if isinstance(r[k], float) else r[k])
                for k in per_trace_fields
            })

    cat_rows: list[dict] = []
    for cat in CATEGORIES:
        sub = [r for r in rows if r["category"] == cat]
        if not sub:
            continue
        cat_rows.append({
            "category": cat,
            "n": len(sub),
            "pure_tage_mpki": mean([r["pure_tage_mpki"] for r in sub]),
            "tage_sc_l_8kb_mpki": mean([r["tage_sc_l_8kb_mpki"] for r in sub]),
            "tage_tm_mpki": mean([r["tage_tm_mpki"] for r in sub]),
            "tage_tm_50p_mpki": mean([r["tage_tm_50p_mpki"] for r in sub]),
            "ipc": mean([r["ipc"] for r in sub]),
            "hard_rate": mean([r["hard_rate"] for r in sub]),
            "wins_vs_pure": sum(1 for r in sub if r["tage_tm_mpki"] < r["pure_tage_mpki"]),
            "wins_vs_scl": sum(1 for r in sub if r["tage_tm_mpki"] < r["tage_sc_l_8kb_mpki"]),
        })

    cat_fields = [
        "category", "n", "pure_tage_mpki", "tage_sc_l_8kb_mpki",
        "tage_tm_mpki", "tage_tm_50p_mpki", "ipc", "hard_rate",
        "wins_vs_pure", "wins_vs_scl",
    ]
    with open(run_dir / "by_category.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cat_fields)
        w.writeheader()
        for c in cat_rows:
            w.writerow({
                k: (f"{c[k]:.6f}" if isinstance(c[k], float) else c[k])
                for k in cat_fields
            })

    mean_pure = mean([r["pure_tage_mpki"] for r in rows])
    mean_scl = mean([r["tage_sc_l_8kb_mpki"] for r in rows])
    mean_tm = mean([r["tage_tm_mpki"] for r in rows])
    gap_closure = ((mean_pure - mean_tm) / (mean_pure - mean_scl) * 100.0) if (mean_pure != mean_scl) else 0.0

    summary = {
        "suite": args.suite,
        "total_traces": len(rows),
        "storage": STORAGE_LEDGER,
        "mean_pure_tage_mpki": mean_pure,
        "mean_tage_sc_l_8kb_mpki": mean_scl,
        "mean_tage_tm_mpki": mean_tm,
        "mean_tage_tm_50p_mpki": mean([r["tage_tm_50p_mpki"] for r in rows]),
        "mean_ipc": mean([r["ipc"] for r in rows]),
        "mean_hard_rate": mean([r["hard_rate"] for r in rows]),
        "gap_closure_vs_scl_pct": gap_closure,
        "wins_vs_pure": sum(1 for r in rows if r["tage_tm_mpki"] < r["pure_tage_mpki"]),
        "wins_vs_scl": sum(1 for r in rows if r["tage_tm_mpki"] < r["tage_sc_l_8kb_mpki"]),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    if args.report:
        rep_path = Path(args.report)
        if not rep_path.is_absolute():
            rep_path = repo_root / rep_path
        write_report(rep_path, rows, cat_rows, summary)

    print(
        f"Summarized {len(rows)} traces: TAGE-TM={mean_tm:.4f} MPKI "
        f"(50P={summary['mean_tage_tm_50p_mpki']:.4f}), Pure-TAGE={mean_pure:.4f}, "
        f"8.22KB TAGE-SC-L={mean_scl:.4f}, wins_vs_pure={summary['wins_vs_pure']}/{len(rows)}, "
        f"wins_vs_scl={summary['wins_vs_scl']}/{len(rows)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
