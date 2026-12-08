#!/usr/bin/env python3
"""Run one CBP2025 trace suite for the TAGE+TM predictor (run_suite.py).

Contract
--------
<repo>/runlists/<suite>.txt holds one trace name per line (no .gz suffix).
Each name resolves to <trace-dir>/<name>.gz or <trace-dir>/<category>/<name>.gz
for category in {int, fp, web, media, compress, infra}.

Per trace the command is exactly:
    nice -n 10 <binary> -E 1000000 <trace.gz>
run with cwd=<repo>, combined stdout+stderr captured in <out-dir>/logs/<trace>.log
(written as .log.tmp first, then renamed; on failure it is renamed too so it can
be inspected).

Outputs (all inside --out-dir):
    logs/<trace>.log    raw simulator log
    traces.tsv          trace, category, path, bytes, sha256
    exitcodes.tsv       trace, exit, skipped, seconds, log  (atomically rewritten
                        after every completion, so a kill keeps partial progress)
    run.log             timestamped START / SKIP / DONE / SUMMARY lines

Resume rule: a trace is skipped iff logs/<trace>.log exists, contains
TAGE_TM_END, and exitcodes.tsv already recorded exit 0 for it.

Exit status: 0 iff every trace ran with rc == 0 and its log contains
TAGE_TM_END, else 1. Usage errors (missing runlist, missing traces, bad
binary) return 2.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

SUITES = ("t6", "v13", "h6", "full105")
MODES = ("closed-loop", "shadow")
CATEGORIES = ("int", "fp", "web", "media", "compress", "infra")
END_MARKER = b"TAGE_TM_END"


def timestamp() -> str:
    return datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def atomic_write_text(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def file_contains(path: Path, needle: bytes, chunk_size: int = 1 << 16) -> bool:
    keep = len(needle) - 1
    carry = b""
    with open(path, "rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                return False
            window = carry + block
            if needle in window:
                return True
            carry = window[-keep:] if keep > 0 else b""
    return False


def read_runlist(path: Path):
    """Return the trace names in a runlist, or None when the file is absent."""
    if not path.is_file():
        return None
    names = []
    seen = set()
    text = path.read_text(encoding="utf-8", errors="replace")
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


def guess_category(name: str, trace_dir: Path) -> str:
    prefix = name.split("_", 1)[0]
    if prefix in CATEGORIES:
        return prefix
    if trace_dir.name in CATEGORIES:
        return trace_dir.name
    return "unknown"


def load_exitcodes(path: Path) -> dict:
    prior = {}
    if not path.is_file():
        return prior
    try:
        with open(path, newline="", encoding="utf-8", errors="replace") as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                trace = (row.get("trace") or "").strip()
                if not trace:
                    continue
                try:
                    exit_code = int(float(row.get("exit", "")))
                except (TypeError, ValueError):
                    continue
                try:
                    seconds = float(row.get("seconds", 0.0))
                except (TypeError, ValueError):
                    seconds = 0.0
                prior[trace] = {"exit": exit_code, "seconds": seconds}
    except OSError:
        return {}
    return prior


def run_one(name: str, trace_path: Path, binary: Path, repo_root: Path,
            logs_dir: Path, timeout: float, log_line) -> dict:
    """Run one trace; always leaves logs/<name>.log behind for inspection."""
    log_path = logs_dir / (name + ".log")
    tmp_path = logs_dir / (name + ".log.tmp")
    log_line("START trace=%s rc=- secs=-" % name)
    started = time.monotonic()
    command = ["nice", "-n", "10", str(binary), "-E", "1000000", str(trace_path)]
    exit_code = None
    timed_out = False
    spawn_error = None
    try:
        with open(tmp_path, "wb", buffering=0) as out:
            proc = subprocess.Popen(command, cwd=str(repo_root), stdout=out,
                                    stderr=subprocess.STDOUT)
            try:
                exit_code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                proc.kill()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    pass
                out.write(("\n[run_suite] TIMEOUT after %g s\n" % timeout).encode())
                exit_code = 124
    except OSError as exc:
        spawn_error = str(exc)
        exit_code = 127
        try:
            with open(tmp_path, "ab") as out:
                out.write(("\n[run_suite] SPAWN ERROR: %s\n" % exc).encode())
        except OSError:
            pass
    try:
        os.replace(tmp_path, log_path)
    except OSError:
        pass
    seconds = time.monotonic() - started
    try:
        has_end = log_path.is_file() and file_contains(log_path, END_MARKER)
    except OSError:
        has_end = False
    return {
        "trace": name,
        "exit": exit_code,
        "seconds": seconds,
        "has_end": has_end,
        "timed_out": timed_out,
        "spawn_error": spawn_error,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run one CBP2025 trace suite for the TAGE+TM predictor.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument("--suite", required=True, choices=SUITES)
    parser.add_argument("--mode", required=True, choices=MODES)
    parser.add_argument("--jobs", type=int, default=6, help="parallel traces (default 6)")
    parser.add_argument("--trace-dir", default=None,
                        help="trace root (default <repo>/training_traces)")
    parser.add_argument("--out-dir", default=None,
                        help="output dir (default <repo>/results/<mode>_<suite>)")
    parser.add_argument("--binary", default=None,
                        help="predictor binary (default <repo>/cbp or <repo>/cbp_shadow)")
    parser.add_argument("--timeout", type=float, default=7200.0,
                        help="per-trace timeout in seconds (default 7200)")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent.parent
    if args.jobs < 1:
        print("run_suite: ERROR: --jobs must be >= 1", file=sys.stderr)
        return 2
    if args.timeout <= 0:
        print("run_suite: ERROR: --timeout must be > 0", file=sys.stderr)
        return 2

    if args.trace_dir:
        trace_dir = Path(args.trace_dir).expanduser().resolve()
    else:
        trace_dir = (repo_root / "training_traces").resolve()
    if args.out_dir:
        out_dir = Path(args.out_dir).expanduser().resolve()
    else:
        out_dir = (repo_root / "results" / (args.mode.replace("-", "_") + "_" + args.suite)).resolve()
    if args.binary:
        binary = Path(args.binary).expanduser().resolve()
    else:
        binary = (repo_root / ("cbp" if args.mode == "closed-loop" else "cbp_shadow")).resolve()

    runlist = repo_root / "runlists" / (args.suite + ".txt")
    names = read_runlist(runlist)
    if names is None:
        print("run_suite: ERROR: runlist not found: %s" % runlist, file=sys.stderr)
        return 2
    if not names:
        print("run_suite: ERROR: runlist is empty: %s" % runlist, file=sys.stderr)
        return 2
    if not trace_dir.is_dir():
        print("run_suite: ERROR: trace dir not found: %s" % trace_dir, file=sys.stderr)
        return 2

    resolved = []
    missing = []
    for name in names:
        direct = trace_dir / (name + ".gz")
        if direct.is_file():
            resolved.append((name, guess_category(name, trace_dir), direct.resolve()))
            continue
        found = False
        for category in CATEGORIES:
            candidate = trace_dir / category / (name + ".gz")
            if candidate.is_file():
                resolved.append((name, category, candidate.resolve()))
                found = True
                break
        if not found:
            missing.append(name)
    if missing:
        print("run_suite: ERROR: %d trace(s) missing under %s:" % (len(missing), trace_dir),
              file=sys.stderr)
        for name in missing:
            print("  missing: %s" % name, file=sys.stderr)
        return 2

    if not binary.is_file():
        print("run_suite: ERROR: binary not found: %s" % binary, file=sys.stderr)
        return 2
    if not os.access(str(binary), os.X_OK):
        print("run_suite: ERROR: binary is not executable: %s" % binary, file=sys.stderr)
        return 2
    binary_sha = sha256_file(binary)
    binary_size = binary.stat().st_size

    logs_dir = out_dir / "logs"
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print("run_suite: ERROR: cannot create %s: %s" % (logs_dir, exc), file=sys.stderr)
        return 2

    print("run_suite: hashing %d trace file(s) for traces.tsv ..." % len(resolved), flush=True)
    traces_lines = ["trace\tcategory\tpath\tbytes\tsha256"]
    for name, category, path in resolved:
        traces_lines.append("%s\t%s\t%s\t%d\t%s" % (
            name, category, path, path.stat().st_size, sha256_file(path)))
    atomic_write_text(out_dir / "traces.tsv", "\n".join(traces_lines) + "\n")

    prior = load_exitcodes(out_dir / "exitcodes.tsv")
    results = {}
    pending = []
    lock = threading.Lock()
    run_log_path = out_dir / "run.log"
    run_log = open(run_log_path, "a", encoding="utf-8")

    def log_line(message: str) -> None:
        with lock:
            run_log.write("[%s] %s\n" % (timestamp(), message))
            run_log.flush()

    def write_exitcodes() -> None:
        with lock:
            lines = ["trace\texit\tskipped\tseconds\tlog"]
            for trace_name, _category, _path in resolved:
                record = results.get(trace_name)
                if record is None:
                    continue
                lines.append("%s\t%s\t%d\t%.3f\tlogs/%s.log" % (
                    trace_name, record["exit"],
                    1 if record.get("skipped") else 0,
                    record["seconds"], trace_name))
            try:
                atomic_write_text(out_dir / "exitcodes.tsv", "\n".join(lines) + "\n")
            except OSError as exc:
                print("run_suite: WARNING: cannot write exitcodes.tsv: %s" % exc,
                      file=sys.stderr)

    log_line("=== RUN SUITE START ===")
    log_line("suite=%s mode=%s jobs=%d timeout=%g" % (
        args.suite, args.mode, args.jobs, args.timeout))
    log_line("repo_root=%s" % repo_root)
    log_line("runlist=%s" % runlist)
    log_line("binary=%s sha256=%s size=%d" % (binary, binary_sha, binary_size))
    log_line("trace_dir=%s out_dir=%s traces=%d" % (trace_dir, out_dir, len(resolved)))

    print("run_suite: suite=%s mode=%s jobs=%d" % (args.suite, args.mode, args.jobs))
    print("run_suite: binary=%s sha256=%s" % (binary, binary_sha))
    print("run_suite: out_dir=%s traces=%d" % (out_dir, len(resolved)))

    total = len(resolved)
    done = 0
    wall_start = time.monotonic()
    for name, _category, _path in resolved:
        log_path = logs_dir / (name + ".log")
        previous = prior.get(name)
        if (log_path.is_file() and previous is not None
                and previous.get("exit") == 0
                and file_contains(log_path, END_MARKER)):
            seconds = float(previous.get("seconds") or 0.0)
            results[name] = {"trace": name, "exit": 0, "seconds": seconds,
                             "has_end": True, "skipped": True}
            done += 1
            log_line("SKIP trace=%s rc=0 secs=%.3f" % (name, seconds))
            print("[%d/%d] SKIP trace=%s rc=0 secs=%.3f" % (done, total, name, seconds),
                  flush=True)
        else:
            pending.append((name, _path))
    write_exitcodes()

    if pending:
        def worker(trace_name: str, trace_path: Path) -> dict:
            return run_one(trace_name, trace_path, binary, repo_root, logs_dir,
                           args.timeout, log_line)

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=args.jobs)
        try:
            futures = {pool.submit(worker, name, path): name for name, path in pending}
            for future in concurrent.futures.as_completed(futures):
                name = futures[future]
                try:
                    record = future.result()
                except Exception as exc:  # noqa: BLE001 - one trace must not abort the suite
                    record = {"trace": name, "exit": 127, "seconds": 0.0,
                              "has_end": False, "spawn_error": str(exc)}
                record["skipped"] = False
                results[name] = record
                done += 1
                good = record["exit"] == 0 and record["has_end"]
                note = ""
                if not good:
                    if record.get("timed_out"):
                        note = " note=timeout"
                    elif record["exit"] == 0:
                        note = " note=no_TAGE_TM_END"
                    else:
                        note = " note=nonzero_rc"
                log_line("DONE trace=%s rc=%s secs=%.3f%s" % (
                    name, record["exit"], record["seconds"], note))
                print("[%d/%d] %s trace=%s rc=%s secs=%.3f%s" % (
                    done, total, "DONE" if good else "FAIL", name,
                    record["exit"], record["seconds"], note), flush=True)
                write_exitcodes()
        finally:
            pool.shutdown(wait=True)

    wall_secs = time.monotonic() - wall_start
    ok = 0
    failed = 0
    skipped = 0
    for name, _category, _path in resolved:
        record = results.get(name)
        if record is None:
            failed += 1
            continue
        if record.get("skipped"):
            skipped += 1
        if record["exit"] == 0 and record.get("has_end"):
            ok += 1
        else:
            failed += 1

    log_line("SUMMARY suite=%s mode=%s total=%d ok=%d failed=%d skipped=%d wall_secs=%.1f" % (
        args.suite, args.mode, total, ok, failed, skipped, wall_secs))
    run_log.close()
    print("run_suite: SUMMARY suite=%s mode=%s total=%d ok=%d failed=%d skipped=%d wall_secs=%.1f" % (
        args.suite, args.mode, total, ok, failed, skipped, wall_secs))
    return 0 if (failed == 0 and ok == total) else 1


if __name__ == "__main__":
    sys.exit(main())
