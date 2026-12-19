# Benchmark redesign — working doc

> Created: 2026-12-19 (discussion between Chuck + pi). Status: **PLANNING** —
> design agreed in discussion, task suite not yet authored. This file is the
> running record; update it as decisions land. Design reference for the current
> harness: `docs/matrix_benchmark_plan.md` (that doc stays valid for the
> perf/latency/stress categories this replaces nothing of).

## Problem

The current benchmark (`scripts/benchmark.sh`) reports precise machine numbers
(TTFT, filler-prompt tok/s, VRAM, stress) plus quality files that are all
`pending_review` — unautomated. The machine numbers describe a workload Chuck
doesn't run; the quality side needs eyeballs. What's missing: **one comparable
score for the work Chuck actually does** — dev-ops (long tool-call chains),
coding, copywriting, planning — measured time-efficiently.

## Agreed design: three separate outputs

The benchmark produces three things because they answer three questions:

### 1. Sizing metrics (keep — existing perf categories, ~5 min)

PP/decode tok/s, TTFT, and **slots × ctx-per-slot**. These are
physics-of-the-card facts that inform the serving choice (how many slots, what
context), *not* model quality. Keep as-is; they're a decision input Chuck
needs per model.

### 2. Workbench quality score (new — the single number)

Fixed task suite, ~12 tasks, auto-graded. **Domain weights (agreed 2026-12-19):
DevOps 25 / Coding 30 / Copywriting 20 / Planning 25.**

| Domain | Tasks | Grading |
|---|---|---|
| DevOps / tool chains | 5 tasks, 3–8 sequential calls vs mock tools (docker logs, systemctl, compose edit, file read…) | deterministic: task-completed?, wasted/rejected calls, malformed tool-call JSON rate |
| Coding | 3 tasks | deterministic: hidden tests / edge-case assertions (parsing script, debugging w/ hidden test, refactor keeping tests green) |
| Copywriting | 2 tasks | deterministic constraints (length, required elements, banned phrases) + LLM-judge rubric |
| Planning | 2 tasks | checklist match (right steps, correct ordering deps, no hallucinated services/tools) + LLM-judge rubric |

**Composite score:** weighted 0–100, with per-domain breakdown underneath so
the "why" is visible.

### 3. Token efficiency + effective task throughput (the decision metric)

Every task records: **wall-time-to-complete, output tokens, reasoning tokens,
retries/wasted tool calls**. Headline:

> **Effective task throughput = tasks completed correctly per minute.**

This captures the fast-but-verbose vs slow-but-terse tradeoff directly: a model
burning 3× tokens per tool call with 2 rejected calls/task can lose on wall
time to a slower, terse, correct model — even at lower tok/s. Per-task table
shows tok/s AND wall-time side by side.

**Concurrency: fit to the model under test** (agreed 2026-12-19). Each model
gets a small ladder — 1 / mid / max-slots-at-acceptable-ctx — measured at each.
How many slots a model holds at usable context is itself a decision input, so
the ladder is reported, not normalized away.

## Judge strategy (no matrix-coder dependency at test time)

**IMPLEMENTED 2026-12-19** (below is the agreed policy; the machinery is live):

- **Judge profile:** `models/profiles/judge.yaml` — a *pointer* profile (never
  launched, in no MODE_PROFILES). The judge = whatever the daily endpoint
  (port 8000) serves at score time, so it automatically follows daily-model
  promotions. Currently: Qwen4-35B-A3B FP8 (root `/data/models/qwen4-35b-a3b-fp8`).
- **Commands:** `model-manager judge` (show resolved judge + fingerprint) and
  `model-manager judge score [RUN_DIR...] [--dry-run|--force|--workers N]`
  → `scripts/workbench_score.py`.
- **Batch scoring (the capability):** collect runs from MULTIPLE experiments
  first, then switch to the judge ONCE and score all of them in one pass.
  Scans `data/benchmarks/workbench/collected/<candidate>/<run>/` for
  `manifest.json` + `transcripts/<task>.json`; the collector bakes the judge
  prompt (rubric + candidate output) into each transcript, so the scorer is
  suite-agnostic. Resumable (per-task `scores/<task>.json`, skipped unless
  `--force`); appends leaderboard rows to
  `data/benchmarks/workbench/leaderboard.jsonl` only when a run has full
  domain coverage (weights devops .25 / coding .30 / copy .20 / planning .25).
- **Reasoning-judge caveat (found 2026-12-19):** the Qwen4 daily spends 300+
  reasoning tokens before answering — scorer uses max_tokens 4096 and falls
  back to `reasoning_content`. Keep an eye on this if the judge changes.
- **Smoke fixture:** `collected/fixture-candidate/20261219_test/` (verified
  end-to-end against the live daily: score 5/5, fingerprint stamped,
  re-run skips, partial-coverage guard holds). Reusable for scorer regression.

Policy (unchanged):

- **Collect ≠ grade.** The GPU-bound run only records transcripts (deterministic
  graders run instantly, no LLM). LLM judging of copy/planning happens
  afterwards, offline, whenever matrix-coder is available again. Testing a new
  model never needs the daily model online.
