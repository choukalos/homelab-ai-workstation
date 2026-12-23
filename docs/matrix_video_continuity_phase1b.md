# Matrix fast-video continuity — Phase 1B orchestration

- Status: **deployed to Matrix; QA PARTIAL — visual seam review not approved**
- Date: 2026-12-23
- Builds on: `docs/matrix_video_continuity_phase1a.md` (pure planner/QC planner)
- Final deployed code: `856ce02`; live evidence: `docs/matrix_video_continuity_qa_2026-12-23.md`
- Scope: targeted Matrix rebuild and synthetic two-window Wan-fast QA only; Thor, real books, cloud TTS, and public publishing remain separate

## 1. Scope and honest boundary

Phase 1B implements the execution state machine and a Matrix adapter for the
Phase 1A manifest. The original branch verification was deterministic unit
testing with fake executors, temporary files, and mocked Matrix flow functions.
The subsequently approved targeted deployment added a real two-window Wan-fast
sample using the existing `/shots`, `/extract_frame`, `/assemble`, `/qc_montage`,
and `/montage_image` contracts. No previous-video or latent conditioning is
added.

The live sample passed technical frame/duration checks and durable resume, but
the inspected seam showed a visible pose/position discontinuity. Visual quality
is therefore **not approved**; technical probing is not a visual quality pass.
See `docs/matrix_video_continuity_qa_2026-12-23.md` for job IDs, commands, and
the remaining verification limits.

## 2. Components and data flow

```text
POST /continuity (one existing FIFO parent job)
        |
        v
continuity_runner.ContinuityRunner
        |
        +--> continuity_matrix.MatrixContinuityExecutor
        |       |
        |       +--> inline child /shots       (separate child job dir/ledger row)
        |       +--> inline child /extract_frame
        |       +--> inline child /assemble
        |       +--> inline child /qc_montage
        |       +--> inline child /montage_image
        |       +--> existing ffprobe summary
        |
        +--> parent-job continuity_manifest.json (atomic save after each unit)

Existing Matrix queue: one parent slot; child steps are synchronous and are
never enqueued. This avoids a parent waiting for its own child on a one-slot
FIFO queue. Thor and the laptop are untouched.
```

`continuity.py` remains the pure validation/planning layer. The runner owns
runtime state (`assembly` and `qc_results`) and persists the derived plan after
window renders, assembly, and QC steps. The Matrix adapter owns all filesystem,
Docker, ComfyUI, ffmpeg, and metering operations.

## 3. HTTP and Python contracts

### Submit

```json
{
  "manifest": {
    "schema_version": 1,
    "scene_id": "two-window-synthetic",
    "subject": "A synthetic subject",
    "model": "wan14b_fast",
    "width": 832,
    "height": 480,
    "frames": 81,
    "fps": 16,
    "seed": 42,
    "overlap_frames": 1,
    "reference_keyframe": "/home/chuck/data/comfyui/run/media_jobs/<upload-job>/input/start.png",
    "windows": [
      {"id": "w1", "action": "establish", "steady_hold": "hold identity"},
      {"id": "w2", "action": "continue", "steady_hold": "continue motion",
       "previous_end": "the subject turns"}
    ]
  },
  "retries": 1,
  "run_qc": true,
  "user": "optional-owner",
  "client": "optional-client"
}
```

The response is the normal Matrix job response, `{"job_id": "..."}`. Poll the
existing `/jobs/{job_id}` endpoint. New submissions always start fresh: supplied
`done` window/assembly/QC state is discarded, and only `resume_job_id` restores
terminal state. Reference keyframes and generated artifacts must resolve to
existing files under `media_jobs`; arbitrary host paths are rejected by the
adapter. Request bodies are capped at 8 MiB by the bounded-body middleware,
including chunked requests without `Content-Length`.

### Resume

```json
{"resume_job_id": "<12-character continuity job id>", "retries": 1, "run_qc": true}
```

Resume loads `<old-job>/continuity_manifest.json`, rejects a queued/running
predecessor, and rejects a replacement manifest in the same request. The job
must be present as a terminal `continuity` job in the live registry or the
durable jobs ledger; a directory containing JSON alone is not sufficient after
a restart. The manifest path is confined and read with the bounded regular-file
reader. A new parent job is created; completed window/assembly/QC artifacts are reused only
when their files still exist and their execution fingerprints match. Fingerprints
cover global render settings and each window's action/hold/boundary/keyframe
definition. Changing an earlier window invalidates it and all downstream
consumers; changing a later window preserves completed predecessors. Failed
windows are retried up to `retries` times, and later windows are cleared after a
failure. No second queue or Thor client is introduced.

