"""workbench_collect — collector harness for the workbench benchmark (suite v1).

Runs suite v1 tasks against an OpenAI-compatible /chat/completions endpoint
and records durable transcripts + manifest under
    <out_dir>/<candidate>/<run_ts>/
        manifest.json
        transcripts/<task_id>.json

Contract (consumed by scripts/workbench_score.py, fixture-verified):
  * manifest.json: {"candidate", "suite_version", "tier", "engine",
    "collected_at", "tasks": {task_id: {"domain", "judge": bool,
    ("det_score": float for non-judge tasks ONLY)}}}
    — engine.model_root is the WEIGHTS identity (HF id / local path) probed
    from {endpoint}/models. The served model id can be a compat alias (the
    2026-12-19 qwen4 daily served under the name qwen38-27b), so trust
    model_root for attribution, not the id.
    — judge tasks must NOT carry det_score in the manifest, or the scorer's
    composite() would prefer it over the LLM-judge score (see
    suite_v1.manifest_task_entry).
  * transcripts/<task_id>.json: {"task_id", "domain", "det_score" (nullable),
    "judge": {"messages": [...]} | null, ...} plus collector bookkeeping:
    timings (started_at/finished_at/duration_s), token counts
    (tokens.{prompt,completion,total,reasoning}), retries, requests,
    tool_trace (devops), final_output, grading detail, error.

Task execution:
  * devops    — tool-call loop: candidate gets the mock env's tool schemas,
                each round's tool_calls are executed against the MockEnv and
                fed back as role=tool messages; malformed tool-call JSON is
                recorded (malformed=true) and reported back to the model.
  * coding /
    copy /
    planning — single-shot completion; grading via suite_v1.grade_task.

Subagent support: transcripts are written as tasks complete and the manifest
is rewritten (atomically, merging any existing tasks) after every task, so
multiple collector processes can share one run dir via --run-id without
clobbering each other.

Pure stdlib (urllib), no GPU/LLM dependency beyond the endpoint itself.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.benchmark import suite_v1 as suite  # noqa: E402
from scripts.benchmark.http_auth import auth_headers  # noqa: E402

BASE = Path("/home/chuck/homelab")
DEFAULT_OUT_DIR = BASE / "data/benchmarks/workbench/collected"
DEFAULT_ENDPOINT = "http://localhost:8000/v1"
DEFAULT_MODEL = "qwen38-27b"  # fallback ONLY — a wrong label silently
                              # misattributes the whole run (2026-12-19)


def probe_served_model(endpoint: str) -> tuple:
    """GET {endpoint}/models -> (served_id, model_root); ('', '') on failure."""
    try:
        req = urllib.request.Request(endpoint.rstrip("/") + "/models", headers=auth_headers())
        with urllib.request.urlopen(req, timeout=5) as r:
            d = json.loads(r.read().decode())
        m = (d.get("data") or [{}])[0]
        return m.get("id") or "", m.get("root") or ""
    except Exception:
        return "", ""

# Per-domain generation budgets (tokens). Reasoning models can spend a few
# hundred tokens before content; keep headroom. The daily (Qwen4-based) spends
# 2000+ reasoning tokens on planning tasks — measured 2026-12-19 — so planning
# needs a large budget or content comes back empty (truncated).
MAX_TOKENS = {"devops": 1024, "coding": 3072, "copywriting": 1536, "planning": 8192}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


# ---------------------------------------------------------------------------
# HTTP layer
# ---------------------------------------------------------------------------

class ChatError(Exception):
    pass


def chat_completion(endpoint: str, model: str, messages: list[dict],
                    tools: Optional[list] = None, max_tokens: int = 1024,
                    timeout: int = 180, retries: int = 2,
                    thinking: bool = False) -> tuple[dict, int]:
    """One chat/completions call with bounded retries on transport/5xx/429.

    thinking=False (default) sends chat_template_kwargs enable_thinking=false:
    the daily is a reasoning model that can burn the entire max_tokens budget
    on reasoning and return empty content (measured 2026-12-19: 8192 reasoning
    tokens, zero content on a planning task). Candidates are measured on task
    output; --thinking opts into reasoning mode.

    Returns (response_json, retries_used). Raises ChatError when the task
    request ultimately fails (caller records it in the transcript).
    """
    payload: dict = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "chat_template_kwargs": {"enable_thinking": bool(thinking)},
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    url = endpoint.rstrip("/") + "/chat/completions"
    data = json.dumps(payload).encode()

    used = 0
    last_err = ""
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(min(2 * attempt, 10))  # 2s, 4s, ... backoff
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json", **auth_headers()}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode()), used
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode()[:300]
            except Exception:
                pass
            last_err = f"HTTP {e.code}: {body}"
            if 400 <= e.code < 500 and e.code != 429:
                raise ChatError(last_err)  # client error: retrying won't help
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as e:
            last_err = f"{type(e).__name__}: {e}"
        used += 1
    raise ChatError(f"failed after {retries} retries: {last_err}")


def _usage_delta(resp: dict) -> dict:
    u = resp.get("usage") or {}
    out = {
        "prompt": u.get("prompt_tokens") or 0,
        "completion": u.get("completion_tokens") or 0,
        "total": u.get("total_tokens") or 0,
        "reasoning": (u.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0,
    }
    return out


def _message_text(msg: dict) -> str:
    """content, falling back to reasoning_content (reasoning models can emit
    content=null when starved; mirrors workbench_score.py's tolerance)."""
    return msg.get("content") or msg.get("reasoning_content") or ""


# ---------------------------------------------------------------------------
# Task runners
# ---------------------------------------------------------------------------

class TaskOutcome:
    def __init__(self, task):
        self.task = task
        self.started_at = now_iso()
        self.t0 = time.monotonic()
        self.finished_at: Optional[str] = None
        self.duration_s: Optional[float] = None
        self.retries = 0
        self.requests = 0
        self.tokens = {"prompt": 0, "completion": 0, "total": 0, "reasoning": 0}
        self.final_output = ""
        self.tool_trace: Optional[list] = None
        self.error: Optional[str] = None

    def finish(self):
        self.finished_at = now_iso()
        self.duration_s = round(time.monotonic() - self.t0, 2)

    def add_usage(self, resp: dict):
        d = _usage_delta(resp)
        for k in self.tokens:
            self.tokens[k] += d[k]


def run_single_shot(task, endpoint: str, model: str, max_tokens: int,
                    timeout: int, retries: int, thinking: bool = False) -> TaskOutcome:
    out = TaskOutcome(task)
    messages: list[dict] = []
    if task.system:
        messages.append({"role": "system", "content": task.system})
    messages.append({"role": "user", "content": task.prompt})
    try:
        resp, used = chat_completion(endpoint, model, messages,
                                     max_tokens=max_tokens, timeout=timeout,
                                     retries=retries, thinking=thinking)
        out.retries += used
        out.requests += 1
        out.add_usage(resp)
        out.final_output = _message_text(resp["choices"][0]["message"])
    except (ChatError, KeyError, IndexError) as e:
        out.error = str(e)
        out.final_output = ""
    out.finish()
    return out


def run_devops(task, endpoint: str, model: str, max_tokens: int,
               timeout: int, retries: int, max_rounds: int,
               thinking: bool = False) -> TaskOutcome:
    out = TaskOutcome(task)
    env = task.env_factory()
    out.tool_trace = []
    messages: list[dict] = []
    if task.system:
        messages.append({"role": "system", "content": task.system})
    messages.append({"role": "user", "content": task.prompt})

    try:
        for _round in range(max_rounds):
            resp, used = chat_completion(endpoint, model, messages,
                                         tools=env.schemas, max_tokens=max_tokens,
                                         timeout=timeout, retries=retries,
                                         thinking=thinking)
            out.retries += used
            out.requests += 1
            out.add_usage(resp)
            msg = resp["choices"][0]["message"]
            tool_calls = msg.get("tool_calls")
            if not tool_calls:
                out.final_output = _message_text(msg)
                break
            # Echo the assistant turn (with its tool_calls) back verbatim.
            messages.append({"role": "assistant",
                             "content": msg.get("content") or "",
                             "tool_calls": tool_calls})
            for tc in tool_calls:
                fn = tc.get("function") or {}
                name = fn.get("name") or ""
                raw_args = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be a JSON object")
                    malformed = False
                except (json.JSONDecodeError, ValueError):
                    args = {}
                    malformed = True
                if malformed:
                    out.tool_trace.append({"name": name, "arguments_raw": raw_args[:500],
                                           "ok": False, "malformed": True})
                    result = ("error: tool call arguments were not valid JSON; "
                              "emit arguments as a JSON object and retry")
                else:
                    ok, result = env.execute(name, args)
                    out.tool_trace.append({"name": name, "arguments": args,
                                           "ok": ok, "malformed": False})
                messages.append({"role": "tool",
                                 "tool_call_id": tc.get("id") or name,
                                 "content": str(result)[:4000]})
            # loop continues: next round gets the tool results
        else:
            # max_rounds exhausted without a final text answer
            out.error = out.error or f"no final answer within {max_rounds} tool rounds"
            out.final_output = out.final_output or ""
    except (ChatError, KeyError, IndexError) as e:
        out.error = str(e)
    out.finish()
    return out


# ---------------------------------------------------------------------------
# Transcript / manifest writing
# ---------------------------------------------------------------------------

def build_transcript(out: TaskOutcome, grading: dict) -> dict:
    task = out.task
    tr = {
        "task_id": task.task_id,
        "domain": task.domain,
        "tier_quick": task.quick,
        "started_at": out.started_at,
        "finished_at": out.finished_at,
        "duration_s": out.duration_s,
        "requests": out.requests,
        "retries": out.retries,
        "tokens": out.tokens,
        "error": out.error,
        "final_output": out.final_output,
        "det_score": grading.get("det_score"),
        "grading": {k: v for k, v in grading.items() if k != "det_score"},
        "judge": None,
    }
    if out.tool_trace is not None:
        tr["tool_trace"] = out.tool_trace
    judge_messages = suite.bake_judge_messages(task, out.final_output)
    if judge_messages is not None:
        tr["judge"] = {"messages": judge_messages}
    return tr


def atomic_write_json(path: Path, obj: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def write_manifest(run_dir: Path, candidate: str, tier: str, endpoint: str,
                   model: str, tasks_meta: dict, summary: dict, thinking: bool = False,
                   model_root: str = ""):
    """Rewrite manifest.json merging with any existing one (subagent-safe)."""
    path = run_dir / "manifest.json"
    existing: dict = {}
    if path.is_file():
        try:
            with open(path) as f:
                existing = json.load(f)
        except Exception:
            existing = {}
    merged_tasks = dict(existing.get("tasks") or {})
    merged_tasks.update(tasks_meta)
    manifest = {
        "candidate": existing.get("candidate", candidate),
        "suite_version": suite.SUITE_VERSION,
        "tier": tier,
        "engine": {"endpoint": endpoint, "model": model,
                   "model_root": model_root,
                   "thinking": bool(thinking),
                   "harness": "workbench_collect"},
        "collected_at": existing.get("collected_at", now_iso()),
        "updated_at": now_iso(),
        "tasks": merged_tasks,
        "summary": summary,
    }
    atomic_write_json(path, manifest)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def select_tasks(tier: str, task_ids: Optional[list[str]]) -> list:
    if tier == "quick":
        tasks = suite.quick_tasks()
    elif tier == "full":
        tasks = suite.full_tasks()
    else:
        raise SystemExit(f"unknown tier: {tier!r} (quick|full)")
    if task_ids:
        by_id = suite.TASKS_BY_ID
        missing = [t for t in task_ids if t not in by_id]
        if missing:
            raise SystemExit(f"unknown task ids: {missing}; "
                             f"known: {sorted(by_id)}")
        tasks = [by_id[t] for t in task_ids]
    return tasks


def run_collector(tier: str, endpoint: str, model: str, candidate: str,
                  out_dir: Path, tasks: list, max_rounds: int = 10,
                  max_tokens_override: Optional[int] = None,
                  timeout: int = 180, retries: int = 2,
                  run_id: Optional[str] = None, thinking: bool = False,
                  dry_run: bool = False, model_root: str = "") -> dict:
    rid = run_id or run_ts()
    run_dir = out_dir / candidate / rid
    tasks_meta: dict = {}
    # Merge with an existing manifest (subagent parallelism / resume).
    manifest_p = run_dir / "manifest.json"
    if manifest_p.is_file():
        try:
            with open(manifest_p) as f:
                tasks_meta = (json.load(f).get("tasks") or {})
        except Exception:
            tasks_meta = {}

    if dry_run:
        for t in tasks:
            print(f"  {t.task_id}  [{t.domain}]  judge={t.judge}")
        print(f"dry run: {len(tasks)} task(s) -> {run_dir} (nothing executed)")
        return {"run_dir": str(run_dir), "executed": 0}

    run_dir.mkdir(parents=True, exist_ok=True)
    print(f"run dir: {run_dir}")
    print(f"tier={tier} endpoint={endpoint} model={model} tasks={len(tasks)} "
          f"thinking={'on' if thinking else 'off'}")

    completed = failed = 0
    t_start = time.monotonic()
    for i, task in enumerate(tasks, 1):
        print(f"[{i}/{len(tasks)}] {task.task_id} ({task.domain}) ...", flush=True)
        mt = max_tokens_override or MAX_TOKENS.get(task.domain, 1024)
        if task.domain == "devops":
            out = run_devops(task, endpoint, model, mt, timeout, retries, max_rounds,
                             thinking=thinking)
        else:
            out = run_single_shot(task, endpoint, model, mt, timeout, retries,
                                  thinking=thinking)
        grading = suite.grade_task(task, out.tool_trace, out.final_output)
        tr = build_transcript(out, grading)
        atomic_write_json(run_dir / "transcripts" / f"{task.task_id}.json", tr)
        tasks_meta[task.task_id] = suite.manifest_task_entry(task, grading.get("det_score"))
        summary = {
            "tasks_planned": len(tasks),
            "tasks_completed": completed,
            "tasks_failed": failed,
            "duration_s": round(time.monotonic() - t_start, 1),
        }
        write_manifest(run_dir, candidate, tier, endpoint, model, tasks_meta, summary,
                       thinking=thinking, model_root=model_root)
        status = "ERROR" if out.error else f"det_score={grading.get('det_score')}"
        print(f"      {status}  ({out.duration_s}s, "
              f"{out.tokens['total']} tok, retries={out.retries})")
        if out.error:
            failed += 1
        else:
            completed += 1

    summary = {
        "tasks_planned": len(tasks),
        "tasks_completed": completed,
        "tasks_failed": failed,
        "duration_s": round(time.monotonic() - t_start, 1),
    }
    write_manifest(run_dir, candidate, tier, endpoint, model, tasks_meta, summary,
                   thinking=thinking, model_root=model_root)
    print(f"done: {completed} ok / {failed} error in {summary['duration_s']}s")
    return {"run_dir": str(run_dir), "executed": len(tasks), **summary}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier", choices=["quick", "full"], default="quick")
    ap.add_argument("--endpoint", default=DEFAULT_ENDPOINT)
    ap.add_argument("--model", default=None,
                    help="model id for requests (default: probe endpoint /models; "
                         "fallback %s)" % DEFAULT_MODEL)
    ap.add_argument("--candidate", default=None,
                    help="label for the model under test (default: --model)")
    ap.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR),
                    help="collected-runs root (default: data/benchmarks/workbench/collected)")
    ap.add_argument("--tasks", default=None,
                    help="comma-separated task ids (overrides tier selection)")
    ap.add_argument("--run-id", default=None,
                    help="run timestamp dir name (default: now; reuse to append "
                         "to an existing run — subagent parallelism)")
    ap.add_argument("--max-rounds", type=int, default=10,
                    help="max tool-call rounds per devops task")
    ap.add_argument("--max-tokens", type=int, default=None,
                    help="override per-domain max_tokens")
    ap.add_argument("--timeout", type=int, default=180, help="per-request timeout s")
    ap.add_argument("--retries", type=int, default=2, help="retries per request")
    ap.add_argument("--thinking", action="store_true",
                    help="enable reasoning mode (chat_template_kwargs "
                         "enable_thinking=true); default off — the daily reasoning "
                         "model can burn the whole token budget on reasoning")
    ap.add_argument("--dry-run", action="store_true",
                    help="list selected tasks, call nothing")
    args = ap.parse_args()

    # Resolve the model under test: explicit --model wins; otherwise probe the
    # endpoint's served id. The probe also records model_root (weights
    # identity) in the manifest — the served id alone can be a compat alias.
    model = args.model
    served_id, model_root = probe_served_model(args.endpoint)
    if model is None:
        model = served_id or DEFAULT_MODEL
        if not served_id:
            print(f"warning: could not probe {args.endpoint}/models — "
                  f"using default model id '{DEFAULT_MODEL}'", file=sys.stderr)

    tasks = select_tasks(args.tier,
                         args.tasks.split(",") if args.tasks else None)
    candidate = args.candidate or model.replace("/", "-")
    result = run_collector(
        tier=args.tier, endpoint=args.endpoint, model=model,
        candidate=candidate, out_dir=Path(args.out_dir), tasks=tasks,
        max_rounds=args.max_rounds, max_tokens_override=args.max_tokens,
        timeout=args.timeout, retries=args.retries, run_id=args.run_id,
        thinking=args.thinking, dry_run=args.dry_run, model_root=model_root)
    print(json.dumps(result))
    return 1 if result.get("tasks_failed") else 0


if __name__ == "__main__":
    sys.exit(main())
