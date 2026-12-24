# QA: Matrix fast-video continuity — 2026-12-23

## Verdict: PARTIAL

The targeted Matrix deployment, technical video checks, durable resume, negative
retry behavior, legacy assembly regression, request limits, and health watch are
verified. **Visual continuity is not approved:** the inspected seam has a
noticeable pose/position discontinuity. The final overall result is therefore
PARTIAL, not a visual-quality pass.

> **2026-12-24 addendum:** the subsequently authorized single continuous
> 161-frame Wan-fast render (`4401b50e1a10`, assembly `a6bffeaf2950`) passed
> technical QC. The initial agent review flagged a looping/reversing triangle;
> Chuck subsequently said the result “doesn't actually look that bad.” See
> `matrix_video_continuity_motion_qa_2026-12-24.md` for the owner disposition.
> That result does not retroactively change this historical two-window report.

## Deployment and code under review

- Historical task branch: `task/fast-video-continuity-1a` (now merged into `main` and deleted).
- Final code commit deployed before this documentation commit: `856ce02`
  (`video: preserve legacy assemble source trims`).
- Follow-up: merged mainline `933ac3c` subsequently deployed prompt contract
  v3 at 23:00 UTC on 2026-12-23. The running container reported
  `PROMPT_VERSION=3`; the merged suite passed **175 tests plus 18 subtests**.
  This report remains the earlier 174-test live baseline; no corrective GPU
  render was submitted and visual QA remains PARTIAL.
- Earlier commits include `ad48826` (bounded bodies), `49e3df3` (durable resume
  validation), `edbae4e` (orchestration), and the Phase 1A planner commits.
- `model-manager rebuild media-pipeline` recreated only `media_pipeline`; no
  whole-stack shutdown, Thor reboot, Caddy change, or public endpoint was used.
- The first `ad48826` image omitted the new modules and failed with
  `ModuleNotFoundError: No module named 'continuity'`. Commit `616a0fa` added
  them to the Dockerfile and a packaging regression. Commit `6fc10f5` then
  rejected symlinked resume job directories. Live QA also exposed a pre-existing
  `out + duration` trim edge case, fixed in `856ce02` with a regression test.
- Final container/source SHA-256 comparisons matched for `server.py`,
  `continuity.py`, `continuity_runner.py`, and `continuity_matrix.py`.
  `media_pipeline` was `Up` with image `media-pipeline:latest`.

## Verified

### Automated checks

- `/tmp/media-pipeline-test-venv/bin/python -m pytest -q` on the final code:
  **174 passed, 18 subtests passed**; one existing Starlette deprecation warning.
- Focused continuity suites: **44 passed**.
- `py_compile` for `server.py`, `continuity.py`, `continuity_runner.py`, and
  `continuity_matrix.py` passed; `git diff --check` passed.
- Manual changed-code scans found zero hardcoded-secret, `shell=True`, unsafe
  deserialization, or user-URL-fetch patterns. `bandit`, `gitleaks`, and
  `semgrep` were unavailable; this is not a substitute for SCA.

### Live two-window Wan-fast render

- Submitted `POST /continuity` with a deterministic synthetic 832×480 keyframe,
  `model=wan14b_fast`, 81 frames/window, 16 fps, one duplicate boundary frame,
  `retries=1`, and `run_qc=true`.
- Parent job `62390679ba54` finished `done`. Window jobs `28381ba3b329` and
  `8f6be8bf5fbb` finished `done`; assembly job `1eae634b0a23` finished `done`.
- Final artifact:
  `/home/chuck/data/comfyui/run/media_jobs/1eae634b0a23/final.mp4`.
- Independent `ffprobe -count_frames` results:
  - each raw window: **81 frames**, 832×480, 16/1 fps, 5.0625 s;
  - final assembly: **161 frames**, 832×480, 16/1 fps, **10.0625 s**.
- The durable parent manifest records both windows `done`, exact frame-80
  handoff extraction, assembly `done`, and QC `done`. The technical probe passed
  width, height, fps, duration, and frame-count checks.
- All 13 parent/child IDs checked in `jobs.jsonl` had terminal `done` rows,
  including shots, extraction, assembly, montage, QC, and continuity parent
  records. A separate process with an empty live registry also loaded the saved
  manifest through the durable ledger.

### Resume, retry, and compatibility checks

- Artifact-only resume `678d88069bfb` returned `resumed_windows=2` and
  `assembly_reused=true`, reusing the same final artifact and QC files without
  new shot/assembly jobs.
- After a real container restart, resume `19a094783405` loaded the old terminal
  job through the durable ledger and again returned `resumed_windows=2` and
  `assembly_reused=true`. A further final-image resume, `ded7b1752764`, passed
  the same checks.
