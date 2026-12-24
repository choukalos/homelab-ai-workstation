# media-pipeline CHANGELOG

## 2026-12-24 — motion QC frame-directory permission fix deployed

Commit `c06e973` routes the nested `motion_frames` directory through the
confined writable-media helper so ComfyUI's ffmpeg user can write sampled PNGs.
The isolated suite passed **197 tests plus 18 subtests**; the focused
motion/continuity/audiobook run passed **119 tests plus 4 subtests**. After an
idle-queue check, only `media_pipeline` was rebuilt/recreated. Live health and
source/container hashes matched.

No-render verification used the existing assembled MP4: standalone job
`bcf62fd95368` completed with 97 analyzed frames, and continuity resume
`f3ebf2dac1a7` reused six windows and the assembly with technical QC passed.
The resumed motion child `e6d9ee489287` completed but returned diagnostic
`motion_status=failed`; `visual_review` remains `pending_visual_review`. The
original `media_jobs/6cf95eb9a605/final.mp4` is preserved. No new GPU render,
publication, ComfyUI restart, or whole-stack restart was performed. Automated
raw-video visual review did not finish within the MCP timeout and is not a
visual pass.

## 2026-12-24 — native motion tests and deterministic QC (deployed and live-verified)

Added `motion_qc.py`, generic `POST /motion_qc`, and continuity motion options.
The native one-window helper preserves Wan-fast 81-frame/16 fps and LTXV
97-frame/25 fps defaults, with zero overlap and optional Wan FLF2V. Prompt
contract v4 adds direction, constant-velocity, opposite-direction, and
no-orbit/rotation/reversal/camera-movement constraints. Motion-enabled prompts
use v4; unchanged motion-disabled prompts retain the legacy v3 fingerprint.
Deterministic CPU QC
supports tight-region template tracking or frame-difference fallback and writes
a diagnostic report without visual approval. Continuity resume reruns QC only
when tracking/threshold settings change; prompt-affecting changes use the render
fingerprint. Ordinary existing draft/production MP4s can use the generic flow,
while automatic motion QC remains specific to continuity jobs.

The new endpoint is confined to approved media roots and has a 1 MiB request
cap. Verification: **197 media-pipeline tests plus 18 subtests passed**, including
**67 focused continuity/motion tests**. After Chuck authorized interruption of
audiobook job `7d7cd34f2e09`, only `media_pipeline` was recreated; resume job
`7fafecefb0a1` is using the saved chapters. Live health, prompt v4, `/motion_qc`,
and source/container hashes were verified. No additional GPU render, Thor change,
or public exposure was performed. At that point real-video motion analysis
remained pending; the later permission-fix verification is recorded above.
See `docs/matrix_motion_qc.md` for the API and compatibility boundary and
`docs/thor_motion_qc_e2e_handoff.md` for the Thor QA handoff.

## 2026-12-24 — single continuous motion QA completed; owner feedback recorded (no code deployment)

- Tested the owner-selected single continuous 161-frame Wan-fast render through
  `/continuity` (parent `4401b50e1a10`, assembly `a6bffeaf2950`). Independent
  `ffprobe` checks passed: 161 frames, 832×480, 16 fps, 10.0625 s.
- The initial agent visual review flagged looping/reversing triangle motion.
  Chuck subsequently said the result “doesn't actually look that bad”; this is
  recorded as owner acceptance for that synthetic QA round, not a general
  continuity guarantee. Technical success remains distinct from visual review.
- Archived the final MP4, contact sheet, approximate trajectory metrics, and
  manifest under `/mnt/lego-media-store/continuity/2026-12-24/single-continuous-motion-qa-4401b50e1a10/`.
- No production code change, Matrix rebuild, Thor change, or further GPU render
  was made. Evidence: `docs/matrix_video_continuity_motion_qa_2026-12-24.md`.

## 2026-12-23 — Continuity prompt contract v3 (deployed)

Resolved a prompt-contract conflict for later windows with an explicit start
keyframe: the explicit start is now the continuity boundary instead of also
requesting the previous window's final pose. The last-frame-handoff prompt rule
is unchanged. Bumped `PROMPT_VERSION` to 3 so execution fingerprints invalidate
artifacts produced under the conflicting v2 rules. Added a focused regression.
Deployed to Matrix at 23:00 UTC on 2026-12-23 from the merged mainline.
Container/source hashes matched and the running container reported
`PROMPT_VERSION=3`. Verification: **175 media-pipeline tests plus 18 subtests
passed**, including **45 focused continuity tests**. No corrective GPU render
was performed; visual QA remains PARTIAL.

