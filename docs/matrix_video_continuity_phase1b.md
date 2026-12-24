# Matrix fast-video continuity — Phase 1B orchestration

- Status: **technical QA passing; owner accepted the 2026-12-24 single-render sample for this QA round.** The earlier two-window seam remains not approved; the agent's motion warning is retained as diagnostic history.
- Date: 2026-12-23; QA addendum updated 2026-12-24
- Builds on: `docs/matrix_video_continuity_phase1a.md` (pure planner/QC planner)
- Final deployed code: merged mainline with prompt contract v3, deployed 2026-12-23 23:00 UTC; live baseline evidence: `docs/matrix_video_continuity_qa_2026-12-23.md`
- Motion follow-up: native-length motion-test manifests, prompt contract v4, and deterministic `/motion_qc` are merged to `main` and the image is built; the live targeted recreate is pending active audiobook job `7d7cd34f2e09`. See `docs/matrix_motion_qc.md` for ordinary draft/production-video compatibility and the visual-review boundary.
- Current deployment: continuity prompt contract v3 (including explicit-start boundary disambiguation) and execution-fingerprint hardening are deployed; the 2026-12-24 single-render QA caused no code change or service rebuild. See `docs/matrix_video_continuity_motion_qa_2026-12-24.md`.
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

Prompt contract v2 makes the supplied start image authoritative for frame 0 and
adds an explicit boundary rule for later windows: match the previous final pose
and motion, without a cut, jump, reset, scene re-establishment, or object pop.
`previous_end` should describe the concrete final pose/position/direction, not
just say "continue". These instructions are a mitigation, not a guarantee;
the 2026-12-23 seam failure led to prompt contract v3; the later 2026-12-24
single continuous render was owner-reviewed, with Chuck finding the artifact
acceptable for that synthetic QA round. Execution
fingerprints include the active prompt contract, so old terminal windows are
not silently reused after a contract change.

### Single continuous motion validation (2026-12-24)

The owner-selected single-window option was rendered as one uninterrupted
161-frame `wan14b_fast` clip through `/continuity` (parent `4401b50e1a10`,
assembly `a6bffeaf2950`). Independent `ffprobe` checks passed: 161 frames,
832×480, 16 fps, 10.0625 s. Initial agent visual review flagged that the
triangle looped around the subject, reversed direction, and changed orientation
instead of making one continuous rightward motion. Chuck subsequently said the
result “doesn't actually look that bad”; owner acceptance for this synthetic QA
round is recorded in the linked evidence. The final MP4, contact sheet, approximate
trajectory metrics, and manifest are archived under
`/mnt/lego-media-store/continuity/2026-12-24/single-continuous-motion-qa-4401b50e1a10/`.
This was a QA render only; no production code or service deployment changed.
Full evidence: `docs/matrix_video_continuity_motion_qa_2026-12-24.md`.

## 5. Resume and QC state

- Window `done` requires a nonempty video artifact that still exists.
- Execution fingerprints bind saved artifacts to the definitions and prompt
  contract version that produced them; missing/legacy signatures do not
  authorize terminal-artifact reuse.
- A missing artifact invalidates that window and every downstream consumer.
- A non-done predecessor invalidates stale done descendants.
- Assembly rerun clears old QC results, even if an output pathname is reused.
- QC stores per-window montages, exact previous-last/current-first/current-retained
  seam frames and montages, a final montage, and an ffprobe summary.
- Technical checks cover dimensions, fps, duration, and frame count when ffprobe
  supplies a count. A missing frame count is reported as unverified, not assumed.
- `review_status` remains `pending_visual_review`; no identity, direction, motion,
  object-pop, or cut/fade check is marked passed by code. For the 2026-12-23
  sample, visual review found a visible seam discontinuity and did not approve
  visual continuity. Owner feedback on the later single-render sample is recorded
  separately and does not retroactively approve this two-window seam.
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
  render were explicitly requested and performed for this deployment. Any further
  GPU renders, real-book processing, Thor/laptop changes, cloud providers, and
  public publishing remain separately approval-gated; no approval is inferred
  from the tests or from the technical render result.

## 7. Verification and live QA

Synthetic/mocked coverage includes: two-window handoff and frame-range math,
resume reuse of windows/assembly/QC, transient retry, permanent failure stopping
later windows, missing-artifact invalidation, exact seam extraction, polish
rejection, probe mismatch, inline child execution without enqueue, path
confinement, API submission/resume validation, durable-ledger resume, symlink
rejection, request caps, the ffmpeg frame-range filter, and prompt-contract
invalidation. The merged prompt-contract v3 iteration passes **175 tests plus 18
subtests**, with **45 focused continuity tests** passing. It was deployed to
Matrix at 23:00 UTC on 2026-12-23; container hashes and `PROMPT_VERSION=3`
were verified. The earlier live QA report remains the 174-test/44-focused-test
baseline; the later 2026-12-24 single continuous motion render was owner-reviewed and accepted for that synthetic QA round.

The approved live QA report is
[`matrix_video_continuity_qa_2026-12-23.md`](matrix_video_continuity_qa_2026-12-23.md).
It records the real render and `ffprobe` results, parent/child ledger checks,
post-restart resume, negative retry behavior, legacy assembly regression, body
caps, and the 10-minute health watch. **Current disposition: the 2026-12-24
single-render sample is owner-reviewed and accepted for that synthetic QA round;
the 2026-12-23 two-window seam remains not approved. See
`matrix_video_continuity_motion_qa_2026-12-24.md` for evidence.**
