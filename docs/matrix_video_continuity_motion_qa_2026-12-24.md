# QA: Matrix continuity — single continuous motion render, 2026-12-24

## Verdict: OWNER-REVIEWED — acceptable for this synthetic QA round; technical video checks pass

The owner-selected option 1 was tested as a **single, uninterrupted Wan-fast
render** through the existing Matrix `/continuity` flow. It was not assembled
from overlapping windows and did not require a production code change or a
service rebuild. The job completed. The initial agent visual review assessed
that the triangle loops around the subject, reverses direction, and changes
orientation, and did not demonstrate the requested continuous rightward motion.

The initial agent review flagged the motion trajectory. Chuck subsequently
provided owner feedback that the result “doesn't actually look that bad.” The
owner disposition for this synthetic QA round is therefore recorded as
acceptable, while the agent warning remains diagnostic history. No further GPU
render was submitted.

## Request and execution

- Parent continuity job: `4401b50e1a10`
- Assembly job: `a6bffeaf2950` (`assembly_reused: false`, `resumed_windows: 0`)
- Model: `wan14b_fast`
- One `continuous` window: 161 frames at 832×480, 16 fps, seed 42
- Zero overlap, retries, polish, or resumed windows
- Synthetic reference:
  `/home/chuck/data/comfyui/run/media_jobs/continuity/20261223T233947_start.png`
- Required scene behavior: fixed head/body/background/camera and one continuous
  rightward triangle motion
- Final video:
  `/home/chuck/data/comfyui/run/media_jobs/a6bffeaf2950/final.mp4`
- Parent manifest:
  `/home/chuck/data/comfyui/run/media_jobs/4401b50e1a10/continuity_manifest.json`
- Pipeline QC montage:
  `/home/chuck/data/comfyui/run/media_jobs/6dd0e9e5c72c/qc_montage.png`

The parent job and its assembly completed successfully. A later poll of child
job `196d7c5be6b5` returned HTTP 404; that polling error did not change the
parent or assembly result.

## Independent technical QC — PASS

Independent `ffprobe` checks were run inside `comfyui_backend` against both the
raw shot and the assembled final MP4:

- 161 decoded frames
- 832×480
- 16 fps (`16/1`)
- 10.0625 seconds
- H.264 final MP4, 684,893 bytes
- Final SHA-256:
  `23eba108bee1237132eb0be4c235b4a00887a94895cf0c42dbecf145e3b24545`

All 161 frames were extracted for review. The technical result establishes
container/duration/frame-count correctness only; it is not visual approval.

## Visual and motion QC — initial agent finding

An 11-frame contact sheet was generated from the encoded final video:

`/tmp/continuous-motion-qa-4401b50e1a10/motion_contact_sheet.png`

The archived copy is:

`/mnt/lego-media-store/continuity/2026-12-24/single-continuous-motion-qa-4401b50e1a10/motion_contact_sheet.png`

Review of frames 0, 16, 32, 48, 64, 80, 96, 112, 128, 144, and 160 found:

- The triangle is right of the subject initially, moves around/above it, appears
  left of the subject around frame 64, and returns to the right later.
- Its pointing direction changes, including leftward orientation around frame 64.
- The motion is not one continuous rightward trajectory.

A deterministic red-region connected-component analysis was also run over the
extracted frames. It is approximate when the triangle is occluded or rotates,
but the sampled centroids corroborate the visual review:

| Frame | Approximate centroid (x, y) |
| ---: | --- |
| 0 | (529.75, 309.90) |
| 16 | (556.48, 234.42) |
| 48 | (487.13, 328.31) |
| 64 | (281.31, 312.09) |
| 80 | (293.71, 173.32) |
| 96 | (504.78, 174.47) |
| 112 | (546.55, 295.31) |
| 160 | (554.97, 266.30) |

Among detected consecutive valid frames there were 19 leftward steps greater
than 2 px and 31 rightward steps greater than 2 px. Full metrics are archived
as `motion_metrics.json` beside the contact sheet. These measurements are QA
evidence, not a claim that the detector is a ground-truth tracker.

## Owner feedback and disposition

Chuck's 2026-12-24 feedback: “Hum that doesn't actually look that bad.”

For this synthetic QA round, that feedback is recorded as owner acceptance of
the artifact. It does not erase the measured motion warning, certify general
continuity, or authorize another render. The earlier two-window seam finding
remains separate.

## Archived evidence

Directory:

`/mnt/lego-media-store/continuity/2026-12-24/single-continuous-motion-qa-4401b50e1a10/`

Contents:

- `final.mp4`
- `motion_contact_sheet.png`
- `motion_metrics.json`
- `continuity_manifest.json`
- `pipeline_qc_montage.png`

The archived final MP4 hash matches the Matrix original. The material remains
on the NAS; it was not publicly published and no source collection or NAS
permission was changed.

## Deployment and repository state

- No production source file was changed for this render.
- `media_pipeline` was not rebuilt or restarted.
- Thor, Caddy, and the whole ComfyUI stack were not changed or restarted.
- No public media endpoint or public media publishing action was taken.
- Documentation-only mainline merge/push was requested on 2026-12-24; no runtime
  deployment applies because this render changed no production source.

## Further improvement and approval gate

A further corrective render or a prior-video/latent-conditioning redesign needs
a new explicit scope/approval decision. In particular, the long Wan-fast
sample does not justify silently submitting repeated renders or claiming that
single-window rendering solves motion continuity.
