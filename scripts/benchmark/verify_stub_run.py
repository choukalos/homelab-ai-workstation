#!/usr/bin/env python3
"""verify_stub_run — TODO 2 verification: run the collector against the stub
endpoint (both tiers) and check the emitted tree matches the schema
scripts/workbench_score.py consumes.

Checks:
  1. manifest.json: candidate/suite_version/tier/engine/collected_at/tasks
     present; per-task entries have domain + judge keys; non-judge tasks carry
     det_score in [0,1]; judge tasks carry NO det_score (scorer composite
     would otherwise ignore the judge score).
  2. transcripts/<id>.json exist for every manifest task; keys task_id,
     domain, det_score (nullable), judge (null or {"messages": [...]}),
     duration_s, tokens{prompt,completion,total}, retries all present and
     non-null; judge tasks have non-empty judge.messages with all rubric
     items baked; retry path exercised (>=1 transcript with retries>0 from
     the stub's simulated 500).
  3. workbench_score.py --dry-run accepts the run (pending judge calls ==
     number of judge tasks) and composite() logic sees full-domain coverage
     when scores are injected.
  4. quick tier selects the intended subset; full tier runs all 12.

Usage: python3 scripts/benchmark/verify_stub_run.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

BASE = Path("/home/chuck/homelab")
sys.path.insert(0, str(BASE))

from scripts.benchmark import suite_v1 as suite  # noqa: E402

FAILURES: list[str] = []
STUB_PORT = 8791
ENDPOINT = f"http://127.0.0.1:{STUB_PORT}/v1"


def check(cond, msg):
    print(f"  [{'ok  ' if cond else 'FAIL'}] {msg}")
    if not cond:
        FAILURES.append(msg)


def wait_for_endpoint(timeout=10):
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            with urllib.request.urlopen(ENDPOINT + "/models", timeout=2) as r:
                json.loads(r.read().decode())
                return True
        except Exception:
            time.sleep(0.2)
    return False


def run_collector(tier, out_dir, run_id):
    cmd = [sys.executable, str(BASE / "scripts/workbench_collect.py"),
           "--tier", tier, "--endpoint", ENDPOINT, "--model", "stub-model",
           "--candidate", "stub-verify", "--out-dir", str(out_dir),
           "--run-id", run_id, "--timeout", "15", "--retries", "2"]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=240)
    return p


def validate_run(run_dir: Path, tier: str, expect_tasks: list, label: str):
    print(f"== validating {label}: {run_dir} ==")
    manifest_p = run_dir / "manifest.json"
    check(manifest_p.is_file(), "manifest.json exists")
    if not manifest_p.is_file():
        return
    manifest = json.loads(manifest_p.read_text())

    for key in ("candidate", "suite_version", "tier", "engine", "collected_at", "tasks"):
        check(key in manifest and manifest[key] is not None, f"manifest.{key} present")
    check(manifest.get("candidate") == "stub-verify", "manifest.candidate == stub-verify")
    check(manifest.get("suite_version") == suite.SUITE_VERSION, "suite_version == v1")
    check(manifest.get("tier") == tier, f"tier == {tier}")
    check(sorted(manifest["tasks"]) == sorted(expect_tasks),
          f"manifest tasks == expected {tier} subset ({len(expect_tasks)})")

    n_judge = 0
    for tid, meta in manifest["tasks"].items():
        task = suite.TASKS_BY_ID.get(tid)
        check(task is not None, f"{tid}: known task")
        check("domain" in meta and "judge" in meta, f"{tid}: domain+judge keys")
        check(meta.get("domain") == (task.domain if task else None),
              f"{tid}: domain matches suite")
        if meta.get("judge"):
            n_judge += 1
            check("det_score" not in meta,
                  f"{tid}: judge task carries NO manifest det_score (scorer gate)")
        else:
            ds = meta.get("det_score")
            check(isinstance(ds, (int, float)) and 0.0 <= ds <= 1.0,
                  f"{tid}: det_score present and bounded ({ds})")

        # transcript
        tr_p = run_dir / "transcripts" / f"{tid}.json"
        check(tr_p.is_file(), f"{tid}: transcript exists")
        if not tr_p.is_file():
            continue
        tr = json.loads(tr_p.read_text())
        check(tr.get("task_id") == tid, f"{tid}: transcript.task_id")
        check("det_score" in tr, f"{tid}: transcript has det_score key (nullable)")
        check(tr.get("duration_s") is not None and tr["duration_s"] >= 0,
              f"{tid}: duration_s recorded ({tr.get('duration_s')})")
        check(tr.get("started_at") and tr.get("finished_at"),
              f"{tid}: started_at/finished_at recorded")
        toks = tr.get("tokens") or {}
        check(all(k in toks and toks[k] is not None for k in ("prompt", "completion", "total")),
              f"{tid}: token counts recorded ({toks})")
        check("retries" in tr and tr["retries"] is not None,
              f"{tid}: retries recorded ({tr.get('retries')})")
        check("error" in tr, f"{tid}: error field present ({tr.get('error')})")
        check(tr.get("final_output"), f"{tid}: final_output non-empty")
        if task and task.judge:
            jm = (tr.get("judge") or {}).get("messages")
            check(isinstance(jm, list) and len(jm) >= 1, f"{tid}: judge.messages baked")
            if jm:
                content = jm[0].get("content", "")
                missing = [i for i, item in enumerate(task.rubric)
                           if item.split(":")[0][:15].lower() not in content.lower()]
                check(not missing, f"{tid}: all {len(task.rubric)} rubric items baked")
        else:
            check(tr.get("judge") is None, f"{tid}: deterministic task judge=null")
        if task and task.domain == "devops":
            tt = tr.get("tool_trace")
            check(isinstance(tt, list), f"{tid}: tool_trace recorded ({len(tt or [])} calls)")

    # retry path: stub 500s the first request ever -> that task retried
    all_retries = [json.loads(p.read_text()).get("retries", 0)
                   for p in (run_dir / "transcripts").glob("*.json")]
    check(any(r and r > 0 for r in all_retries),
          f"retry path exercised (retries seen: {all_retries})")
    return n_judge


def validate_scorer_compat(run_dir: Path, n_judge: int, label: str):
    print(f"== scorer compatibility ({label}) ==")
    # dry-run must list exactly the judge tasks as pending
    p = subprocess.run(
        [sys.executable, str(BASE / "scripts/workbench_score.py"),
         str(run_dir), "--endpoint", ENDPOINT, "--dry-run"],
        capture_output=True, text=True, timeout=60)
    check(p.returncode == 0, f"workbench_score --dry-run exits 0 (stderr: {p.stderr[:200]})")
    out = p.stdout
    check(f"{n_judge} judge call(s) pending" in out,
          f"dry-run plans {n_judge} judge call(s): {out.strip().splitlines()[-3:]}")

    # composite(): inject fake scores and confirm full-coverage composite works
    manifest = json.loads((run_dir / "manifest.json").read_text())
    scores_dir = run_dir / "scores"
    scores_dir.mkdir(parents=True, exist_ok=True)
    domains = set()
    for tid, meta in manifest["tasks"].items():
        domains.add(meta["domain"])
        if meta.get("judge"):
            (scores_dir / f"{tid}.json").write_text(json.dumps({"score_norm": 0.75}))
    sys.path.insert(0, str(BASE / "scripts"))
    import importlib.util
    spec = importlib.util.spec_from_file_location("wbs", BASE / "scripts/workbench_score.py")
    wbs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wbs)
    comp = wbs.composite(run_dir, manifest)
    check(comp is not None, f"composite() computes for {label} run with injected scores "
                            f"(domains={sorted(domains)}, composite={comp})")
    if domains >= {"devops", "coding", "copywriting", "planning"}:
        check(comp is not None and 0 <= comp <= 100, "composite in [0,100] for full coverage")


def main() -> int:
    # start stub
    stub = subprocess.Popen(
        [sys.executable, str(BASE / "scripts/benchmark/stub_endpoint.py"), str(STUB_PORT)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        if not wait_for_endpoint():
            print("stub endpoint never came up:", stub.stderr.read() if stub.stderr else "")
            return 1

        tmp = Path(tempfile.mkdtemp(prefix="wb-verify-"))
        try:
            # --- quick tier ---
            p = run_collector("quick", tmp, "20261219_stubquick")
            if p.returncode not in (0, 1):
                print(p.stdout, p.stderr)
            check(p.returncode in (0, 1), f"quick collector exits 0/1 (got {p.returncode})")
            quick_ids = [t.task_id for t in suite.quick_tasks()]
            n_judge_q = validate_run(tmp / "stub-verify" / "20261219_stubquick",
                                     "quick", quick_ids, "quick tier")
            validate_scorer_compat(tmp / "stub-verify" / "20261219_stubquick",
                                   n_judge_q or 0, "quick")

            # --- full tier ---
            p = run_collector("full", tmp, "20261219_stubfull")
            check(p.returncode in (0, 1), f"full collector exits 0/1 (got {p.returncode})")
            full_ids = [t.task_id for t in suite.full_tasks()]
            check(len(full_ids) == 12, "full tier has 12 tasks")
            n_judge_f = validate_run(tmp / "stub-verify" / "20261219_stubfull",
                                     "full", full_ids, "full tier")
            validate_scorer_compat(tmp / "stub-verify" / "20261219_stubfull",
                                   n_judge_f or 0, "full")

            # subset check
            check(set(quick_ids) < set(full_ids), "quick tier is a strict subset of full")
            qd = {}
            for tid in quick_ids:
                d = suite.TASKS_BY_ID[tid].domain
                qd[d] = qd.get(d, 0) + 1
            check(set(qd) == set(suite.DOMAIN_WEIGHTS),
                  f"quick tier covers all 4 domains ({qd})")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    finally:
        stub.terminate()
        stub.wait(timeout=5)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} CHECK(S) FAILED")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("ALL STUB-RUN VERIFICATION CHECKS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
