# Benchmark redesign — active work

> Status: **ACTIVE**. The 12-task suite, deterministic graders, collector,
> batch judge scorer, and unified `benchmark.sh` wrapper are implemented.
> Completed implementation items are intentionally not repeated here. Current
> design reference: `docs/matrix_benchmark_plan.md` for the performance,
> latency, and stress categories.

## What the benchmark produces

1. **Sizing metrics:** prefill/decode throughput, TTFT, VRAM, and
   slots × context-per-slot. These describe the serving configuration, not
   model quality.
2. **Workbench quality:** a fixed 12-task suite covering DevOps tool chains,
   coding, copywriting, and planning. Domain weights are DevOps 25 / Coding 30
   / Copywriting 20 / Planning 25. Deterministic checks handle tool use, code,
   and constraints; an LLM judge handles the copy/planning rubrics.
3. **Effective task throughput:** correctly completed tasks per minute, with
   wall time, output/reasoning tokens, retries, and wasted tool calls recorded
   per task. Each model gets a concurrency ladder appropriate to its slots and
   usable context.

Quick tier is the short unattended probe (perf + 5 DevOps + 1 coding task).
Full tier runs all 12 tasks plus performance and concurrency measurements.
Scores are comparable only within the same suite version and with awareness of
the judge generation.

## Judge and collection contract

- Collection records transcripts; deterministic grading happens immediately.
  LLM judging of copy/planning is a separate, later step.
- `model-manager judge` resolves the current daily endpoint as the judge. The
  current daily is Basalt/NemoChonk, so judge identity must be stamped with
  every result.
- `model-manager judge score [RUN_DIR...] [--dry-run|--force|--workers N]`
  batch-scores collected runs, resumes per task, and appends leaderboard rows
  only for full domain coverage.
- Raw transcripts are retained so a judge change can trigger re-grading without
  repeating GPU work. Scores from different judge generations are not directly
  comparable until the reference anchor is re-graded.
- Collector manifests record the probed engine model and `engine.model_root`;
  attribution must use the served weights/root, not an alias alone.

## Open items

- [ ] **Reference anchor + clean suite-v1.1 full run.** Establish a valid anchor
      on the current Basalt/NemoChonk daily, or explicitly retain a Qwen3.8
      rollback anchor if that comparison is still required. The old qwen38
      quick run is invalid because it was collected while Qwen4 was serving
      under the qwen38 name. Run the full suite with the corrected service-chain
      affordance, then judge-score all copy/planning tasks.
- [ ] **Automated judge recalibration.** Add a repeatable workflow that re-grades
      stored reference transcripts after a judge change and records the new
      fingerprint and comparability decision.
- [ ] **Quick-tier thresholds.** Decide pass/fail or early-rejection thresholds
      and record them alongside the suite version.
- [ ] **Basalt validation judge backlog.** Score the 27B and Qwen4 runs from the
      2026-12-20 Basalt windows; copy/planning judging was still pending when
      the daily adoption decision was made.

## Useful commands

```bash
./scripts/benchmark.sh --category workbench
./scripts/benchmark.sh --category perf
./scripts/model-manager judge
./scripts/model-manager judge score [RUN_DIR...] --dry-run
```

The wrapper auto-targets the active experiment or daily and supports
`--variant`, `--endpoint`, and `--candidate` for tagged reruns and non-vLLM
endpoints. Historical implementation and label-fix evidence is retained in
`docs/archive/benchmark_todo.pre-cleanup-2026-12-24.md`; it is not an active
checklist.
