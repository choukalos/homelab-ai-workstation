# Media-Pipeline HTTP API (port 8189) — THE CONTRACT

> **Audience:** media-mcp developers, integrators, and anyone calling the
> media-pipeline service.
> **Status:** verified live 2026-09-07 (all 12 job flows + 6 sync endpoints +
> metering; QA suite `media-pipeline/qa_part1.py`, 38/38); job visibility
> (`GET /jobs` + job-ID logging) verified live 2026-11-04 (run in
> `docs/matrix_validation_log.md`).
> **Supersedes:** the API contract section of the old `workspace/media-todo.md`
> (deleted 2026-09-06 — project complete).
> **Related:** `docs/matrix_images_mode.md` §Media pipeline orchestrator (ops),
> `docs/matrix_comfyui_media_api.md` (low-level ComfyUI :8188 API),
> `docs/matrix_validation_log.md` (2026-09-06 run — metering verification + calibration),
> `media-mcp-client/` (pointer to the `mcp_media` MCP server — `mcp/servers/media` in the homelab-ai-harness repo).
> **Continuity:** `POST /continuity` is deployed on the LAN-only Matrix service
> with prompt contract v3; see [Phase 1B](matrix_video_continuity_phase1b.md) and
> the [2026-12-23 QA report](matrix_video_continuity_qa_2026-12-23.md). Technical
> checks passed, but the sampled visual seam was not approved. The native-length
> motion-test path, prompt contract v4, and generic `POST /motion_qc` are
> **deployed and live-verified 2026-12-24**: prompt contract v4 and `/motion_qc`
> are present; existing-video analysis and the permission-fix recovery were
> live-verified on 2026-12-24. The sample's motion diagnostic failed and visual
> review remains pending. See [Motion QC](matrix_motion_qc.md).
> **Audiobook:** see [Book-to-audiobook pipeline](audiobook_pipeline.md) for ingestion,
> resume, M4B, OCR, and the XTTS narration-style boundary. Thor-side integration
> is maintained separately; see [the Thor contract](matrix_thor_contract.md).

The **media-pipeline** service (container `media_pipeline`, image
`media-pipeline:latest`) is a thin FastAPI orchestrator on the GPU host with no
GPU of its own. It owns the GPU job queue, drives ComfyUI (:8188) + vLLM
(:8000), spawns TTS/ACE-Step workers, and does ffmpeg assembly.

Base URL: `http://<gpu-host>:8189` (LAN-only, no auth — never expose publicly.
Public auth is the Caddy layer on thor only; the MCP layer authenticates per-user
(key = user, key passed to the pipeline), and finished files are exposed publicly
via `siri.choukalos.com` / `choukalos.com/files`).

---

## 1. Job model (all flows are async)

Every `POST /<flow>` returns immediately:

```json
{"job_id": "a8530f40171b"}
```

Poll:

```
GET /jobs/{job_id}
→ {"job_id":"...","status":"queued|running|done|error|timeout|killed",
   "output":{...},"error":"...","user":"...","client":"...",
   "progress":{"stage","completed","total","label"}?}
```

- `status=done` → `output` holds result paths (host paths on the GPU host).
- `status=error` → `error` holds the message.
- `status=timeout` → the worker exceeded its per-flow timeout (added 2026-09-06;
  previously timeouts surfaced as `error`).
- `status=killed` → the job was `DELETE`d while queued (2026-11-19, M2). Killed
  jobs get a ledger row, so they stay listable via `GET /jobs?status=killed`
  across restarts.
- `progress` (2026-11-19, M5) → in-flight **assemble** jobs expose
  `{stage, completed, total, label}` (stages: `normalize`/`upscale` → `concat`
  → `finalize`; coarse `assemble` per-shot for no-upscale assembles). In-memory
  only — the terminal `progress` (`stage: "done"`) lands in `output` and the
  ledger row. Other flows may omit it.
- **Identity:** every job POST accepts optional `user` and `client` fields
  (JSON body or Form fields). They are recorded on the job and in the metering
  output (§5). Omitted → `unknown`. The remote media-mcp server should forward
  the caller's identity (see `media-mcp-client/` — `mcp/servers/media` in the homelab-ai-harness repo).
- **Job visibility:** `GET /jobs/{id}` covers the live registry (this process's
  lifetime; unknown/expired IDs → structured 404 with a hint). `GET /jobs` (§2)
  lists jobs **across restarts**: the durable `jobs.jsonl` ledger (§5) merged
  with the live registry, filterable by `client`/`user`/`flow`/`status`/`since`.
  If a caller loses a `job_id`, list recent jobs and match by client/time —
  job IDs are also logged to `docker logs media_pipeline` on submit + finish.
- GPU flows are **serialized** by an internal GPU lock (`gpu_locked` in
  `/health`); the bounded queue (§3) serializes all flows.

## 2. Endpoints

