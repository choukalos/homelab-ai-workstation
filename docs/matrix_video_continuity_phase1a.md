# Matrix fast-video continuity — Phase 1A architecture (planner)

- Status: historical planner contract — Phase 1B execution was subsequently deployed; see its current QA status
- Date: 2026-12-23
- Spec: `media_enhancement_todo.md`, Phase 1A (local planning source)
- Supersedes: none
- Phase 1B: `docs/matrix_video_continuity_phase1b.md` adds the execution adapter
  and `/continuity` parent job. The Phase 1A non-goal of no HTTP endpoint applied
  to the planner-only stage; it does not describe the later Phase 1B code.

## 1. Context & goals

Matrix already has independent-shot `/shots` flows for `ltxv2b`, `wan14b`, and
`wan14b_fast`, plus `/extract_frame`, `/assemble`, `/qc_montage`, and `/polish`.
The running container contains the fast Wan graphs. What it does not have is a
continuity manifest or orchestration for chaining short windows into a longer,
smoother shot. Phase 1A defines and tests that contract without rendering.

Goals:
- Validate a versioned, bounded continuity manifest.
- Produce deterministic per-window prompts, frame/timeline math, and handoff
  instructions using the existing shot-model defaults.
- Reconcile job status and invalidate a window plus all downstream windows when
  a boundary or other dependency changes.
- Leave a documented contract ready for a later rendering flow.

Non-goals:
- No GPU render, model change, new inference backend, H3/Tela/AnyFlow integration,
  latent-video conditioning, or claim of a seamless join.
- No new HTTP endpoint, queue, service, Thor tool, or audiobook change.
- At the planner stage, no deployment until the separate Thor audiobook-tooling gate is satisfied. The later Phase 1B targeted Matrix deployment is documented separately and does not approve Thor or real-book work.

## 2. Component diagram

```text
[LAN] Matrix caller / future internal flow
                    |
                    v
          continuity.py (pure validation/planning)
                    |
                    v
          versioned manifest + derived window plans
                    |
                    v
          future Matrix rendering flow (not in 1A)
                    |
                    +--> existing /shots (+ optional end_keyframe)
                    +--> existing /extract_frame (last-frame handoff)
                    +--> existing /assemble
                    +--> existing /qc_montage
                    +--> existing /polish (optional, later phase)

Thor audiobook MCP tools and skills: separate workstream; no dependency here.
Public network: none. Matrix port 8189 remains LAN-only.
```

## 3. Data flow

An untrusted brief or manifest is validated at the pure-module boundary before
any future job submission. The planner returns a deep copy; it does not mutate
the caller's object or perform file, network, Docker, ffmpeg, or GPU I/O.
Derived prompts and handoff instructions remain data until a later flow resolves
and validates the referenced assets. Job records are supplied to the reconciliation
function as data, not fetched by this module.

```text
untrusted manifest/brief
  --validate/types/bounds--> trusted normalized manifest
  --deterministic planning--> prompts + frame math + handoff specs
  --future job execution--> existing Matrix tools and durable job artifacts
```

## 4. Interfaces/contracts

| Interface | Shape | Auth | Error contract | New/changed |
|-----------|-------|------|----------------|-------------|
| `continuity.create_manifest(...)` | Brief fields plus window dictionaries | Internal Python only | `ContinuityError` for invalid input | new |
| `continuity.validate_manifest(...)` | Manifest dict | Internal Python only | `ContinuityError`; no I/O | new |
| `continuity.plan_manifest(...)` | Validated manifest | Internal Python only | `ContinuityError`; returns derived deep copy | new |
| `continuity.plan_qc(...)` | Planned manifest | Internal Python only | `ContinuityError`; returns derived extraction/montage instructions | new |
| `continuity.reconcile_manifest(...)` | Manifest plus job-record mapping | Internal Python only | Invalid records become explicit window errors; stale downstream done windows are invalidated | new |
| `continuity.invalidate_from(...)` | Manifest plus 1-based window index/reason | Internal Python only | `ContinuityError` for bad index/reason | new |

No existing HTTP interface changes in Phase 1A. A future rendering flow will map
internal handoff data to the existing multipart `/shots` and JSON tool contracts;
it will not pass a previous video or latent tensor to `/shots`, because the
current API does not support either.

For windows after the first, the handoff records the previous video/window IDs,
expected last-frame extraction, and an optional end keyframe. `extract_frame`
contains exact zero-based `frame: frames - 1` and its `source` is the previous
video only when that predecessor is done; otherwise the source is `null` and the
flow must wait. A later explicit `start_keyframe` instead produces
`explicit-start-i2v` with no extraction instruction. The existing `/extract_frame` can produce that indexed PNG; the future flow must
place it in the approved job/source area and pass that path as the next window's
`keyframe`. An `end_keyframe` uses the existing Wan FLF2V path. Neither path is
a latent join or a guarantee of a seamless boundary.

`plan_qc` adds per-window `/extract_frame` and `/qc_montage` instruction
payloads, exact boundary-frame instructions, and final-review metadata. Window
videos use zero-based raw frame indices: the previous boundary is local frame
`frames - 1`; the later window's generated first frame is local frame `0`, and
duplicate removal leaves local frame `overlap_frames` as its first retained
frame. QC window metadata distinguishes `generated_frames` (the raw video) from
`expected_output_frames` (after duplicate removal). A null `source` means that
artifact is not done and the future flow must wait. These are instructions only,
not rendered seam or visual-QC results.

## 5. Data model

