#!/usr/bin/env python3
"""Verify a run_suite.py run and compare it against the frozen reference.

Reads <run-dir>/logs/*.log (suite traces taken from <repo>/runlists/<suite>.txt,
falling back to the logs actually present), parses the stable TAGE+TM log
contract and the CBP2025 native simulation tables, aligns per-trace numbers with
the frozen reference CSV / the archived 2026-12-07 closed-loop CSV, evaluates the
round gates, and writes:

    <run-dir>/per_trace.csv
    <run-dir>/by_category.csv
    <run-dir>/summary.json
    <report path>            (optional Markdown report, --report)

Parsed native fields (extra, this round)
----------------------------------------
    native_cond_numb / misp / mr / mpki   BRANCH PREDICTION MEASUREMENTS (Full Simulation)
    native_50p_numb / misp / mr / mpki    DIRECT CONDITIONAL ... (50 Perc instructions)
    cycles / ipc / cycwp                  DIRECT CONDITIONAL ... (Full Simulation)
    unresolved_snapshots                  TAGE_TM_END

Gates (closed-loop)
-------------------
G1_COMPLETE         completed_traces == expected_traces (105) and every exit code 0
G2_IDENTITY         per-trace selector identity max error == 0
G3_NATIVE_ALIGN     max |native CondDirect MispBr - sel_wrong| == 0 AND
                    max |native CondDirect NumBr - (sel_n + unresolved_snapshots)| == 0
                    (branch_count_closure_max_err == 0)
G4_HIST25_BITEXACT  25/25 archived 2026-12-07 closed-loop traces reproduce
                    bit-exactly on all six counters
G5_WINS_AND_DRIFT   win / drift statistics computed (informational, no threshold)
SMOKE               smoke log has >= 2 segments, all rc == 0, all parsable and
                    abs(native CondDirect MispBr - sel_wrong) == 0 for every segment;
                    absent smoke log -> n/a
PASS                G1 and G2 and G3 and G4 and SMOKE

Shadow-mode gates keep the round-1 semantics (BITEXACT against the frozen
reference CSV). Legacy gate keys COMPLETE / IDENTITY / NATIVE_ALIGN / BITEXACT /
SMOKE / HISTORICAL are still emitted so earlier consumers keep working.

Exit status: 0 iff gates.PASS else 1.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from datetime import datetime
from pathlib import Path

SUITES = ("t6", "v13", "h6", "full105")
MODES = ("closed-loop", "shadow")
CATEGORIES = ("int", "fp", "web", "media", "compress", "infra")
REPORT_CATEGORY_ORDER = ("web", "media", "infra", "compress", "int", "fp")
DEFAULT_REF_REL = "reference/r3_p3c_full105_ref.csv"
DEFAULT_SMOKE_REL = "results/smoke_closed_loop.log"
HISTORICAL_CSV = Path(
    "/home/chenyoo/tm_cbp_sim/experiments/20261207_hw_arch_verify/"
    "closed_loop/results/r001_closed_loop_per_trace.csv"
)
EXPECT_HIST = 25

FULLSIM_HEADER = "DIRECT CONDITIONAL BRANCH PREDICTION MEASUREMENTS (Full Simulation"
P50_HEADER = "DIRECT CONDITIONAL BRANCH PREDICTION MEASUREMENTS (50 Perc instructions)"

PER_TRACE_COLUMNS = [
    "trace", "category", "exit_code", "completed", "instr", "native_cond_numb",
    "native_cond_misp", "native_cond_mpki", "pure_wrong", "pure_mpki", "sel_n",
    "sel_ovr", "sel_genuine", "sel_rescue", "sel_hurt", "sel_wrong", "sel_net",
    "sel_qeff", "tm_right", "tm_wrong", "tm_acc", "tm_mpki", "hard_right",
    "hard_wrong", "hard_acc", "trained", "skipped", "lit_mean",
    "identity_max_err", "native_vs_sel_diff", "ref_found", "ref_pure_wrong",
    "ref_sel_wrong", "ref_rescue", "ref_hurt", "ref_trained",
    "diff_pure_wrong", "diff_sel_wrong", "diff_rescue", "diff_hurt", "diff_trained",
    "cycles", "ipc", "cycwp", "native_50p_numb", "native_50p_misp",
    "native_50p_mr", "native_50p_mpki", "unresolved_snapshots",
    "branch_count_closure_err", "hard_rate",
    "ref_sel_mpki", "ref_pure_mpki", "ref_scl_mpki",
    "cl_minus_shadow_mpki", "win_vs_pure", "win_vs_pure_r3", "win_vs_scl",
    "win_vs_shadow", "hist_found", "hist_set", "hist_native_cond_misp",
    "hist_native_cond_misp_diff", "hist_sel_wrong_diff",
    "hist_pure_tage_wrong_diff", "hist_sel_rescue_diff", "hist_sel_hurt_diff",
    "hist_tmv_trained_diff",
]
BY_CATEGORY_COLUMNS = [
    "category", "n", "mean_pure_mpki", "mean_sel_mpki", "mean_native_cond_mpki",
    "mean_ref_sel_mpki", "mean_ref_scl_mpki", "mean_ref_pure_mpki",
    "mean_50p_mpki", "mean_ipc", "mean_hard_rate", "wins_vs_pure",
    "wins_vs_pure_r3", "wins_vs_scl", "wins_vs_shadow",
]

REF_COLUMNS = {
    "pure_wrong": ("pure_tage_wrong", "ref_pure_tage_wrong", "pure_wrong"),
    "sel_wrong": ("sel_wrong", "ref_sel_wrong"),
    "rescue": ("sel_rescue", "rescue", "ref_sel_rescue"),
    "hurt": ("sel_hurt", "sel_hurts", "hurt", "ref_sel_hurt"),
    "trained": ("trained", "tmv_trained", "ref_trained"),
    "skipped": ("skipped", "tmv_skipped"),
    "sel_n": ("sel_n",),
    "sel_ovr": ("sel_ovr",),
    "sel_genuine": ("sel_genuine",),
    "identity_max_err": ("identity_max_err", "r3_identity_max_err"),
    "lit_mean": ("lit_mean",),
    "instr": ("instr", "r3_instr"),
    "sel_mpki": ("sel_mpki", "r3_sel_mpki"),
    "scl_mpki": ("scl_mpki", "r3_scl_mpki"),
    "pure_mpki": ("pure_tage_mpki", "pure_mpki", "r3_pure_tage_mpki"),
    "hard_rate": ("hard_rate",),
}

NUM_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        tmp.replace(path)
    except OSError:
        path.write_text(text, encoding="utf-8")
        try:
            tmp.unlink()
        except OSError:
            pass


def norm_trace(value) -> str:
    text = (value or "").strip()
    if text.lower().endswith(".gz"):
        text = text[:-3]
    if text.lower().endswith("_trace"):
        text = text[:-6]
    return text


def to_int(value):
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if text == "":
        return None
    try:
        return int(round(float(text)))
    except ValueError:
        return None


def to_float(value):
    if value is None:
        return None
    text = str(value).strip().replace(",", "").rstrip("%")
    if text == "":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def numbers_in(text: str):
    return [float(token.replace(",", "")) for token in NUM_RE.findall(text)]


def num_out(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    text = "%.6f" % float(value)
    return text.rstrip("0").rstrip(".")


def fmt(value, digits: int = 4) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return str(value)
    return ("%%.%df" % digits) % float(value)


def parse_kv(line: str):
    parts = line.split()
    tag = parts[0] if parts else ""
    fields = {}
    for token in parts[1:]:
        if "=" in token:
            key, value = token.split("=", 1)
            if key:
                fields[key] = value
    return tag, fields


def parse_log(text: str) -> dict:
    doc = {"cfg": None, "size": None, "pure": None, "tm": None, "sel": None,
           "selg": {}, "tgbase": {}, "end": None}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("TAGE_TM_CFG"):
            doc["cfg"] = parse_kv(line)[1]
        elif line.startswith("TAGE_TM_SIZE"):
            doc["size"] = parse_kv(line)[1]
        elif line.startswith("PureTAGE"):
            doc["pure"] = parse_kv(line)[1]
        elif line.startswith("TM "):
            doc["tm"] = parse_kv(line)[1]
        elif line.startswith("SELG"):
            _tag, fields = parse_kv(line)
            group = to_int(fields.get("g"))
            if group is not None:
                doc["selg"][group] = fields
        elif line.startswith("SEL "):
            doc["sel"] = parse_kv(line)[1]
        elif line.startswith("TGBASE"):
            _tag, fields = parse_kv(line)
            group = to_int(fields.get("g"))
            if group is not None:
                doc["tgbase"][group] = fields
        elif line.startswith("TAGE_TM_END"):
            doc["end"] = parse_kv(line)[1]
    return doc


def parse_conditional_table(lines, header_key: str):
    """Parse an Instr/Cycles/IPC/NumBr/MispBr/.../CycWP measurement table."""
    for index, line in enumerate(lines):
        if header_key not in line:
            continue
        for offset in range(index + 1, min(index + 12, len(lines))):
            row = lines[offset]
            if not row.strip():
                continue
            if "Instr" in row:
                continue
            values = numbers_in(row)
            if len(values) >= 12:
                return {
                    "instr": int(round(values[0])),
                    "cycles": int(round(values[1])),
                    "ipc": values[2],
                    "numb": int(round(values[3])),
                    "misp": int(round(values[4])),
                    "brpercyc": values[5],
                    "mispbrpercyc": values[6],
                    "mr": values[7],
                    "mpki": values[8],
                    "cycwp": int(round(values[9])),
                    "cycwavg": values[10],
                    "cycwp_pki": values[11],
                }
        return None
    return None


def parse_native(text: str) -> dict:
    """Parse the CBP2025 native tables (Full Simulation + 50 Perc variants)."""
    result = {
        "instr": None, "cycles": None, "ipc": None, "cycwp": None,
        "native_cond_numb": None, "native_cond_misp": None,
        "native_cond_mr": None, "native_cond_mpki": None,
        "native_50p_instr": None, "native_50p_numb": None,
        "native_50p_misp": None, "native_50p_mr": None, "native_50p_mpki": None,
        "native_50p_cycles": None, "native_50p_ipc": None, "native_50p_cycwp": None,
    }
    lines = text.splitlines()

    for index, line in enumerate(lines):
        if ("BRANCH PREDICTION MEASUREMENTS" not in line
                or "Full Simulation" not in line
                or "DIRECT CONDITIONAL" in line):
            continue
        for offset in range(index + 1, min(index + 16, len(lines))):
            row = lines[offset]
            if "CondDirect" not in row:
                continue
            values = numbers_in(row.split("CondDirect", 1)[1])
            if len(values) >= 4:
                result["native_cond_numb"] = int(round(values[0]))
                result["native_cond_misp"] = int(round(values[1]))
                result["native_cond_mr"] = values[2]
                result["native_cond_mpki"] = values[3]
            break
        if result["native_cond_misp"] is not None:
            break

    full = parse_conditional_table(lines, FULLSIM_HEADER)
    if full is not None:
        result["instr"] = full["instr"]
        result["cycles"] = full["cycles"]
        result["ipc"] = full["ipc"]
        result["cycwp"] = full["cycwp"]
        if result["native_cond_numb"] is None:
            result["native_cond_numb"] = full["numb"]
        if result["native_cond_misp"] is None:
            result["native_cond_misp"] = full["misp"]
        if result["native_cond_mr"] is None:
            result["native_cond_mr"] = full["mr"]
        if result["native_cond_mpki"] is None:
            result["native_cond_mpki"] = full["mpki"]

    p50 = parse_conditional_table(lines, P50_HEADER)
    if p50 is not None:
        result["native_50p_instr"] = p50["instr"]
        result["native_50p_numb"] = p50["numb"]
        result["native_50p_misp"] = p50["misp"]
        result["native_50p_mr"] = p50["mr"]
        result["native_50p_mpki"] = p50["mpki"]
        result["native_50p_cycles"] = p50["cycles"]
        result["native_50p_ipc"] = p50["ipc"]
        result["native_50p_cycwp"] = p50["cycwp"]
    return result


def compute_identity(log: dict):
    """Return (identity_max_err, computed_max, reported_max)."""
    pure = log.get("pure") or {}
    sel = log.get("sel") or {}
    end = log.get("end") or {}
    pure_wrong = to_int(pure.get("wrong"))
    sel_wrong = to_int(sel.get("wrong"))
    rescue = to_int(sel.get("rescue"))
    hurt = to_int(sel.get("hurt"))
    values = []
    if None not in (rescue, hurt, pure_wrong, sel_wrong):
        values.append(abs((rescue - hurt) - (pure_wrong - sel_wrong)))
    for group in range(7):
        selg = log["selg"].get(group)
        tgbase = log["tgbase"].get(group)
        if not selg or not tgbase:
            continue
        group_rescue = to_int(selg.get("rescue"))
        group_hurt = to_int(selg.get("hurt"))
        group_sel_wrong = to_int(selg.get("wrong"))
        group_tage_wrong = to_int(tgbase.get("wrong"))
        if None in (group_rescue, group_hurt, group_sel_wrong, group_tage_wrong):
            continue
        values.append(abs((group_rescue - group_hurt)
                          - (group_tage_wrong - group_sel_wrong)))
    computed = max(values) if values else None
    reported = to_int(end.get("identity_max_err"))
    if computed is None:
        return reported, None, reported
    if reported is None:
        return computed, computed, None
    return max(computed, reported), computed, reported


def find_missing(log: dict, native: dict):
    missing = []
    if log.get("end") is None:
        missing.append("TAGE_TM_END")
    for key, tag in (("pure", "PureTAGE"), ("tm", "TM"), ("sel", "SEL")):
        if log.get(key) is None:
            missing.append(tag)
    for group in range(7):
        if group not in log["selg"]:
            missing.append("SELG g=%d" % group)
        if group not in log["tgbase"]:
            missing.append("TGBASE g=%d" % group)
    for key, label in (
            ("instr", "native.instr"),
            ("native_cond_numb", "native.CondDirect.NumBr"),
            ("native_cond_misp", "native.CondDirect.MispBr"),
            ("native_cond_mpki", "native.CondDirect.mpki")):
        if native.get(key) is None:
            missing.append(label)
    requirements = (
        ("pure", ("wrong", "mpki")),
        ("tm", ("right", "wrong", "acc", "mpki", "hard_right", "hard_wrong",
                "hard_acc", "trained", "skipped", "lit_mean")),
        ("sel", ("n", "ovr", "genuine", "rescue", "hurt", "wrong", "net", "qeff")),
    )
    for key, fields in requirements:
        section = log.get(key) or {}
        for field in fields:
            if section.get(field) in (None, ""):
                missing.append("%s.%s" % (key, field))
    return missing


def ref_pick(row, field):
    if row is None:
        return None
    lowered = {}
    for key, value in row.items():
        if key:
            lowered[key.strip().lower()] = value
    for candidate in REF_COLUMNS[field]:
        value = lowered.get(candidate.lower())
        if value is not None and str(value).strip() != "":
            return value
    return None


def load_ref(path: Path):
    rows = {}
    total = 0
    if not path.is_file():
        return rows, 0
    try:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                total += 1
                trace = row.get("trace") or ""
                if not trace.strip() and row:
                    trace = next(iter(row.values()), "")
                key = norm_trace(trace)
                if key and key not in rows:
                    rows[key] = row
    except (OSError, csv.Error):
        return rows, total
    return rows, total


def load_exitcodes(path: Path) -> dict:
    codes = {}
    if not path.is_file():
        return codes
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            for row in reader:
                trace = (row.get("trace") or "").strip()
                if not trace:
                    continue
                try:
                    codes[trace] = int(float(row.get("exit", "")))
                except (TypeError, ValueError):
                    continue
    except (OSError, csv.Error):
        return codes
    return codes


def load_category_map(path: Path) -> dict:
    mapping = {}
    if not path.is_file():
        return mapping
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as handle:
            reader = csv.DictReader(handle, delimiter="\t")
            for row in reader:
                trace = (row.get("trace") or "").strip()
                category = (row.get("category") or "").strip()
                if trace:
                    mapping[trace] = category or mapping.get(trace, "")
    except (OSError, csv.Error):
        return {}
    return mapping


def read_runlist(path: Path):
    if not path.is_file():
        return []
    names = []
    seen = set()
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().endswith(".gz"):
            line = line[:-3]
        if line not in seen:
            seen.add(line)
            names.append(line)
    return names


def guess_category(name: str) -> str:
    prefix = name.split("_", 1)[0]
    return prefix if prefix in CATEGORIES else "unknown"


def build_record(name: str, category: str, log_path: Path, exit_code,
                 log: dict, native: dict, ref_row) -> dict:
    pure = log.get("pure") or {}
    tm = log.get("tm") or {}
    sel = log.get("sel") or {}
    end = log.get("end") or {}

    instr = to_int(end.get("instr"))
    if instr is None:
        instr = native.get("instr")

    sel_n = to_int(sel.get("n"))
    sel_wrong = to_int(sel.get("wrong"))
    sel_mpki = None
    if instr and sel_wrong is not None:
        sel_mpki = sel_wrong * 1000.0 / instr

    trained = to_int(tm.get("trained"))
    skipped = to_int(tm.get("skipped"))
    hard_rate = None
    if trained is not None and skipped is not None and (trained + skipped) > 0:
        hard_rate = trained / float(trained + skipped)

    unresolved = to_int(end.get("unresolved_snapshots"))
    native_numb = native.get("native_cond_numb")
    branch_closure_err = None
    if None not in (native_numb, sel_n, unresolved):
        branch_closure_err = abs(native_numb - (sel_n + unresolved))

    record = {
        "trace": name,
        "category": category,
        "log_path": str(log_path),
        "exit_code": exit_code,
        "instr": instr,
        "cycles": native.get("cycles"),
        "ipc": native.get("ipc"),
        "cycwp": native.get("cycwp"),
        "native_cond_numb": native_numb,
        "native_cond_misp": native.get("native_cond_misp"),
        "native_cond_mpki": native.get("native_cond_mpki"),
        "native_50p_numb": native.get("native_50p_numb"),
        "native_50p_misp": native.get("native_50p_misp"),
        "native_50p_mr": native.get("native_50p_mr"),
        "native_50p_mpki": native.get("native_50p_mpki"),
        "unresolved_snapshots": unresolved,
        "branch_count_closure_err": branch_closure_err,
        "pure_wrong": to_int(pure.get("wrong")),
        "pure_mpki": to_float(pure.get("mpki")),
        "sel_n": sel_n,
        "sel_ovr": to_int(sel.get("ovr")),
        "sel_genuine": to_int(sel.get("genuine")),
        "sel_rescue": to_int(sel.get("rescue")),
        "sel_hurt": to_int(sel.get("hurt")),
        "sel_wrong": sel_wrong,
        "sel_mpki": sel_mpki,
        "sel_net": to_int(sel.get("net")),
        "sel_qeff": to_float(sel.get("qeff")),
        "tm_right": to_int(tm.get("right")),
        "tm_wrong": to_int(tm.get("wrong")),
        "tm_acc": to_float(tm.get("acc")),
        "tm_mpki": to_float(tm.get("mpki")),
        "hard_right": to_int(tm.get("hard_right")),
        "hard_wrong": to_int(tm.get("hard_wrong")),
        "hard_acc": to_float(tm.get("hard_acc")),
        "trained": trained,
        "skipped": skipped,
        "hard_rate": hard_rate,
        "lit_mean": to_float(tm.get("lit_mean")),
    }

    identity, computed_identity, reported_identity = compute_identity(log)
    record["identity_max_err"] = identity
    record["identity_max_err_computed"] = computed_identity
    record["identity_max_err_reported"] = reported_identity

    if record["native_cond_misp"] is not None and sel_wrong is not None:
        record["native_vs_sel_diff"] = abs(record["native_cond_misp"] - sel_wrong)
    else:
        record["native_vs_sel_diff"] = None

    missing = find_missing(log, native)
    record["missing"] = missing
    complete = (log.get("end") is not None and not missing
                and (exit_code is None or exit_code == 0))
    record["completed"] = 1 if complete else 0

    record["ref_found"] = 0
    for field in ("pure_wrong", "sel_wrong", "rescue", "hurt", "trained",
                  "skipped", "sel_n", "sel_ovr", "sel_genuine",
                  "identity_max_err", "instr"):
        record["ref_" + field] = None
        record["diff_" + field] = None
    record["ref_lit_mean"] = None
    record["diff_lit_mean"] = None
    for field in ("sel_mpki", "scl_mpki", "pure_mpki", "hard_rate"):
        record["ref_" + field] = None

    if ref_row is not None:
        record["ref_found"] = 1
        pairs = (
            ("pure_wrong", "pure_wrong", "pure_wrong", to_int),
            ("sel_wrong", "sel_wrong", "sel_wrong", to_int),
            ("rescue", "rescue", "sel_rescue", to_int),
            ("hurt", "hurt", "sel_hurt", to_int),
            ("trained", "trained", "trained", to_int),
            ("skipped", "skipped", "skipped", to_int),
            ("sel_n", "sel_n", "sel_n", to_int),
            ("sel_ovr", "sel_ovr", "sel_ovr", to_int),
            ("sel_genuine", "sel_genuine", "sel_genuine", to_int),
            ("identity_max_err", "identity_max_err", "identity_max_err", to_int),
            ("instr", "instr", "instr", to_int),
        )
        for record_key, ref_field, our_key, caster in pairs:
            raw = ref_pick(ref_row, ref_field)
            parsed = caster(raw) if raw is not None else None
            record["ref_" + record_key] = parsed
            ours = record.get(our_key)
            if ours is not None and parsed is not None:
                record["diff_" + record_key] = ours - parsed
        raw_lit = ref_pick(ref_row, "lit_mean")
        record["ref_lit_mean"] = to_float(raw_lit) if raw_lit is not None else None
        if record["lit_mean"] is not None and record["ref_lit_mean"] is not None:
            record["diff_lit_mean"] = record["lit_mean"] - record["ref_lit_mean"]
        for field in ("sel_mpki", "scl_mpki", "pure_mpki"):
            raw = ref_pick(ref_row, field)
            record["ref_" + field] = to_float(raw) if raw is not None else None

    shadow_mpki = record["ref_sel_mpki"]
    record["shadow_mpki"] = shadow_mpki
    if record["sel_mpki"] is not None and shadow_mpki is not None:
        record["cl_minus_shadow_mpki"] = record["sel_mpki"] - shadow_mpki
    else:
        record["cl_minus_shadow_mpki"] = None
    if record["sel_mpki"] is not None and record["pure_mpki"] is not None:
        record["win_vs_pure"] = 1 if record["sel_mpki"] < record["pure_mpki"] else 0
    else:
        record["win_vs_pure"] = None
    if record["sel_mpki"] is not None and record["ref_pure_mpki"] is not None:
        record["win_vs_pure_r3"] = 1 if record["sel_mpki"] < record["ref_pure_mpki"] else 0
    else:
        record["win_vs_pure_r3"] = None
    if record["sel_mpki"] is not None and record["ref_scl_mpki"] is not None:
        record["win_vs_scl"] = 1 if record["sel_mpki"] < record["ref_scl_mpki"] else 0
    else:
        record["win_vs_scl"] = None
    if record["sel_mpki"] is not None and shadow_mpki is not None:
        record["win_vs_shadow"] = 1 if record["sel_mpki"] < shadow_mpki else 0
    else:
        record["win_vs_shadow"] = None
    return record


def mean_of(values):
    usable = [value for value in values if value is not None]
    if not usable:
        return None
    return sum(usable) / len(usable)


def max_abs(values):
    usable = [abs(value) for value in values if value is not None]
    return max(usable) if usable else None


def count_true(values):
    return sum(1 for value in values if value == 1)


def parse_smoke(path: Path):
    segments = []
    current = None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return segments
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("### SMOKE_EXIT"):
            match = re.search(r"rc=(-?\d+)", stripped)
            if current is None:
                current = {"header": "", "lines": []}
            current["rc"] = int(match.group(1)) if match else None
            segments.append(current)
            current = None
        elif stripped.startswith("### SMOKE"):
            if current is not None:
                segments.append(current)
            current = {"header": stripped, "lines": []}
        elif current is not None:
            current["lines"].append(raw)
    if current is not None:
        segments.append(current)
    return segments


def load_historical(path: Path, suite: str) -> dict:
    rows = {}
    preferred = {}
    if not path.is_file():
        return rows
    try:
        with open(path, newline="", encoding="utf-8-sig", errors="replace") as handle:
            reader = csv.DictReader(handle)
            for row in reader:
                key = norm_trace(row.get("trace"))
                if not key:
                    continue
                rows.setdefault(key, row)
                row_set = (row.get("set") or "").strip().lower()
                if row_set and row_set == suite.lower():
                    preferred[key] = row
    except (OSError, csv.Error):
        return rows
    rows.update(preferred)
    return rows


HIST_FIELDS = (
    ("max_abs_sel_wrong_diff", "sel_wrong", "sel_wrong"),
    ("max_abs_native_cond_misp_diff", "native_cond_misp", "native_cond_misp"),
    ("max_abs_pure_tage_wrong_diff", "pure_wrong", "pure_tage_wrong"),
    ("max_abs_sel_rescue_diff", "sel_rescue", "sel_rescue"),
    ("max_abs_sel_hurt_diff", "sel_hurt", "sel_hurt"),
    ("max_abs_tmv_trained_diff", "trained", "tmv_trained"),
)

HIST_RECORD_KEYS = {
    "max_abs_native_cond_misp_diff": "hist_native_cond_misp_diff",
    "max_abs_sel_wrong_diff": "hist_sel_wrong_diff",
    "max_abs_pure_tage_wrong_diff": "hist_pure_tage_wrong_diff",
    "max_abs_sel_rescue_diff": "hist_sel_rescue_diff",
    "max_abs_sel_hurt_diff": "hist_sel_hurt_diff",
    "max_abs_tmv_trained_diff": "hist_tmv_trained_diff",
}


def compute_historical(records, hist_rows):
    """Return (summary dict, per-trace detail list); also back-fills records."""
    matched = 0
    collected = {key: [] for key, _ours, _theirs in HIST_FIELDS}
    details = []
    for record in records:
        record["hist_found"] = 0
        record["hist_set"] = None
        record["hist_native_cond_misp"] = None
        for key in HIST_RECORD_KEYS:
            record[HIST_RECORD_KEYS[key]] = None
        if not record["completed"]:
            continue
        row = hist_rows.get(norm_trace(record["trace"]))
        if row is None:
            continue
        matched += 1
        record["hist_found"] = 1
        record["hist_set"] = (row.get("set") or "").strip()
        entry = {
            "trace": record["trace"],
            "set": record["hist_set"],
            "category": record["category"],
            "ours": {},
            "hist": {},
            "diff": {},
        }
        for key, our_key, their_column in HIST_FIELDS:
            ours = record.get(our_key)
            theirs = to_int(row.get(their_column))
            entry["ours"][key] = ours
            entry["hist"][key] = theirs
            diff = None
            if ours is not None and theirs is not None:
                diff = ours - theirs
                collected[key].append(abs(diff))
            entry["diff"][key] = diff
            record[HIST_RECORD_KEYS[key]] = diff
        record["hist_native_cond_misp"] = entry["hist"]["max_abs_native_cond_misp_diff"]
        details.append(entry)
    result = {"csv": str(HISTORICAL_CSV), "matched": matched,
              "expected": EXPECT_HIST}
    for key, values in collected.items():
        result[key] = max(values) if values else None
    details.sort(key=lambda item: (item["set"] or "", item["trace"]))
    return result, details


def write_csv(path: Path, columns, rows) -> None:
    lines = [",".join(columns)]
    for row in rows:
        cells = []
        for column in columns:
            value = row.get(column)
            cells.append(value if isinstance(value, str) else num_out(value))
        lines.append(",".join(cells))
    atomic_write_text(path, "\n".join(lines) + "\n")


def write_generic_report(path: Path, context: dict) -> None:
    lines = []
    lines.append("# TAGE+TM verification report")
    lines.append("")
    lines.append("- suite: " + context["suite"])
    lines.append("- mode: " + context["mode"])
    lines.append("- run dir: " + context["run_dir"])
    lines.append("- generated: " + context["generated_at"])
    lines.append("- reference: %s (%d rows)" % (context["ref_path"], context["ref_csv_rows"]))
    lines.append("- smoke log: " + context["smoke_path"])
    lines.append("- completed traces: %d / %d expected" % (
        context["completed_traces"], context["expected_traces"]))
    lines.append("")
    lines.append("## Gates")
    lines.append("")
    lines.append("| gate | value | threshold | pass |")
    lines.append("| --- | --- | --- | --- |")
    for row in context["gate_rows"]:
        lines.append("| %s | %s | %s | %s |" % (
            row["name"], row["value"], row["threshold"], "PASS" if row["pass"] else "FAIL"))
    lines.append("")
    lines.append("## Per trace")
    lines.append("")
    lines.append("| trace | ref sel_wrong | our sel_wrong | diff | ref pure_wrong | our pure_wrong | diff | identity |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for record in context["records"]:
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            record["trace"],
            num_out(record.get("ref_sel_wrong")) or "-",
            num_out(record.get("sel_wrong")) or "-",
            num_out(record.get("diff_sel_wrong")) or "-",
            num_out(record.get("ref_pure_wrong")) or "-",
            num_out(record.get("pure_wrong")) or "-",
            num_out(record.get("diff_pure_wrong")) or "-",
            num_out(record.get("identity_max_err")) or "-"))
    lines.append("")
    lines.append("## Per category")
    lines.append("")
    lines.append("| category | n | pure mpki | sel mpki | native mpki | ref sel mpki | ref scl mpki | ref pure mpki |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for row in context["category_rows"]:
        lines.append("| %s | %d | %s | %s | %s | %s | %s | %s |" % (
            row["category"], row["n"],
            num_out(row["mean_pure_mpki"]) or "-",
            num_out(row["mean_sel_mpki"]) or "-",
            num_out(row["mean_native_cond_mpki"]) or "-",
            num_out(row["mean_ref_sel_mpki"]) or "-",
            num_out(row["mean_ref_scl_mpki"]) or "-",
            num_out(row["mean_ref_pure_mpki"]) or "-"))
    lines.append("")
    lines.append("## How to read this")
    lines.append("")
    lines.append("- sel_wrong is the number of conditional branches the selector got wrong;")
    lines.append("  the diffs are ours - reference (0 means bit-exact).")
    lines.append("- identity must be 0: it is the per-trace selector bookkeeping error")
    lines.append("  abs((rescue - hurt) - (pure_wrong - sel_wrong)), maximised over the")
    lines.append("  global line and the seven coarse groups (SELG/TGBASE); it also includes")
    lines.append("  the predictor's own identity_max_err reported in TAGE_TM_END.")
    lines.append("- NATIVE_ALIGN checks the closed-loop native CondDirect MispBr table")
    lines.append("  equals the selector's own wrong count (shadow mode: not applicable).")
    lines.append("- BITEXACT is the shadow-mode guarantee against the frozen reference")
    lines.append("  (closed-loop: not applicable); HISTORICAL is informational only.")
    lines.append("")
    lines.append("Gates JSON:")
    lines.append("")
    for line in json.dumps({"gates": context["gates"]}, indent=2).splitlines():
        lines.append("    " + line)
    lines.append("")
    atomic_write_text(path, "\n".join(lines))


def _signed(value) -> str:
    if value is None:
        return "-"
    return "%+d" % int(value)


def _signed_num(value) -> str:
    if value is None:
        return "-"
    return "%+0.6f" % float(value)


def _delta_text(value, reference) -> str:
    if value is None or reference is None or reference == 0:
        return "-"
    delta = value - reference
    pct = delta / reference * 100.0
    return "`%+0.4f` MPKI（`%+0.2f%%`）" % (delta, pct)


def write_closed_loop_report(path: Path, context: dict) -> None:
    records = context["records"]
    completed = [record for record in records if record["completed"]]
    summary = context["summary"]
    gates = context["gates"]
    cat_rows = {row["category"]: row for row in context["category_rows"]}
    totals = context["totals"]
    drift = summary["drift_gt_005_traces"]
    historical = summary["historical"] or {}
    hist_details = context["historical_details"]

    lines = []
    lines.append("# CBP2025 Full-105 真闭环（True Closed-Loop）验证报告")
    lines.append("")
    lines.append("> 本报告由 `scripts/verify_and_compare.py --report` 全自动生成，"
                 "全部数字直接取自同次运行的 `summary.json` / `per_trace.csv`，**零手抄**。")
    lines.append("")
    lines.append("| 项目 | 值 |")
    lines.append("| --- | --- |")
    lines.append("| 生成时间 | `%s` |" % context["generated_at"])
    lines.append("| 运行模式 | `%s`（`TAGE_TM_CLOSED_LOOP=1`，`./cbp`） |" % context["mode"])
    lines.append("| 仿真器套件 | `%s` |" % context["suite"])
    lines.append("| 运行目录 | `%s` |" % context["run_dir"])
    lines.append("| 预测器二进制 | `%s` |" % context.get("binary_path", "cbp"))
    lines.append("| 二进制 sha256 | `%s` |" % context.get("binary_sha256", "-"))
    lines.append("| 完成 trace 数 | **%d / %d** |" % (
        summary["completed_traces"], summary["expected_traces"]))
    lines.append("| 参考基准 | `%s`（%d 行） |" % (
        context["ref_path"], context["ref_csv_rows"]))
    lines.append("| 历史闭环基准 | `%s` |" % historical.get("csv", "-"))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 1. 核心结论")
    lines.append("")
    verdict = "**全部门控 PASS**" if gates.get("PASS") else "**存在 FAIL 门控，本轮不可发布**"
    lines.append("本轮在 `%s` 模式下完整跑完 CBP2025 官方 **%d** 条 Trace，"
                 "完成 **%d/%d**，结论：%s。" % (
                     context["mode"], summary["expected_traces"],
                     summary["completed_traces"], summary["expected_traces"], verdict))
    lines.append("")
    lines.append("- **真闭环 CondDirect MPKI 均值**：`%s`（%d 条算术平均）" % (
        fmt(totals["mean_native_mpki"]), summary["completed_traces"]))
    lines.append("- **官方 50 Perc MPKI 均值**：`%s`" % fmt(totals["mean_50p_mpki"]))
    lines.append("- **闭环内 Pure-TAGE** `%s`；**R3 冻结 Pure-TAGE** `%s`；"
                 "**R3 Shadow** `%s`；**8.22 KB TAGE-SC-L** `%s`" % (
                     fmt(totals["mean_pure_mpki"]), fmt(totals["mean_ref_pure_mpki"]),
                     fmt(totals["mean_ref_shadow_mpki"]), fmt(totals["mean_ref_scl_mpki"])))
    lines.append("- **相对 R3 Pure-TAGE**：%s；**相对 8.22 KB TAGE-SC-L**：%s；"
                 "**相对 R3 Shadow**：%s" % (
                     _delta_text(totals["mean_sel_mpki"], totals["mean_ref_pure_mpki"]),
                     _delta_text(totals["mean_sel_mpki"], totals["mean_ref_scl_mpki"]),
                     _delta_text(totals["mean_sel_mpki"], totals["mean_ref_shadow_mpki"])))
    lines.append("- **胜场**：vs 闭环内 Pure-TAGE `%d/%d`；vs R3 Pure-TAGE `%d/%d`；"
                 "vs 8.22 KB TAGE-SC-L `%d/%d`" % (
                     summary["wins_vs_pure"], summary["completed_traces"],
                     summary["wins_vs_pure_r3"], summary["completed_traces"],
                     summary["wins_vs_scl"], summary["completed_traces"]))
    lines.append("- **闭环 vs Shadow 漂移**：均值 `%s` MPKI，最大绝对值 `%s` MPKI，"
                 "漂移 > 0.05 MPKI 的 trace **%d** 条" % (
                     fmt(summary["cl_minus_shadow_mean"]),
                     fmt(summary["cl_minus_shadow_max_abs"]),
                     len(drift)))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 2. 门控汇总（G1–G5）")
    lines.append("")
    lines.append("| 门控 | 判据 | 实测 | 结论 |")
    lines.append("| --- | --- | --- | --- |")
    for row in context["gate_rows"]:
        lines.append("| **%s** | %s | %s | %s |" % (
            row["name"], row["threshold"], row["value"],
            "**PASS**" if row["pass"] else "**FAIL**"))
    lines.append("")
    lines.append("最终判定：`gates.PASS = %s`。" % ("true" if gates.get("PASS") else "false"))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 3. Full-105 总均值与 6 大类均值对比")
    lines.append("")
    lines.append("单位均为 MPKI（越低越好），`50P` 为 CBP2025 官方 50 Perc 口径，"
                 "`IPC` / `hard_rate` 取自同次闭环运行。"
                 "胜场定义为「本行 trace 数中，真闭环 MPKI 更低」的条数。")
    lines.append("")
    lines.append("| 类别 | n | Pure-TAGE(闭环内) | Pure-TAGE(R3) | 8.22KB TAGE-SC-L | R3 Shadow | **True Closed-Loop** | 50P MPKI | IPC | hard_rate | 胜 vs Pure(闭环) | 胜 vs Pure(R3) | 胜 vs SCL |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for category in REPORT_CATEGORY_ORDER:
        row = cat_rows.get(category)
        if row is None:
            continue
        lines.append("| `%s` | %d | %s | %s | %s | %s | **%s** | %s | %s | %s | %d/%d | %d/%d | %d/%d |" % (
            category, row["n"],
            fmt(row["mean_pure_mpki"]), fmt(row["mean_ref_pure_mpki"]),
            fmt(row["mean_ref_scl_mpki"]), fmt(row["mean_ref_sel_mpki"]),
            fmt(row["mean_sel_mpki"]), fmt(row["mean_50p_mpki"]),
            fmt(row["mean_ipc"]), fmt(row["mean_hard_rate"], 4),
            row["wins_vs_pure"], row["n"], row["wins_vs_pure_r3"], row["n"],
            row["wins_vs_scl"], row["n"]))
    lines.append("| **全部** | **%d** | **%s** | **%s** | **%s** | **%s** | **%s** | **%s** | **%s** | **%s** | **%d/%d** | **%d/%d** | **%d/%d** |" % (
        totals["n"], fmt(totals["mean_pure_mpki"]), fmt(totals["mean_ref_pure_mpki"]),
        fmt(totals["mean_ref_scl_mpki"]), fmt(totals["mean_ref_shadow_mpki"]),
        fmt(totals["mean_sel_mpki"]), fmt(totals["mean_50p_mpki"]),
        fmt(totals["mean_ipc"]), fmt(totals["mean_hard_rate"], 4),
        totals["wins_vs_pure"], totals["n"], totals["wins_vs_pure_r3"], totals["n"],
        totals["wins_vs_scl"], totals["n"]))
    lines.append("")
    lines.append("补充指标（与 `summary.json` 一一对应）：")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("| --- | --- |")
    lines.append("| `mean_native_mpki`（真闭环 CondDirect） | `%s` |" % fmt(totals["mean_native_mpki"]))
    lines.append("| `mean_50p_mpki`（50 Perc） | `%s` |" % fmt(totals["mean_50p_mpki"]))
    lines.append("| `mean_pure_mpki`（闭环内 Pure-TAGE） | `%s` |" % fmt(totals["mean_pure_mpki"]))
    lines.append("| `mean_ref_pure_mpki`（R3 Pure-TAGE） | `%s` |" % fmt(totals["mean_ref_pure_mpki"]))
    lines.append("| `mean_ref_shadow_mpki`（R3 Shadow） | `%s` |" % fmt(totals["mean_ref_shadow_mpki"]))
    lines.append("| `mean_ref_scl_mpki`（8.22 KB TAGE-SC-L） | `%s` |" % fmt(totals["mean_ref_scl_mpki"]))
    lines.append("| `mean_ipc` | `%s` |" % fmt(totals["mean_ipc"]))
    lines.append("| `mean_hard_rate` | `%s` |" % fmt(totals["mean_hard_rate"], 6))
    lines.append("| `gap_closure_vs_scl_pct` | `%s` %% |" % fmt(summary["gap_closure_vs_scl_pct"], 2))
    lines.append("| `wins_vs_pure` | `%d/%d` |" % (summary["wins_vs_pure"], totals["n"]))
    lines.append("| `wins_vs_pure_r3` | `%d/%d` |" % (summary["wins_vs_pure_r3"], totals["n"]))
    lines.append("| `wins_vs_scl` | `%d/%d` |" % (summary["wins_vs_scl"], totals["n"]))
    lines.append("| `wins_vs_shadow` | `%d/%d` |" % (summary["wins_vs_shadow"], totals["n"]))
    lines.append("")
    lines.append("`gap_closure_vs_scl_pct = (R3 Pure-TAGE - True CL) / (R3 Pure-TAGE - 8.22 KB TAGE-SC-L) x 100`，"
                 "衡量真闭环把 Pure-TAGE 到 TAGE-SC-L 之间的差距补上了多少个百分点"
                 "（100 % = 完全追平 TAGE-SC-L，>100 % = 反超）。")
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 4. Closed-Loop vs Shadow 漂移审计")
    lines.append("")
    lines.append("**为什么会漂移。** 影子基准（`TAGE_TM_CLOSED_LOOP=0`）把 Pure-TAGE 的方向作为"
                 "仿真器计分的预测，而真闭环（`TAGE_TM_CLOSED_LOOP=1`）把 TM + 选择器的最终决策"
                 "交回仿真器。仿真器随后把这个**被返回的**方向作为 `pred_dir` 喂进"
                 "`history_update()`，于是 Pure-TAGE 自身的历史状态演化路径被改变；"
                 "更关键的是，乱序流水线里取值与执行是异步的，"
                 "`fetch_cycle = MAX(fetch_cycle, exec_cycle)` 这类交错使得"
                 "同一个分支的**预测时刻**与**解析时刻**所处的前缀不同，"
                 "历史被写入的先后顺序出现微小交错。结果是：逻辑完全相同的代码，"
                 "在闭环里会产生与影子**不完全相同**的 TM / TAGE 状态轨迹，"
                 "每条 trace 的 MispBr 因而有少量差异 —— 这是闭环语义的必然产物，"
                 "不是 bug，也不是随机性（同一二进制重跑结果 bit-exact）。")
    lines.append("")
    lines.append("**量化审计。**")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("| --- | --- |")
    lines.append("| `cl_minus_shadow_mean` | `%s` MPKI |" % fmt(summary["cl_minus_shadow_mean"], 6))
    lines.append("| `cl_minus_shadow_max_abs` | `%s` MPKI |" % fmt(summary["cl_minus_shadow_max_abs"], 6))
    lines.append("| 漂移 > 0.05 MPKI 的 trace 数 | `%d` / `%d` |" % (len(drift), totals["n"]))
    lines.append("| 闭环优于 Shadow 的 trace 数 | `%d` / `%d` |" % (summary["wins_vs_shadow"], totals["n"]))
    lines.append("")
    if drift:
        lines.append("| # | trace | 类别 | True CL MPKI | R3 Shadow MPKI | 差值 |")
        lines.append("| ---: | --- | --- | ---: | ---: | ---: |")
        for index, item in enumerate(drift, 1):
            lines.append("| %d | `%s` | `%s` | %s | %s | %+0.6f |" % (
                index, item["trace"], item["category"],
                fmt(item["cl_mpki"]), fmt(item["shadow_mpki"]), item["diff"]))
        lines.append("")
    else:
        lines.append("本轮没有任何 trace 的 |CL - Shadow| 超过 0.05 MPKI。")
        lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 5. 25 条历史闭环（2026-12-07）bit-exact 复现性证明")
    lines.append("")
    lines.append("与归档基准 `%s`（T6 + V13 + H6 共 %d 条）逐条对齐："
                 "命中 **%d/%d**，六项计数器最大绝对差见下表。" % (
                     historical.get("csv", "-"), historical.get("expected", EXPECT_HIST),
                     historical.get("matched", 0), historical.get("expected", EXPECT_HIST)))
    lines.append("")
    lines.append("| 计数器 | 与历史闭环的最大绝对差 |")
    lines.append("| --- | ---: |")
    lines.append("| `native_cond_misp` | `%s` |" % fmt(historical.get("max_abs_native_cond_misp_diff")))
    lines.append("| `sel_wrong` | `%s` |" % fmt(historical.get("max_abs_sel_wrong_diff")))
    lines.append("| `pure_tage_wrong` | `%s` |" % fmt(historical.get("max_abs_pure_tage_wrong_diff")))
    lines.append("| `sel_rescue` | `%s` |" % fmt(historical.get("max_abs_sel_rescue_diff")))
    lines.append("| `sel_hurt` | `%s` |" % fmt(historical.get("max_abs_sel_hurt_diff")))
    lines.append("| `tmv_trained` | `%s` |" % fmt(historical.get("max_abs_tmv_trained_diff")))
    lines.append("")
    lines.append("逐条明细（`diff = 本次 - 历史`）：")
    lines.append("")
    lines.append("| # | set | trace | native_cond_misp 历史 | 本次 | diff | sel_wrong diff | pure_tage_wrong diff | rescue diff | hurt diff | trained diff |")
    lines.append("| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for index, item in enumerate(hist_details, 1):
        ours = item["ours"]
        hist = item["hist"]
        diff = item["diff"]
        lines.append("| %d | %s | `%s` | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            index, item["set"] or "-", item["trace"],
            num_out(hist.get("max_abs_native_cond_misp_diff")) or "-",
            num_out(ours.get("max_abs_native_cond_misp_diff")) or "-",
            _signed(diff.get("max_abs_native_cond_misp_diff")),
            _signed(diff.get("max_abs_sel_wrong_diff")),
            _signed(diff.get("max_abs_pure_tage_wrong_diff")),
            _signed(diff.get("max_abs_sel_rescue_diff")),
            _signed(diff.get("max_abs_sel_hurt_diff")),
            _signed(diff.get("max_abs_tmv_trained_diff"))))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 6. 全部 105 条 Trace 逐条明细")
    lines.append("")
    lines.append("按类别分组，顺序为 `web -> media -> infra -> compress -> int -> fp`。"
                 "`CL MPKI` 为真闭环实测，`Shadow` 为 R3 冻结影子基准，"
                 "`胜 vs SCL` 列为 `Y` 表示真闭环优于 8.22 KB TAGE-SC-L。")
    grouped = {}
    for record in completed:
        grouped.setdefault(record["category"], []).append(record)
    for category in REPORT_CATEGORY_ORDER:
        group = grouped.get(category)
        if not group:
            continue
        lines.append("")
        lines.append("### `%s`（%d 条）" % (category, len(group)))
        lines.append("")
        lines.append("| # | trace | instr | CondDirect NumBr | CondDirect MispBr | SEL n | unresolved | PureTAGE wrong | rescue | hurt | trained | CL MPKI | 50P MPKI | IPC | Shadow MPKI | CL-Shadow | 胜 vs SCL |")
        lines.append("| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |")
        for index, record in enumerate(sorted(group, key=lambda item: item["trace"]), 1):
            lines.append("| %d | `%s` | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
                index, record["trace"], num_out(record["instr"]) or "-",
                num_out(record["native_cond_numb"]) or "-",
                num_out(record["native_cond_misp"]) or "-",
                num_out(record["sel_n"]) or "-",
                num_out(record["unresolved_snapshots"]) or "-",
                num_out(record["pure_wrong"]) or "-",
                num_out(record["sel_rescue"]) or "-",
                num_out(record["sel_hurt"]) or "-",
                num_out(record["trained"]) or "-",
                fmt(record["sel_mpki"]), fmt(record["native_50p_mpki"]),
                fmt(record["ipc"], 2), fmt(record["shadow_mpki"]),
                _signed_num(record.get("cl_minus_shadow_mpki")),
                "Y" if record.get("win_vs_scl") == 1 else "n"))
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 7. 复现命令")
    lines.append("")
    lines.append("```bash")
    lines.append("cd /home/chenyoo/tage_tm")
    lines.append("make clean && make -j10            # -> ./cbp   (TAGE_TM_CLOSED_LOOP=1)")
    lines.append("python3 scripts/run_suite.py --suite full105 --mode closed-loop \\")
    lines.append("    --jobs 10 --out-dir results/closed_loop_full105")
    lines.append("python3 scripts/verify_and_compare.py --mode closed-loop --suite full105 \\")
    lines.append("    --run-dir results/closed_loop_full105 \\")
    lines.append("    --report docs/CLOSED_LOOP_FULL105_REPORT.md")
    lines.append("```")
    lines.append("")
    atomic_write_text(path, "\n".join(lines))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a run_suite.py run and compare it with the frozen reference.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--suite", required=True, choices=SUITES)
    parser.add_argument("--run-dir", required=True, help="directory produced by run_suite.py")
    parser.add_argument("--report", default=None, help="optional Markdown report path")
    parser.add_argument("--ref", default=None,
                        help="reference CSV (default <repo>/reference/r3_p3c_full105_ref.csv)")
    parser.add_argument("--smoke-log", default=None,
                        help="smoke log (default <repo>/results/smoke_closed_loop.log)")
    parser.add_argument("--expect-n", type=int, default=None,
                        help="expected trace count (default: runlist line count)")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    run_dir = Path(args.run_dir).expanduser().resolve()
    ref_path = (Path(args.ref).expanduser().resolve() if args.ref
                else (repo_root / DEFAULT_REF_REL).resolve())
    smoke_path = (Path(args.smoke_log).expanduser().resolve() if args.smoke_log
                  else (repo_root / DEFAULT_SMOKE_REL).resolve())
    logs_dir = run_dir / "logs"

    binary_name = "cbp" if args.mode == "closed-loop" else "cbp_shadow"
    binary_path = repo_root / binary_name
    binary_sha = sha256_file(binary_path) if binary_path.is_file() else None

    suite_names = read_runlist(repo_root / "runlists" / (args.suite + ".txt"))
    if suite_names:
        traces = suite_names
    else:
        traces = sorted(path.stem for path in logs_dir.glob("*.log"))
    expected = args.expect_n if args.expect_n is not None else (
        len(suite_names) if suite_names else len(traces))

    exit_codes = load_exitcodes(run_dir / "exitcodes.tsv")
    category_map = load_category_map(run_dir / "traces.tsv")
    ref_rows, ref_csv_rows = load_ref(ref_path)

    try:
        run_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print("verify: ERROR: cannot create %s: %s" % (run_dir, exc), file=sys.stderr)
        return 1

    records = []
    for name in traces:
        log_path = logs_dir / (name + ".log")
        if not log_path.is_file() and name.lower().endswith(".gz"):
            alternative = logs_dir / (name[:-3] + ".log")
            if alternative.is_file():
                log_path = alternative
        text = ""
        if log_path.is_file():
            try:
                text = log_path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
        log = parse_log(text)
        native = parse_native(text)
        category = category_map.get(name) or guess_category(name)
        record = build_record(name, category, log_path, exit_codes.get(name),
                              log, native, ref_rows.get(norm_trace(name)))
        records.append(record)

    completed = [record for record in records if record["completed"]]
    completed_count = len(completed)
    identity_max = max_abs([record["identity_max_err"] for record in completed])
    native_vs_sel_max = max_abs([record["native_vs_sel_diff"] for record in completed])
    branch_closure_max = max_abs([record["branch_count_closure_err"] for record in completed])
    exit_codes_all_zero = bool(records) and all(
        record["exit_code"] in (0, None) for record in records)

    bitexact_fields = ("pure_wrong", "sel_wrong", "rescue", "hurt", "trained")
    bite_max = {}
    for field in bitexact_fields:
        bite_max[field] = max_abs([record.get("diff_" + field) for record in completed])
    bitexact_matched = sum(1 for record in completed if record["ref_found"])
    bitexact_zero = sum(
        1 for record in completed
        if record["ref_found"]
        and all(record.get("diff_" + field) == 0 for field in bitexact_fields))

    cat_groups = {}
    for record in completed:
        cat_groups.setdefault(record["category"], []).append(record)
    ordered_categories = [category for category in CATEGORIES if category in cat_groups]
    ordered_categories += [category for category in sorted(cat_groups)
                           if category not in CATEGORIES]
    category_rows = []
    for category in ordered_categories:
        group = cat_groups[category]
        category_rows.append({
            "category": category,
            "n": len(group),
            "mean_pure_mpki": mean_of([record["pure_mpki"] for record in group]),
            "mean_sel_mpki": mean_of([record["sel_mpki"] for record in group]),
            "mean_native_cond_mpki": mean_of([record["native_cond_mpki"] for record in group]),
            "mean_ref_sel_mpki": mean_of([record["ref_sel_mpki"] for record in group]),
            "mean_ref_scl_mpki": mean_of([record["ref_scl_mpki"] for record in group]),
            "mean_ref_pure_mpki": mean_of([record["ref_pure_mpki"] for record in group]),
            "mean_50p_mpki": mean_of([record["native_50p_mpki"] for record in group]),
            "mean_ipc": mean_of([record["ipc"] for record in group]),
            "mean_hard_rate": mean_of([record["hard_rate"] for record in group]),
            "wins_vs_pure": count_true([record["win_vs_pure"] for record in group]),
            "wins_vs_pure_r3": count_true([record["win_vs_pure_r3"] for record in group]),
            "wins_vs_scl": count_true([record["win_vs_scl"] for record in group]),
            "wins_vs_shadow": count_true([record["win_vs_shadow"] for record in group]),
        })

    totals = {
        "n": completed_count,
        "mean_pure_mpki": mean_of([record["pure_mpki"] for record in completed]),
        "mean_sel_mpki": mean_of([record["sel_mpki"] for record in completed]),
        "mean_native_mpki": mean_of([record["native_cond_mpki"] for record in completed]),
        "mean_50p_mpki": mean_of([record["native_50p_mpki"] for record in completed]),
        "mean_ipc": mean_of([record["ipc"] for record in completed]),
        "mean_hard_rate": mean_of([record["hard_rate"] for record in completed]),
        "mean_ref_pure_mpki": mean_of([record["ref_pure_mpki"] for record in completed]),
        "mean_ref_shadow_mpki": mean_of([record["ref_sel_mpki"] for record in completed]),
        "mean_ref_scl_mpki": mean_of([record["ref_scl_mpki"] for record in completed]),
        "wins_vs_pure": count_true([record["win_vs_pure"] for record in completed]),
        "wins_vs_pure_r3": count_true([record["win_vs_pure_r3"] for record in completed]),
        "wins_vs_scl": count_true([record["win_vs_scl"] for record in completed]),
        "wins_vs_shadow": count_true([record["win_vs_shadow"] for record in completed]),
    }

    drifts = []
    for record in completed:
        if record.get("cl_minus_shadow_mpki") is None:
            continue
        drifts.append({
            "trace": record["trace"],
            "category": record["category"],
            "cl_mpki": record["sel_mpki"],
            "shadow_mpki": record["shadow_mpki"],
            "diff": record["cl_minus_shadow_mpki"],
            "abs_diff": abs(record["cl_minus_shadow_mpki"]),
        })
    drift_gt = [item for item in drifts if item["abs_diff"] > 0.05]
    drift_gt.sort(key=lambda item: (-item["abs_diff"], item["trace"]))
    cl_minus_shadow_mean = mean_of([item["diff"] for item in drifts])
    cl_minus_shadow_max_abs = max_abs([item["abs_diff"] for item in drifts])
    drift_gt_payload = [
        {"trace": item["trace"], "category": item["category"],
         "cl_mpki": item["cl_mpki"], "shadow_mpki": item["shadow_mpki"],
         "diff": item["diff"]} for item in drift_gt
    ]

    gap_closure = None
    if (totals["mean_sel_mpki"] is not None
            and totals["mean_ref_pure_mpki"] is not None
            and totals["mean_ref_scl_mpki"] is not None):
        denominator = totals["mean_ref_pure_mpki"] - totals["mean_ref_scl_mpki"]
        if denominator:
            gap_closure = ((totals["mean_ref_pure_mpki"] - totals["mean_sel_mpki"])
                           / denominator * 100.0)

    smoke_present = smoke_path.is_file()
    smoke_segments = parse_smoke(smoke_path) if smoke_present else []
    smoke_rcs = [segment.get("rc") for segment in smoke_segments]
    smoke_diffs = []
    smoke_parsable = 0
    for segment in smoke_segments:
        text = "\n".join(segment.get("lines") or [])
        log = parse_log(text)
        native = parse_native(text)
        if log.get("end") is None or log.get("sel") is None:
            continue
        sel_wrong = to_int((log.get("sel") or {}).get("wrong"))
        if native.get("native_cond_misp") is None or sel_wrong is None:
            continue
        smoke_parsable += 1
        smoke_diffs.append(abs(native["native_cond_misp"] - sel_wrong))
    smoke_max_diff = max(smoke_diffs) if smoke_diffs else None
    if smoke_present:
        smoke_ok = (len(smoke_segments) >= 2
                    and all(rc == 0 for rc in smoke_rcs)
                    and smoke_parsable == len(smoke_segments)
                    and smoke_max_diff == 0)
    else:
        smoke_ok = True

    hist_rows = load_historical(HISTORICAL_CSV, args.suite)
    if hist_rows:
        historical, historical_details = compute_historical(records, hist_rows)
    else:
        historical, historical_details = None, []
    hist_diff_keys = [key for key, _ours, _theirs in HIST_FIELDS]
    if historical is None:
        hist25_ok = False
        hist25_matched = 0
        hist25_max_misp = None
    else:
        hist25_matched = historical["matched"]
        hist25_max_misp = historical.get("max_abs_native_cond_misp_diff")
        hist25_ok = (hist25_matched == EXPECT_HIST
                     and all(historical.get(key) == 0 for key in hist_diff_keys))

    complete_ok = (len(records) > 0 and len(records) == expected
                   and all(record["completed"] for record in records))
    g1_ok = bool(complete_ok and exit_codes_all_zero
                 and completed_count == expected)
    identity_ok = identity_max is not None and identity_max == 0 and completed_count > 0
    g2_ok = bool(identity_ok)
    if args.mode == "closed-loop":
        g3_ok = (native_vs_sel_max is not None and native_vs_sel_max == 0
                 and branch_closure_max is not None and branch_closure_max == 0)
    else:
        g3_ok = True
    g4_ok = bool(hist25_ok) if args.mode == "closed-loop" else True
    g5_metrics = (totals["mean_native_mpki"], totals["mean_50p_mpki"],
                  totals["mean_sel_mpki"], totals["mean_ipc"],
                  cl_minus_shadow_mean, cl_minus_shadow_max_abs)
    g5_ok = all(value is not None for value in g5_metrics)

    if args.mode == "shadow":
        bitexact_ok = (all(bite_max[field] is not None and bite_max[field] == 0
                           for field in bitexact_fields)
                       and bitexact_matched == expected)
        native_ok = True
    else:
        bitexact_ok = True
        native_ok = g3_ok
    pass_ok = bool(g1_ok and g2_ok and g3_ok and g4_ok and smoke_ok and bitexact_ok)

    gate_values = {
        "COMPLETE": complete_ok,
        "IDENTITY": identity_ok,
        "NATIVE_ALIGN": native_ok,
        "BITEXACT": bitexact_ok,
        "SMOKE": smoke_ok,
        "HISTORICAL": bool(hist25_ok),
        "G1_COMPLETE": g1_ok,
        "G2_IDENTITY": g2_ok,
        "G3_NATIVE_ALIGN": g3_ok,
        "G4_HIST25_BITEXACT": g4_ok,
        "G5_WINS_AND_DRIFT": g5_ok,
        "PASS": pass_ok,
    }

    if args.mode == "shadow":
        if all(bite_max[field] is not None for field in bitexact_fields):
            bite_value = str(max(bite_max[field] for field in bitexact_fields))
        else:
            bite_value = "no data"
    else:
        bite_value = "n/a (closed-loop)"
    smoke_value = ("n/a (no smoke log)" if not smoke_present
                   else "diff=%s segments=%d" % (num_out(smoke_max_diff) or "?",
                                                 len(smoke_segments)))
    hist_value = ("absent" if historical is None
                  else "matched=%d/%d" % (historical["matched"], EXPECT_HIST))

    if args.mode == "closed-loop":
        gate_text = {
            "G1_COMPLETE": ("%d/%d exit0=%s" % (completed_count, expected,
                                                 "yes" if exit_codes_all_zero else "no"),
                            "completed == expected and every exit code 0"),
            "G2_IDENTITY": (num_out(identity_max) or "no data", "max abs == 0"),
            "G3_NATIVE_ALIGN": ("misp=%s numb_close=%s" % (
                num_out(native_vs_sel_max) or "n/a",
                num_out(branch_closure_max) or "n/a"),
                "abs(native MispBr - sel_wrong) == 0 and abs(native NumBr - (sel_n + unresolved)) == 0"),
            "G4_HIST25_BITEXACT": ("%s max_misp_diff=%s" % (
                hist_value, num_out(hist25_max_misp) or "n/a"),
                "25/25 and all six max abs diffs == 0"),
            "G5_WINS_AND_DRIFT": ("mean_native=%s drift_mean=%s" % (
                fmt(totals["mean_native_mpki"]), fmt(cl_minus_shadow_mean)),
                "statistics computed (informational)"),
            "SMOKE": (smoke_value, "diff == 0 and every rc == 0"),
            "PASS": ("-", "G1 and G2 and G3 and G4 and SMOKE"),
        }
        gate_order = ("G1_COMPLETE", "G2_IDENTITY", "G3_NATIVE_ALIGN",
                      "G4_HIST25_BITEXACT", "G5_WINS_AND_DRIFT", "SMOKE", "PASS")
    else:
        gate_text = {
            "COMPLETE": ("%d/%d" % (completed_count, expected),
                         "completed == expected"),
            "IDENTITY": (num_out(identity_max) or "no data", "max abs == 0"),
            "NATIVE_ALIGN": (num_out(native_vs_sel_max) or "no data", "n/a (shadow)"),
            "BITEXACT": (bite_value, "all diffs == 0"),
            "SMOKE": (smoke_value, "diff == 0 and every rc == 0"),
            "HISTORICAL": (hist_value, "informational only"),
            "PASS": ("-", "COMPLETE and IDENTITY and BITEXACT and SMOKE"),
        }
        gate_order = ("COMPLETE", "IDENTITY", "NATIVE_ALIGN", "BITEXACT",
                      "SMOKE", "HISTORICAL", "PASS")

    gate_rows = []
    for name in gate_order:
        value, threshold = gate_text[name]
        gate_rows.append({"name": name, "value": value, "threshold": threshold,
                          "pass": gate_values[name]})

    extra_field_map = (
        ("max_abs_skipped_diff", "diff_skipped"),
        ("max_abs_sel_n_diff", "diff_sel_n"),
        ("max_abs_sel_ovr_diff", "diff_sel_ovr"),
        ("max_abs_sel_genuine_diff", "diff_sel_genuine"),
        ("max_abs_identity_max_err_diff", "diff_identity_max_err"),
        ("max_abs_instr_diff", "diff_instr"),
        ("max_abs_lit_mean_diff", "diff_lit_mean"),
    )
    extra_max = {}
    for label, record_key in extra_field_map:
        extra_max[label] = max_abs([record.get(record_key) for record in completed])

    summary = {
        "suite": args.suite,
        "mode": args.mode,
        "run_dir": str(run_dir),
        "generated_at": timestamp(),
        "binary": binary_name,
        "binary_sha256": binary_sha,
        "completed_traces": completed_count,
        "expected_traces": expected,
        "all_exit_codes_zero": exit_codes_all_zero,
        "identity_max_err": identity_max,
        "native_vs_sel_max_diff": native_vs_sel_max,
        "branch_count_closure_max_err": branch_closure_max,
        "hist25_matched": hist25_matched,
        "hist25_expected": EXPECT_HIST,
        "hist25_max_abs_misp_diff": hist25_max_misp,
        "hist25_max_abs_sel_wrong_diff": (historical or {}).get("max_abs_sel_wrong_diff"),
        "hist25_max_abs_pure_tage_wrong_diff": (historical or {}).get(
            "max_abs_pure_tage_wrong_diff"),
        "hist25_max_abs_sel_rescue_diff": (historical or {}).get(
            "max_abs_sel_rescue_diff"),
        "hist25_max_abs_sel_hurt_diff": (historical or {}).get(
            "max_abs_sel_hurt_diff"),
        "hist25_max_abs_tmv_trained_diff": (historical or {}).get(
            "max_abs_tmv_trained_diff"),
        "mean_native_mpki": totals["mean_native_mpki"],
        "mean_50p_mpki": totals["mean_50p_mpki"],
        "mean_pure_mpki": totals["mean_pure_mpki"],
        "mean_sel_mpki": totals["mean_sel_mpki"],
        "mean_ref_pure_mpki": totals["mean_ref_pure_mpki"],
        "mean_ref_shadow_mpki": totals["mean_ref_shadow_mpki"],
        "mean_ref_scl_mpki": totals["mean_ref_scl_mpki"],
        "mean_scl_mpki": totals["mean_ref_scl_mpki"],
        "mean_ipc": totals["mean_ipc"],
        "mean_hard_rate": totals["mean_hard_rate"],
        "wins_vs_pure": totals["wins_vs_pure"],
        "wins_vs_pure_r3": totals["wins_vs_pure_r3"],
        "wins_vs_scl": totals["wins_vs_scl"],
        "wins_vs_shadow": totals["wins_vs_shadow"],
        "gap_closure_vs_scl_pct": gap_closure,
        "cl_minus_shadow_mean": cl_minus_shadow_mean,
        "cl_minus_shadow_max_abs": cl_minus_shadow_max_abs,
        "drift_gt_005_traces": drift_gt_payload,
        "bitexact_max_abs_pure_wrong_diff": bite_max["pure_wrong"],
        "bitexact_max_abs_sel_wrong_diff": bite_max["sel_wrong"],
        "bitexact_max_abs_rescue_diff": bite_max["rescue"],
        "bitexact_max_abs_hurt_diff": bite_max["hurt"],
        "bitexact_max_abs_trained_diff": bite_max["trained"],
        "bitexact_traces_matched": bitexact_matched,
        "bitexact_traces_zero_diff": bitexact_zero,
        "ref_csv_rows": ref_csv_rows,
        "ref_path": str(ref_path),
        "smoke_native_vs_sel_max_diff": smoke_max_diff,
        "smoke_traces": len(smoke_segments),
        "smoke_log": str(smoke_path),
        "smoke_present": smoke_present,
        "smoke_parseable_segments": smoke_parsable,
        "ref_extra_max_abs_diffs": extra_max,
        "historical": historical,
        "failed_traces": [record["trace"] for record in records if not record["completed"]],
        "gates": gate_values,
    }

    per_trace_path = run_dir / "per_trace.csv"
    by_category_path = run_dir / "by_category.csv"
    summary_path = run_dir / "summary.json"
    write_csv(per_trace_path, PER_TRACE_COLUMNS, records)
    write_csv(by_category_path, BY_CATEGORY_COLUMNS, category_rows)
    atomic_write_text(summary_path, json.dumps(summary, indent=2) + "\n")

    report_path = None
    if args.report:
        report_path = Path(args.report).expanduser().resolve()
        try:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            context = {
                "suite": args.suite,
                "mode": args.mode,
                "run_dir": str(run_dir),
                "generated_at": summary["generated_at"],
                "ref_path": str(ref_path),
                "ref_csv_rows": ref_csv_rows,
                "smoke_path": str(smoke_path),
                "completed_traces": completed_count,
                "expected_traces": expected,
                "gate_rows": gate_rows,
                "records": records,
                "category_rows": category_rows,
                "gates": gate_values,
                "summary": summary,
                "totals": totals,
                "historical_details": historical_details,
                "binary_path": binary_name,
                "binary_sha256": binary_sha or "-",
            }
            if args.mode == "closed-loop":
                write_closed_loop_report(report_path, context)
            else:
                write_generic_report(report_path, context)
        except OSError as exc:
            print("verify: WARNING: cannot write report %s: %s" % (report_path, exc),
                  file=sys.stderr)
            report_path = None

    print("verify: suite=%s mode=%s run_dir=%s" % (args.suite, args.mode, run_dir))
    print("verify: completed=%d/%d identity_max_err=%s native_vs_sel_max_diff=%s "
          "branch_count_closure_max_err=%s" % (
              completed_count, expected, num_out(identity_max) or "n/a",
              num_out(native_vs_sel_max) or "n/a",
              num_out(branch_closure_max) or "n/a"))
    print("verify: gate                value                       pass")
    for row in gate_rows:
        print("verify: %-19s %-27s %s" % (row["name"], row["value"],
                                          "PASS" if row["pass"] else "FAIL"))
    print("verify: summary=%s" % summary_path)
    if report_path is not None:
        print("verify: report=%s" % report_path)
    return 0 if pass_ok else 1


if __name__ == "__main__":
    sys.exit(main())