## 2026-12-23 — Continuity prompt contract v2 (branch-only)

Strengthened continuity prompts so the supplied start image is authoritative for
frame 0 and later windows explicitly match the previous final pose and motion.
Added prompt contract v2 to execution fingerprints and bumped the execution
contract to version 2, preventing prompt-only changes from reusing old terminal
windows. Added regressions for the new prompt rules and invalidation behavior.

Verification: **175 media-pipeline tests plus 18 subtests passed**, including
**45 focused continuity tests**; `py_compile` and `git diff --check` passed.
No Matrix deployment or corrective GPU render was performed; the existing
visual QA verdict remains PARTIAL.

## 2026-12-23 — Fast-video continuity targeted deployment and live QA (PARTIAL)

Merged and pushed the continuity branch, then rebuilt only `media_pipeline`.
The first image exposed a missing-module packaging defect (`ad48826`), fixed in
`616a0fa` with all continuity modules copied and a regression test. Commit
`6fc10f5` rejects symlinked resume job directories. Live legacy assembly QA
then exposed and fixed a pre-existing `out + duration` trim edge case in
`856ce02`; the repeated request returned 16 frames / 1.000 s.

The approved synthetic two-window Wan-fast render (`62390679ba54`) produced
81 frames per window and a 161-frame / 10.0625 s final at 832×480, 16 fps.
Durable post-restart resume reused both windows and assembly, negative retry
stopped later windows, both live 8 MiB body-cap checks returned 413 without
creating jobs, and a 600-second health/log watch had zero issues. Final tests:
**174 passed plus 18 subtests**, including **44 focused continuity tests**.

**Visual QA is not approved:** the inspected seam montage showed a noticeable
pose/position discontinuity. Overall QA is PARTIAL; no additional GPU render was
submitted without separate approval. See
`docs/matrix_video_continuity_qa_2026-12-23.md` for evidence and limitations.
No Thor, real-book, cloud-TTS, public-publishing, or whole-stack change was made.

## 2026-12-23 — Continuity resume validation hardening

Static/security review found that a saved manifest directory alone could be
accepted after a Matrix restart. Resume now requires a live or durable-ledger
record proving a terminal `continuity` job, confines the manifest path, and uses
the bounded regular-file reader. The 8 MiB request cap now also runs through
the bounded-body middleware before buffering, including chunked requests.
Added regressions for missing/wrong durable records, manifest symlinks, and
chunked oversized bodies.

Verification: **171 media-pipeline tests plus 18 subtests passed**; focused
continuity tests **41 passed**; `py_compile` and `git diff --check` passed.

## 2026-12-23 — Fast-video continuity Phase 1B orchestration (synthetic/mocked only)

Added `continuity_runner.py` for sequential, resumable window/assembly/QC execution
and `continuity_matrix.py` for inline reuse of existing Matrix flows without
child-queue deadlock. Added the `/continuity` parent-job route and resume loading,
plus backward-compatible frame-range assembly normalization for exact duplicate
boundary removal. Added synthetic runner, mocked adapter, API, and ffmpeg-filter
tests. Execution fingerprints invalidate changed windows and downstream consumers;
new submissions discard supplied terminal state, while resume requires a saved
job manifest. Request/artifact path hardening is included. Polish remains explicitly
deferred; visual seam review and live rendering are not claimed. No render, job
submission, Thor change, merge, push, rebuild, or deployment is included.

Verification: **168 media-pipeline tests passed plus 18 subtests**; one existing
Starlette deprecation warning. `py_compile` and `git diff --check` passed.

## 2026-12-23 — Fast-video continuity Phase 1A contract review fixes

Static review found and fixed two contract issues: continuity handoffs now use
exact zero-based `frame: frames - 1` extraction instead of time-based
`positions: ["last"]`, and QC window metadata now distinguishes raw
`generated_frames` from post-trim `expected_output_frames`. Added regression
assertions for both behaviors and updated the Phase 1A contract documentation.
No render, HTTP endpoint, Thor change, merge, push, or deployment is included.

Verification: **15 Phase 1A tests passed**; full media-pipeline suite passed
**145 tests plus 18 subtests**.