- **Judge skew:** scores are comparable as long as the judge (matrix-coder) is
  unchanged. When the daily model changes the judge generation, scores across
  judge generations are NOT directly comparable. Mitigation (same pattern as
  the locked baseline): stamp judge identity (model + version) into every
  result; on judge change, **re-grade the stored transcripts of a reference
  model** (free — no GPU time) to recalibrate. Raw transcripts are kept so
  re-judging never re-runs GPU work.

## Tiers & time budget

- **Quick tier (~15 min, unattended):** perf probe + 5 DevOps + 1 coding task.
  For profile tweaks / early rejection of bad candidates.
- **Full tier (~30–45 min, unattended):** all 12 tasks + perf probes +
  concurrency ladder. Replaces today's "numbers + pending_review + eyeballs".
- Harness builds on `scripts/bench_sse.py` (already correct about SSE parsing,
  token counting, failure capture). Main authoring effort: the task suite +
  graders (~1–2 sessions for v1; tasks are reused forever).

## Open items

- [x] Judge profile + batch scorer (`models/profiles/judge.yaml`,
      `scripts/workbench_score.py`, `model-manager judge`) — 2026-12-19
- [x] Author the 12-task suite + deterministic graders + collector — DONE
      2026-12-19 (`scripts/benchmark/` + `scripts/workbench_collect.py`; see
      TODO.md for the verification evidence). First leaderboard row:
      qwen38-27b composite **88.8** (suite v1, quick tier, judge fp e1672ca4).
- [x] Harness — decided: **`benchmark.sh` is the unified wrapper** (2026-12-19):
      perf categories stay in it; `--category workbench|quality` delegates to
      `workbench_collect.py`; default target auto-resolves to the active
      experiment (`state/active_experiment`) else the daily; `--variant NAME`
      tags re-runs after changes (dir suffix `__variant` + summary.json field,
      baseline-diff friendly); `--endpoint` override for non-vLLM engines
      (Basalt :8001); `--candidate` names the workbench run; old manual quality
      files behind `--category quality-legacy`. Verified end-to-end against the
      stub endpoint (variant/candidate/workbench fields in summary + report).
- [ ] Stale metadata: `models/profiles/matrix-coder.yaml` still describes the
      unsloth 27B, but the live daily is Qwen4-35B-A3B FP8 (2026-12-05 swap)
      — profile should be updated or a note added (endpoint resolution is
      live-queried, so the wrapper works regardless)
- [x] LLM-judge rubrics for copy + planning — baked into suite v1 task specs
- [ ] Reference-model anchor for judge recalibration (anchor = qwen38-27b's
      stored quick-run transcripts; re-grade on judge change)
- [ ] Decide quick-tier pass/fail thresholds
- [ ] Full-tier (12-task) first run — schedule alongside an Experiment 15 window

---

## Candidate models parked on this benchmark (Experiment 13 / 14)

Phase 0 engine-support research done 2026-12-19 (see EXPERIMENTS_RESULTS.md
Experiment 13 draft):

- **Muse-Glimmer-1.5-30B-NVFP4** — vLLM support = draft PR vllm-project#75696
  (opened 2026-12-18, post-v0.35.0); llama.cpp draft PRs #35153/#35154.
  NVFP4 weights only 17.4 GB → many slots on the 72 GB card. **Wait for the
  upstream PRs to land before running.**
- **Mistral 5 Nano / NemoChonk 95B-A7B** — Mistral-maintained vLLM fork, source
  build; supported matrix lists SM100/SM103/SM90 only — **RTX PRO 5000/4000 are
  SM120, not in the matrix** (biggest unknown). ~58 GiB MXFP4 → tight KV on one
  card; attractive with the RTX PRO 4000 as peer GPU. **Wait for engine
  support to settle; probe SM120 viability cheaply first.**

## Engine candidate to evaluate: Basalt (basaltllm.com)

Purpose-built inference engine for **SM120 Blackwell** (our exact cards) —
NVFP4-optimized, OpenAI + Anthropic APIs, constrained decoding that blocks
malformed JSON (kills the tool-call retry failure mode), multi-GPU expert
tiering (VRAM → peer GPU → RAM), claims up to ~2× prefill / 1.7× decode vs
similar engines (self-reported). Requirements we meet: Linux x86-64,
Blackwell + CUDA 13, CMake 3.24+, Py 3.10+.

**Packs exist for BOTH candidates (verified 2026-12-19, HF search):**
- `jesdga/Muse-Glimmer-1.5-Basalt` (official author, new)
- `rapidraid/NemoChonk-Nano-95B-A7B-MXFP4-Basalt` (**35.7k downloads** —
  heavily used) + `samurai-hps/NemoChonk-Nano-95B-A7B-Uncensored-MXFP4-Basalt`

⇒ Basalt is plausibly the **fastest path** to running Exp 13/14 on our SM120
cards — sidesteps the vLLM draft PR (Muse) and the SM100-only kernel matrix
(NemoChonk). v0.9.0 (2026-12-18) release notes **confirm both models are
officially supported by the engine**: Mistral 5 Nano from Mistral's own
checkpoint (59.2 GB pack, expert tiering VRAM→peer-GPU→RAM up to 3 peer cards,
64 slots, MTP drafting, 1M ctx verified); Muse Glimmer 1.5 listed in the README
model set. Revised plan: **Basalt first** as the trial engine; vLLM/llama.cpp
paths remain the fallback once upstream support settles. Validate Basalt on a
known model first — **Experiment 15** (EXPERIMENTS_RESULTS.md).