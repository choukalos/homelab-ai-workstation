#!/usr/bin/env python3
"""workbench_score — batch LLM-judge scoring for collected workbench runs.

Part of the benchmark redesign (benchmark_todo.md). Collection (GPU runs) and
grading are decoupled: GPU runs record transcripts under
    data/benchmarks/workbench/collected/<candidate>/<run_ts>/
        manifest.json          candidate, model/engine fingerprint, suite_version,
                               tasks: {task_id: {domain, judge: bool, ...}}
        transcripts/<id>.json  {task_id, domain, det_score (nullable),
                                judge: {messages: [...]} | null, ...}
This script grades EVERY collected run in ONE pass against ONE judge — the
current daily (models/profiles/judge.yaml: pointer profile, resolved at score
time from http://localhost:8000/v1). Judge calls happen when the daily is
idle-ish; it never needs the candidate model online.

Design rules (agreed 2026-12-19, benchmark_todo.md):
  * The collector BAKES the judge prompt (rubric + candidate output) into
    transcripts/<id>.json under "judge.messages"; this scorer stays
    suite-agnostic — it does not know what a task is.
  * Resumable: per-task scores are written to scores/<id>.json; existing
    score files are skipped unless --force.
  * Judge fingerprint: resolved judge (served id + model root + endpoint) is
    hashed and stamped into every score file and the leaderboard row, so a
    judge-generation change is visible and re-gradable (transcripts are
    durable; re-scoring never re-runs GPU work).
  * Composite (when all tasks of a run are scored): domain weights
    devops .25 / coding .30 / copywriting .20 / planning .25; det_score and
    judge score (1-5 -> 0..1) both normalize to [0,1].

Usage:
    workbench_score.py [--dry-run] [--force] [--workers N] [--endpoint URL]
                       [--root-dir DIR] [RUN_DIR ...]

    No RUN_DIR args  -> scan --root-dir for all collected runs.
    --dry-run        list what would be scored + the resolved judge, call nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

try:
    from scripts.benchmark.http_auth import auth_headers
except ImportError:  # direct execution: scripts/ is sys.path[0]
    from benchmark.http_auth import auth_headers

BASE = Path("/home/chuck/homelab")
DEFAULT_ROOT = BASE / "data/benchmarks/workbench/collected"
LEADERBOARD = BASE / "data/benchmarks/workbench/leaderboard.jsonl"
DEFAULT_ENDPOINT = "http://localhost:8000/v1"
DOMAIN_WEIGHTS = {"devops": 0.25, "coding": 0.30, "copywriting": 0.20, "planning": 0.25}

JUDGE_SYSTEM = (
    "You are a strict, impartial benchmark judge. Grade the candidate output "
    "against the rubric in the user message. Respond with ONLY a JSON object: "
    '{"score": <integer 1-5>, "reason": "<one or two sentences>"}. '
    "5 = excellent, 3 = acceptable with flaws, 1 = fails the rubric."
)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_json(url: str, payload: dict | None = None, timeout: int = 300):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json", **auth_headers()},
        method="POST" if payload is not None else "GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def resolve_judge(endpoint: str) -> dict:
    models = http_json(endpoint.rstrip("/") + "/models")
    if not models.get("data"):
        raise SystemExit(f"judge endpoint {endpoint} serves no models")
    m = models["data"][0]
    fp_input = json.dumps({"endpoint": endpoint, "id": m.get("id"), "root": m.get("root")}, sort_keys=True)
    return {
        "endpoint": endpoint,
        "served_id": m.get("id"),
        "model_root": m.get("root"),
        "fingerprint": hashlib.sha256(fp_input.encode()).hexdigest()[:16],
        "resolved_at": now_iso(),
    }


def find_runs(root: Path, run_args: list[str]) -> list[Path]:
    if run_args:
        return [Path(a).resolve() for a in run_args]
    if not root.is_dir():
        return []
    runs = []
    for manifest in sorted(root.glob("*/*/manifest.json")):
        runs.append(manifest.parent)
    return runs


def load_json(p: Path):
    with open(p) as f:
        return json.load(f)


def score_one(judge: dict, run_dir: Path, task_id: str, tr: dict, force: bool) -> dict:
    out = run_dir / "scores" / f"{task_id}.json"
    if out.exists() and not force:
        return {"task": task_id, "status": "skipped (already scored)"}
    messages = [{"role": "system", "content": JUDGE_SYSTEM}] + tr["judge"]["messages"]
    resp = http_json(judge["endpoint"].rstrip("/") + "/chat/completions", {
        "model": judge["served_id"],
        "messages": messages,
        # Reasoning judges (e.g. Qwen4 daily) can spend 300+ tokens on
        # reasoning before the answer — 400 starved it to content=null
        # (found in the 2026-12-19 fixture run).
        "max_tokens": 4096,
        "temperature": 0.0,
    })
    msg = resp["choices"][0]["message"]
    content = msg.get("content") or msg.get("reasoning_content") or ""
    # Tolerate fenced/ prefixed JSON; pull the first {...} block.
    start, end = content.find("{"), content.rfind("}")
    graded = json.loads(content[start:end + 1]) if start >= 0 else {}
    score = graded.get("score")
    if not isinstance(score, (int, float)) or not 1 <= score <= 5:
        raise ValueError(f"judge returned non-conforming score for {task_id}: {content[:200]!r}")
    rec = {
        "task": task_id,
        "judge": judge,
        "score_raw": int(score),
        "score_norm": round((int(score) - 1) / 4, 4),
        "reason": graded.get("reason", ""),
        "scored_at": now_iso(),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w") as f:
        json.dump(rec, f, indent=2)
    return {"task": task_id, "status": "scored", "score_raw": rec["score_raw"]}


def composite(run_dir: Path, manifest: dict) -> dict | None:
    """Weighted composite if every task has a score (det or judge)."""
    per_domain: dict[str, list[float]] = {}
    for task_id, meta in manifest.get("tasks", {}).items():
        dom = meta.get("domain")
        det = meta.get("det_score")
        sf = run_dir / "scores" / f"{task_id}.json"
        if det is not None:
            val = float(det)
        elif sf.exists():
            val = load_json(sf)["score_norm"]
        else:
            return None  # incomplete
        per_domain.setdefault(dom, []).append(val)
    total, weight_sum = 0.0, 0.0
    for dom, vals in per_domain.items():
        w = DOMAIN_WEIGHTS.get(dom)
        if w is None:
            return None  # unknown domain — refuse to guess
        total += w * (sum(vals) / len(vals))
        weight_sum += w
    if abs(weight_sum - 1.0) > 1e-6:
        return None  # partial domain coverage — no composite
    return round(total * 100, 1)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="*", help="specific run dirs (default: scan --root-dir)")
    ap.add_argument("--root-dir", default=str(DEFAULT_ROOT))
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--workers", type=int, default=2, help="parallel judge calls (keep low; judge is the daily)")
    ap.add_argument("--force", action="store_true", help="re-score tasks that already have score files")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    judge = resolve_judge(args.endpoint)
    print(f"judge: {judge['served_id']} (root={judge['model_root']}) fp={judge['fingerprint']}")

    runs = find_runs(Path(args.root_dir), args.runs)
    if not runs:
        print("no collected runs found")
        return 0

    plan = []  # (run_dir, task_id, transcript)
    for run_dir in runs:
        manifest_p = run_dir / "manifest.json"
        if not manifest_p.is_file():
            print(f"  WARN {run_dir}: no manifest.json — skipping")
            continue
        manifest = load_json(manifest_p)
        for task_id, meta in manifest.get("tasks", {}).items():
            if not meta.get("judge"):
                continue
            tr_p = run_dir / "transcripts" / f"{task_id}.json"
            if not tr_p.is_file():
                print(f"  WARN {run_dir.name}/{task_id}: judge task but no transcript — skipping")
                continue
            score_p = run_dir / "scores" / f"{task_id}.json"
            if score_p.exists() and not args.force:
                continue
            plan.append((run_dir, task_id, load_json(tr_p)))

    print(f"{len(runs)} run(s), {len(plan)} judge call(s) pending")
    for run_dir, task_id, _ in plan:
        print(f"  {run_dir.parent.name}/{run_dir.name}: {task_id}")
    if args.dry_run:
        print("(dry run — nothing scored)")
        return 0
    if not plan:
        return 0

    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as ex:
        futs = {ex.submit(score_one, judge, rd, tid, tr, args.force): (rd, tid) for rd, tid, tr in plan}
        for fut in futs:
            try:
                results.append(fut.result())
            except Exception as e:  # keep the batch going; report at end
                rd, tid = futs[fut]
                results.append({"task": tid, "status": f"ERROR: {e}"})
                print(f"  ERROR {rd.name}/{tid}: {e}", file=sys.stderr)

    for r in results:
        print(f"  {r['status']}: {r['task']}" + (f" -> {r.get('score_raw')}" if "score_raw" in r else ""))

    # Leaderboard rows for runs that reached a full composite.
    # Append-only log: one row per (candidate, run) — skip runs already on the
    # board (re-scoring a run with --force updates its score files, not the log).
    existing = set()
    if LEADERBOARD.is_file():
        for line in LEADERBOARD.read_text().splitlines():
            try:
                r = json.loads(line)
                existing.add((r.get("candidate"), r.get("run")))
            except Exception:
                pass
    rows = []
    for run_dir in runs:
        manifest_p = run_dir / "manifest.json"
        if not manifest_p.is_file():
            continue
        manifest = load_json(manifest_p)
        comp = composite(run_dir, manifest)
        if comp is None:
            continue
        if (manifest.get("candidate"), run_dir.name) in existing:
            continue
        # Judge identity comes from the score files (the judge that actually
        # produced the scores), not the current judge — score files are
        # reusable across judge changes and the stamp must stay honest.
        fps = {}
        for p in sorted((run_dir / "scores").glob("*.json")):
            try:
                j = load_json(p).get("judge") or {}
                if j.get("fingerprint"):
                    fps[j["fingerprint"]] = (j.get("served_id"), j.get("resolved_at") or "")
            except Exception:
                pass
        if fps:
            fp = max(fps, key=lambda k: fps[k][1])  # latest judge wins on re-grade
            row_judge = {"fingerprint": fp, "served_id": fps[fp][0]}
            if len(fps) > 1:
                row_judge["note"] = f"mixed judge generations: {sorted(fps)}"
        else:
            row_judge = {"fingerprint": judge["fingerprint"], "served_id": judge["served_id"]}
        rows.append({
            "candidate": manifest.get("candidate"),
            "run": run_dir.name,
            "suite_version": manifest.get("suite_version"),
            "composite_0_100": comp,
            "judge_fingerprint": row_judge["fingerprint"],
            "judge_model": row_judge["served_id"],
            **({"note": row_judge["note"]} if "note" in row_judge else {}),
            "scored_at": now_iso(),
        })
    if rows:
        LEADERBOARD.parent.mkdir(parents=True, exist_ok=True)
        with open(LEADERBOARD, "a") as f:
            for row in rows:
                f.write(json.dumps(row) + "\n")
        print(f"leaderboard: appended {len(rows)} row(s) -> {LEADERBOARD}")
    return 0


if __name__ == "__main__":
    sys.exit(main())