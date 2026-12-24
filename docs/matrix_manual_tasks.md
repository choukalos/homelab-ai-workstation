# Matrix manual tasks

This file lists only work that still needs an operator decision or an
approval-gated action. Completed container cleanup and credential checks are
historical and are not repeated as open tasks.

## Current operator-gated items

- **Thor mounted-config review:** inspect the actual LiteLLM config before a
  consumer rebuild. SSH to Thor from Matrix is currently unavailable; the repo
  config does not prove what Thor has mounted.
- **Live fallback verification:** after an approved failure window, verify
  `matrix-copywriter → matrix-main`. The normal copywriter probe used the
  Ollama primary with zero attempted fallbacks; admin fallback/router reads
  returned 401 with the available key.
- **Fast-alias reasoning decision:** decide whether default
  `matrix-main-fast` requests should emit reasoning despite
  `supports_reasoning: false`, or whether clients must explicitly send
  `reasoning_effort: "none"`. Document the chosen contract and update probes.
- **Lego wrapper installation:** install the corrected repo wrapper at
  `/usr/local/sbin/lego-backup-rsync` with sudo before running live backup or
  verification. The repo now has no-destination-write dry-run, forced dry-run
  verification, itemized counts, and verify-before-prune behavior.
- **Lego retention decision:** confirm whether “one copy” means one current
  model set or one retained snapshot. The current `MODELS_KEEP=2` is unchanged;
  changing it to `1` prunes the previous snapshot after verification.
- **Fresh Lego snapshot:** after installing the wrapper, create and verify a
  recent model snapshot and run a temporary-target restore drill. Media-job
  artifacts and the canonical workspace store are out of scope per Chuck's
  2026-12-24 decision.
- **Real-book audiobook validation:** Chuck must approve real book text and the
  complete laptop → Thor → Matrix → M4B test before it is run.
- **Further media renders:** approve multi-window/longer-form continuity tests
  and any new GPU render or model change separately.

## Resolved historical notes

- HF_TOKEN was verified as set on 2026-08-28.
- The stopped experiment containers noted earlier were removed on 2026-09-27.

These notes are retained to prevent old checklist entries from being mistaken
for current work; they are not action items. The pre-cleanup version is retained
in `archive/matrix_manual_tasks.pre-cleanup-2026-12-24.md`.
