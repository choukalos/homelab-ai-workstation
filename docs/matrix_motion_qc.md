# Matrix native motion tests and deterministic motion QC

**Status: deployed and live-verified on 2026-12-24; permission fix included.**
The targeted `media_pipeline` rebuild/recreate is complete. The live service
reports prompt contract v4, the `motion-qc` feature, and `/motion_qc`; the
running container's `server.py` hash matches the checkout. Standalone QC job
`bcf62fd95368` analyzed the existing assembled MP4 and wrote 97 frames;
continuity resume `f3ebf2dac1a7` reused all six windows and the assembly and
passed technical QC. Its motion result is `failed` (diagnostic only), and
`visual_review` remains `pending_visual_review`; no visual approval is claimed.

## What changed

1. **Native-length motion-test manifests.** `continuity.create_native_motion_manifest()`
   creates a one-window continuity plan with `overlap_frames=0` and the selected
   model's native defaults. Wan/Wan-fast defaults to **81 frames at 16 fps**
   (832×480); LTXV defaults to **97 frames at 25 fps** (768×512). Wan FLF2V is
   available when an explicit `end_keyframe` is supplied; LTXV still rejects end
   keyframes. The helper does not change a model, renderer, or run a render.
2. **Clearer motion prompting.** With `motion.enabled=true`, prompt contract v4
   adds the requested direction, constant-velocity language, prohibitions on
   orbiting/rotation/reversal/camera movement, and the opposite direction. Caller
   constraints are appended as bounded text. Motion-enabled prompts use v4 and
   include prompt-affecting motion settings in the continuity execution
   fingerprint. Unchanged motion-disabled prompts retain the legacy v3
   fingerprint, avoiding unnecessary legacy GPU rerenders.
3. **Deterministic CPU motion QC.** `motion_qc.py` analyzes sampled PIL frames
   without GPU work or direct video/filesystem I/O. The server samples approved
   videos with the existing ffmpeg/ffprobe tooling and writes
   `<job>/motion_qc.json`. Continuity runs this check on its final video when
   motion QC is enabled; ordinary video jobs can submit `/motion_qc` explicitly.

## Generic HTTP flow

```http
POST /motion_qc
Content-Type: application/json

{
  "source": "media_jobs/<existing-job>/final.mp4",
  "direction": "right",
  "track_region": [0.11, 0.34, 0.10, 0.15],
  "max_frames": 120,
  "threshold": 18
}
```

`source` must identify an existing video under the established Matrix run or
basedir roots. The endpoint returns the normal asynchronous `{"job_id": "..."}`;
poll `GET /jobs/<job_id>`. A completed analysis job has an output containing
`report`, `motion_status`, `method`, `frames_analyzed`, direction metrics, and
`"visual_review": "pending_visual_review"`. **Job `done` means the analysis
completed, not that the motion passed.** The JSON report's `status` can be
`passed`, `failed`, or `inconclusive`.

Options are bounded: `direction` is `right`, `left`, `up`, or `down`;
`max_frames` is 4–240; `threshold` is 1–255; and `track_region` is normalized
`[x, y, width, height]`. Omitting `track_region` selects the frame-difference
fallback. A tight region around the moving subject is recommended for template
tracking; a loose region containing mostly background can produce unreliable
matches. The request body is capped at 1 MiB and source paths are confined to
the approved media roots.

The two analysis modes are:

- **Template tracker:** zero-mean normalized cross-correlation in a bounded
  search around the previous position. Flat/background-only matches are not
  treated as confident tracks.
- **Frame difference:** centroid of changed pixels between adjacent sampled
  frames. This is a scene-motion proxy, most useful with a fixed camera and
  background.

The report contains sampled coordinates, source frame indices, direction score,
reverse fraction, displacement metrics, probe summary, and limitations. It does
not contain the continuity manifest, render prompt, or book text. The analysis
raster and frame count are bounded to avoid unbounded CPU/memory work.

## Continuity use

A continuity manifest can carry the same motion options:

```json
{
  "enabled": true,
  "direction": "right",
  "track_region": [0.11, 0.34, 0.10, 0.15],
  "constraints": ["Keep the camera locked off"]
}
```

