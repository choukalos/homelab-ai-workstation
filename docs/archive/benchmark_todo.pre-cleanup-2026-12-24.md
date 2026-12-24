# Benchmark redesign — PRE-CLEANUP HISTORICAL SNAPSHOT

> **Not active work.** Retained only for history; see the current
> `benchmark_todo.md` and this directory's `README.md`.

> Created: 2026-12-19 (discussion between Chuck + pi). Status: **ACTIVE** —
> the 12-task suite, deterministic graders, collector, batch judge scorer, and
> unified `benchmark.sh` wrapper are implemented; open items below remain for
> reference-model anchoring, quick-tier thresholds, and later engine validation.
> Last documentation audit: 2026-12-23. This file is the running record; update
> it as decisions land. Design reference for the current harness:
> `docs/matrix_benchmark_plan.md` (that doc stays valid for the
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
- [x] Stale metadata: `models/profiles/matrix-coder.yaml` still described the
      unsloth 27B, but the live daily was Qwen4-35B-A3B FP8 (2026-12-05 swap)
      — RESOLVED 2026-12-19: qwen4 demoted at 19:21 (ungated daily, Chuck's
      rule: no promotion without a benchmark run), 27B NVFP4 restored;
      profile + compose headers now match the live daily.
- [x] LLM-judge rubrics for copy + planning — baked into suite v1 task specs
- [ ] Reference-model anchor for judge recalibration — **anchor invalidated
      2026-12-19**: the stored "qwen38-27b" quick-run transcripts
      (20261219T154027Z) were collected PRE-DEMOTION against the qwen4 daily
      (served under the name qwen38-27b) and now live under
      `collected/qwen4-35b-a3b-fp8/`. A genuine qwen38 anchor run is needed.
- [ ] Decide quick-tier pass/fail thresholds
- [x] Full-tier (12-task) first run — DONE 2026-12-19 (pre-demotion qwen4
      full run 20261219T191947Z, composite 78.5, judge fp 533ba79c). A
      qwen38 full-tier run is still open alongside the Experiment 15 window.

---

## Label-fix incident + integrity patches (2026-12-19 evening)

**Incident:** the qwen4 daily (2026-12-05..19) was served on :8000 **under the
name `qwen38-27b`** (LiteLLM compat, old compose header). The collector's
`--model` default was `qwen38-27b` and `benchmark.sh` never passed one, so
`engine.model` in manifests recorded the served NAME, not the weights. Result:
the 15:40 quick run (and its leaderboard row) was qwen4 data mislabeled as
qwen38-27b. The 19:19 full run was correctly labeled qwen4 (its `--candidate`
was explicit).

**Fixes landed (same evening):**
- Labels: `collected/qwen38-27b/20261219T154027Z` →
  `collected/qwen4-35b-a3b-fp8/20261219T154027Z` (+ manifest candidate);
  leaderboard row re-stamped to candidate qwen4-35b-a3b-fp8 (kept the original
  15:41 row — its judge fp e1672ca4 is the honest qwen4-judge stamp, confirmed
  by the score files' `model_root: /data/models/qwen4-35b-a3b-fp8`).
- `collector.py`: probes `{endpoint}/models` when `--model` is absent (default
  is now a fallback, not a label) and records **`engine.model_root`** (weights
  identity) in the manifest — trust model_root for attribution, not the id.
- `benchmark.sh`: parses `launch.port` from the profile (experiments hit their
  own port — 8128 for qwen4 — instead of hardcoded 8000), passes the probed
  `--model` to the collector, and the vLLM model-id one-liner no longer reads
  stdin twice (it always crashed → MODEL_ID was always "unknown").
- `workbench_score.py`: leaderboard is append-only with **one row per
  (candidate, run)** (dedupe), and the row's judge stamp comes from the score
  files (the judge that actually produced the scores), not the current judge.

**Leaderboard state (2026-12-19):**
- qwen4-35b-a3b-fp8 quick 88.8 (judge fp e1672ca4 = qwen4 judge)
- qwen4-35b-a3b-fp8 full 78.5 (judge fp 533ba79c = qwen38 judge; devops 0.79
  dragged by devops_service_chain=0.0, copywriting 0.5, planning 0.75,
  coding 1.0)
- **qwen38-27b has NO workbench run yet** — the restored daily needs a
  baseline quick + full run (this is also the judge-recalibration anchor).
- Cross-judge caveat: the two qwen4 rows were judged by different judges
  (stamped, so comparable-with-care only); re-grade the anchor run on judge
  change per the policy above.

**Suite v1.1 (2026-12-20):** `devops_service_chain` was under-specified in
v1 — the only config path (`/etc/nginx/sites-enabled/app.conf`) was
undiscoverable (no ls tool, `fs_read` miss says only "no such file", logs
never named it), so the task required blind filename guessing. Both
qwen38-27b (daily baseline run 20261220T035025Z) and qwen4-35b-a3b-fp8
(19:19 run) failed it the identical way: correct diagnosis, then 6+ rounds
of path guessing, "no final answer within 10 tool rounds". Fix: the
nginx-proxy log line now includes `[vhost conf: <path>]` (realistic
affordance); `SUITE_VERSION` bumped v1 → v1.1 (scores comparable within a
suite_version only). Verified: single-task re-run on the daily completes
the full diagnose→fix→restart→verify chain, det 0.98, 7 requests. The
v1 daily baseline (20261220T035025Z) carries the contaminated 0.0 — a
v1.1 full re-run is the clean anchor.

## Candidate models parked on this benchmark (Experiment 13 / 14)

**Listing placeholders added 2026-12-20:** `models/profiles/experiment-muse-glimmer-30b-nvfp4.yaml`
+ `experiment-mistral5-nemochonk-95b-mxfp4.yaml` (status: parked, NO COMPOSE —
`experiment list` shows them, `experiment start --profile` refuses them until
the compose lands). The Q8 GGUF experiment (12) was retired the same day —
the FP8 variant is the only Qwen4 experiment.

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

**QUEUED 2026-12-20:** `experiment-basalt-qwen38-27b` +
`experiment-basalt-qwen4-35b` profiles (queued placeholders with runbooks —
native engine, port 8001, both packs on disk, `basalt doctor` green with
both GPUs SM 12.0; EXPERIMENTS_RESULTS.md Experiment 15, Phase B pending a
downtime window). The Glimmer + NemoChonk parked profiles point at
Experiment 15 as the trial engine. Repo README (fetched 2026-12-20)
confirms official packs for all four targets: Qwen3.8-27B, Qwen4-35B-A3B,
Mistral 5 Nano, Muse Glimmer 1.5.

**Tooling cleanup 2026-12-20 (post-window):** Basalt configs + start script
+ pack registry checked into the repo under `basalt/` (git is source of
truth); `model-manager basalt status|prepare|start|stop` now owns the
downtime window (GATE-enforced — the 04:32 mislabel failure mode is
impossible through it); `experiment start/switch --profile` dispatches on
`backend: basalt`. Protocol correction: experiments run ONLY on the RTX
PRO 5000 72 GB card (daily stopped, card dedicated) — no peer-GPU usage;
MoE experts tier VRAM → host RAM → SSD. Glimmer pack downloaded +
size-verified; its config checked in. Pair B is now:
`model-manager basalt start experiment-basalt-qwen4-35b`.

**First Phase B window 2026-12-20 (04:28–04:33Z):** pair A (27B) done —
workbench full 12/12 in **31 s** (vs ~10–14 min for the vLLM daily); pair B
mislabeled (config swap skipped — the second run served 27B again; caught by
the manifest's `engine.model`, moved to `basalt-qwen38-27b/`). model-manager
gaps fixed: :8001 native-basalt probe in `status` + idempotent vLLM start.
Pair B (Qwen4 pack) + perf shapes still pending — see EXPERIMENTS_RESULTS.md
Experiment 15 ("Phase B, first window").

**Second Phase B window 2026-12-20 (15:09–15:12Z):** pair B (Qwen4) done —
`basalt-qwen4-35b/20261220T151124Z`, workbench full 12/12 + perf shapes, GATE
held (served alias `qwen4` from the repo config). `basalt stop` pkill-pattern
bug found + fixed (Basalt runs as `python -m serve.server --engine-bin ...
/bin/basalt` — the old pattern left a hollow :8001 shell). All three Basalt
runs now pending judge scoring: `model-manager judge score`.