#!/usr/bin/env python3
"""Run an Hspec test binary in parallel OS processes by splitting slow modules into groups.

Hspec marks `sequential $ aroundAll` subtrees as non-parallelizable across threads inside a
single process, serializing all such groups onto one worker even when `--jobs` is passed.
Splitting those modules by group into separate OS processes (matching `haskell-dev`'s share
algorithm) runs independent `aroundAll` worlds concurrently while keeping every group's own
examples sequential.
"""

import argparse
import collections
import fnmatch
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

COLOUR = re.compile(r"\x1b\[[0-9;]*m")
TEST_LINE = re.compile(r"\[.\](?: \(\d+ms\))?$")
NOT_A_MODULE = re.compile(r"^(Finished in|Randomized with|Failures:|\d+ examples?,)")
SUMMARY_LINE = re.compile(r"^(\d+) examples?, (\d+) failures?(?:, (\d+) pending)?")


def matches_any(module, patterns):
    return any(fnmatch.fnmatchcase(module, pat) for pat in patterns)


def parse_listing(listing, slow_patterns):
    tests = collections.OrderedDict()
    loose = set()
    module = group = None
    expected = None
    for raw in COLOUR.sub("", listing).splitlines():
        m = SUMMARY_LINE.match(raw.strip())
        if m:
            expected = int(m.group(1))
            continue
        if not raw.strip() or NOT_A_MODULE.match(raw):
            continue
        if not raw.startswith(" "):
            module, group = raw.strip(), None
        elif TEST_LINE.search(raw):
            if group is None:
                loose.add(module)
            tests[(module, group)] = tests.get((module, group), 0) + 1
        elif re.match(r"^  \S", raw):
            group = raw.strip()
    counts = collections.OrderedDict()
    is_slow = {}
    for (mod, grp), count in tests.items():
        apart = matches_any(mod, slow_patterns) and mod not in loose and grp is not None
        pattern = f"/{mod}/{grp}/" if apart else f"/{mod}/"
        counts[pattern] = counts.get(pattern, 0) + count
        if apart:
            is_slow[pattern] = True
    shares = list(counts.items())
    # Start slow-spec shares first (putting Integration & Mempool at the very front so the longest
    # node groups start at t=0 and never trail at the end).
    def share_rank(item):
        pat, cnt = item
        if pat.startswith("/Haskoin.Store.Integration/"):
            tier = 0
        elif pat.startswith("/Haskoin.Store.Mempool/"):
            tier = 1
        elif is_slow.get(pat):
            tier = 2
        else:
            tier = 3
        return (tier, -cnt)

    shares.sort(key=share_rank)
    return shares, expected


