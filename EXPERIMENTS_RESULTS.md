# Experiment Results

> Current deployment audited 2026-12-24. This file now records the current
> deployment and the completed Basalt validation decision. Closed/retired
> experiment checklists and superseded research are intentionally omitted;
> earlier reports and the pre-cleanup checklist are retained in
> `docs/archive/EXPERIMENTS_RESULTS.pre-cleanup-2026-12-24.md`.

## Current deployment — Basalt / NemoChonk

- Matrix is in `main` mode. Native Basalt v0.10.0 serves
  `nemochonk-95b-mxfp4` on port 8000 through `basalt-daily.service`.
- The production model is Mistral 5 Nano / NemoChonk 95B-A7B Preview, MXFP4.
  The direct authenticated Basalt catalog contains only that model.
- The former qwen38 vLLM daily remains the rollback path. Reviving the legacy
  LiteLLM aliases requires an unblocked config and re-homing their old upstream;
  they are not live rollback aliases.
- Verification, authentication, rates, probe limitations, and rollback commands:
  [`docs/basalt_daily_swap_runbook.md`](docs/basalt_daily_swap_runbook.md).

## Experiment 15 — Basalt engine validation (validation window complete)

The same-card Qwen3.8-27B and Qwen4-35B-A3B Basalt runs were completed on
2026-12-20. The model-manager gate caught and prevented the earlier pack/alias
mislabeled run by requiring the served model to match the profile.

- Pair A: `basalt-qwen38-27b/20261220T042845Z` — full 12-task workbench run in
  about 31 seconds; deterministic tasks completed, with copy/planning judging
  left to the benchmark backlog.
- Pair B: `basalt-qwen4-35b/20261220T151124Z` — full 12-task workbench run plus
  performance shapes; the served alias gate held.
- The daily adoption decision was made on 2026-12-21: Basalt/NemoChonk became
  the production daily. Quantization and quality comparisons still require the
  workbench suite; raw engine speed alone is not a quality verdict.
- Remaining judge scoring and reference-anchor work are tracked in
  `benchmark_todo.md`, not as an unfinished Experiment 15 checklist.

## Experiment 14 — NemoChonk promotion (complete)

NemoChonk was promoted through Basalt on 2026-12-21. The old parked vLLM-fork
research is historical; the live config is
`basalt/configs/nemochonk-95b-daily.json`, and the current served identity is
`nemochonk-95b-mxfp4`.

## Experiment 13 — Muse-Glimmer (parked, not active)

The Muse-Glimmer pack and Basalt v0.10.0 adapter are present, but no smoke test
or evaluation window has been scheduled. The earlier vLLM/llama.cpp draft-PR
watch list is not an active TODO. Any future run needs an approved downtime
window and the workbench suite.

## Closed and retired work

Experiments 3–12 are closed, superseded, or retired. Their old unchecked
run/bench/quality items were removed rather than carried forward as active work.
The current operational state and remaining validation are in `TODO.md`,
`benchmark_todo.md`, `media_enhancement_todo.md`, and the dated docs under
`docs/`.