For a native-length single-window test, use the helper or submit an equivalent
one-window manifest with native `frames`/`fps` and zero overlap. With `run_qc=true`,
the continuity runner adds the motion report to `qc.motion` after the final
assembly. Motion metrics remain diagnostic: they never set `visual_review` to a
pass and do not override the technical probe result. Changing only tracking or
threshold settings reruns QC on resume; changing prompt-affecting settings uses
the render execution fingerprint.

## Does this work for ordinary draft and production videos?

**For QC of an existing MP4: yes, by design.** `/motion_qc` accepts a normal
decodable draft or production video from the approved media roots and does not
require a new render. The endpoint is deployed and its live route is verified.
On 2026-12-24, standalone job `bcf62fd95368` completed real-video frame sampling
and report generation for `media_jobs/6cf95eb9a605/final.mp4` (97 frames
analyzed). The deterministic analyzer was also exercised against the already
archived 161-frame continuity video using its extracted frames.

**For automatic continuity behavior: only the continuity flow gets it
automatically.** Ordinary `/shots`, `/assemble`, draft, and production jobs do
not automatically run motion QC; callers must submit `/motion_qc` after the
existing video is produced. The native-length helper is a continuity-test
convenience, not a change to ordinary shot rendering.

**For guaranteed visual continuity: no.** Direction metrics are not identity,
object-pop, cut, camera, or aesthetic review. Camera movement and background
change can make the fallback inconclusive, and template tracking needs a useful
region. A tight region, optical-flow/tracker improvements, or a separate visual
review may still be needed. The authenticated Thor `media_motion_qc` path was
used for the live check; production call sites/UI and human visual QA remain
separate work. Matrix deployment is complete, but this sample is not visually
approved.

No additional GPU render is needed just to analyze an existing video. Submitting
a new native-length continuity render still requires the normal render approval.

## Verification

The isolated media-pipeline suite passed **197 tests plus 18 subtests**, including
**67 focused continuity/motion tests**. Tests cover native defaults, FLF2V
metadata, prompt constraints, option validation, steady motion, reversal,
static/inconclusive results, even frame sampling, bounded rasters, source-path
confinement, request caps, report persistence, and QC-only resume behavior. The
targeted image build and `media_pipeline` recreate completed with the queue
idle; no additional GPU render, Thor code change, public deployment, ComfyUI
restart, or whole-stack restart was performed. The live health/route and
source/container hash checks passed. The permission fix and the no-render
paper-airplane recovery are recorded below.

## Follow-up — paper-airplane E2E and permission fix (2026-12-24)

The paper-airplane keyframe, six continuity windows, and assembly completed.
Assembly job `6cf95eb9a605` produced `media_jobs/6cf95eb9a605/final.mp4`
(30.062 seconds, 481 frames, 832×480, 16 fps), and a full ffmpeg decode passed.
Parent job `01aa331516ff` nevertheless ended in `error` because follow-up
motion-QC children failed after assembly. This is a QC failure, not a render
failure; the assembled artifact must be preserved.

The failed motion jobs could not create PNG frames in the nested
`motion_frames` directory: the orchestrator created it with orchestrator
ownership, while ffmpeg runs as the ComfyUI user. Commit `c06e973` routes that
directory through the confined writable-media helper, preserving symlink/root
checks and the existing ComfyUI write-permission pattern. The full isolated
suite passes **197 tests plus 18 subtests**, including the new writability
regression assertion. The fix was deployed with a targeted `media_pipeline`
rebuild after the queue was confirmed idle; no new render was submitted.

Standalone QC `bcf62fd95368` completed and wrote 97 frames. Resume
`f3ebf2dac1a7` of parent `01aa331516ff` reused all six completed windows and the
assembly, passed technical QC, and reran motion QC as child `e6d9ee489287`.
That diagnostic report completed with `motion_status=failed` (97 frames,
`direction_score=0.0068`, `reverse_fraction=0.4787`); it is not a motion or
visual pass. The original assembled MP4 is preserved. The earlier visual review
flagged abrupt framing/background changes, airplane size/silhouette changes,
possible object pop, and cuts; publication remains blocked pending owner
approval. A further render or fight/action sequence needs separate explicit
approval. The later automated raw-video vision attempt did not complete within
the MCP timeout, so it does not provide a visual pass.