def main():
    p = argparse.ArgumentParser(description="Run an Hspec test binary in parallel OS processes.")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--max-jobs", type=int, default=8)
    p.add_argument("--slow", action="append", default=[])
    p.add_argument("--rts", default="", help="Extra +RTS options (without +RTS/-RTS) per worker process")
    p.add_argument("cmd", nargs=argparse.REMAINDER)
    args = p.parse_args()
    cmd = args.cmd[1:] if args.cmd and args.cmd[0] == "--" else args.cmd
    if not cmd:
        p.error("missing test binary command after --")

    jobs = max(1, min(args.jobs, args.max_jobs))
    rts_args = ["+RTS", *args.rts.split(), "-RTS"] if args.rts.strip() else []
    dry = subprocess.run([*cmd, "--dry-run"], capture_output=True, text=True)
    if dry.returncode != 0:
        sys.stdout.write(dry.stdout)
        sys.stderr.write(dry.stderr)
        return dry.returncode

    shares, expected = parse_listing(dry.stdout, args.slow)
    if not shares:
        print("parallel-hspec: no shares discovered from --dry-run", file=sys.stderr)
        return 1
    discovered = sum(c for _, c in shares)
    if expected is not None and discovered != expected:
        print(f"parallel-hspec: discovered {discovered} tests != dry-run {expected}; running whole suite",
              file=sys.stderr)
        return subprocess.run([*cmd, f"--jobs={jobs}", *rts_args]).returncode

    print(f"parallel-hspec: running {discovered} examples across {len(shares)} shares with {jobs} processes",
          flush=True)
    started = time.monotonic()
    work_q = queue.Queue()
    for item in shares:
        work_q.put(item)

    results = []
    in_flight = {}
    last_done = [started]
    stop_hb = threading.Event()
    lock = threading.Lock()
    shm_ok = os.path.isdir("/dev/shm") and os.access("/dev/shm", os.W_OK)
    tmp_root = tempfile.mkdtemp(prefix="parallel-hspec-", dir="/dev/shm" if shm_ok else None)

    def heartbeat():
        while not stop_hb.wait(30.0):
            now = time.monotonic()
            with lock:
                if now - last_done[0] >= 29.0 and in_flight:
                    active = ", ".join(
                        f"{now - t:.0f}s {pat}"
                        for pat, t in sorted(in_flight.items(), key=lambda kv: kv[1])[:4]
                    )
                    print(f"parallel-hspec: {len(results)}/{len(shares)} done ({now - started:.0f}s elapsed; active: {active})",
                          flush=True)

    def worker(idx):
        own_tmp = os.path.join(tmp_root, f"p{idx}")
        os.makedirs(own_tmp, exist_ok=True)
        env = dict(os.environ, TMPDIR=own_tmp)
        while True:
            try:
                pattern, count = work_q.get_nowait()
            except queue.Empty:
                return
            t0 = time.monotonic()
            with lock:
                in_flight[pattern] = t0
            try:
                r = subprocess.run(
                    [*cmd, "--match", pattern, *rts_args],
                    capture_output=True, text=True, errors="replace", env=env, timeout=300,
                )
                rc = r.returncode
                out = r.stdout + r.stderr
            except subprocess.TimeoutExpired as exc:
                rc = 124
                out = ((exc.stdout or "") if isinstance(exc.stdout, str) else (exc.stdout or b"").decode(errors="replace")) + \
                      ((exc.stderr or "") if isinstance(exc.stderr, str) else (exc.stderr or b"").decode(errors="replace")) + \
                      "\nTIMEOUT after 300s\n"
            dt = time.monotonic() - t0
            ex_count = fail_count = pend_count = 0
            for line in reversed(COLOUR.sub("", out).splitlines()):
                m = SUMMARY_LINE.match(line.strip())
                if m:
                    ex_count = int(m.group(1))
                    fail_count = int(m.group(2))
                    pend_count = int(m.group(3) or 0)
                    break
            with lock:
                in_flight.pop(pattern, None)
                last_done[0] = time.monotonic()
                results.append((pattern, count, ex_count, fail_count, pend_count, rc, dt, out))
                done = len(results)
                if rc != 0:
                    print(f"FAIL {pattern} (rc={rc}, {dt:.1f}s):\n{out}", flush=True)
                elif dt >= 10.0 or done % 25 == 0 or done == len(shares):
                    print(f"parallel-hspec: {done}/{len(shares)} done ({time.monotonic() - started:.0f}s elapsed; last {dt:.1f}s: {pattern})",
                          flush=True)

    hb = threading.Thread(target=heartbeat, daemon=True)
    hb.start()
    threads = [threading.Thread(target=worker, args=(i,)) for i in range(jobs)]
    try:
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        stop_hb.set()
        shutil.rmtree(tmp_root, ignore_errors=True)

    elapsed = time.monotonic() - started
    total_ex = sum(r[2] for r in results)
    total_fail = sum(r[3] for r in results)
    total_pend = sum(r[4] for r in results)
    bad = [r for r in results if r[5] != 0]
    slowest = max(results, key=lambda r: r[6])
    pend_str = f", {total_pend} pending" if total_pend else ""
    print(f"Finished in {elapsed:.4f} seconds (slowest share {slowest[6]:.1f}s: {slowest[0]})", flush=True)
    print(f"{total_ex} examples, {total_fail} failures{pend_str}", flush=True)
    if bad or total_fail > 0:
        return 1
    if expected is not None and total_ex != expected:
        print(f"parallel-hspec: executed {total_ex} examples != expected {expected}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