- Negative no-GPU job `cb8c70a0c10d` used a missing keyframe. It finished
  `error`; the durable manifest left window 1 `error`, window 2 `pending`, and
  assembly `pending`, so later work did not run.
- Legacy `/assemble` request `619cfd5d0813` initially reproduced the
  `out=1,duration=1` bug and returned 81 frames. After fix `856ce02`, the same
  request (`9bd1d4c4a9b2`) returned **16 frames / 1.000 s**, confirming the
  legacy source trim.
- Live `Content-Length` and chunked bodies larger than 8 MiB both returned
  **413** with `{"error":"request body is too large"}`; the corresponding job
  queries returned zero jobs.

### Post-deploy watch

- Watch window: **2026-12-23T22:20:13Z through 22:30:14Z** (600 seconds).
- 20 health samples: `ok=true`, `gpu_locked=false`, running `[]`, queued `[]`.
- No new `Traceback`, `ModuleNotFoundError`, `status=error`, `ERROR`, or
  `Exception` log lines were observed during the watch.

## Visual QC — not approved

Reviewed these two representative review artifacts:

- Seam montage: `/home/chuck/data/comfyui/run/media_jobs/00f426b0d1c1/montage_image.png`
- Final montage: `/home/chuck/data/comfyui/run/media_jobs/ba99f89e3b9b/qc_montage.png`

The color-bar background is present, but the geometric subject shows a visible
motion/position change between the previous window's last frame and the next
window's first generated frame. This is a potential object pop/motion
discontinuity. Identity, screen direction, motion continuity, object-pop, and
cut/fade checks therefore remain **not approved**. The manifest's technical
`review_status` remains `pending_visual_review`; this visual finding is recorded
here rather than silently rewriting the job state. This is recorded as a visual
review finding, not as evidence of owner approval.

At this 2026-12-23 review, no additional GPU render had been submitted because
additional renders require separate approval. The later 2026-12-24 single
continuous render was authorized. Its initial agent motion warning remains in
history, but Chuck later provided owner feedback that the single-render sample
“doesn't actually look that bad”; that disposition does not retroactively
approve the two-window seam. Further GPU work still requires approval.

## Static and security review record

Scope: the continuity planner/runner/adapter, the new server route and assembly
changes, Dockerfile, and their tests. Trust boundary assumed: Matrix port 8189
is LAN-only and unauthenticated by the existing design; it must not be exposed
publicly without a separate authentication design.

- **A01 access control/path traversal:** resume IDs, terminal job records,
  canonical path confinement, bounded reads, and job/manifest symlink rejection
  are present. No new public auth surface was added.
- **A02 cryptography/secrets:** no hardcoded credentials or new cryptographic
  protocol. SHA-1 is used only for non-security filename deduplication.
- **A03 injection:** new adapter calls use argument arrays and existing flow
  functions; no SQL or new shell-command construction was found.
- **A04/A05 design/configuration:** bounded manifests, retry limits, body caps,
  and artifact checks are present. The existing LAN unauthenticated surface,
  container root/docker-socket model, and potential GPU spend remain operator
  warnings, not newly introduced public exposure. Visual continuity is an
  approximation, not a latent join.
- **A06 dependencies:** no dependency change in this diff; current CVE state is
  deferred to SCA.
- **A07 authentication/session:** no login, session, or credential flow changed.
- **A08 integrity/deserialization:** JSON parsing and schema validation only;
  no unsafe object deserialization or unverified update path was found.
- **A09 logging/monitoring:** job submission/completion logging and durable
  ledger records were exercised. Existing caller identity logging remains a
  context warning; no secret was added to logs by this change.
- **A10 SSRF:** no user-controlled URL fetch was added; inputs are confined
  local media paths.

**Security self-review verdict: PASS with warnings; 0 open blockers after the
fixes above.** This is a code-level review record, not a taint analysis, CVE
scan, or independent QA-stage sign-off.

## Could not verify

- A fresh independent QA-stage reviewer has not signed off; this report is the
  current session's evidence and self-review record.
- Visual seam approval is not verified and the inspected sample fails review.
  A separately approved corrective render and human review are needed.
- No real-book processing, Thor audiobook wrapper/MCP smoke call, or laptop
  upload/download/M4B round trip was performed in this video deployment.
- Native XTTS style application, cloud TTS, multiple speakers, and voice
  cloning were not tested or approved.
- Dependency CVE scanning was not run because the scanners are unavailable.
- No public publishing, source-book modification, NAS permission change, or
  whole-stack/Thor deployment was performed.