## 2026-12-23 — Fast-video continuity Phase 1A baseline audit (read-only)

Recorded the Matrix health/job-ledger reconciliation in the Phase 1A design.
Six 2026-12-13 rows preserve `params.model: wan14b_fast` but have the historical
LTXV metering label. The current container's metering code matches the branch
and maps `wan14b_fast` to `wan2.2-14b-i2v-fast-4step`; the rows are therefore
historical stale labels, not evidence of a current regression. No ledger
rewrite, job submission, render, Thor change, or deployment was performed.

## 2026-12-23 — Fast-video continuity Phase 1A QC planning (not deployed)

Added `continuity.plan_qc()` for deterministic per-window and seam QC contracts.
It derives existing `/extract_frame` and `/qc_montage` payloads, exact zero-based
raw boundary indices, duplicate-trim metadata, timeline references, and review
checklist data. Null sources explicitly wait for unfinished artifacts; no
ffmpeg/ffprobe call, render, visual-QC claim, HTTP endpoint, Thor change, or
deployment is included.

Verification: **15 Phase 1A tests passed**; the full media-pipeline test suite
passed **145 tests plus 18 subtests**. Deployment remains gated on the separate
Thor audiobook-tooling readiness review.

## 2026-12-23 — Fast-video continuity Phase 1A planner (not deployed)

Added `continuity.py`, a pure deterministic planner for versioned continuity
manifests. It validates model-specific frame/dimension rules, composes repeated
identity and previous-end/action/hold prompts, calculates overlap/timeline math,
and derives last-frame/FLF2V handoff instructions. Reconciliation tracks job
state, rejects missing done outputs, and invalidates stale downstream windows;
explicit dependency invalidation resets a window and all later consumers.
No HTTP endpoint, queue, rendering, model change, Thor change, or deployment is
included. The nine-window arithmetic example produces 721 frames / 45.0625 s at
81 frames per window, 16 fps, and one duplicate boundary frame removed.

Verification: **12 Phase 1A tests passed**; the full media-pipeline test suite
passed **142 tests plus 18 subtests**. Deployment remains gated on the separate
Thor audiobook-tooling readiness review.

## 2026-12-23 — Audiobook resume hardening regression coverage (test-only)

Added synthetic coverage for missing and corrupt chapter audio during resume,
transient TTS retry success, and retry exhaustion stopping later chapters. The
tests verify selective regeneration without duplicate narration and no final
M4B after exhausted retries. All four cases passed; the full audiobook suites
passed **74 tests plus 18 subtests**. No production code fix was needed, so no
Matrix fix proposal was created. This is test-only; no deployment or Thor change
is included.

## 2026-12-23 — Audiobook interrupted-chapter resume regression (test-only)

Added `test_flow_resumes_only_missing_chapters_after_mid_book_failure` to
`media-pipeline/test_audiobook_flow.py`, using a synthetic three-chapter EPUB
and mocked TTS/ffmpeg/ffprobe. The test fails chapter 2 once, resumes the
original job, and verifies chapter 1 reuse, chapter 2 regeneration, chapter 3
single narration, `resumed_chapters: 1`, and three final M4B markers.

Verification: focused test **1 passed**; audiobook suites **70 passed plus 18
subtests**; `py_compile` and `git diff --check` passed. This is test coverage,
not a runtime fix or deployment. **Matrix follow-up item:** run the new
regression test in the Matrix media-pipeline environment and record a live
synthetic three-chapter interruption/resume result. This is independent of
Thor and does not authorize real-book processing.

## 2026-12-23 — Audiobook OCR runtime and fallback (deployed 2026-12-23)

Added Tesseract with English data and Poppler utilities (`pdftotext` and
`pdftoppm`) to the `media-pipeline` Dockerfile, plus Pillow for `pypdf` embedded
image decoding. `_ocr_pdf()` now decodes all `pypdf` images before OCR and falls
back to rendering the page with `pdftoppm` if decoding fails, without duplicating
partial OCR text. Added a regression test for that fallback.

