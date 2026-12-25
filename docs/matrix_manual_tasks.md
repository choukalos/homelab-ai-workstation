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
- **Real-book audiobook validation:** Chuck must approve real book text and the
  complete laptop → Thor → Matrix → M4B test before it is run.
- **Further media renders:** approve multi-window/longer-form continuity tests
  and any new GPU render or model change separately.

## Resolved historical notes

- **Lego model backup (2026-12-25):** retention confirmed as `ROUTINE_KEEP=4`
  and `MODELS_KEEP=2`; the `2026-12-25` snapshot passed verification and a
  temporary-target restore drill. The older `2026-09-27` model snapshot was
  pruned only after verification. See `matrix_backup.md`.
- HF_TOKEN was verified as set on 2026-08-28.
- The stopped experiment containers noted earlier were removed on 2026-09-27.

These notes are retained to prevent old checklist entries from being mistaken
for current work; they are not action items. The pre-cleanup version is retained
in `archive/matrix_manual_tasks.pre-cleanup-2026-12-24.md`.