| Method | Path | Inputs | `output` on done |
|---|---|---|---|
| GET | `/health` | — | `{ok, gpu_locked, jobs, max_concurrent, max_queue_depth, max_pending, pending, running, queued, queue_depth, queue, features}` — `running`/`queued` are **lists of job IDs**; `queue = {counts: {running, queued}, queued_jobs: [{job_id, flow, client, created, waited_s}] (FIFO order), oldest_queued}` (2026-11-19, M3); `features` includes `assemble-duration-hold`, `job-kill`, `queue-summary`, `job-progress`, `audiobook`, `audiobook-resume`, and `video-continuity` for client feature-detection. Invariant: `pending == counts.running + counts.queued` |
| GET | `/jobs/{id}` | — | job status (above; `queue_position` while queued; `progress` for in-flight assembles). Unknown/expired ID → 404 `{detail:{error:"unknown_job", message, hint}}` (hint points at `GET /jobs`) |
| GET | `/jobs` | query: `status?` (comma-separated subset of `queued,running,done,error,timeout,killed`, or `all`), `client?`, `user?`, `flow?` (exact match), `since?` (ISO-8601), `limit?` (1..200, default 50) | `{count, jobs:[{job_id, flow, status, client, user, created, done, queue_position?, model, duration_s, cost_usd, error, output, outputs}]}` — newest first. Merges the durable `jobs.jsonl` ledger (finished jobs, **survives restarts**) with the live registry (in-flight + this process's `output`; the registry status is authoritative for in-flight). Ledger `created` ≈ `done − queue_wait − duration` (approximate). `output` = result dict (this process only; may include `duration_adjustments` / terminal `progress`); `outputs` = run-dir-relative files read from disk (null when the job dir was retention-swept) |
| DELETE | `/jobs/{id}` | optional `?client=<tag>` | kill a **queued** job: `{job_id, killed: true, status: "killed", queue_position_freed}` — removes it from the FIFO (slot freed, next job starts) + ledger row. `running` → **409** `{error: "job is running (GPU work in progress); kill is queued-only", status: "running"}` (GPU work is never killed). Terminal (`done`/`error`/`timeout`/`killed`) → **200** `{job_id, killed: false, status}` (idempotent no-op). Unknown ID → 404 + hint. `?client=` mismatch on a tagged job → 403 (nominal scoping — the pipeline is unauthenticated by design). Alias: `POST /jobs/{id}/kill` (2026-11-19, M2) |
| GET | `/files/{name:path}` | — | file bytes (download; name = path relative to the run dir) |
| GET | `/metrics` | — | Prometheus text format (metering; 404 when disabled — §5) |
| POST | `/storyboard` | JSON `{brief, n_shots=5, aspect="16:9"}` | `{"storyboard":"<path>/storyboard.json","n_shots":N,"usage":{prompt_tokens,completion_tokens,total_tokens}}` |
| POST | `/images` | JSON `{prompt, width=1280, height=720, seed=42, steps=25, model?="qwen21"\|"legacy", lora? (legacy only)}` | `{"image":"<path>.png","model":"<model>"}` |
| POST | `/images/edit` | multipart `file, prompt, seed=42, steps=25, model?="qwen21"\|"legacy", references? (qwen21 only)` | `{"image":"<path>.png","model":"<model>","references":N}` |
| POST | `/shots` | multipart `file(keyframe), prompt, model?="ltxv2b"\|"wan14b"\|"wan14b_fast", width?, height?, frames?, fps?, steps=8, strength=0.7, seed=42, end_keyframe? (file), project?, shot_id?` — omitted dims/frames/fps fall back to **per-model native defaults** (ltxv2b: 768×512/97f/25 fps; wan14b[_fast]: 832×480/81f/16 fps); wan14b[_fast] accepts **480p (832×480) or 720p (1280×720)** — any other dims → clean 400; ltxv2b accepts any dims (768×512 default; **1280×720 supported** → 1280×704 out, LTXV snaps height to ×32; ~18 s/clip at 720p, QA 2026-11-22); wan14b frames must be 4k+1 — **81f recommended, 129f (~8.1 s) accepted but experimental** (QA 2026-11-22: fits easily — 13.5 GB delta — but quality degrades vs 81f: softer detail, texture noise, dark-bg banding; ~115 min/clip at 720p). **`end_keyframe` (Films B2, 2026-11-27, wan14b only):** an optional second keyframe → **first-last-frame (FLF2V)** — the clip interpolates from `file` (start pose) to `end_keyframe` (exact end-pose control, e.g. a lightsaber block). Uses the official Comfy-Org `WanFirstLastFrameToVideo` graph (dual-expert, **shift 8.0, cfg 4.0** — the FLF2V-specific sampling vs i2v's shift 5.0/cfg 5.0). `end_keyframe` + `model=ltxv2b` → clean 400. Metered like a wan14b shot (same work units); the result carries `end_keyframe: true` | `{"video":"<path>.mp4","frames":N,"fps":F,"model":M,"end_keyframe":bool}` |
| POST | `/continuity` | JSON `{manifest, retries=1, run_qc=true, user?, client?, resume_job_id?}` — schema-1, bounded continuity manifests using existing `/shots`, `/extract_frame`, `/assemble`, `/qc_montage`, and `/montage_image` flows inline under one FIFO parent. New submissions discard supplied terminal artifacts; resume requires a terminal continuity job in the live registry or durable ledger. Reference/generated paths are confined to `media_jobs`; bodies are capped at 8 MiB; polish execution is deferred. See `docs/matrix_video_continuity_phase1b.md`. A one-window manifest can request a continuous render; the 2026-12-24 161-frame Wan-fast motion sample passed technical QC; the initial agent motion warning was retained, and Chuck's owner feedback accepted the single-render sample for that synthetic QA round (see `docs/matrix_video_continuity_motion_qa_2026-12-24.md`). | job ID; done output includes final `video`, `assembly`, `qc`, `resumed_windows`, `assembly_reused`, `manifest`, and `visual_review` |
| POST | `/motion_qc` | **Deployed and live-verified 2026-12-24, including real-video frame sampling after the permission fix.** JSON `{source, direction, track_region?, max_frames=120, threshold=18}` for deterministic CPU analysis of an existing approved video; 1 MiB body cap and media-root path confinement | normal job ID; completed output includes `report`, `motion_status`, `method`, `frames_analyzed`, and `visual_review: pending_visual_review`. Job `done` means analysis completed, not motion passed. See `docs/matrix_motion_qc.md` |
| POST | `/tts` | JSON `{text, voice="trailer"}` — `voice` = library name (see `/voices`) **or** a reference wav path (host absolute under run/basedir, or run-dir-relative) | `{"audio":"<path>/vo.wav"}` |
| GET | `/voices` | sync (not a job) — list the TTS voice library | `{"voices":[{name, description, gender, style, added, protected, ref_exists, sample}]}` |
| POST | `/voices` | JSON `{name, source, description?, gender?, style?, sample_text?}` — register a new voice from a reference wav (3–15 s; QC'd, normalized to 16 kHz mono, sample generated on GPU) | `job_id` → `{"voice","ref","sample","ref_duration_s"}` |
| DELETE | `/voices/{name}` | sync — remove a voice (ref + sample + manifest entry). `trailer`/`default` are protected → 400 | `{"deleted":"<name>"}` |
| POST | `/audiobook` | JSON `{source, voice="default", provider="xtts-v2", style_prompt?, max_chars=6000, retries=2, ocr=true}` or multipart `file` + the same Form fields; `resume_job_id` can replace `source` for a terminal prior audiobook job | job ID; done output includes `audiobook`/`m4b`, `manifest`, `provider`, `style_application`, `chapters`, `chapter_markers`, `duration_s`, `resumed_chapters`, `cover_embedded`, and optional `local_output` |
| POST | `/audiobook/upload` | Explicit multipart alias of `/audiobook` | job ID |
| POST | `/music` | JSON `{prompt, lyrics="", duration=30, seed=42}` | `{"audio":"<path>/music.wav"}` |
| POST | `/sfx` | multipart `file(video), duration=8, steps=25, cfg=4.5, seed=42, prompt="", negative_prompt="", fps=24` | `{"audio":"<path>.flac"}` |
| POST | `/upscale` | multipart `file(video), pipeline="b"\|"a2", resolution=1080, noise_scale=0.0, fps=24, seed=42` | `{"video":"<path>.mp4"}` |
| POST | `/polish` | multipart `file(video), fps_in=16, multiplier=2, scale=2, quality="ULTRA", fg_mode="MEDIUM"` — RTX finish: SDK frame-rate interpolation (`fps_in*multiplier`) + Video Super Resolution (`scale`×); fast companion to `/upscale` (seconds, not minutes; NVIDIA VFX nodes; 2026-12-13) | `{"video":"<path>.mp4","fps_out":F,"scale":S}` |
| POST | `/assemble` | JSON `{shots, vo?, music?, sfx?, width=1920, height=1080, fps=24, vo_volume=1.0, music_volume=0.35, sfx_volume=0.9, vo_start=0.0, loudnorm=false, upscale_each=false, upscale_resolution=1080, upscale_noise_scale=0.0, upscale_fps=24, upscale_seed=42, text_overlays=[{text,start,end,position,size,color}], lut?, grain?}` — `shots` items may be paths OR objects `{path, in?, out?, duration?}` (still images need `duration`). **Object-shot `duration` (2026-11-19, M1):** `in`/`out` define the source window first; `duration` then applies to the resulting clip — `duration > natural` → **frame-hold** the last frame (`tpad=stop_mode=clone`), `duration < natural` → **trim** the tail, |Δ| ≤ 0.1 s → no-op. With `upscale_each` the adjustment happens **before** upscaling (one pass). Every adjustment is reported as `duration_adjustments: [{shot, natural_s, requested_s, applied: hold|trim|none, held_s?/trimmed_s?}]` in the result + ledger row (field omitted when no shot requested a duration). Plain-string shots are unchanged (natural length). Continuity also accepts zero-based, end-exclusive object-shot `start_frame`/`end_frame` ranges; they cannot be combined with `in`/`out`/`duration`. **Fix, not a breaking change:** clients passing `duration` before 2026-11-19 were silently getting natural length — the field now does what it says. **`lut` / `grain` (Films B2, 2026-11-27):** optional final grade applied to the concat in the same re-encode pass (absent = today's behavior). `lut` = a `.cube` 3D LUT — a bundled name (`cinematic_teal_amber` / `warm_neutral` / `cool_noir`, staged into `RUN_DIR/luts/` at startup so comfyui_backend's ffmpeg reads them at `/comfy/mnt/luts/`), a RUN_DIR-relative path, or an absolute path (unresolvable → clean 400 at submit). `grain` ∈ [0,1] maps to a subtle temporal film grain (`noise=alls=<v>:allf=t`; out of range → clean 400). Both are **starting points, not masters** — the bundled LUTs are generic looks. | `{"video":"<path>/final.mp4"}` (+ `duration_adjustments`, terminal `progress`; + `final_titled.mp4` when `text_overlays` given) |
| POST | `/trim` | JSON `{source, start=0.0, end \| duration, fps?, width?, height?}` — exactly one of `end` (absolute seconds) / `duration` (length) | `{"video":"<path>/mp_<jid>_00001.mp4"}` |
| POST | `/freeze` | JSON `{source, duration=2.0, frame?=0, fps=24, width=1280, height=720}` — still image, or a video + `frame` (frame index) | `{"video":"<path>/mp_<jid>_00001.mp4"}` |
| POST | `/caption` | JSON `{source, text, start?, end?, position="bottom", font_size?, color="white", outline?=3}` (drawtext; multiline via `textfile`) | `{"video":"<path>/mp_<jid>_00001.mp4","caption":"<path>/caption.txt"}` |
| POST | `/animatic` | JSON `{shots: [{image, duration, move}], audio?, width=1280, height=720, fps=24, font?}` (Films B2, ffmpeg only, no GPU) — the **Tier-0 pacing gate**: stitch storyboard keyframes into a preview cut with simulated camera moves (zoompan) + shot labels, so you can watch the whole scene before burning video-diffusion time. Per-shot: pre-scale to 3× (anti-jitter) → `zoompan` move → `drawtext` label; concat + optional audio mux (`-shortest`). `move` ∈ `push_in`/`pull_out`/`pan_left`/`pan_right`/`shake`/`static` (unknown move / bad shape → clean 400 at submit). `image` = run-dir-relative or absolute host path | `{"video":"<path>/mp_<jid>_00001.mp4","shots":N,"duration_s":D,"width":W,"height":H,"fps":F}` |
| POST | `/extract_frame` | JSON `{source, frame? \| time? \| positions? \| n?}` (Films B2, ffmpeg only) — extract frame(s) from a video for frame-chaining (last clean frame → next shot's start) and QC. **Exactly one of**: `frame` (int index), `time` (seconds), `positions` (list of `first`/`middle`/`last`), or `n` (int → n frames evenly spaced across the duration). Wrong count → clean 400 at submit. **Type validation at submit (2026-12-01, tier1):** `frame`/`n` = int or base-10-int string (bool rejected), `time` = JSON number only (strings rejected), `positions` = a list of exactly `first`/`middle`/`last` — any violation → clean 400 with JSON detail (previously accepted at submit, then failed mid-flight with a raw `ValueError` job error); a bad `frame` returns exactly `frame must be an int frame index - use positions: ["last"] for named frames`. The last frame (the `n` path and `positions: "last"`) is clamped 100 ms before the end (same as `/qc_montage` — `-ss` past the last decodable frame yields no frame); if no frame is produced at any requested position the job errors loudly (no dangling paths) | `{"frames":["<path>.png",…],"count":N}` |
| POST | `/qc_montage` | JSON `{source, n?=3, label?=true, width?=480, height?=270}` (Films B3, ffmpeg only) — **clip QC montage**: n even-spaced frames (first/middle/last for n=3) → a **single hstack PNG** with index+timestamp labels (`0  0.0s`, `1  2.5s`, …), so one image → one vision call (the existing montage subagent pattern). `n` ∈ [2,12] (out of range / non-int → clean 400 at submit). Shares the even-spacing frame-extraction helper with `/montage` (B5). The last frame is clamped 100 ms before the end so it is safely before the last decodable frame at any common frame rate | `{"image":"<path>/qc_montage.png","frames":N,"timestamps":[…]}` |
| POST | `/montage` | JSON `{source, n?=9, label?=true, width?=480, height?=270}` (Films B5, ffmpeg only) — **generic video → montage grid**: n even-spaced frames (inclusive ends; last clamped 100 ms before the end) → a **grid PNG** of `cols=ceil(√n)` × `rows=ceil(n/cols)` cells (default 9 = 3×3), each cell scaled to `width×height` with an optional index+timestamp label (`0  0.0s`, `1  7.5s`, …); the last row is padded with black cells so every row is uniform. `n` ∈ [2,36] (out of range / non-int → clean 400 at submit). Reuses the B3 `_extract_even_frames()` helper. Fun tool + long-render review (one image → one vision call) | `{"image":"<path>/montage.png","frames":N,"grid":"<cols>x<rows>","timestamps":[…]}` |
| POST | `/lipsync` | JSON `{video, audio, face_box?=[x1,y1,x2,y2], save_coord?=false}` (Films B4, **GPU 1** — MuseTalk v1.5 in the dedicated `musetalk` worker container; the orchestrator `docker exec`s inference, no new deps in the pipeline container) — **lip-sync**: video + wav → clip with the **lower face re-animated to the audio** (upper face untouched; the source audio is muxed in unchanged). `video`/`audio` = run-dir-relative or absolute host paths (audio must carry an audio stream; missing `video`/`audio` or a malformed `face_box` → clean 400 at submit). `face_box` optional — when absent, MuseTalk auto-detects the face (dwpose). `save_coord=true` also returns the per-frame face boxes (pkl). Output duration ≈ audio length (one frame per audio chunk at the source fps; audio longer than the video cycles the face — keep the line shorter than the shot). ~90 s for an 8 s clip; the headroom guard frees ≥10 GiB on the media card first (stops the Ollama copywriter if resident) | `{"video":"<path>/lipsync.mp4","duration_s":D,"width":W,"height":H,"audio_codecs":["aac"],"face_boxes":"<path>.pkl" (save_coord only)}` |
| POST | `/transcribe` | JSON `{path, instrument="guitar", tuning="standard", lyrics=true, stems=true, full_notes=false, whisper_model?, transpose_semitones=0, target_key?, chord_style="as_detected", capo=false, shape_hints=true}` — `path` = media file under `media_jobs` (audio **or** video; the audio track is extracted). v1: `instrument=guitar` + `tuning=standard` only (anything else → 400 at submit). Song → guitar tab (6-string, standard tuning) + timestamped lyrics; ~3–8 min for a 5-min song. Key transpose: `transpose_semitones` (int, −12..12) shifts notes/chords/key (the tab is re-mapped in the new key); `target_key` (tonic, e.g. `"E"`, `"Bb"`, `"F#m"`) computes the offset from the detected key (shortest direction; if both are given, `target_key` wins). `chord_style`: `as_detected` (default) \| `triads` (7th/9th/6th → triads, actual key) \| `power` (everything → `X5` root+5th, mode-agnostic — idiomatic for metal; also corrects the arbitrary major/minor guess on recorded power chords). `capo=true` (independent of `chord_style`) suggests, when the key has no open shapes, the smallest capo (0–5) landing on G/C/D/A/E/Bm/Em/Am — chords shown as **finger shapes** (shifted down by the capo). `shape_hints=true` (default) annotates every chord with its easiest fingering (open / E-shape barre / A-shape barre / power + fret) on the final finger chord — spec: `docs/transcribe_thor_spec.md` | `{"analysis":"<path>/analysis.json","tab":"<path>/tab.md","lyrics":"<path>/lyrics.txt","lyrics_raw":"<path>/lyrics_raw.txt","midi":"<path>/song.mid","audio":"<path>/audio.wav"}` |
| GET | `/info?path=` | sync (not a job) — ffprobe metadata for any media file | `{duration_s, width, height, fps, video_codec, audio_codecs, size_bytes, bitrate_bps}` (404 missing, 400 unprobeable) |
| POST | `/upload_local` | JSON `{source, subdirectory?}` — sync bridge of a **basedir/** host file into `media_jobs/uploads/` (source confined to the ComfyUI basedir; 400 otherwise) | `{"path":"<media_jobs>/uploads/<ts>_<name>"}` |
| POST | `/download` | JSON `{url, subdirectory?}` — sync ingest of an http(s) URL into `media_jobs/uploads/` | `{"path":"<media_jobs>/uploads/<ts>_<name>"}` |
| POST | `/upload` | multipart `file` (+ optional `subdirectory`) — sync client file upload into `media_jobs/uploads/` (cap `MEDIA_UPLOAD_MAX_MB`, default 500 → 413) | `{"path":"<media_jobs>/uploads/<ts>_<name>"}` |
| POST | `/dl_token` | JSON `{path, ttl_hours=24}` — sync mint of an HMAC-SHA256 signed pull token (max ttl 168h → 400; path confined to media_jobs → 404; secret unset → 503) | `{"token","url_path","expires_at"}` |
| GET | `/dl/{token}` | sync signed download (Range-capable; token is path-bound + time-limited; bad/expired → 404, nothing logged) | file bytes |
| POST | `/projects` | JSON `{slug, title?, kind?="film"}` — create a project (sync, not a job). `kind` = `film` \| `comic` \| `song` \| `album` \| `art` \| `story` \| `presentation` (400 on unknown; selects the per-kind dir layout + approval gates). `slug` = `[a-z0-9_]{1,64}` (400 otherwise; 409 if exists, locally **or** on the NAS). Creates the on-disk layout (see note) + `project.json` + pushes to the canonical NAS store | `{"slug","project","status","nas_sync"}` |
| GET | `/projects` | sync — list projects. Canonical mode: union of local + NAS (NAS-only projects hydrate into the local cache first) | `{"projects":[{slug,title,status,updated,nas_pending}],"root","nas_root"}` |
| GET | `/projects/{slug}` | sync — full project state (404 unknown). **Hydrates on load**: local missing/stale (NAS `project.json` newer beyond a 2 s tolerance) → pull from the NAS (NAS wins) | `{…project.json fields incl. kind, tree:{<top-level section>:file_count}, takes}` |
| POST | `/projects/{slug}/assets` | multipart `file` + `path` (project-relative, e.g. `bible/characters/hero/turnaround.png`; 400 on `..`/absolute; **non-film kinds must stay under their conventional sections** — 400 otherwise; film is unvalidated, pre-P0 behavior; **exception 2026-12-04: the two project-root durable-record paths `takes.json` + `state.json` are kind-agnostic** — every kind may register/overwrite them (full-file mirror, media-film F5 / comic-book convention)). Sync copy into the project dir | `{"path":"<abs>","size"}` |
| POST | `/projects/{slug}/shotplan` | JSON `{shotplan:{scene_id, beats:[{beat_id, narrative_goal, micro_shots:[{shot_id, shot_category, risk_level, shot_type, duration_frames, keyframe_prompt, motion_prompt, animatic_move}]}]}}` or a bare shotplan — two-tier plan (scene→beats→micro_shots). Validated: enums, `duration_frames` ≡ 4k+1, `action_impact` ≤ 49f, unique `shot_id`. **400 with the exact field list on any violation** (never 500). Motion verbs (run/walk/turn/…) in `keyframe_prompt` become `schema_warnings` (they belong in `motion_prompt`) | `{"shotplan":"<path>","warnings":[…]}` |
| GET | `/projects/{slug}/shotplan` | sync — fetch the saved shotplan (404 if none) | the saved shotplan + `schema_warnings` + `saved` |
| POST | `/projects/{slug}/storyboard_pages` | JSON `{per_page=6, page_size="640x360"}` — render the shotplan's keyframes into review grid pages (ffmpeg `drawtext` labels: shot_id · type · frames · move · risk; missing keyframes → placeholder cell). Sync (CPU); pushes to the NAS after render | `{"pages":["<abs>/page_01.png",…],"n_shots","n_pages","page_size","per_page"}` |
| POST | `/projects/{slug}/approve` | JSON `{what, note?, by?}` — the **approval gate** (idempotent). film: `what="storyboard"` (the anti-suck-atude gate; no draft video before this; status → `storyboard_approved`). Other kinds: per-kind gates — story/presentation `outline`, comic `thumbnails` + `page_<n>`, album `concept`, art `spec` — recorded under `approval.gates`, status → `approved`. 400 on unknown `what` for the kind | `{"slug","status","approval"}` |
| POST | `/projects/{slug}/sync` | sync — force the NAS push now (the CIFS mount probe **always** runs; unmounted → `ok:false, pending:true, reason:"nas not mounted"`) | `{"ok","pending","files","local_files","dest"}` |

Notes:
- `shots`, `upscale`, `sfx`, `images/edit` accept **multipart file uploads**
  (the server copies them into the job dir). `assemble`/`storyboard`/`images`/
  `tts`/`music` accept **JSON** with host paths (or paths relative to the run
  dir). All 12 job routes accept optional `user` + `client` (JSON field or Form
  field).
- **`/assemble` timing (2026-11-04):** `text_overlays[].start`/`.end` and
  `sfx[].at` are **absolute seconds on the final cut's timeline** (the video
  starts at 0; `vo_start` delays only the VO, not the video). Compute them
  from per-shot durations: `start_of_shot_N = Σ duration(shot_0..N−1)`, where
  each shot's duration = its `duration` override, `out − in`, or `GET /info`
  `duration_s` (a still image's `duration` counts in full). Worked example
  (19-shot cut, uniform 5.0625 s shots): overlay at shot 12 →
  `11 × 5.0625 = 55.7 s`; end card at `18 × 5.0625 + 4.5 = 95.6 s`.
- `model` for `/images` + `/images/edit` (2026-09-23): `qwen21` (default,
  Qwen-Image-2.1) or `legacy` (Qwen-Image-2512/2511 GGUF + Lightning). Server
  default follows `MEDIA_IMAGE_MODEL` in `.env` (unset → `qwen21`). qwen21
  `steps` is clamped to [10, 50] (default 25 — no distilled LoRA at launch);
  legacy keeps its 4/8 defaults. `lora` only applies to legacy.
- `references` for `/images/edit` (2026-09-23, qwen21 only): comma-separated
  list of up to 9 reference images for character/product consistency (10 image
  slots total incl. the edit target). Each entry is either a filename already
  in ComfyUI `input/` or a media_jobs-relative path (e.g.
  `media_jobs/<jid>/mp_<jid>_00001.png`) — the pipeline stages the latter into
  ComfyUI `input/` server-side. The canvas follows the uploaded edit target.
- `pipeline` for `/upscale`: `b` = SeedVR2 3B (quality, ~5 min), `a2` =
  4xUltrasharp (fast, ~1 min).
- `voice` for `/tts` (2026-09-25): a **library name** from `GET /voices`
  (e.g. `trailer`, `default`, `narrator_f`, `deep_m`) or a **reference wav
  path** (host absolute under the run/basedir dirs, or run-dir-relative). The
  `/tts` behavior is unchanged — `trailer`/`default` pass through as `--voice`,
  everything else resolves to `--reference-audio`. Unknown name → clean 400
  listing available voices (previously: a worker crash with an argparse
  traceback). Raw-path support now actually works (previously the server never
  forwarded `--reference-audio`).
- **`/audiobook`** (2026-12-22): additive book-to-M4B flow using the existing
  job queue and XTTS voice library. EPUB spine order, per-book EPUB folders,
  DRM-checked MOBI, PDF text/OCR hooks, per-chapter manifests, validated resume,
  bounded retries, chapter markers/metadata/cover, and atomic finalization are
  implemented. Sources are confined to job/run/basedir paths or an explicitly
  configured read-only `AUDIOBOOK_SOURCE_ROOT`; optional local pickup output is
  `AUDIOBOOK_OUTPUT_DIR`, never a NAS publish. See
  [the audiobook pipeline guide](audiobook_pipeline.md) for format requirements,
  API examples, and the important limitation that XTTS-v2 has no native
  style-prompt API (requested style text is preserved in manifest metadata with
  `applied: false`, while the current worker narrates source text and passes no
  style argument). Thor's integration contract is in
  [`matrix_thor_contract.md`](matrix_thor_contract.md); sending real book text
  to Matrix requires Chuck's separate approval.
- **Voice library** (2026-09-25): manifest at
  `<basedir>/models/tts/voices/manifest.json` (auto-seeded on first boot with
  the protected `trailer` + `default` entries). `POST /voices` QC's the
  reference (3–15 s), normalizes it to 16 kHz mono, installs
  `<name>_ref.wav`, and generates a `<name>_sample.wav` audition via the TTS
  worker on the GPU. Re-POSTing a name re-registers it (keeps `added`).
  `DELETE /voices/{name}` removes ref + sample + manifest entry (protected
  names → 400). The retention sweeper only touches `media_jobs/` — the voices
  dir is permanent. Current portfolio: `trailer` (deep male, ~123 Hz F0),
  `default` (stock male, ~193 Hz), `deep_m` (warm deep male, ~150 Hz),
  `narrator_f` (female, ~212 Hz — pitch-shifted clone of the stock sample).
  All XTTS-v2 zero-shot clones of the same stock speaker; add a real recorded
  reference (3–15 s clean speech) via `POST /voices` for a truly new speaker.
- **`/transcribe`** (2026-10-31, spec `docs/transcribe_pipeline_spec.md`):
  song → deterministic guitar tab + timestamped lyrics. Stages (one worker
  process, `venv-transcribe`): ffmpeg ingest → basic-pitch (ONNX) note events
  → beat tracking (60–180 half/double-time guard; beat frames converted to
  seconds — `beat_track` returns hop-grid frames) → CQT chord-template
  matching (1-beat window; a chord is only *reliable* when it beats the best
  template of any other root by ≥1.5 pts — same-root quality variants like
  Dmaj7 vs D7 are near-ties by construction (7th/9th is CQT-ambiguous) — and
  a change commits when the reliable new root beats the incumbent's own
  template in the *same* window by ≥3 pts for 2 consecutive beats; the
  same-window comparison suppresses the random flapping CQT matching
  produces on sparse/dense mixes) → key (multi-signal: chord-root tonic when
  chords are plentiful — K-S correlation breaks root-count ties (I–V–vi–iii
  loops), else the strongest bass-root pitch class when the runner-up is a
  perfect 5th above (dominant-confirmed), else Krumhansl–Schmuckler; mode from
  tonic chord qualities, else the 3rd decision — major-3rd vs minor-3rd CQT
  energy) → deterministic section segmentation (quiet-runs, then chord-change
  boundaries, then fixed ~20 s division for continuous music) → [demucs
  htdemucs vocals] → faster-whisper (word timestamps, VAD) → deterministic
  string/fret mapping → primary-LLM polish through Basalt / `matrix-main`
  (section labels, lyrics cleanup, confidence notes — may only *lower* confidence).
  **Design principle (binding):** the tab *data* is computed deterministically
  from the audio (reproducible, verifiable against `analysis.json`/
  `song.mid`); the LLM only labels/cleans/annotates, is diff-checked against
  the deterministic output, and a failed LLM step falls back to the
  deterministic rendering (`polish_fallback: true`) — the job is never
  blocked on the LLM. `lyrics=false` skips ASR (`lyrics.txt` carries a
  `# lyrics disabled` header); `stems` defaults to `true` — demucs runs first
  and ASR transcribes the **vocal stem**, which is dramatically cleaner than
  the full mix (the speech-tuned VAD inside faster-whisper drops
  guitar-dominated passages on a full mix — Riptide: 4 garbled lines on the
  mix vs 55 clean lines on the stem, 2026-10-31); `stems=false` forces
  full-mix ASR (noisier on dense mixes). Demucs failure falls back to the
  full mix with a caveat (the job is never blocked on stems). **Key
  transpose + easy chords** (deterministic post-processing, stage 5.5 — the
  LLM never touches it): `transpose_semitones` (−12..12) or `target_key`
  (tonic like `"E"`/`"Bb"`/`"F#m"`; offset computed from the detected key,
  shortest direction) shift note events, chord symbols and the key label —
  `notes.json` + `song.mid` are rewritten so the MIDI matches the transposed
  analysis, and the string/fret mapping runs on the transposed events (the
  tab is in the new key with natural fingerings). Lyrics/BPM/section
  boundaries are time-based and unchanged; the caveat records
  `transposed ±n semitones (detected X -> Y)`. `chord_style` transforms the
  chord symbols: `triads` simplifies 7th/9th/6th to triads (Dmaj7→D, Bm7→Bm);
  `power` collapses everything to `X5` (root + 5th, mode-agnostic) — for
  metal, where a recorded power chord's 3rd is absent so the detector's
  major/minor guess is arbitrary (the root stays solid). `capo=true` is
  **independent** of `chord_style` (a capo is a player preference, not a fact
  about the song): when the (transposed) key has no open shapes it suggests
  the smallest capo (0–5) landing on a friendly key (G/C/D/A/E/Bm/Em/Am) —
  `analysis.json` carries `capo_suggestion: {capo, finger_key}` and chords
  are shown as the finger shapes (shifted down by the capo); `tab.md` gets a
  `Capo: n — chords shown as X finger shapes (sounding key Y)` header line.
  `shape_hints=true` (default) annotates every chord with its easiest
  fingering on the final finger chord: open-shape set = roots with a standard
  nut shape (C D E F G A B, major & minor); sharp roots (C# D# F# G# A#) →
  E-shape or A-shape barre at the lower of (pc−4) mod 12 / (pc−9) mod 12
  (tie → E); power style uses the same fret math on power shapes (fret 0 =
  open E5/A5). The chord symbol carries the mode (minor symbol + "E-shape
  barre @ 4" = minor E-shape barre; sus/dim use the major-form basic shape).
  Shape object per chord event: `{type: open|barre|power, base: E|A|null,
  fret: 0-12|null}`; `tab.md` renders e.g. `A#m7 [A-shape barre @ 1]`,
  `A#5 [power @ 1 (A-shape)]`, `A5 [open A5]`. The polish prompt is told
  about the capo so the LLM doesn't flag the key/chord mismatch as an
  inconsistency. Invalid `target_key`/`transpose_semitones`/`chord_style`/
  `capo`/`shape_hints` → 400 at submit. Full contract:
  `docs/transcribe_thor_spec.md`. Distinct job
  errors: no decodable audio track,
  `audio too short` (<10 s), whisper model missing. Job budget 30 min
  (`MEDIA_TRANSCRIBE_TIMEOUT_S`). VRAM headroom gate 4 GiB (demucs peak).
  Config envs: `MEDIA_TRANSCRIBE_WHISPER_MODEL` (default `large-v3`),
  `MEDIA_TRANSCRIBE_WHISPER_DEVICE` (`cuda`|`cpu`), `MEDIA_TRANSCRIBE_MAX_FRET`
  (15), `MEDIA_TRANSCRIBE_MIN_SECTION_S` (4), `MEDIA_TRANSCRIBE_DEMUCS_MODEL`
  (`htdemucs`). Primary LLM endpoint/model/key use `MEDIA_PRIMARY_URL`,
  `MEDIA_PRIMARY_MODEL`, and `MEDIA_PRIMARY_API_KEY` (or `BASALT_API_KEY`);
  transcription-specific `MEDIA_TRANSCRIBE_VLLM_*` overrides remain supported.
- `model` for `/shots` (2026-10-31): `ltxv2b` (LTXV 2B, fast, ~15 s/clip at 768×512 / ~18 s at 1280×720 — 720p-class drafts since 2026-11-22),
  `wan14b` (Wan 2.2 I2V A14B, quality, 480p ~10–12 min/clip, 720p ~55 min/clip at 81f (~115 min at 129f — experimental);
  480p + 720p supported since 2026-11-21 — any other dims → clean 400), or
  `wan14b_fast` (same experts + lightx2v 4-step distilled LoRA, **~2 min/clip at 480p**,
  equal-or-better sharpness — 2026-12-13; 4 steps/cfg 1.0/shift 8.0 via `WAN_FAST_*` env;
  FLF2V supported; the recommended default for drafts and most production takes).
  Server default from `MEDIA_SHOT_MODEL` env (currently `wan14b` — quality
  by default, user decision 2026-10-25); per-request `model` always wins.
  `strength` is **ltxv2b-only** (wan14b[_fast] ignores it).
- `strength` for `/shots` (ltxv2b): how strongly the keyframe anchors the clip
  (default **0.7** — empirical warble knee; lower = less warble, less motion).
  Prompt visual **style**, not fast motion.
- `upscale_each` for `/assemble`: B-upscale (SeedVR2) each shot before concat —
  the recommended path for 1080p-quality commercials (never stretch raw
  768×512 shots).
- Output paths are **host paths** on the GPU host. The remote MCP server
  fetches them via `GET /files/{name}` (name = path relative to the run dir) or
  directly if it has filesystem access. **Off-LAN alternative (2026-09-07):**
  `POST /dl_token` mints a signed `GET /dl/{token}` URL (HMAC-SHA256,
  path-bound, time-limited, default 24h) that needs no auth on matrix and no
  filesystem access — the token IS the credential.
- **Sync endpoints** (`/info`, `/upload_local`, `/download`, `/upload`,
  `/dl_token`, `/dl/{token}`) return directly — no `job_id`, no queue. Job
  flows (`/trim`, `/freeze`, `/caption` and the original nine) are async.
- `/trim`/`/freeze`/`/caption` are CPU-only (ffmpeg via `docker exec -u comfy
  comfyui_backend`); they share the same bounded FIFO queue as GPU jobs
  (no fast lane — VRAM-constrained design, see `media_pipeline_gaps.md`).
- **Creative project store** (`/projects`, Films B1 2026-11-27 → **P0
  creative store 2026-11-29**): a **NAS-canonical project store** for AI
  creative production (film / comic / song / album / art / story /
  presentation — `kind` on `project.json`, default `film`). **Canonical
  root** = `CREATIVE_STORE_ROOT` (set to
  `/mnt/lego-media-store/creative-studio/projects` — the lego *workspace*
  share, visible from both machines); **unset = legacy mode** (local truth
  + append-only mirror to `MEDIA_NAS_ROOT`, default
  `/mnt/lego/media_projects` — now a stale legacy copy). The local
  `MEDIA_PROJECTS_ROOT` (default `<RUN_DIR>/media_projects/<slug>/`) is a
  rebuildable working cache: **hydrate on load** (local missing/stale →
  `rsync -rt` pull from the NAS, NAS wins beyond a 2 s mtime tolerance; no
  `--delete`) and **push after every mutation** (`rsync -rt
  --modify-window=1`, never `--delete` — a local cache deletion must never
  destroy canonical data). A CIFS **mount probe** (`df --output=source` must
  show a `//` source) guards every sync; if the share is unmounted the sync
  is skipped, `nas_sync.pending=true` is recorded, and the hourly retention
  loop retries. A NAS failure **never fails a mutation**. Per-kind layouts:
  film `bible/`+`storyboard/`+`production/` (+`takes.json` append-only
  registry); story `story-bible/`+`drafts/`+`critiques/`; comic
  `characters/`+`art-direction/`+`panels/`+`pages/`+`exports/`; song/album
  `briefs/`+`takes/`+`masters/`+`artwork/`; art `reference-boards/`+
  `art-direction/`+`candidates/`+`approved/`; presentation `outline/`+
  `slides/`. The two project-root durable-record files — `takes.json` (GPU job
  ledger) and `state.json` (crash-proofing state) — are **kind-agnostic**:
  every kind may register/overwrite them via `POST /projects/{slug}/assets`
  (2026-12-04; the per-kind content-prefix rules apply to everything else).
  **Approval gates** (`POST /projects/{slug}/approve`): film
  `storyboard` (the anti-suck-atude gate — no draft video before it; status
  → `storyboard_approved`); other kinds per-kind gates (story/presentation
  `outline`, comic `thumbnails`+`page_<n>`, album `concept`, art `spec`) under
  `approval.gates`, status → `approved`. All `/projects` routes are **sync**
  (no `job_id`, no queue) — the storyboard page renderer is CPU-only ffmpeg
  and pushes after render. Hydration restores open-up modes (dirs 777 /
  files 666) so comfy (uid 1024) can write pages/clips. Detail + gotchas:
  the 2026-11-29 changelog entry below + `docs/matrix_backup.md` (mount).
- **Production tools** (`/animatic`, `/extract_frame`, `/shots` `end_keyframe`,
  `/assemble` `lut`/`grain` — 2026-11-27, Films B2 — plan
  `media-pipeline/films_plan_matrix.md`): the AI-film production layer.
  **`/animatic`** is the Tier-0 pacing gate (ffmpeg only, no GPU): stitch
  storyboard keyframes with simulated zoompan camera moves + labels so you can
  watch a whole scene in seconds before burning video-diffusion time. **`/extract_frame`**
  pulls frame(s) for frame-chaining (last clean frame → next shot's start) and
  QC. **`/qc_montage`** (B3) collapses a clip to a single hstack PNG of n
  even-spaced, labeled frames — one image → one vision call for clip QC.
  **`/montage`** (B5) is the generic grid variant: any video + `n` (default 9,
  3×3) → a grid PNG of n even-spaced, optionally labeled frames (last row padded
  with black cells) — the long-render review tool. Both share the
  `_extract_even_frames()` helper. **`/shots` `end_keyframe`** (wan14b only) = first-last-frame (FLF2V) —
  interpolate from a start keyframe to an exact end pose (official Comfy-Org
  `WanFirstLastFrameToVideo`, shift 8.0 / cfg 4.0). **`/assemble` `lut`/`grain`**
  apply a 3D LUT + temporal film grain to the final concat (backward compatible;
  bundled LUTs are starting points, not masters). All are strictly additive —
  existing flows are unchanged. `/animatic` + `/extract_frame` are CPU-only
  (share the bounded FIFO like the other ffmpeg flows); FLF2V is GPU (holds
  `GPU_LOCK`, metered like a wan14b shot).

## 3. Queue & back-pressure

- Bounded FIFO queue + fixed worker pool. At most `MAX_CONCURRENT_JOBS`
  (default **1**, set in `/home/chuck/homelab/.env`) jobs run at once; the rest
  wait with `status=queued` (visible position via `/health` + `queue_position`).
- Waiting depth capped by `MAX_QUEUE_DEPTH` (default **5**); total in-flight =
  `MAX_CONCURRENT_JOBS + MAX_QUEUE_DEPTH` (default 6). When full, new jobs are
  rejected with **HTTP 503** + a `retry_after_seconds` back-off hint (linear
  estimate `~90 s/job`, floored 120 s, capped 900 s). No job record is created.
- **Job kill (2026-11-19, M2):** `DELETE /jobs/{id}` removes a **queued** job
  from the FIFO (slot freed; ledger row written). Running jobs are never killed
  (409). Use it to free slots held by superseded/orphaned jobs.
- FIFO, no priority (deferred).

### 3.1 Job-dir retention

`media_jobs/` grows without bound (one dir per job: inputs, outputs,
intermediates, plus `uploads/`). A background sweeper thread runs every hour
and reclaims stale entries:

- **Job dirs** whose mtime is older than `MEDIA_JOB_RETENTION_DAYS` days
  (default **14**) are deleted (`shutil.rmtree`). Age = dir mtime ≈ last
  output write. Live jobs (`status` queued/running in the in-memory table) are
  never swept.
- **`uploads/`** top-level files older than the same window are deleted.
- **`metrics/`** (the `jobs.jsonl` billing/audit trail) is **never touched**.

Config (env, read from `/home/chuck/homelab/.env`):

| Var | Default | Meaning |
|---|---|---|
| `MEDIA_JOB_RETENTION_DAYS` | `14` | age window (days) before job dirs/uploads are reclaimed |
| `MEDIA_RETENTION_SWEEP_INTERVAL_S` | `3600` | sweep period (seconds) |

`/health` exposes `retention_days`, `retention_last_run`,
`retention_last_deleted`, `retention_last_bytes_freed`.

**Implication:** finished deliverables older than the window are NOT durable —
pull them out (e.g. via `media_pull` / `/dl/{token}`) or move them to
`data/media/projects/` while the job is fresh.

## 4. Models (per flow)

| Flow | Model |
|---|---|
| `storyboard` | NemoChonk 95B MXFP4 via Basalt :8000 (`matrix-main`; strict JSON shot list) |
| `images` | **Qwen-Image-2.1** (7B unified DiT, int8_convrot) + Qwen3-VL 8B int8 encoder + 64-ch RGBA VAE — 25 steps, cfg=1.0 (default since 2026-09-23; `model=legacy` → Qwen-Image-2512 GGUF + 4-step Lightning — file via `QWEN_IMAGE_2512_MODEL` env, default Q4_0; **Q6_K staged 2026-11-22** as a marginal legacy upgrade, vision-ranked Q6_K > Q4_0 but < qwen21, so qwen21 stays the default) |
| `images/edit` | **same Qwen-Image-2.1 model** (unified T2I + edit; canvas follows the edited image; up to 10 images incl. references; `model=legacy` → Qwen-Image-Edit-2511 Q4 + 8-step Lightning) |
| `shots` | **LTXV 2B 0.9.6** distilled (8-step sigma schedule) + T5-XXL fp8 — `model=ltxv2b` (fast path, ~15 s/clip at 768×512; 1280×720 drafts supported 2026-11-22 → 1280×704 out, ~18 s/clip) · **Wan 2.2 I2V A14B** Q8_0 GGUF (dual HighNoise/LowNoise models, 40 steps) + UMT5-XXL fp8 + Wan 2.1 VAE — `model=wan14b` (quality, 480p ~10–12 min/clip, 720p ~55 min/clip at 81f (CPU offload); default since 2026-10-31 via `MEDIA_SHOT_MODEL`; Q8_0 promoted 2026-11-22 — Phase 6 quant decision, was Q5_K_M; 129f accepted but experimental — QA 2026-11-22: quality degrades vs 81f) · **Wan 2.2 fast** — same experts + lightx2v 4-step distilled LoRAs, 4 steps/cfg 1.0/shift 8.0 — `model=wan14b_fast` (480p ~2 min/clip, ~7× faster than base, equal-or-better sharpness — 2026-12-13; FLF2V supported) |
| `tts` | XTTS-v2 (separate venv, releases VRAM on exit) |
| `audiobook` | XTTS-v2 narration + ffmpeg/ffprobe chaptered M4B finalization |
| `music` | ACE-Step 1.5 (short-lived server per job) |
| `transcribe` | basic-pitch (ONNX, ~1 GB CPU) + faster-whisper `large-v3` (~3 GB, `venv-transcribe`) + primary-LLM polish (Basalt / `matrix-main`) — deterministic tab data; the LLM only labels/cleans/annotates (validated, deterministic fallback) |
| `lipsync` | **MuseTalk v1.5** (Films B4) — UNet v1.5 + SD-VAE + dwpose + whisper-tiny + face-parse-bisent, in the dedicated `musetalk` worker container (GPU 1 pinned, idle `sleep` host; clone + venv + weights live in the b4 worker area, mounted at `/b4`). Orchestrator-driven via `docker exec` — no GPU and no new deps in the pipeline container. Phase-0 VRAM gate PASS 2026-11-27: peak 9,079 MiB (15.4 GB headroom on the 24 GB card) |
| `sfx` | MMAudio large-44k-v2 (in ComfyUI) |
| `upscale` | SeedVR2 3B FP8 (`b`) / 4xUltrasharp (`a2`) |
| `assemble` | ffmpeg (in-container, CPU) |
| `trim` / `freeze` / `caption` | ffmpeg (in-container, CPU; 0 work units, model label `ffmpeg`) |

## 5. Metering (implemented + calibrated 2026-09-06)

The pipeline attributes each job to its `user`/`client` and measures the work:

- **`GET /metrics`** — Prometheus text format, scraped by Thor's Prometheus
  (15 s). 404 when `MEDIA_METRICS_ENABLED=false` (kill switch = zero behavior
  change). Metrics:

  | Metric | Type | Labels |
  |---|---|---|
  | `media_jobs_total` | counter | `user, client, stage, status` |
  | `media_job_duration_seconds` | histogram | `user, stage` |
  | `media_tokens_total` | counter | `user, stage, kind` (storyboard only; real vLLM tokens) |
  | `media_cost_usd_total` | counter | `user, stage` |
  | `media_work_units_total` | counter | `user, stage, kind` |
  | `media_queue_depth` / `media_jobs_active` / `media_up` | gauge | — |

- **Work units** (deterministic, not energy-based — DCGM is broken on this
  driver/GPU): `images`/`images_edit` = **effective steps** × output MP
  (`mpix_steps`; qwen21 steps are the clamped [10,50] value, legacy the
  requested 4/8);
  `shots`/`upscale`/`assemble`-with-`upscale_each` = frames × output MP
  (`mpix_frames`); `tts`/`music`/`sfx` = output audio seconds via ffprobe
  (`audio_seconds`); `transcribe` = input audio seconds via ffprobe
  (`transcribe` kind, placeholder rate $3.1e-5/s — spec §8); `storyboard` = real primary-LLM prompt/completion tokens;
  `assemble` (no upscale) = 0; `trim`/`freeze`/`caption` = 0 (CPU-only
  ffmpeg, model label `ffmpeg`).
- **Rates** (full-cost: electricity + GPU amortization; calibrated 2026-09-06
  against 1 Hz `nvidia-smi power.draw`, baseline-subtracted):
  `$0.000053`/mpix_step, `$0.0000058`/mpix_frame, `$0.000031`/audio_s;
  `transcribe` = `$0.000031`/s placeholder (spec §8 — calibrate after the
  first real runs, energy-based, report back to Thor);
  storyboard priced at the live `matrix-main` / `nemochonk-95b-mxfp4`
  LiteLLM rate ($3/M in / $15/M out). Active env lines in
  `/home/chuck/homelab/.env`:
  `MEDIA_MATRIX_MAIN_IN_USD=0.000003` and
  `MEDIA_MATRIX_MAIN_OUT_USD=0.000015`. The legacy
  `MEDIA_MATRIX_CODER_IN_USD` / `MEDIA_MATRIX_CODER_OUT_USD` aliases remain
  supported; MAIN takes precedence if both are set. Thor's cache rates are
  $0.30/M cache creation and
  $0.03/M cache read; media metering currently prices prompt/completion
  tokens only. Other env vars: `MEDIA_PRICE_*`.
  The `transcribe` LLM polish call is **not** metered in media $. It calls
  Basalt directly, so its spend is outside Thor LiteLLM tracking unless
  accounted separately (no double counting).
- **`jobs.jsonl`** — durable per-job record at
  `/home/chuck/data/comfyui/run/media_jobs/metrics/jobs.jsonl` (10 MB cap,
  keep-newest rotation). One line per completed job:
  `ts, job_id, flow, status, user, client, model, work_units, work_unit_kind,
  cost_usd, tokens{prompt,completion}, duration_s, queue_wait_s, params, error`.

## 6. VRAM & disk budget (flows run sequentially, never simultaneously)

Media work runs on the **dedicated 24 GB GPU 1** (RTX PRO 4000, Phase 1+
layout — vLLM's daily model is on GPU 0 and never shares this card). Free
VRAM for media work: ~23 GB when the card is idle. The only co-tenant is the
Ollama copywriter (XOR — see the headroom guard below). Per-flow peaks
(measured where noted):

| Flow | Peak VRAM | Notes |
|---|---|---|
| Qwen-Image-2512 gen/edit | ~12–14 GB | proven in production (GGUF Q4 + offload); measured 2026-11-22 @1280×720: Q4_0 20,513 MiB / 28 s, **Q6_K 21,601 MiB / 22 s** (both fit; Q6_K staged as `QWEN_IMAGE_2512_MODEL` opt-in) |
| LTXV 0.9.6 2B shot gen | ~10–12 GB (768×512) · **18,335 MiB (1280×720, measured 2026-11-22: 18 s/clip)** | T5 fp8 encoder; distilled 8-step; 720p output is 1280×704 (height snapped to ×32) |
| **Wan 2.2 I2V A14B shot gen** | **~14 GB** 480p (measured 2026-10-31: +13.9 GB delta, 14.4 GB peak, 480p/81f) · **~19.6 GB** 720p/81f (Q8_0, the promoted quant, measured 2026-11-22: 19,577 MiB peak on the 24 GB GPU 1 card, 4.9 GB headroom; Q5_K_M baseline 19,641 MiB 2026-11-21 — same envelope; ComfyUI auto-offloads ~1.8 GB of weights to CPU) · **~14.7 GB** 720p/**129f** (Q8_0, measured 2026-11-22: 14,720 MiB peak / 115.1 min — *lower* than 81f: ComfyUI offloads more aggressively on the longer latent; quality degrades → experimental) | ~10 GiB stays resident after the job; the headroom guard's XOR with the copywriter is unchanged |
| ACE-Step music | ~6–8 GB | separate short-lived server |
| TTS VO (XTTS-v2) | ~4–6 GB | separate venv, releases on exit |
| Transcribe (demucs + whisper) | ~4–5 GB | separate venv (`venv-transcribe`); peak = demucs htdemucs; basic-pitch ONNX runs on CPU |
| MuseTalk v1.5 lipsync | **9,079 MiB (measured 2026-11-27, Phase-0 gate: 8 s demo pair, 1 Hz nvidia-smi sampling; 15.4 GB headroom → gate PASS)** | dedicated `musetalk` worker container pinned to GPU 1 (idle host; orchestrator `docker exec`s inference); source audio muxed in unchanged |
| MMAudio SFX | ~2–4 GB | in ComfyUI |
| SeedVR2 upscale (b) | ~10.4 GB | measured |
| A2 upscale (4xUltrasharp) | ~8.4 GB | measured |
| Assembly | 0 | ffmpeg (in-container), CPU |
| Storyboard | 0 (ComfyUI) | vLLM's own share, separate process |

**No flow exceeds the 24 GB card** (largest measured peak: Wan 720p at
19.6 GB, 4.8 GB headroom). Rule: the pipeline serializes GPU work (one flow
at a time); ComfyUI unloads models between jobs; separate-process workers
release VRAM on exit. Per-flow OOM fallbacks: offload text encoder to CPU →
lower res/frames → (last resort, ask first) drop the resident Wan model
(`docker restart comfyui_backend`).

**VRAM headroom guard (2026-10-31, Ollama extension 2026-11-21):** ComfyUI
keeps its last-loaded model resident (a wan14b shot leaves ~10 GiB), which
starves the out-of-ComfyUI GPU workers (ACE-Step music ~6.5 GiB, TTS): CUDA
OOM (found in E2E 2026-10-31). `server.py` now measures free VRAM
(`docker exec comfyui_backend nvidia-smi`) before `music` (≥8 GiB required)
and `tts`/`voices-add` (≥2 GiB) and `transcribe` (≥4 GiB — demucs peak)
and `lipsync` (≥10 GiB — MuseTalk peak 9.1 GB, Films B4), and,
if headroom is low:
1. **stops the resident Ollama copywriter first** (`docker exec ollama
   ollama stop gemma4:31b` — model via `OLLAMA_COPYWRITER_MODEL` env; instant,
   the next copy request reloads it in ~10–30 s) — the 2-GPU-era co-tenant
   (plan §4.1.4; verified 2026-11-21: 1.9 GiB free → copywriter stopped →
   music job done in 46 s, ComfyUI never restarted);
2. **else restarts `comfyui_backend`** (~40 s, only when its queue is idle)
   to drop the resident model, then waits for it to come back.
No-op when headroom is sufficient or unmeasurable. Sfx is a ComfyUI flow —
ComfyUI's own OOM-offload handles it; LTXV shots are small enough not to
trigger this.

## 7. End-to-end commercial recipe (what the LLM should call)

1. `media_storyboard(brief, n_shots=6)` → shot list
2. (consistency) `media_generate_image` character sheets → `media_edit_image`
   each keyframe from the sheet
3. per shot: `media_generate_shot(keyframe, style_prompt)` (768×512, ~97 f —
   or 1280×720 for 720p-class drafts, ~18 s/clip) — **style prompt, not fast
   motion** — or `model="wan14b"` (832×480 ~10–12 min/clip or 1280×720 ~55
   min/clip at 81f; 129f experimental) for higher quality (the server default
   since 2026-10-31)
4. `media_text_to_speech(vo_script, voice="trailer")` → VO
5. `media_generate_music(prompt, duration=total)` → music
6. (optional) `media_sfx(video, description)` per shot
7. `media_assemble(shots=[raw shots], vo, music, sfx, width=1920, height=1080,
   upscale_each=true)` — B-upscale each shot inside assemble (SeedVR2)
8. `text_overlays=[{text, start, end, position, size, color}]` — titles
   composited in post (readable; video diffusion can't render text)

Post tools (2026-09-07): `media_trim` (cut a clip to a time range),
`media_freeze` (still image or video frame → static N-second clip — the
"hero product still" shot), `media_caption` (burn text into a clip),
`media_info` (probe metadata). Assemble now also takes object shots
(`{path, in, out, duration}`), a timestamped SFX list (`[{path, at}]`),
`vo_start`, and `loudnorm`.

Result: sharp 1080p, multi-shot, 24–40 s, readable text, minimal warble.

### 7.1 Polling & timeouts (client guidance — read before orchestrating)

- **The MCP gateway has a 60 s hard timeout** (litellm-proxy → mcp_media hop).
  `media_job_result` polls block up to `wait_seconds` (max 25). Transient
  `MCP request timed out after 60000ms` errors are **expected** on long
  orchestrations — retry the call (the job is unaffected; it keeps running on
  the GPU host). Wrap every MCP call in retry logic (≥3 attempts).
- **Queue back-pressure:** when 1 running + 5 queued is full, submits return
  HTTP 503 + `retry_after_seconds`. Stop submitting and poll instead of
  spinning; keep ≤5 in-flight submissions per client.
- **Lost job IDs are recoverable:** (a) `GET /health` lists `running` +
  `queued` job IDs live **plus the full queue summary** (M3: per-queued-job
  `job_id`/`flow`/`client`/`created`/`waited_s` + `oldest_queued`); (b) `GET
  /jobs?client=<your client>&since=<iso>` (or the `media_list_jobs` MCP tool)
  lists finished jobs from the durable ledger — including `killed` (M2); (c) `docker logs media_pipeline` logs `job submitted:` / `job
  finished:` lines with IDs. Orphaned duplicate resubmits are harmless
  (14-day retention).
- **Client state:** long orchestrations must persist their job registry to a
  file on the caller's side after every submit (the `media-film` skill —
  `agents-skills/media-film/` in the homelab-ai-harness repo — encodes the full
  pattern). In-memory-only state is lost when the orchestrating script dies.

## 8. Deployment (GPU host)

Docker container (`media_pipeline`, image `media-pipeline:latest`) in
`compose/comfyui.yml` under the **`image` profile** — starts/stops as a unit
with ComfyUI via `model-manager`. Host networking (reaches ComfyUI/vLLM on the
host loopback; binds `0.0.0.0:8189`), `/var/run/docker.sock` mounted (for
`docker exec`/`cp` into `comfyui_backend`), comfy `run`/`basedir` +
`/home/chuck/homelab/.env` (ro) volumes, `restart: unless-stopped`.

```bash
model-manager images                   # up   (ComfyUI + media-pipeline)
model-manager qwen-coder               # down (stops them)
model-manager rebuild media-pipeline   # rebuild image from media-pipeline/ + recreate
curl -s http://127.0.0.1:8189/health   # {"ok":true,...}
```

Build context: `homelab/media-pipeline/` (`server.py`, `workflows.py`,
`comfy_client.py`, `metering.py`, `workers/`, `Dockerfile`, `requirements.txt`).
The container runs as root and shells out to `docker` (workers + ffmpeg); job
dirs are created in the 1024-owned run dir via `docker exec -u comfy`.

## 9. Changelog

| Date | Change |
|---|---|
| 2026-12-13 | **Fast Wan path + RTX polish (`wan14b_fast`, `POST /polish`)** (Reddit/MiniMax-H3-workflow inspiration; strictly additive — base models unchanged): **(1) `model=wan14b_fast` on `/shots`** — same Wan 2.2 A14B experts as `wan14b` plus the lightx2v 4-step self-forcing distillation LoRAs (`wan2.2_i2v_lightx2v_4steps_lora_v1_{high,low}_noise.safetensors`, /basedir/models/loras), distilled sampling: **4 steps total / cfg 1.0 / euler-simple / shift 8.0** (split at the expert midpoint; env-tunable `WAN_FAST_STEPS` / `WAN_FAST_SHIFT` / `WAN_FAST_LORA_{HIGH,LOW}`). Measured 2026-12-13 on GPU 1, 832×480×81f, same keyframe/seed: base 1034.8 s vs fast 170.4 s cold / 123.1 s warm (**~7×**); final-frame sharpness (Laplacian variance) **8.9 fast vs 3.7 base** — the distillation keeps or increases motion amplitude; shift 5.0 vs 8.0 no visible difference. FLF2V fast variant included (`end_keyframe` + `wan14b_fast`). Metering label `wan2.2-14b-i2v-fast-4step` (env `WAN_FAST_METERING_LABEL`). **(2) `POST /polish`** — RTX finishing pass via the official **Comfy-Org/ComfyUI_Nvidia_VFX_Nodes** (`nvidia-vfx 0.2.0.0` in the comfy venv, cloned into `/basedir/custom_nodes` — the BASE_DIRECTORY load path): `RTXVideoFrameGeneration` (SDK frame interpolation, 40-series+) + `RTXVideoSuperResolution` (ULTRA). Multipart `file(video), fps_in=16, multiplier=2 (2-16), scale=2 (1-4), quality=ULTRA, fg_mode=MEDIUM`; output `fps_in*multiplier` @ `scale`×. Measured: 81f 832×480@16 → 161f 1664×960@32 in **14 s** (the local RIFE-equivalent + upscaler combo in ~1/20th the time). Caveat: nvvfx wants torch cu130 (we run cu128) — works, re-test after torch upgrades. QA: negative tests 3/3 clean 400s (bad model / multiplier / frames); live E2E `/shots model=wan14b_fast` 176 s → `/polish` → ffprobe 1664×960@32/161f PASS. Deployed via `model-manager rebuild media-pipeline`. |
| 2026-12-04 | **Kind-agnostic durable-record asset paths (`takes.json`, `state.json`)** (thor-side proposal `2026-11-30-tier2-creative-store-takes-all-kinds`, matrix handoff `matrix_creative_store_takes_all_kinds_handoff.md` — retired on closeout; commits `6dcc6e9` code + `ab28523` docs): `POST /projects/{slug}/assets` now accepts the two project-root durable-record files — `takes.json` (GPU job ledger) and `state.json` (crash-proofing state) — for **every** kind (previously: 400 `path for kind 'comic' must be under one of: ...` for non-film kinds — the 2026-11-30 failure that left the M1 comic smoke run's 104 GPU job IDs unrecorded in the store). `projects.py`: `DURABLE_RECORD_PATHS = frozenset({takes.json, state.json})`; `server.py`: the per-kind prefix check is skipped for those two exact root paths only — per-kind content-prefix rules otherwise **unchanged** (additive; film was already unvalidated). Re-registration overwrites (full-file mirror — the media-film F5 / comic-book convention) and flows through the normal `nas_sync` path; the store's own auto-registration of `takes.json` (`/shots` form fields) is unchanged. Deployed via `model-manager rebuild media-pipeline` (GPU queue idle at restart: `gpu_locked=false`, 0 running/queued); rollback image `media-pipeline:pre-takes-all-kinds-20261204`. Acceptance **21/21 PASS** (qa slugs `qa_akk_comic`/`qa_akk_film`/`qa_akk_story` + M1 `static_saints_comic`): comic `takes.json`+`state.json` 200 with `nas_sync.ok` (the M1 failure case), full mirror verified (size 48→95, content replaced on disk **and** NAS), `bogus/x.png` still 400 with the exact prefix-list error, film unchanged, story spot check 200, M1 auto-created `takes.json` still `{}`. Full results: `media-pipeline/CHANGELOG.md`. Thor-side follow-ups (pipeline-contract doc + M1 backfill registration into `static_saints_comic`) finished on thor 2026-12-04. | 
| 2026-12-01 | **`/extract_frame` submit-time payload validation (tier1)** (thor-side proposal `2026-11-30-tier1-extract-frame-param-validation`, applied+archived on thor; fix commit `814a80e`, merged to `main` as `5f0a89f`): `validate_extract_frame_payload()` runs in `POST /extract_frame` **before job creation** — the existing exactly-one-of rule plus type checks: `frame`/`n` = int or base-10-int string (bool rejected), `time` = JSON number only (strings rejected), `positions` = a list of exactly `first`/`middle`/`last`. Violations → HTTP 400 with JSON detail at submit (previously: accepted at submit, then a mid-flight `ValueError` job error — the bug case was `frame: "last"` from the mcp_media client, which now gets `frame must be an int frame index - use positions: ["last"] for named frames`). Deployed 2026-12-01 ~02:41Z (image rebuilt from branch `814a80e`; container recreated only after the GPU queue drained — gate PASS 02:40:57Z, `gpu_locked=false`). Live 4-case verification 4/4 PASS (see `docs/matrix_validation_log.md`, 2026-12-01 run); the running `/app/server.py` is md5-identical to `main` (verified at deploy, re-verified at merge). | 
| 2026-11-29 | **P0 creative store: NAS-canonical flip + kind/gates** (todo `p0_creative_store_matrix_todo.md`, commit `8e843ed`). The project store is now **NAS-canonical**: canonical root = `CREATIVE_STORE_ROOT` (`/mnt/lego-media-store/creative-studio/projects` — lego *workspace* share, new systemd-native autofs mount on matrix; visible from both machines); local `media_projects` is a rebuildable cache — **hydrate on load** (NAS wins beyond a 2 s mtime tolerance) + **push after every mutation** (`-rt --modify-window=1`, never `--delete`). `CREATIVE_STORE_ROOT` unset = legacy behavior (the rollback path; pre-flip image `bd7209e8049b`). **Schema**: `kind` on `project.json` (default `film`) + per-kind dir layouts + approval gates (story/presentation `outline`, comic `thumbnails`+`page_<n>`, album `concept`, art `spec`; film `storyboard` unchanged — legacy shape + `storyboard_approved`). Asset uploads validated against kind sections for non-film kinds only. `GET /projects/{slug}` tree is dynamic (film yields the pre-P0 `bible`/`storyboard`/`production`). Fixes found during verification: `storyboard_pages` now `nas_sync`s after render (was the one mutation endpoint that didn't); `_hydrate` restores open-up modes (777/666) — CIFS has no real unix modes and comfy (uid 1024) must write pages/clips. The old backup-share mirror `/mnt/lego/media_projects` is a **stale legacy copy** (verified untouched post-flip). Verified live: `rm -rf` local `rooftop_run` → `media_project_get` re-hydrates byte-identical; mutation with host share unmounted succeeds + converges; film flow (storyboard render 13 shots → 3 pages) unchanged + auto-pushes. `qa_creative_store.py` 40+ checks, 5/5 clean runs. |
| 2026-11-27 | **Films plan close (final wrap-up)**: (1) **`/extract_frame` fix** — latent bug found by the final regression: the `n` even-spacing path and `positions: "last"` still used the pre-B3-fix `dur−0.04` clamp; on a 24 fps clip the last `-ss` (59.960 s of a 60 s clip) lands past the last decodable frame (59.9583 s), so ffmpeg produced no frame and the job reported success with a dangling path. Now clamped to `dur−0.1` (same as B3's `_even_frame_times()`), and every extraction path raises a job error when no frame is produced. (2) **Final regression 26/26 PASS** (`regress_final.py`, log `logs/regress_final.log`): `/health` ok + all 8 Films features; one cheap job per CPU flow — `/trim`, `/freeze`, `/extract_frame` (n=3, 3 PNGs on disk), `/animatic` (2 shots + wav, dur ≈ 5 s), `/assemble` (5 s window + `lut=cinematic_teal_amber` + `grain=0.3`), `/qc_montage` (n=3), `/montage` (n=4 → 2×2 grid), `/projects` (list + manifest + `nas_sync.ok`). GPU flows (shots/images/upscale/tts/music/sfx/transcribe/lipsync) were each exercised end-to-end in their per-batch QA (qa_b1–qa_b4 logs). (3) **NAS mirror verified append-only (DoD)**: CIFS mount probe (`//lego.local/backup`); new files propagate to `/mnt/lego/media_projects/` (md5-verified); **local deletions do NOT propagate** — after a local `rm` + re-sync, `qa_final_mirror/bible/mirror_probe.txt` remains on the NAS with content md5 intact (sync report `files:4 > local_files:3`). Plan `media-pipeline/films_plan_matrix.md` **CLOSED** — B1–B5 shipped. |
| 2026-11-27 | **Films B4: `/lipsync` (MuseTalk v1.5, dedicated GPU 1 worker)** (plan `media-pipeline/films_plan_matrix.md`; strictly additive). `POST /lipsync` `{video, audio, face_box?, save_coord?}` — video + wav → clip with the **lower face re-animated to the audio** (upper face untouched, source audio muxed in unchanged). Phase-0 VRAM gate PASS 2026-11-27 (MuseTalk v1.5 peak **9,079 MiB** on GPU 1, 15.4 GB headroom vs the 20 GB gate — `logs/b4_gate_result.json`). Integration: new `musetalk` compose service (idle `python:3.12-slim` host, GPU 1 pinned `device_ids ['1']`, the b4 worker area mounted at `/b4`, job dirs at the same host path) — the orchestrator `docker exec`s `scripts.inference` with the host venv + weights; **no new deps in media-pipeline proper** (plan §7). Inputs staged under the job dir; per-run face boxes via `--saved_coord` (pkl); the headroom guard extended to `lipsync` (≥10 GiB); metering row `flow=lipsync, model=musetalk-v1.5, kind=mpix_frames` (one diffusion frame per output frame). Submit-time 400s: missing `video`/`audio`, malformed `face_box`. QA `media-pipeline/qa_films_b4.py` **23/23 PASS** (TTS line + talking-head clip: deterministic lip-motion alignment at 3 timestamps — lower face re-rendered MSE 185–248 vs upper-face MSE 8–11 preserved, mouth MAD 3.2–8.2; audio pass-through intact via `/info`; all 400 paths; metering row; regression `/health` + `/montage` done — log `logs/qa_b4.log`). |
| 2026-11-27 | **Films B5: `/montage` generic video → montage grid** (plan `media-pipeline/films_plan_matrix.md`; strictly additive). `POST /montage` `{source, n?=9, label?=true, width?=480, height?=270}` (ffmpeg only, no GPU) — n even-spaced frames (inclusive ends; last clamped 100 ms before the end via the shared `_even_frame_times()`) → a **grid PNG** of `cols=ceil(√n)` × `rows=ceil(n/cols)` cells (default 9 = 3×3), each cell scaled to `width×height` with an optional index+timestamp label; the last row is padded with black cells so `vstack` rows are uniform. `n` ∈ [2,36] (out of range / non-int / missing source → clean 400 at submit). Reuses the B3 `_extract_even_frames()` helper (no new code path for frame extraction). Fun tool + long-render review (one image → one vision call). QA `media-pipeline/qa_films_b5.py` **22/22 PASS** (60 s clip: n=9 3×3 dims 1440×810 + 9 evenly spaced timestamps correct vs `/info`, n=4 2×2, n=5 3×2 with 1 black pad cell, label=false, all 400 paths). Regression: `/health` + `/trim` + `/freeze` + `/qc_montage` (shared-helper flow) all done (13/13, log `logs/regress_b5.log`). |
| 2026-11-27 | **Films B3: `/qc_montage` clip QC montage** (plan `media-pipeline/films_plan_matrix.md`; strictly additive). `POST /qc_montage` `{source, n?=3, label?=true, width?=480, height?=270}` (ffmpeg only, no GPU) — n even-spaced frames (first/middle/last for n=3) → a **single hstack PNG** with index+timestamp labels (`0  0.0s`, …), so one image → one vision call (the existing montage subagent pattern). `n` ∈ [2,12] (out of range / non-int → clean 400 at submit). New shared helper `_even_frame_times()` + `_extract_even_frames()` (the even-spacing frame extraction reused by B5 `/montage`). The last frame is clamped 100 ms before the end so it is safely before the last decodable frame at any common frame rate (`-ss` past the final frame yields no frame — the original 40 ms clamp failed on a 5 s/24 fps clip). QA `media-pipeline/qa_films_b3.py` **19/19 PASS** (n=3 dims 1440×270, frames pixel-identical to `/extract_frame` positions, n=5 even spacing, label=false, all 400 paths). |
| 2026-11-27 | **Films B2: FLF2V `end_keyframe`, `/animatic`, `/extract_frame`, `/assemble` LUT/grain** (plan `media-pipeline/films_plan_matrix.md`; strictly additive — existing flows unchanged). **(1) `/shots` `end_keyframe` (wan14b only):** first-last-frame (FLF2V) — interpolate from a start keyframe to an exact end pose (e.g. a lightsaber block). New `wan22_flf2v()` workflow = the official Comfy-Org `WanFirstLastFrameToVideo` graph (dual-expert, **shift 8.0 / cfg 4.0** vs i2v's 5.0/5.0, 20+20 steps split at 10). `end_keyframe` + `model=ltxv2b` → clean 400; result carries `end_keyframe:true`; metered like a wan14b shot (ledger `model=wan2.2-14b-i2v-gguf-q8`, `cost>0`). **VRAM gate (GPU 1, 24 GB): 720p ADMITTED** — 480p FLF2V peak 23066 MiB, 720p FLF2V peak 23349 MiB (total on card, incl. Ollama's transient co-residency; ComfyUI's own footprint ≈ the i2v precedent). End-pose QA: last frame MSE 43.6 to END vs 29244.8 to START (first≈start, last≈end). **(2) `/animatic`:** the Tier-0 pacing gate (ffmpeg only, no GPU) — stitch storyboard keyframes with simulated zoompan camera moves (`push_in`/`pull_out`/`pan_left`/`pan_right`/`shake`/`static`; 3× pre-scale anti-jitter) + shot labels + optional audio, so you can watch a whole scene in seconds before burning video-diffusion time. **(3) `/extract_frame`:** pull frame(s) for frame-chaining (last clean frame → next shot's start) and QC — exactly one of `frame` (int) / `time` (s) / `positions` (first/middle/last) / `n` (even spacing). **(4) `/assemble` `lut`/`grain`:** optional final grade in the concat re-encode — a 3D LUT (bundled name / `.cube` filename / RUN_DIR-relative / absolute; bundled LUTs staged into `RUN_DIR/luts/` at startup so comfyui_backend's ffmpeg reads them at `/comfy/mnt/luts/`) + temporal film grain (`grain` ∈ [0,1] → `noise=alls=<v>:allf=t`). All new flows have **submit-time validation** (bad move / exactly-one-of / bad lut / grain>1 → clean 400, not a job error). QA: CPU tools `qa_films_b2.py` **24/24 PASS**; FLF2V GPU `qa_films_b2_flf2v*.py` **5/5 PASS** (480p+i2v+720p renders, end-pose landing, metering). **Caveat:** Ollama copywriter (`gemma4:31b`, ~14 GB) was co-resident on GPU 1 during QA → early CPU offload slowed renders (480p FLF2V 17.8 min vs i2v ~10 min) + contaminated the VRAM baseline; all renders completed without OOM. `/animatic` + `/extract_frame` are CPU-only (share the bounded FIFO); FLF2V is GPU (holds `GPU_LOCK`). |
| 2026-11-27 | **Films B1: NAS-durable film project store + storyboard approval gate** (plan `media-pipeline/films_plan_matrix.md`). New **sync** `/projects` surface (no `job_id`, no queue): `POST/GET /projects`, `GET/DELETE /projects/{slug}`, `POST /projects/{slug}/assets` (multipart, project-relative path, traversal-guarded), `POST/GET /projects/{slug}/shotplan` (two-tier scene→beats→micro_shots; validated enums, `duration_frames`≡4k+1, `action_impact`≤49f, unique `shot_id`; **400 with a `validation` field list, never 500**; motion verbs in `keyframe_prompt` → `schema_warnings`), `POST /projects/{slug}/storyboard_pages` (ffmpeg `drawtext` review grids), `POST /projects/{slug}/approve` (the **anti-suck-atude gate**: no draft video before the storyboard is reviewed+approved), `POST /projects/{slug}/sync`. On-disk layout under `MEDIA_PROJECTS_ROOT` (default `<RUN_DIR>/media_projects/<slug>/`): `project.json`, `shotplan.json`, `bible/`, `storyboard/` (+`pages/`), `production/` (`clips/` + append-only `takes.json`). **NAS mirror** = append-only `rsync --ignore-existing` to `MEDIA_NAS_ROOT` (default `/mnt/lego/media_projects/<slug>/`) after every mutation, guarded by a CIFS **mount probe** (`df --output=source` must show `//`); unmounted → `nas_sync.pending=true` + hourly retry; a NAS failure never fails a job. `DELETE` removes the local dir only (NAS mirror kept — durable by design). **Infra**: `projects.py` module; `/mnt/lego:/mnt/lego` bind + `rsync` added to the media-pipeline image; `import projects` moved after `load_dotenv()` (env config). QA `media-pipeline/qa_films_b1.py` **35/35 PASS** (CRUD, shotplan validation incl. all 400 paths, storyboard page render + grid dims, approve gate, NAS sync + failure/recovery via `MEDIA_NAS_ROOT` override, `/images` regression). LUTs (B2, subagent): `media-pipeline/luts/` = 3× 33³ `.cube` starting points (cinematic_teal_amber, warm_neutral, cool_noir) — **ffmpeg 6.1 `lut3d` reads interleaved RGB triples (Iridas), not the 3-section R/G/B layout** (verified empirically: identity maxdiff=1, channel-swap exact); staged into `RUN_DIR/luts/` at startup (`stage_luts()`) so comfyui_backend's ffmpeg reads them at `/comfy/mnt/luts/<name>.cube`. |
| 2026-11-22 | **Phase 7 media QoL: LTXV 720p drafts promoted, wan14b 129f documented as experimental, Qwen-Image-2512 Q6_K staged** (add_card_plan Phase 7 — task doc `media-pipeline/phase7_qol_todo.md`; all three §4.3 QoL items QA'd on GPU 1 with vision-subagent compares). **(1) LTXV 720p fast lane — PROMOTED**: `model=ltxv2b` at 1280×720 (any dims were already API-legal) measured 18.0 s/clip, peak 18,335 MiB / 17,186 delta (fits the 24 GB card); output is **1280×704** (LTXV snaps height to ×32). Vision compare vs the 768×512 draft (same keyframe/prompt/seed): sharper fur/teeth, no new artifacts → 1280×720 documented as a supported draft option (768×512 stays the default) so dry-runs match final framing. **(2) wan14b 129f (~8.1 s clips) — REJECTED as recommended, documented as experimental**: 129f is 4k+1-legal (no cap added); QA `qa_wan_phase1.py 720 --gpu 1 WAN_QA_LENGTH=129` (Q8_0): success, wall 115.1 min (~2× the 81f 56.8 min), peak 14,720 MiB / 13,457 delta — *lower* than the 81f 19,577 (ComfyUI offloads more aggressively on the longer latent). Vision compare (2 montage frames vs the 81f baseline, same keyframe/prompt/seed): **quality degrades** — softer fur, texture noise, dark-bg banding, pose drift (different latent shape) → 81f remains the recommended max; 129f stays available with the caveat documented. **(3) Qwen-Image-2512 Q6_K keyframes — keep qwen21 default, Q6_K staged as opt-in**: Q6_K GGUF (17.95 GB, `unsloth/Qwen-Image-2512-GGUF` — same publisher as the shipped Q4_0) downloaded + staged in diffusion_models; `workflows.py` gains `QWEN_IMAGE_2512_MODEL` / `QWEN_IMAGE_EDIT_2511_MODEL` env overrides (defaults = shipped Q4_0 pair; pipeline rebuilt). 3-way QA @1280×720 (same prompt/seed, direct ComfyUI, `qa_images_phase7.py`): qwen21 48 s / 16,929 MiB; 2512-Q4 28 s / 20,513; 2512-Q6 22 s / 21,601 — all fit. Vision ranking: **qwen21 > Q6_K > Q4_0** (qwen21 most detail + natural light; Q6_K slightly less waxy than Q4_0) → `MEDIA_IMAGE_MODEL` unchanged (qwen21 stays the production keyframe default); Q6_K is a marginal legacy upgrade via the env. **Housekeeping (same task)**: scratch convention = `/home/chuck/workspace/<task>/` (never `/home/chuck/tmp` — removed); `scripts/workspace-cleanup.sh` (30-day file age + empty-dir sweep, `--dry-run`/`--days`, logged) on daily cron 04:30 — first live run removed 31 stale files (~50 MB). §2/§4/§6 + the mcp_media tool descriptions + media-film contract updated to match. |
| 2026-11-22 | **wan14b quant promoted: Q5_K_M → Q8_0** (add_card_plan Phase 6, item 2 — quant experiments `media-pipeline/phase6_quant_todo.md`): all three candidates passed the 720p VRAM gate — Q6_K 19,769 MiB / 56.7 min, Q8_0 19,577 MiB / 56.8 min, FP8 (UNETLoader path) **17,579 MiB / 43.9 min** (fastest + lightest). Quality vs the Q5_K_M baseline (same prompt/seed; vision-subagent side-by-side compare, 2 montage frames per candidate): Q8_0 best (sharper face/fur, cleaner edges, better color fidelity, no artifacts), Q6_K close behind, FP8 mixed (cleaner on one frame, dark-background banding on the other) → **Q8_0 promoted on quality** (decision 2026-11-22, Chuck — despite FP8's speed/VRAM edge). Live: `WAN_HIGHNOISE_MODEL`/`WAN_LOWNOISE_MODEL` = Q8_0 GGUF pair + `WAN_METERING_LABEL=wan2.2-14b-i2v-gguf-q8` in `compose/comfyui.yml` (env-only change, no rebuild; `media_pipeline` recreated, queue idle). T5-on-GPU and both-experts-resident sub-experiments rejected by math (26 GB / 30 GB → OOM on the 24 GB card at 720p). Loser models deleted post-decision (Q6_K ×2 12 GB, FP8 ×2 14.29 GB — re-downloadable, OUT-of-manifest per `docs/matrix_backup.md`); Q5_K_M pair kept as the documented fallback. §4 model row + §6 Wan row updated; metering label now follows the active quant. |
| 2026-11-21 | **§6 VRAM budget refreshed for the 2-GPU era + headroom guard gains the Ollama-stop step** (add_card_plan Phase 6, items 3 + 4): media work runs on the dedicated 24 GB GPU 1 (vLLM's daily model is on GPU 0 and never shares the card); the "14 GB limit" / "lower vLLM `gpu-memory-utilization" fallbacks are gone (largest measured peak is now Wan 720p at 19.6 GB). The VRAM headroom guard (music ≥8 GiB / tts ≥2 GiB / transcribe ≥4 GiB) now, when headroom is low, **first stops the resident Ollama copywriter** (`ollama stop gemma4:31b` — `OLLAMA_COPYWRITER_MODEL` env; instant, ~10–30 s reload on the next copy request) and only falls back to the `comfyui_backend` restart if still low (plan §4.1.4). Verified live 2026-11-21: copywriter resident (22 GB, 1.9 GiB free) → music job → guard stopped the copywriter, job done in 46 s, ComfyUI never restarted; copywriter reloaded in 9.8 s on the next generate. |
| 2026-11-21 | **wan14b 720p cap lifted** (add_card_plan Phase 6, item 1): `WAN_RESOLUTIONS` is now `{(832, 480), (1280, 720)}` — the 720p gate on the 24 GB GPU 1 card passed (`qa_wan_phase1.py 720 --gpu 1`, 2026-11-21: peak **19,641 MiB** = 4.8 GB headroom, 57 min wall incl. model load; output `wan22_p1_1280x720_00001.mp4`). The original 480p-only gate (2026-10-25) was set against the GPU-0 co-location ceiling; on the dedicated 24 GB card ComfyUI's dynamic VRAM management auto-offloads ~1.8 GB of weights to CPU, which is why 720p fits — and why it's ~5× slower per clip (~55 min vs ~10 min). API 400 message, `wan22_i2v`/`resolve_shot_model` docstrings, §4 + §6 tables, the mcp_media tool descriptions, and the media-film skill contract updated to match. The `assemble` `upscale_each` (SeedVR2 → 1080p) path is unchanged — raw 720p shots still go through the same downstream flows. |
| 2026-11-21 | **M1–M5 MCP client layer** (Thor-side follow-up to the M1–M5 pipeline work — the `mcp_media` server in the `homelab-ai-harness` repo): new `media_kill_job` (M2 — queued-only kill, client-scoped via `client` param; 409 running / 403 tag mismatch / 404 unknown surfaced as structured errors) + `media_queue_status` (M3 — `/health` + queue summary) tools; `media_assemble`/`media_list_jobs`/`media_job_result` descriptions updated to the new semantics (duration now enforced + `duration_adjustments` in result; `queued`/`killed` statuses; `progress` passthrough on running polls). Companion docs updated: `docs/media-mcp-handoff.md` §4 contract table, `agents-skills/media-film/references/pipeline-contract.md` (C14 rule + tool table), `mcp/servers/media/README.md`. Client-layer acceptance: `mcp/servers/media/test_m1m5_client.py` **24/24 PASS** live against `:8189` (kill semantics incl. 409/403/404, queue summary populated + idle shapes, durable ledger rows, M1 hold through the client: 2×3.88 s clips → 14.0 s final). |
| 2026-11-21 | **M1–M5 queue/assemble improvements** (spec `docs/media_pipeline_m1_m5_handoff.md`, from the 2026-11-17 SW Holiday Spoof production evidence — C14 root cause, C13 progress, A4 queue visibility). **M1 — `/assemble` object-shot `duration` now frame-holds/trims** (was silently ignored — the C14 root cause: a 36-shot 226 s plan cut to 181.5 s): `in`/`out` window first, then `duration` vs the resulting clip — hold last frame (`tpad=stop_mode=clone`, the production-proven fix-forward) when longer, trim the tail when shorter, 0.1 s tolerance; applied **before** `upscale_each` (one pass); every adjustment reported as `duration_adjustments` in result + ledger (omitted when unused). Fix, not a breaking change (clients passing `duration` before were silently getting natural length). **M2 — `DELETE /jobs/{id}`** (alias `POST /jobs/{id}/kill`): queued-only kill frees the FIFO slot + writes a ledger row (`status=killed`, listable across restarts); running → 409 (GPU work never killed); terminal → 200 no-op; unknown → 404; nominal `?client=` scoping (403 on mismatch). **M3 — `/health` queue summary**: `queue = {counts, queued_jobs: [{job_id, flow, client, created, waited_s}] (FIFO), oldest_queued}` + `features: ["assemble-duration-hold", "job-kill", "queue-summary", "job-progress"]` for feature-detection; invariant `pending == counts.running + counts.queued`. **M4 — accurate `GET /jobs` statuses**: failed submissions (upload/copy errors) now land as `status=error` instead of zombie `queued` (the film-run root cause of phantom in-flight jobs); `?status=running|queued` IDs match `/health` exactly. **M5 — in-flight assemble `progress`**: `GET /jobs/{id}` returns `{stage, completed, total, label}` (stages `normalize`/`upscale` → `concat` → `finalize`; coarse `assemble` per-shot without upscale); terminal `progress` (`stage: "done"`) in result + ledger row; ledger stays one-row-per-job. Additive only — no existing field removed/renamed. QA: `media-pipeline/qa_m1_m5.py` (all acceptance items PASS — see `PIPELINE_CHANGES.md`). |
| 2026-11-04 | **Job visibility** (follow-up to the 2026-11-02 film-run incident — lost job IDs were unrecoverable): new `GET /jobs` (sync, LAN-only): merges the durable `jobs.jsonl` ledger (finished jobs — **survives restarts**, 10 MB cap) with the live in-memory registry (in-flight + this process's `output`); filters `status`/`client`/`user`/`flow`/`since`/`limit` (1..200); per-job `outputs` read from disk (null when retention-swept). `GET /jobs/{id}` unknown/expired → structured 404 (`unknown_job` + hint pointing at `GET /jobs`). Job IDs now logged to `docker logs media_pipeline` (`job submitted: <id> flow=... client=... user=...` on submit, `job finished: <id> status=...` on terminal). Docs: `/assemble` overlay/SFX absolute-timing math (§2 note), MCP 60 s timeout + retry + queue-back-pressure + lost-ID recovery guidance (§7.1). Companion docs: `docs/thor_media_mcp_handoff.md` (mcp_media additions: `media_list_jobs`, SUBMIT/DONE log lines, timeout docs, `media_fetch` collision fix, mcp_vision fix) and `docs/media_film_skill_spec.md` (client-side orchestration skill). SQLite job registry evaluated and **deferred** — the existing `jobs.jsonl` ledger + `GET /jobs` covers the incident's recovery needs at current volume. |
| 2026-10-31 | **`/transcribe` key transpose + chord styles + shape hints** (deterministic post-processing, stage 5.5 — the LLM never touches it; full contract: `docs/transcribe_thor_spec.md`; payload: `transpose_semitones` (int −12..12, default 0), `target_key` (tonic like `"E"`/`"Bb"`/`"F#m"`, offset from detected key via shortest direction, takes precedence), `chord_style` (enum `as_detected`|`triads`|`power`, default `as_detected` — replaced the earlier `easy_chords` bool), `capo` (bool, default false — independent of chord_style: a capo is a player preference, not a fact about the song), `shape_hints` (bool, default true); invalid values → clean 400 at submit). **Transpose** shifts note events, chord symbols (root shifted, quality preserved) and the key label; `notes.json` + `song.mid` are rewritten so the MIDI matches the transposed analysis, and the string/fret mapping runs on the transposed events — the tab is in the new key with natural fingerings. **Chord styles**: `triads` simplifies 7th/9th/6th to triads (Dmaj7→D, Bm7→Bm, G6→G; dim/aug/sus kept); `power` collapses everything to `X5` (root+5th, mode-agnostic) — idiomatic for metal and a *correction* there: a recorded power chord has no 3rd, so the CQT detector's major/minor guess is arbitrary (root stays solid). **Capo**: when the (transposed) key has no open shapes, suggests the smallest capo (0–5) landing on a friendly open-shape key (G/C/D/A/E/Bm/Em/Am) — chords shown as finger shapes (shifted down by the capo); `capo_suggestion: {capo, finger_key}` in analysis.json + `Capo: n — …` header line. **Shape hints**: every chord annotated with its easiest fingering on the final finger chord — open-shape set = roots with a standard nut shape (C D E F G A B, major & minor); sharp roots (C# D# F# G# A#) → E-shape or A-shape barre at the lower of (pc−4) mod 12 / (pc−9) mod 12 (tie → E); power style uses the same fret math on power shapes (fret 0 = open E5/A5). Shape object per chord event `{type: open|barre|power, base: E|A|null, fret: 0-12|null}`; the chord symbol carries the mode (sus/dim → major-form basic shape); `tab.md` renders e.g. `A#m7 [A-shape barre @ 1]`, `A#5 [power @ 1 (A-shape)]`, `A5 [open A5]`. The polish prompt is told about the capo (a `capo_note` in the compact input) so the LLM doesn't flag the key/chord mismatch. Verified on Riptide (detected C# major, chords A#m7–G#maj7–C#maj7–F#maj7): `target_key: "E"` → +3 → E major, all 537 MIDI notes exactly +3; `transpose_semitones: -3` → A# major; `target_key: "Gb"` → +5 → F# major (enharmonic); `chord_style: power` → A#5/G#5/C#5/F#5 with shapes A@1/E@4/A@4/E@2; `power` + capo 1 → A5 open, G5 E@3, C5 A@3, F5 E@1; `triads` → A#m/G#/C#/F# barres; `shape_hints: false` omits the field cleanly; QA checker now validates the new top-level fields + shape objects. `transcribe_qa_check.py` PASS in every mode; unit tests: shape hints for all 12 pcs × both styles (fret-math sanity), power_chord, simplify_chord, shift round-trip identity, suggest_capo across all 24 keys. |
| 2026-10-31 | **`/transcribe` lyrics fix** (Riptide QA: 4 lines total for a 3:24 song — first 2 correct, rest garbled; defect in the VAD/ASR stage, not the LLM): root cause — ASR ran on the **full mix** (`stems` defaulted `false`). The Silero VAD inside faster-whisper is a *speech* detector: on a full mix it classifies vocal-dominated passages as speech and guitar-dominated ones as music — measured: VAD kept 7% of the full mix (the quiet, vocal-dominated verse) and dropped ~140 s of the guitar-heavy chorus, while on the demucs vocal stem it kept 64% in clean contiguous regions. Fixes: (1) **`stems` now defaults `true`** (worker + server payload; `stems=false` remains an explicit opt-out) — demucs htdemucs vocals → VAD+ASR on the stem; demucs failure falls back to full-mix ASR + caveat (the job is never blocked on stems). (2) Hallucination backstop: segments with `compression_ratio > 2.4` or `avg_logprob < -1.0` are dropped (`no_speech_prob` deliberately *not* used — sung vocals score 0.6–0.9 even on genuine lines, so it would nuke verses). (3) Consecutive identical lines merged (whisper repeats lines over instrumental breaks). (4) Polish validation: the word-subset check (which forbade fixing *any* mishearing — “sistone” → “stoning” was a “new word”) replaced by a text-similarity ≥ 0.5 check vs the raw line, plus **nearest-raw-line matching** (the first-match-in-window matcher mispairs lines <1 s apart — “Oh”/“Lady” — and rejected an otherwise-perfect polish); the prompt now explicitly allows ASR-mishearing fixes. (5) `lyrics.txt` now carries the **final polished** lines (matching `tab.md`); the raw ASR is preserved in `lyrics_raw.txt` (reproducible). Verified on Riptide m4a via the API (no explicit `stems`): 41 clean lines across the full track (was 4), “sistone” → “stoning” corrected, sections labeled intro/verse/chorus/bridge/outro, `stems_used: true`, `polish_fallback: false`, `transcribe_qa_check.py` PASS. |
| 2026-10-31 | **`/transcribe` chord detection fix** (QA found 0 chord changes on the 40 s test track, 1 on the 204 s track — "chord data is empty for all sections"): three defects in `workers/transcribe_worker.py`. (1) `stage_bpm`: `librosa.beat.beat_track` returns beat **frames** (hop grid), not seconds — the old code treated them as seconds, so `stage_chords`' `b >= dur` break fired on beat 0 and the loop never ran (0 chords). Now converted via `frames_to_time`. (2) `stage_chords`: the new chord was compared against the incumbent's score from the window it was *committed in* (stale, non-comparable) — after a high-scoring first chord nothing could beat `incumbent + MARGIN`, so even with correct beats only 1 change committed. Now the incumbent's own template is re-scored in the **same** window (normalized scores are only comparable within a window; matches spec §5.3), 1-beat windows (the old 2-beat window straddled chord changes), and reliability = margin vs the best template of a **different root** (same-root quality variants like Dmaj7 vs D7 are near-ties by construction and were blocking every commit). (3) `stage_key`: K-S correlation tiebreak when chord-root counts tie (typical I–V–vi–iii loops). Verified on the QA inputs: 40 s track → 20 changes (Dmaj7–Amaj7–Bm7–Gmaj7 loop ×5, conf 0.86–0.94, key D major); 204 s track → 19 changes, all diatonic to C# major, key C# major. `transcribe_qa_check.py` PASS on both; deterministic fields byte-identical across runs and across the API path. |
| 2026-10-31 | **`/transcribe` — song → guitar tab + lyrics** (spec `docs/transcribe_pipeline_spec.md`): new job flow + worker (`workers/transcribe_worker.py`, separate venv `venv-transcribe`: librosa, basic-pitch ONNX, faster-whisper large-v3, demucs, pretty_midi). Stages: ffmpeg ingest → basic-pitch note events (`song.mid` + `notes.json`) → beat tracking (60–180 half/double-time guard) → CQT chord-template matching (2-beat window; reliable = beats runner-up ≥1.5 pts; change commits ≥3 pts for 2 consecutive beats) → multi-signal key (chord-root tonic → dominant-confirmed bass-root → Krumhansl–Schmuckler; mode from chord qualities → 3rd decision) → deterministic section segmentation (quiet-runs → chord-changes → fixed ~20 s division) → [demucs htdemucs vocals] → faster-whisper (word timestamps, VAD, beam 5) → deterministic guitar mapping (role + string/fret, invariant-asserted) → matrix-coder polish (thinking OFF). **Binding design principle:** tab data is deterministic from the audio; the LLM only labels sections / cleans ASR lyrics / writes confidence notes (may only lower confidence) — its output is diff-checked (section count/order, lyric word-subset, ±1 s timestamps) with a deterministic fallback (`polish_fallback: true`); the job is never blocked on the LLM. Outputs: `analysis.json` (v1 schema), `tab.md` (deterministic 16th-note grid), `lyrics.txt`, `song.mid`, `audio.wav`. Whisper-hallucination guard (sections with >10 s without onsets lose their lines). Config: `MEDIA_TRANSCRIBE_WHISPER_MODEL/DEVICE`, `MEDIA_TRANSCRIBE_MAX_FRET`, `MEDIA_TRANSCRIBE_MIN_SECTION_S`, `MEDIA_TRANSCRIBE_DEMUCS_MODEL`, `MEDIA_TRANSCRIBE_VLLM_URL/MODEL`, `MEDIA_TRANSCRIBE_TIMEOUT_S` (1800). Metering: new `transcribe` work-unit kind (input audio seconds, placeholder rate $3.1e-5/s); LLM polish not metered in media $ (LLM $ on Thor side — no double counting). VRAM headroom gate 4 GiB. v1: `instrument=guitar` + `tuning=standard` only (else clean 400 at submit). QA: `media-pipeline/transcribe_qa_check.py` (schema checker, spec §9.3) — all 9 spec §9 items verified (happy path, fallback, `lyrics=false`, error cases, metering). |
| 2026-10-31 | **Wan 2.2 I2V A14B shots** (plan `wan_shots_todo.md`, phases 1–3): `/shots` gains `model` (`ltxv2b`\|`wan14b`; per-request > `MEDIA_SHOT_MODEL` env > built-in default — env set to `wan14b`, quality by default); per-model native defaults (ltxv2b 768×512/97f/25 fps, wan14b 832×480/81f/16 fps; wan frames must be 4n+1); wan14b 480p-only gate (720p OOM'd the 14 GB gate → clean 400); `strength` ltxv2b-only; metering label `wan2.2-14b-i2v-gguf-q5`. E2E: storyboard → 2× qwen21 keyframes → 2× wan14b shots (625 s + 530 s) → TTS → music → assemble (SeedVR2 upscale_each + loudnorm) → 1920×1080/24 fps final. **VRAM headroom guard**: pre-flight free-VRAM check before `music` (≥8 GiB) / `tts`+`voices-add` (≥2 GiB); low headroom + idle ComfyUI queue → auto `docker restart comfyui_backend` (~40 s) to drop the resident model (fixes the post-wan-shot music/sfx OOM). Verified: no-op path (15.7 GiB free, no restart) and restart path (2.8 GiB free → restart → music OK → qwen21 image OK). |
| 2026-09-25 | **TTS voice library** (plan `voices_todo.md`): `GET/POST/DELETE /voices` + manifest at `<basedir>/models/tts/voices/manifest.json` (auto-seeded; `trailer`/`default` protected); `/tts` `voice` now accepts a library name **or** a reference wav path (raw-path support fixed — the server previously never forwarded `--reference-audio`); unknown voice → clean 400 instead of a worker crash; `POST /voices` QC (3–15 s) + 16 kHz mono normalization + GPU sample generation; seeded `narrator_f` (female, ~212 Hz F0) + `deep_m` (~150 Hz) as pitch-shifted clones of the stock sample. Worker CLI unchanged; all logic in `server.py`. | **Qwen-Image-2.1 upgrade**: `/images` + `/images/edit` default to Qwen-Image-2.1 (ComfyUI v0.37.0 native nodes, int8_convrot weights, 25 steps, cfg=1.0); unified model for create + edit; `/images/edit` gains `references` (up to 9, 10 total) for cross-shot consistency; `model` field (`qwen21`\|`legacy`) + `MEDIA_IMAGE_MODEL` env on both image flows; legacy 2512/2511 GGUF+Lightning kept as fallback; qwen21 steps clamped [10,50]; metering model label + work units follow the selected model/effective steps. Runbook: `media_todo.md`. |
| 2026-09-21 | **Job-dir retention** (`MEDIA_JOB_RETENTION_DAYS`, default 14 d): hourly background sweeper reclaims job dirs + stale `uploads/` files; `metrics/` (jobs.jsonl) and live jobs never touched; `/health` exposes sweep state. One-off: removed `acestep_test/`/`ltxv_test/`/`tts_test/` scratch dirs. |
| 2026-09-07 | **Part-1 gap fill** (plan `media_pipeline_gaps.md`): `/trim`, `/freeze`, `/caption` job flows (ffmpeg, CPU); `/assemble` extensions — object shots `{path,in,out,duration}`, timestamped SFX list `[{path,at}]`, `vo_start`, `loudnorm` (backward compatible); sync endpoints `/info`, `/upload_local` (basedir-confined), `/download`, `/upload` (multipart, 500 MB cap), `/dl_token` + `GET /dl/{token}` (HMAC-signed, path-bound, time-limited pull URLs); ffmpeg flows metered at 0 work units (model `ffmpeg`). QA: `media-pipeline/qa_part1.py` 38/38. |
| 2026-09-06 | **Work-unit metering** (spec `matrix_media_work.md` v2.1): `/metrics` endpoint, `user`/`client` on all 9 job routes, `timeout` status, `jobs.jsonl`, calibrated rates. |
| 2026-08-28 | Bounded queue depth (`MAX_QUEUE_DEPTH=5`) + HTTP 503 back-pressure; `strength` default 1.0 → 0.7 (warble knee). |
| 2026-08-27 | Containerized (model-manager managed); `upscale_each` + `text_overlays` on `/assemble`; all 10 flows verified end-to-end. |