Verification: focused audiobook suites passed (**69 tests plus 18 subtests**),
plus **56 additional flow/regression tests**. The change was merged to `main` in
`ac04ff4` and deployed with `model-manager rebuild media-pipeline`. The live
container passed a synthetic scanned-PDF `_extract_pdf()` OCR check with the
expected text; Tesseract 5.5.0, Poppler 25.03.0, Pillow 13.0.0, and pypdf 7.4.2
were verified. A 10-minute post-deploy health/log watch remained healthy with no
new errors. No real-book processing, Thor/laptop deployment, model change, or
NAS change was performed.

## 2026-12-23 — Audiobook documentation architecture correction (no code/deploy)

Updated `media_enhancement_todo.md` and `docs/audiobook_pipeline.md` to the
intended flow: laptop upload → Thor MCP → Matrix `/audiobook` rendering → M4B
returned to the laptop. The separate `docs/thor_audiobook_handoff.md` was later
removed because Thor-side integration is maintained separately. The earlier
laptop-local worker/bridge design is superseded; `docs/audiobook_laptop_scaffold.md`
is now a historical note only. A historical earlier read-only 2026-12-23 Thor
tool-list check found no audiobook-named tools and an unresolved `mcp_audiobooks`
entry with `status: internal`; this is recorded as a historical verification
item, not a working integration or the current gateway state.
No implementation, deployment, real-book render, or NAS change is included.

## 2026-12-22 — Audiobook hardening follow-up (not deployed)

Completed the second independent-review hardening cycle. JSON and multipart
request bodies are bounded before routing, including chunked requests; large
bodies are spooled to a bounded temporary file rather than accumulated in
memory. EPUB/MOBI/PDF/OCR/tool-output and preview-render budgets are enforced,
and legacy TTS text uses `--text-file` rather than large argv. Randomized
`mkstemp` partials, atomic replacement/copy helpers, and symlink-tree checks
protect reused job directories and source collections. Regular-file-only reads,
finite timeout/integral-number validation, and attempt-based rollback cover
FIFO, numeric, and failed-commit edge cases. Failed preview/final replacement
preserves the previous good WAV/M4B where possible. The focused audiobook,
preview, flow, laptop, and legacy suites pass: **124 tests plus 18 subtests**.
No commit, push, container restart, laptop render, or Thor deployment is included.

## 2026-12-22 — Laptop short-preview scaffold (not deployed)

Added a loopback-only laptop scaffold for proposed voice/style catalog entries,
short preview requests, optional local command rendering, serialized preview
manifests, and deterministic mono/24 kHz/16-bit/non-silent WAV QC. Preview input
keeps XTTS-v2 style text out of provider arguments and records `applied: false`;
failed QC leaves no complete preview. The scaffold has no built-in model and
does not deploy a Thor bridge or a real Dylan laptop voice provider. Synthetic
WAV renderer tests cover preview creation, catalog metadata, manifest round trips,
QC failures, HTTP behavior, and laptop/Matrix isolation. See
`docs/audiobook_laptop_scaffold.md` for the superseded historical note; this
entry is retained as history, not as the current deployment plan.

## 2026-12-22 — Book-to-audiobook flow

Additive `POST /audiobook` (+ `/audiobook/upload`) async flow: authorized
DRM-free EPUB/folder/MOBI/PDF/TXT ingestion, ordered chapter manifests,
style-aware prompt files, existing XTTS voice resolution, per-chapter validation
and bounded retries, resume from a terminal audiobook job, and one ffmpeg M4B
with AAC audio, metadata, chapter markers, and optional cover. Final M4B creation
is gated on ffprobe validation; failed chapters never replace a previous good
M4B, and partial output is discarded. `pypdf` is the lightweight PDF text dependency; scanned OCR uses local
`tesseract` (and `pdftoppm` when needed). Sources remain confined to approved
job/run/basedir or explicit read-only roots; optional local output is separate
from NAS publishing. Existing queue, ledger, retention, and other flow behavior
is unchanged. Hardening confines resume/chapter/cover paths and writable
job directories, removes FFmetadata control-character injection, bounds EPUB,
book-text/chapter/PDF/tool-output resource use, passes narration through
`--text-file` instead of argv, and preserves prior M4Bs on failed finalization.

Tests: `test_audiobooks.py` (deterministic ingestion/manifest tests) and
`test_audiobook_flow.py` (flow, resume, failure cleanup, routes). Real synthetic
EPUB + generated-WAV smoke jobs verified two chapter markers/AAC audio and an
embedded JPEG cover with ComfyUI ffmpeg/ffprobe. See
`docs/audiobook_pipeline.md` for the API and the XTTS-v2 style-prompt limitation.

