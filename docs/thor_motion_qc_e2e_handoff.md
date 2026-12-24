# Thor handoff: motion-aware continuity and end-to-end video QA

**Date:** 2026-12-24
**Scope:** instructions for an authorized Thor host/operator. No render is submitted by this document.

## Current integration facts

- Matrix owns rendering, continuity orchestration, the FIFO, durable resume, and
  motion analysis. Thor is the thin authenticated MCP integration; the laptop is
  only the upload/download client.
- A read-only Thor gateway tools/list check found `media_continuity` with the
  fields `manifest`, `resume_job_id`, `retries`, `run_qc`, `client`, and
  `non_blocking`.
- A later authenticated check found `media_motion_qc`; the wrapper is live and
  was used for the existing-video QC verification on 2026-12-24.
- The Matrix motion implementation is merged to `main` and deployed on
  2026-12-24. The recreated `media_pipeline` reports prompt contract v4, the
  `motion-qc` feature, and `/motion_qc`; source/container hashes matched for the
  continuity and motion-QC files. Audiobook job `7d7cd34f2e09` was interrupted
  with Chuck's authorization and resumed as `7fafecefb0a1`. Live route/health
  verification is complete. Existing-video motion analysis and the permission-fix
  recovery are live-verified; visual review remains pending.

## Thor cutover checks

Do not rebuild Thor merely because of container start time. First use the
authenticated tools/list and an actual read-only call. The existing harness
runbook is:

`/home/chuck/workspace/homelab-ai-harness/docs/operations/fast-video-continuity-cutover.md`

If `media_continuity` is absent on another Thor instance, update the reviewed
harness checkout and recreate **only** `mcp_media` using
`compose/compose.mcp.yml`, then register the portable skill with the host's
master key. Do not restart LiteLLM, Caddy, ComfyUI, or the whole stack. The
current host used for this handoff lacks SSH access to Thor and the Skill Hub
master key, so those host steps remain manual.

## Approved end-to-end continuity QA runbook

A new render requires separate Chuck approval. Use authorized synthetic assets
first; do not put private manifests, prompts, or book text in chat or logs.

1. **Stage the reference image.** Use the existing `media_put` or `media_upload`
   flow and retain the returned GPU-host path. Do not create a laptop renderer
   or a second queue.
2. **Submit one native-length continuity job.** Use `media_continuity` with a
   schema-1 manifest equivalent to:

   ```json
   {
     "schema_version": 1,
     "scene_id": "synthetic-motion-e2e",
     "subject": "synthetic triangle on fixed color bars",
     "model": "wan14b_fast",
     "width": 832,
     "height": 480,
     "frames": 81,
     "fps": 16,
     "seed": 42,
     "overlap_frames": 0,
     "reference_keyframe": "media_jobs/<upload>/start.png",
     "motion": {
       "enabled": true,
       "direction": "right",
       "track_region": [0.11, 0.34, 0.10, 0.15],
       "constraints": ["Keep the camera locked off"]
     },
     "windows": [{
       "id": "motion_001",
       "action": "Move the triangle right at constant velocity",
       "steady_hold": "Keep the camera fixed",
       "previous_end": ""
     }]
   }
   ```

   Use `run_qc=true`, `non_blocking=true`, and a unique client tag such as
   `qa/motion-e2e/20261224`. Save the returned `job_id`. If the response is lost,
   reconcile with `media_list_jobs`; do not submit a duplicate manifest.
3. **Poll and inspect the result.** Use `media_job_result(job_id)` until a
   terminal state. On `done`, inspect `video`, `assembly`, `qc.technical`,
   `qc.motion`, and `visual_review`. The motion report is at
   `qc.motion.report`; its `motion_status` can be `passed`, `failed`, or
   `inconclusive`.
4. **Run mechanical QC.** Use `media_info(video)` for ffprobe metadata and
   `media_qc_montage(video, n=...)` for a labeled review image. Fetch the final
   MP4 and motion JSON through the existing authenticated retrieval path when
   local inspection is needed.
5. **Perform human visual QA.** Watch the complete final video and inspect the
   montages for identity drift, direction reversal, orbiting, rotation, object
   pop, cuts, and camera movement. A technical pass or `motion_status=passed`
   is not visual approval. Record the owner's decision separately.
6. **Archive only through the approved workflow.** Finished media belongs in
   the NAS media archive; public publishing is not the default.

## Already-assembled MP4s

For a non-continuity draft or production MP4, Matrix exposes `POST /motion_qc`
and Thor's authenticated `media_motion_qc` wrapper is available. The wrapper
calls that endpoint through the existing `MediaPipelineClient` path, preserves
job-ID polling, and returns safe validation errors without raw manifests or
upstream bodies. Do not bypass Thor with a laptop-local Matrix connection. The
2026-12-24 live check (`bcf62fd95368`) completed real-video frame sampling; its
`motion_status=failed` is diagnostic only and `visual_review` remains
`pending_visual_review`.

## Rollback and safety

- Matrix rollback is a targeted `media_pipeline` image/container change only;
  never stop ComfyUI or the whole stack as part of this handoff.
- Do not interrupt an active job to make room for deployment. Wait for a safe
  idle point or obtain explicit authorization for the interruption.
- No public route, NAS permission change, cloud provider, real-book processing,
  or new GPU render is authorized by these instructions.
