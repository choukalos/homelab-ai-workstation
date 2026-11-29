# Todo — missing media pipeline tooling (matrix)

- date: 2026-11-29
- status: **DONE (matrix side, 2026-11-29) — T1–T4 implemented, deployed, live-verified.**
  Remaining: T4 step-1 audit (thor) + thor-side `mcp_media` companion
  (tracked in `todo_more_media_skills.md` S4). T5 deferred (thor-side PIL).
- work host: **MATRIX (192.168.4.55)** — pipeline server source lives on matrix
  (under `/home/chuck/data/comfyui/` — verify exact path first, per the
  tier-2-matrix-media-pipeline-improvements convention). `mcp_media` on thor
  is a thin proxy to `matrix:8189`; nothing here runs on thor.
- source: `docs/research/R10-media-skills-gap-comics-memes-songs.md` §6
- companion doc: `todo_more_media_skills.md` (thor-side skills + the
  `mcp_media` interface work that pairs with each item below)

## Context

The pipeline already covers: image gen (Qwen-Image-2.1), image edit with up
to 9 identity references, I2V (wan14b / ltxv2b), TTS + voice library,
ACE-Step music (with lyrics), MMAudio SFX, MuseTalk lipsync, video assemble
(lut/grain/upscale), video upscaling (SeedVR2/4xUltrasharp), video→montage
grids, song transcription (demucs stems used internally), durable job
ledger, queue status, job kill. Gaps below are the ones the new comics /
song-creation / meme skills need.

Conventions to keep (verified 2026-11-29): jobs go through the serial queue
(1 running + 5 queued, 503 + `retry_after_seconds` when full), every job
lands in the durable ledger with `client` tagging, artifacts retain 14 d,
inputs accept GPU-host paths / run-dir-relative / staging uploads, sync
endpoints are instant and job endpoints return a job id.

## Status (2026-11-29)

- **T1** ✅ implemented + deployed + live-verified (2×1 and 1×2 grids,
  outputs ffprobe-checked). Two live bugs found by smoke testing and fixed:
  probe-flattening `not an image` bug + `vstack=inputs=1` (2058620), and the
  `cols=1` empty filtergraph segment (8826ab1).
- **T2** ✅ implemented + deployed + live-verified (a2 pipeline: 320×240 →
  256×192). SeedVR2 `b` path not live-run yet — first real use is the
  verification (risk note stands: a2 first).
- **T3** ✅ implemented + deployed + live-verified (8 s wav → vocals +
  accompaniment stems, both 8.000 s). Worker deployed to
  `/home/chuck/data/comfyui/run/media_workers/`; demucs 4.1.0 in
  venv-transcribe.
- **T4** ✅ step 2 (code) landed: `MUSIC_MAX_DURATION_S` (default 240)
  advertised in `/health`, enforced in `/music` (clean 400, never silent).
  **Step 1 (audit) outstanding — thor's to run** (60/120/180/240 s
  generation, `client=ace-audit/<n>`); if the model caps below 240 s, update
  the env var or land continuation.
- **T5** ⏸ deferred (comics skill v1 does CMYK/halftone locally on thor).
- **Thor companion** ⏳ outstanding (thor-side, `todo_more_media_skills.md`
  S4): `media_montage_image` / `media_upscale_image` / `media_separate_stems`
  MCP tools + client methods + tests + pipeline-contract update.

Full detail + verification evidence: `docs/missing_media_tooling_t1_t4.md`.
Commits: 982427a (T1–T4), 2058620 (probe + single-row fix), 8826ab1
(single-column fix).

---

## T1 — Image montage flow (stills → grid PNG)  [P1]

`media_montage` / `media_qc_montage` are **video-only**. Comics (and any
stills workflow) need the same thing for images: a contact sheet / review
grid from N panel images in one shot.

- **Endpoint:** `POST /montage_image` (job)
- **Payload:** `{images: [<path>...], cols?: int, rows?: int, width?: int
  (default 480), height?: int (default 270), label?: bool (default true),
  gutter?: int (default 4), client?: str}` — paths follow the standard
  input semantics (GPU-host / run-dir-relative / staging auto-upload).
- **Behavior:** grid PNG, rows×cols (default cols = ceil(sqrt(n)); pad last
  row black), each cell scaled to width×height, optional index label
  (same style as `media_qc_montage`). n = 2..36.
- **Returns:** `{path, location, cells, grid: '<cols>x<rows>'}`.
- **Acceptance:** 9 panel PNGs → one labeled 3×3 grid; 4 images → 2×2 with
  no padding; n>36 or empty list → clean 400; job appears in the ledger
  with the `client` tag.
- **Why:** comic panel QC + page review loops (R10 §3.3/§3.5); also useful
  for any stills batch. ffmpeg `tile` or PIL — either is fine.

## T2 — Still-image upscaler flow  [P1]