## 2026-12-13 — SageAttention experiment: NOT wired in (verdict recorded)

Tested the Reddit-workflow trick (SageAttention via KJNodes'
`PathchSageAttentionKJ`) on the new `wan14b_fast` path. **No code change —
intentionally not integrated.**

- Build: SageAttention **2.2.0 from source** in the comfyui venv
  (`thu-ml/SageAttention`, `TORCH_CUDA_ARCH_LIST=12.0`, nvcc 12.8, ~3 min);
  `sageattn_qk_int8_pv_fp16_cuda` kernel verified on GPU 1 (sm_120).
  **KJNodes** installed in `/basedir/custom_nodes` (same dir rule as the VFX
  nodes). Both stay installed, unused by any shipped graph.
- Do NOT use ComfyUI's `--use-sage-attention` flag: it selects the Triton
  backend, which black-frames some Wan/Qwen models (ComfyUI discussion
  #11583). The KJNodes patch node with an explicit backend is the safe route.
- Speed (wan14b_fast 832×480×81f, same seed, warm — ComfyUI node cache makes
  identical-graph reruns instant, so A/B needs a fresh seed):
  no-Sage 120.1 s → fp16-PV 108.1 s (**+10%**) → fp8-PV 99.1 s (**+17.5%**).
  Far below the ~30% community figures, which were measured on 40-step
  sampling; at 4-step distilled sampling the fixed load/VAE/decode share is
  much larger.
- Quality: sharpness preserved (6.5–6.7 vs 6.5 proxy), no artifacts — but
  trajectories drift (mean |pixel diff| vs no-Sage grows ~7→13/255 over the
  clip).
- Verdict: 10–17% is not worth the dependency + drift on an already-7×-faster
  path. Revisit only for high-step models (e.g. a future MiniMax H3 eval,
  where attention share is larger).

## 2026-12-13 — Fast Wan path (wan14b_fast) + RTX polish (/polish)

Inspired by a community MiniMax-H3 workflow (few-step distillation + NVIDIA
RTX finishing). Strictly additive — base models and existing flows unchanged.

- `workflows.py`: `wan22_i2v_fast()` / `wan22_flf2v_fast()` — same GGUF A14B
  dual experts + lightx2v 4-step self-forcing distillation LoRAs
  (`wan2.2_i2v_lightx2v_4steps_lora_v1_{high,low}_noise.safetensors`),
  4 steps / cfg 1.0 / euler-simple / shift 8.0 (env: `WAN_FAST_STEPS`,
  `WAN_FAST_SHIFT`, `WAN_FAST_LORA_{HIGH,LOW}`). `rtx_polish()` —
  `RTXVideoFrameGeneration` + `RTXVideoSuperResolution` (Comfy-Org
  ComfyUI_Nvidia_VFX_Nodes + nvidia-vfx 0.2.0.0, installed under
  /basedir/custom_nodes — the BASE_DIRECTORY custom-node load path).
- `server.py`: `wan14b_fast` in `SHOT_MODELS` (same 480p/720p + 4k+1 gates,
  FLF2V via `end_keyframe`); new `POST /polish` (multipart; `fps_in`,
  `multiplier` 2–16, `scale` 1–4, `quality`, `fg_mode`; submit-time 400s).
- `metering.py`: `wan14b_fast` label `wan2.2-14b-i2v-fast-4step`
  (env `WAN_FAST_METERING_LABEL`); `polish` → `nvidia-vfx-rtx` (no work
  units — SDK-level work).

Measurements (2026-12-13, GPU 1 RTX PRO 4000 24 GB, 832×480×81f, same
keyframe/seed): base 1034.8 s vs fast 170.4 s cold / 123.1 s warm (~7×);
final-frame Laplacian variance 8.9 (fast) vs 3.7 (base) — distillation keeps
or increases motion amplitude; shift 5.0 ≈ 8.0. Polish: 81f 832×480@16 →
161f 1664×960@32 in 14.0 s.

QA: graph sanity (py_compile + graph asserts), 3/3 negative submit tests
(clean 400s), live E2E `/shots model=wan14b_fast` 176 s → `/polish` →
ffprobe 1664×960@32/161f PASS. Caveat: nvvfx prefers torch cu130 (running
cu128) — re-test after torch upgrades.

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