### Python adapter

`ContinuityExecutor` is the adapter boundary. Every flow method returns
`{"job_id": str, "output": dict}` synchronously. `MatrixContinuityExecutor`
implements it with the existing server flow registry and records child terminal
status/metering rows without calling `enqueue_job`.

## 4. Frame and handoff contract

For `F` generated frames per window, `N` windows, and `O` duplicate frames:

```text
raw window frame indices:       0 .. F-1
previous handoff frame:         F-1 (zero-based, exact)
later window first generated:   0
later window first retained:    O
assembly source range:          start_frame=O, end_frame=F (end-exclusive)
final frame count:              N*F - (N-1)*O
```

Unless a later window supplies an explicit `start_keyframe`, the runner extracts
the previous raw last frame for that window's start keyframe. Explicit starts
are labeled `explicit-start-i2v` and do not claim a last-frame handoff. Assembly
passes frame ranges to the existing normalization flow;
`trim=start_frame=O:end_frame=F,setpts=PTS-STARTPTS` plus an exact output frame
cap avoids rounded timestamp trimming. Existing `/assemble` callers using
`in`/`out`/`duration` retain their behavior, and frame ranges cannot be combined
with those fields.

`early_object_hold` uses Wan FLF2V with identical start/end images when no
explicit end keyframe is supplied. LTXV rejects that action rather than silently
ignoring it. This is an existing-model approximation, not a latent join; visual
review is required.

## 5. Resume and QC state

- Window `done` requires a nonempty video artifact that still exists.
- Execution fingerprints bind saved artifacts to the definitions that produced
  them; missing/legacy signatures do not authorize terminal-artifact reuse.
- A missing artifact invalidates that window and every downstream consumer.
- A non-done predecessor invalidates stale done descendants.
- Assembly rerun clears old QC results, even if an output pathname is reused.
- QC stores per-window montages, exact previous-last/current-first/current-retained
  seam frames and montages, a final montage, and an ffprobe summary.
- Technical checks cover dimensions, fps, duration, and frame count when ffprobe
  supplies a count. A missing frame count is reported as unverified, not assumed.
- `review_status` remains `pending_visual_review`; no identity, direction, motion,
  object-pop, or cut/fade check is marked passed by code. For the 2026-12-23
  sample, the separate human review found a visible seam discontinuity and did
  not approve visual continuity.
- `polish.enabled=true` is rejected in this phase. Finishing/pass comparison is a
  later validation item; enabling it would change frame rate/duration and must not
  be silently ignored.

## 6. Security and deployment constraints

- Matrix port 8189 remains LAN-only; no public endpoint, laptop listener, local
  worker, queue, TTS provider, or Thor change is introduced.
- Manifest writes are confined to the parent job directory. Artifact resolution
  is confined to `media_jobs`; source collections and NAS permissions are not
  changed.
- Child jobs have separate directories and ledger rows, but do not consume a
  second queue slot. Parent failure still leaves a durable manifest for resume.
- Merging/pushing, the targeted container rebuild, and the synthetic two-window
  render were explicitly requested and performed for this deployment. Additional
  GPU renders, real-book processing, Thor/laptop changes, cloud providers, and
  public publishing remain separately approval-gated; no approval is inferred
  from the tests or from the technical render result.

## 7. Verification and live QA

Synthetic/mocked coverage includes: two-window handoff and frame-range math,
resume reuse of windows/assembly/QC, transient retry, permanent failure stopping
later windows, missing-artifact invalidation, exact seam extraction, polish
rejection, probe mismatch, inline child execution without enqueue, path
confinement, API submission/resume validation, durable-ledger resume, symlink
rejection, request caps, and the ffmpeg frame-range filter. The final suite is
**174 tests plus 18 subtests**, with **44 focused continuity tests** passing.

The approved live QA report is
[`matrix_video_continuity_qa_2026-12-23.md`](matrix_video_continuity_qa_2026-12-23.md).
It records the real render and `ffprobe` results, parent/child ledger checks,
post-restart resume, negative retry behavior, legacy assembly regression, body
caps, and the 10-minute health watch. **Overall QA is PARTIAL because visual seam
review failed; no corrective GPU render was submitted without separate approval.**
