# TODO

Active work only. Last consolidated: 2026-12-24. Completed and retired
benchmark, experiment, media-enhancement, audiobook, and continuity items have
been removed from this file. Historical evidence remains in
`EXPERIMENTS_RESULTS.md` and the dated documents under `docs/`. Pre-cleanup
snapshots are retained in `docs/archive/` and are not active work. The detailed
checklists in `benchmark_todo.md`, `media_enhancement_todo.md`, and the Basalt
runbook are drill-downs of the sections below, not additional tasks.

## Benchmark and model serving

- [ ] Establish a valid reference-model anchor and a clean suite-v1.1 full run.
      The current daily is Basalt/NemoChonk; the old `qwen38-27b` quick
      transcript was collected while a different model was serving under that
      name and is not a valid anchor. If a Qwen3.8 comparison is still wanted,
      run it explicitly through the rollback profile. See `benchmark_todo.md`.
- [ ] Automate judge re-grading of stored transcripts when the judge identity
      changes; the batch scorer exists, but the recalibration workflow is not
      automated.
- [ ] Decide and record quick-tier pass/fail thresholds, including the suite
      version they apply to.
- [ ] Judge-score the three 2026-12-20 Basalt validation runs; their copy and
      planning tasks were still pending when the engine validation window
      closed. See `EXPERIMENTS_RESULTS.md`.

Muse-Glimmer remains parked rather than active work: the Basalt pack and the
v0.10.0 adapter are present, but no Glimmer smoke test or evaluation window has
been scheduled. The old upstream-PR watch checklist is retired.

## Lego backup — Matrix to Lego only

The existing tracks are live: weekly routine snapshots and on-demand model
snapshots on Lego. The approved 2026-12-24 scope adds the Basalt v0.10/v0.9
runtimes, `cuda-libs`, and the v0.9 archive; media-job artifacts and the
canonical workspace store are excluded. The repo now has no-destination-write
dry-run, forced dry-run verification, itemized counts, and verify-before-prune
logic.
The earlier zero-line verifier output was invalid and must not be relied on;
see `docs/matrix_backup.md`. The corrected wrapper is installed and matches the
repo. A live no-write model dry-run passed against the full 2026-12-22 snapshot
path; existing sources reported zero changes and only the new Basalt entries
were pending.

- [ ] **Confirm retention interpretation:** current settings are
      `ROUTINE_KEEP=4` and `MODELS_KEEP=2`. Does “one copy” mean one model
      snapshot (`MODELS_KEEP=1`) or one model pack in the manifest, and should
      routine retention be 2 or remain 4? Pruning has not been run.
- [ ] **Create and verify a recent Lego model snapshot** after the retention
      decision, then perform a temporary-target restore drill outside
      `/home/chuck/data`.
- [ ] Optional operator cleanup on Lego: keep/delete decisions for the old
      machine-backup directories and recycle contents. This is not a blocker
      for the Matrix→Lego snapshots; `#recycle` remains excluded.
- [ ] Continue the normal weekly/on-demand snapshot schedule and monthly
      restore drill. Routine operation is documented in
      `scripts/backup/README.md`.

## Thor deployment gates

- [ ] Review Thor's actual mounted LiteLLM config before a consumer rebuild.
      SSH to Thor is unavailable from Matrix (`192.168.4.54` rejects the
      available credentials); the repo config is not proof of the mounted file.
- [ ] Verify the live `matrix-copywriter → matrix-main` failover in an approved
      failure window. Normal probes used the Ollama primary with zero attempted
      fallbacks; the available key cannot read the admin fallback/router
      endpoints. The repo config declares the fallback, but live failover is not
      yet confirmed.
- [ ] Resolve or explicitly accept `matrix-main-fast` reasoning behavior. A
      default request emitted `reasoning_content` despite
      `supports_reasoning: false`; an explicit `reasoning_effort: "none"`
      request returned zero reasoning tokens. See
      `docs/basalt_daily_swap_runbook.md`.
- [ ] After the approved Thor rebuild, repeat `/v1/models`, `/model/info`, and
      chat probes for both current aliases, including auth, rates, fallback,
      and reasoning behavior.

## Approval-gated media validation

- [ ] With Chuck's separate approval, validate authorized real-book inputs and
      the complete laptop → Thor → Matrix → returned-M4B path, including
      `ffprobe`, chapter order/metadata/cover, and preview behavior.
- [ ] Run the live synthetic three-chapter interruption/resume check and review
      predefined-voice/style previews. XTTS-v2 style text remains requested
      metadata, not an applied narration effect.
- [ ] With separate render approval, validate multi-window/longer-form
      continuity, every seam, and the Thor-driven resume/failure path. The
      earlier two-window seam failed review; no 45-second continuity sample is
      claimed. See `media_enhancement_todo.md` and the dated continuity QA
      reports.