`media_upscale_video` (SeedVR2 / 4xUltrasharp) is **video-only**. Print
panels (300 DPI comic pages, ~1650×2550 px) need stills upscaled; the
Qwen-Image-2.1 default 1280×720 is below print resolution.

- **Endpoint:** `POST /upscale_image` (job)
- **Payload:** `{image: <path>, resolution?: int (default 1080, = longest
  side target), pipeline?: 'b' (SeedVR2) | 'a2' (4xUltrasharp),
  noise_scale?: float, seed?: int, client?: str}`.
- **Returns:** `{path, location, width, height}`.
- **Acceptance:** 1280×720 PNG → ≥1080 on the longest side with sane
  aspect; `pipeline=a2` fast path ~1 min; `pipeline=b` quality path;
  non-image input → clean 400; ledger entry with `client`.
- **Why:** R10 §3.4/§3.6 — print-quality comic panels; also cover art and
  any high-res still.

## T3 — Stem separation flow (expose demucs)  [P2]

Demucs is **already in the pipeline** (used internally by the transcribe
flow). Expose it as a first-class flow for song work: instrumental/vocal
splits for karaoke, remixes, A/B vocal takes.

- **Endpoint:** `POST /separate_stems` (job)
- **Payload:** `{audio: <path>, model?: 'htdemucs' | 'htdemucs_ft'
  (default htdemucs), six_stems?: bool (default false), client?: str}`.
- **Returns:** `{vocals, accompaniment}` (four-stem mode) or
  `{vocals, drums, bass, other}` (six_stems=true) — all GPU-host paths.
- **Acceptance:** a 3-min song → vocal stem with the lead audible and
  instrumental with vocals removed (spot-check 10 s of each); job in
  ledger; ~2–4× source duration expected on the GPU queue.
- **Why:** R10 §4 — the song-creation skill wants instrumentals + vocal
  takes without re-generating.

## T4 — ACE-Step duration audit + cap advertisement  [P2, read-only first]

`media_generate_music` defaults `duration=30`. The song-creation skill
needs to know the real ceiling before promising full songs (~180–240 s).

- **Step 1 (audit, no code):** generate at duration 60 / 120 / 180 / 240
  (same prompt, `client=ace-audit/<n>`). Record: accepted? returned
  duration (`media_info`)? quality degradation? queue time? Report the
  numbers.
- **Step 2 (code, based on audit):**
  - Advertise the verified max in `/health` (e.g.
    `"music_max_duration_s": 240`).
  - If the model caps below 240 s: implement **section continuation**
    (generate to the cap, continue from the tail with overlap crossfade,
    stitch) OR document the cap loudly and reject `duration` above it with
    a clean 400 (never silently truncate — the M1 lesson: loud, never
    silent).
  - Verify `duration` is honored exactly (±0.5 s) for values below the cap.
- **Acceptance:** `/health` shows the cap; a 240 s request either returns a
  240 s file or a clean 400 naming the cap; a 30 s request returns ~30 s.
- **Why:** R10 §4/§6 — full songs are the point of the song skill.

## T5 — CMYK / halftone post-process  [P3 — DEFERRED]

For authentic 4-color comics (palette quantize + per-channel halftone
screen). **Deferred: the comics skill v1 does this locally on thor with
PIL** (R10 §3.1). Revisit only if the local pass proves inadequate or if
chuck wants it in the pipeline for other clients.

---

## Thor companion (media_mcp interface — tracked in `todo_more_media_skills.md` S4)

For each of T1–T4 landing on matrix, thor needs:

1. `mcp/servers/media/server.py` — new `@mcp.tool` definitions:
   `media_montage_image`, `media_upscale_image`, `media_separate_stems`
   (and any music-cap surface change from T4). Follow the existing tool
   pattern: `non_blocking` + `client` + the standard 503/retry doc text.
2. `mcp/servers/media/media_pipeline_client.py` — client methods
   (`montage_image`, `upscale_image`, `separate_stems`) mirroring the
   existing `montage` / `upscale_video` implementations.
3. Tests: extend `test_mcp_e2e.py` (or a new `test_t1_t4_client.py` in the
   style of `test_m1m5_client.py`) — client-level + MCP E2E through the
   proxy.
4. `agents-skills/media-film/references/pipeline-contract.md` — new
   endpoints + semantics (the tier-2 pattern: contract updated when the
   feature lands).

## Risk + rollback

Low–medium. T1/T3 are additive (new endpoints, no existing flow touched).
T2 reuses the existing video-upscale models on a still input — verify the
SeedVR2 still path before promoting it (a2 first). T4 step 2 touches the
music flow — land the audit report first; the continuation feature is
opt-in by `duration` value, existing 30 s calls unaffected. Rollback =
revert the pipeline server (keep the running image until the new one is
verified, per the tier-2 convention).

## Suggested order

T4-audit (read-only, any time) → T1 → T2 → T3. Batch T1+T2 (both image
flows) in one matrix session if convenient.
