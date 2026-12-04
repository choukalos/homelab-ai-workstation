# media-pipeline CHANGELOG

## 2026-12-04 — Kind-agnostic durable-record asset paths (takes.json, state.json)

Project-store asset registration (`POST /projects/{slug}/assets`) now accepts
the two project-root durable-record files — `takes.json` (GPU job ledger)
and `state.json` (crash-proofing state) — for **every** project kind
(`film`, `comic`, `song`, `album`, `art`, `story`, `presentation`).

- `projects.py`: new `DURABLE_RECORD_PATHS = frozenset({"takes.json", "state.json"})`.
- `server.py` (`api_projects_assets`): the per-kind content-prefix check is
  skipped only for those two exact root paths. Per-kind prefix rules are
  otherwise **unchanged** (additive change; film was already unvalidated).
- Re-registration overwrites (full-file mirror — the media-film F5 /
  comic-book convention) and flows through the normal `nas_sync` path.
- No change to the store's own auto-registration of `takes.json`
  (`/shots` form fields).

Origin: `proposals/2026-11-30-tier2-creative-store-takes-all-kinds.md`
(matrix handoff `matrix_creative_store_takes_all_kinds_handoff.md`).
Fixes the 2026-11-30 400 (`path for kind 'comic' must be under one of: ...`)
that left the M1 comic smoke run's 104 GPU job IDs unrecorded.

Deploy: `model-manager rebuild media-pipeline` (GPU queue idle at restart —
`gpu_locked: false`, 0 running/queued). Rollback image:
`media-pipeline:pre-takes-all-kinds-20261204`.

Acceptance (all 21 checks passed, 2026-12-04):

| # | Check | Slug | Result |
|---|-------|------|--------|
| 1 | comic root `takes.json` → 200, `nas_sync` ok (M1 failure case) | `qa_akk_comic` | 200, nas_sync ok=True pending=False |
| 1 | comic root `state.json` → 200 | `qa_akk_comic` | 200 |
| 2 | full mirror: re-register `takes.json` w/ new content → 200, size updated, content replaced | `qa_akk_comic` | 200, size 48→95, content verified on disk + NAS |
| 3 | regression: comic `panels/p1.png` → 200; `bogus/x.png` → 400 with the exact prefix-list error | `qa_akk_comic` | 200 / 400 (`path for kind 'comic' must be under one of: characters, art-direction, panels, pages, exports`) |
| 4 | regression: film root `takes.json` + `state.json` → 200 (unchanged) | `qa_akk_film` | 200 / 200 |
| 5 | spot check: story root `takes.json` + `state.json` → 200; story `bogus/x.png` → 400 | `qa_akk_story` | 200 / 200 / 400 |
| 6 | existing projects unaffected: M1 `static_saints_comic` auto-created `takes.json` still `{}` | `static_saints_comic` | GET 200, takes `{}` |
