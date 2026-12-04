# matrix handoff: creative project store — root `takes.json` + `state.json` asset paths for all kinds

> **Work host: MATRIX (192.168.4.55).** Pipeline API `:8189`
> (`http://192.168.4.55:8189`). The pipeline server source lives on matrix —
> the proposal draft assumed it was under `/home/chuck/data/comfyui/`
> (**exact path TBD, verify first**), but the 2026-12-01 extract-frame
> closeout confirmed the server source is in the homelab repo on matrix at
> `/home/chuck/homelab/media-pipeline/server.py` (matrix's own repo
> `choukalos/homelab-ai-workstation`; deploy path is the `media-pipeline`
> Docker image, `model-manager rebuild media-pipeline`). Locate the
> project-store asset validation first (search the source for the 400 message
> `path for kind`). This is a self-contained spec: make the two root
> durable-record paths kind-agnostic, run the acceptance tests, and report
> back. Thor-side follow-ups (contract docs, M1 backfill registration) happen
> after the change lands and are NOT part of this handoff.
>
> **Origin:** `proposals/2026-11-30-tier2-creative-store-takes-all-kinds.md`
> (homelab repo) + the M1 smoke-run closeout (2026-11-30,
> `todo_creative_studio_closeout.md`, takes.json note) + the 400 observed
> 2026-11-30 when registering the M1 takes backfill.
>
> **Binding context:** the pipeline is unauthenticated by design (LAN trust;
> public auth is the Caddy layer on thor). The change is **additive** — the
> per-kind content-prefix rules are unchanged; existing clients (thor
> `mcp_media`, the Mac's codemode scripts) must keep working unchanged.
> Companion thor-side work already landed: the comic-book skill's takes.json
> convention (homelab commit `dba886f`) and `creative_spend.py`
> client-tag variant matching (commit `575ac67`).

---

## Current behavior (verified 2026-11-30, M1 backfill attempt)

- The project store **auto-creates** a root `takes.json` (`{}`) for the
  project — it exists in the M1 project store on the NAS
  (`media_projects/static_saints_comic/`).
- The per-kind asset-path validation for `POST /projects/{slug}/assets`
  rejects the root durable-record files for kinds other than `film`. Observed
  400 (2026-11-30, kind `comic`):
  `400: path for kind 'comic' must be under one of: characters,
  art-direction, panels, pages, exports`
- Kind `film` allows the root `takes.json` (documented in the pipeline
  contract: `media_project_asset(slug, "takes.json", <local file>)`).
- Consequence: the M1 comic smoke run (task #26, 2026-11-29) left its 104 GPU
  job IDs (39 units) unrecorded in the store (the skill had no takes
  convention at the time — since fixed). The reconstructed backfill
  (`docs/creative-studio/m1-smoke-run-takes-backfill.json`, cost totals
  $0.1188) could only be saved repo-durable because the store refused the
  write (the 400 above). `state.json` (the crash-proofing state file) has the
  same gap: the M1 run never synced it to the NAS, so job IDs lived only on
  the executor.
- The new comic-book skill convention (media-film F5 pattern: mirror the full
  `takes.json` via `media_project_asset` after each registration, and keep
  `state.json` in the store) is **unenforceable for comic projects** until
  the store accepts these paths — the next comic run would repeat the M1 gap.

## Required behavior

1. Allow the two project-root durable-record paths — `takes.json` and
   `state.json` — as registrable asset paths for **every** project kind
   (`film`, `comic`, `song`, `album`, `art`, `story`, `presentation`).
   Cleanest form: make them **kind-agnostic** (allowed regardless of kind),
   rather than adding them to each kind's prefix list.
2. **Scope:** only these two root files. Do NOT loosen the per-kind
   content-prefix rules (they exist so content lands in the right tree) — a
   `bogus/x.png` registration for kind `comic` must still 400 with the
   prefix-list error.
3. Re-registration (full-file mirror) must work: the skill convention
   (media-film F5, now also comic-book) mirrors the **full** `takes.json` via
   `POST /projects/{slug}/assets` after each registration — i.e. registering
   `takes.json`/`state.json` overwrites the previous content (same as film
   today).
4. NAS mirror: a successful registration of either file must flow through the
   normal `nas_sync` path (mirror to the NAS after every mutation; a NAS
   failure never fails a mutation — `nas_sync.pending` + hourly retry,
   unchanged).
5. No changes to the store's own auto-registration of `takes.json` (fired by
   `/shots` `project`/`shot_id` form fields) — it already writes the root
   file; this change only makes the client-side registration path accept it.

## Acceptance (run these after the change)

1. **Comic (the M1 failure case):** on a `qa_*` comic project,
   `POST /projects/{slug}/assets` with `path: "takes.json"` (small JSON
   file) → 200, asset registered, `nas_sync` ok. Same with
   `path: "state.json"` → 200.
2. **Full mirror:** re-register `takes.json` with different content → 200,
   `GET /projects/{slug}` shows the updated size; content replaced.
3. **Regression — per-kind prefixes unchanged:** kind `comic` with
   `path: "panels/p1.png"` → 200 (allowed prefix); `path: "bogus/x.png"` →
   400 with the same prefix-list error as before.
4. **Regression — film unchanged:** root `takes.json` registration on a film
   project still 200 (behavior identical to before).
5. **Other kinds (spot check):** at least one non-film, non-comic kind (e.g.
   `story` or `album`) accepts root `takes.json` + `state.json`.
6. **Existing projects unaffected:** `GET /projects` +
   `GET /projects/{slug}` on the M1 project (`static_saints_comic`) — the
   store's auto-created `takes.json` (`{}`) is untouched by the code change
   itself (registration only happens when a client POSTs).

## Constraints

- **Additive only.** No existing field removed/renamed; per-kind prefix rules
  unchanged; the only behavior change is that the two root paths pass
  validation for all kinds.
- **No new public surface.** Everything stays on `:8189` LAN (public routes
  are the thor Caddy layer).
- **Keep the running version** (image/config) until the new one passes all
  acceptance tests — rollback is restoring it.
- **Restart gate:** rebuild/restart the pipeline ONLY when the GPU queue is
  idle — `GET /health` shows `gpu_locked: false` and no `running`/`queued`
  jobs. A mid-run restart kills in-flight I2V jobs (the M3 video run, task
  #27, was in production when the proposal was drafted 2026-11-30).
- **Change notes:** when done, write a short CHANGELOG entry (or equivalent)
  in the pipeline source tree: date, the kind-agnostic durable-record paths,
  and the acceptance-test results (slugs + 200/400 outcomes).

## Thor-side follow-ups (NOT this handoff — for the record)

- `agents-skills/media-film/references/pipeline-contract.md` (homelab repo):
  document the kind-agnostic durable-record paths after the change lands.
- Register the M1 backfill into the store: once the store accepts root
  `takes.json` for kind `comic`, write
  `docs/creative-studio/m1-smoke-run-takes-backfill.json` into the M1 project
  (`static_saints_comic`) via `media_project_asset` so the 104 job IDs are
  NAS-durable.
- The comic-book skill's Verification item (`state.json` + `takes.json`
  registered in the project store) becomes enforceable for comic projects —
  the next comic run should close the M1 gap.

---
_Drafted 2026-12-04 (pi, thor) from
`proposals/2026-11-30-tier2-creative-store-takes-all-kinds.md`.
Self-contained: hand this file to a matrix pi session
(`scripts/matrix-agent-launch.sh` with this file's content as the prompt)._