The manifest uses `schema_version: 1` and contains:

- Scene/global fields: `scene_id`, `subject`, `model`, `width`, `height`, `fps`,
  `frames`, `seed`, `reference_keyframe`, `overlap_frames`, and `boundary_mode`.
- Optional polish settings: `polish` with enablement and the existing polish
  controls; disabled is the default.
- A non-empty, bounded `windows` list. Each window has a stable `id`, 1-based
  `index`, `action`, `steady_hold`, optional `previous_end`, `early_objects`,
  optional start/end keyframe references, optional `seed`, and resumable
  `status`/`job_id`/`video` fields.
- Derived plan fields: composed `prompt`, `shot` settings, `timeline`, output
  frame count/duration, `handoff` instructions, and optional `qc` window/seam/
  final instructions. These are derived data, not a second source of truth.

There is no database migration and no existing manifest backfill. The first
schema version is introduced with this branch; later incompatible changes require
a new schema version.

## 6. Tech choices with rationale

| Choice | Why | Alternatives considered | Why rejected |
|--------|-----|-------------------------|--------------|
| Pure standard-library planner plus the existing workflow defaults | Deterministic, testable without GPU/Docker, and avoids model-default drift | New service or endpoint | Adds deployment and trust-boundary work before the contract is proven |
| Dictionary manifest with explicit schema version | Matches existing manifest/job patterns and is easy to inspect | Database or class-based model | No second consumer or query need yet |
| Last-frame extraction plus optional FLF2V end keyframe | Uses capabilities that actually exist | Previous-video/latent conditioning | Current `/shots` cannot accept it |
| Duplicate-boundary removal math | Matches the enhancement file's arithmetic example | Assumed latent overlap or automatic crossfade | Would claim an unimplemented join |

## 7. Constraints & trade-offs

- At the Phase 1A planner stage, this branch did not deploy or alter the running Matrix container. Phase 1B's later targeted deployment is a separate decision recorded in `docs/matrix_video_continuity_phase1b.md`.
- The planner does not prove visual quality; Phase 1B requires rendered seam/QC
  review and Chuck's approval before scaling.
- No previous-video/latent conditioning is claimed. The handoff is explicit about
  extracting the previous last frame and using FLF2V only when an end keyframe is
  supplied.
- The planner adds deterministic bookkeeping complexity but avoids a second queue
  and preserves existing `/shots` defaults and behavior.
- Matrix remains LAN-only; no public surface or NAS/source-collection write is
  introduced.

## 8. ADRs

### ADR-1 — Pure planner, no new endpoint
- **Context:** Phase 1A needs a stable contract before rendering or Thor integration.
- **Decision:** implement internal pure functions and tests only.
- **Alternatives:** add a dry-run HTTP route or asynchronous continuity flow.
- **Consequences:** easier validation and lower risk, but no user-facing endpoint yet.

### ADR-2 — Explicit last-frame/FLF2V handoff
- **Context:** the Reddit technique describes overlapping windows, but Matrix's
  current shot API has no previous-video/latent input.
- **Decision:** record last-frame extraction and optional end-keyframe instructions.
- **Alternatives:** assume latent overlap or add a new backend.
- **Consequences:** honest capability boundary; rendered seam testing remains required.

## 9. Rollout plan

1. Commit and test this branch without merging or deploying.
2. Review the manifest contract and deterministic tests with Chuck.
3. Phase 1B execution code and mocked tests may be prepared on the task branch.
   The original Thor-readiness condition for the live render was superseded for
   this targeted synthetic Matrix QA by Chuck's explicit 2026-12-23 request; no
   Thor deployment or real-book processing was approved by that request.
4. The later Phase 1B targeted deployment received its own health/log watch and
   approval. Rollback remains a targeted image/service operation; no database
   migration is required. Current visual QA is PARTIAL, not approved.

## 10. Read-only baseline reconciliation (2026-12-23)

Performed while the Thor audiobook workstream is separate. This audit used only
`GET /health`, `GET /jobs`, and read-only inspection of the durable
`jobs.jsonl`; it submitted no job and performed no render.

- Matrix health was `ok: true`, with no running or queued jobs. The default
  `/jobs` response returned 50 rows; the raw durable ledger contains 430 shot
  rows, so that response count is not the ledger total.
- Six historical rows have `params.model: wan14b_fast` but ledger
  `model: ltxv-2b-0.9.6-distilled`: `8882b4f476fc`, `e89121d609ce`,
  `e43fdacea07d`, `6156527ff8f2`, `189326b99485`, and `0c609e696aba`.
  Five belong to `spaceship-battle`; the other is the QA script row. All are
  dated 2026-12-13.
- The current container image was created/started on 2026-12-23, after those
  rows. Its `/app/metering.py` SHA-256 matches the branch file
  (`2a3cb1deff91d70865ead5d4afcb12ab1f21dbefb1d153225b7ac4fd6ae386f6`).
  A read-only call to the deployed `_model_for()` returned:
  `ltxv2b -> ltxv-2b-0.9.6-distilled`,
  `wan14b -> wan2.2-14b-i2v-gguf-q8`, and
  `wan14b_fast -> wan2.2-14b-i2v-fast-4step`.

**Conclusion:** the six rows are historical stale metering labels, not evidence
of a current deployed model-label regression. Do not use the ledger's `model`
field alone for fast-vs-base spend or timing comparisons; use the preserved
`params.model` and normalize historical rows explicitly. The ledger was not
rewritten. Existing benchmark figures were not re-measured in this audit.
