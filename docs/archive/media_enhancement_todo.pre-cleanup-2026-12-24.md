# Media enhancement research and phased plan — PRE-CLEANUP HISTORICAL SNAPSHOT

> **Not active work.** Retained only for history; see the current
> `media_enhancement_todo.md` and this directory's `README.md`.

**Status:** Matrix audiobook flow and OCR runtime/fallback are implemented and synthetically verified; Matrix continuity orchestration and prompt contract v3 are deployed, with technical QA passing and owner acceptance of the 2026-12-24 single-render sample for that synthetic QA round; the earlier two-window seam and initial agent motion warning remain documented; the live Thor gateway exposes owner-scoped `media_audiobook`/`media_audiobook_upload` (46 `mcp_media` tools with required authorization), a read-only Thor check now confirms `media_continuity` is present, the authenticated `media_motion_qc` path is live-verified; audio-pipeline testing is deferred until the combined Thor pilot; audiobook job `7d7cd34f2e09` was interrupted with authorization and resumed as `7fafecefb0a1`; final real-book/laptop round-trip validation remains pending; the native motion-test/deterministic QC follow-up and frame-directory permission fix are deployed and live-verified; the paper-airplane resume reused six windows and the assembly with technical QC passed, while motion_status=failed and visual_review=pending_visual_review
**Updated:** 2026-12-24
**Branch:** `main` (targeted `media_pipeline` recreate and prompt v4/motion-QC deployment verified 2026-12-24; prior media deployment at `933ac3c`); continuity QA documentation is on `task/continuous-motion-qa-20261224`; native motion-test/deterministic QC work is merged to `main` (implementation `dc28c0e`, permission fix `c06e973`) and deployed; harness continuity tooling was published at `dcb9c6f` (current GitHub `main` is authoritative); `media_enhancement_todo.md` is tracked on main; the 2026-12-24 deployment follow-up was reviewed on `task/motion-qc-permission-fix-20261224` for mainline merge
**Authority:** Matrix OCR, the targeted synthetic continuity baseline, and the requested mainline media-pipeline deployment were approved on 2026-12-23. The approved 2026-12-24 single continuous QA render was completed; Chuck provided owner feedback accepting it for that synthetic QA round. Further GPU renders, real-book processing, model changes, cloud TTS, and NAS permission changes still require separate approval; audio testing is deferred until the combined Thor pilot

## Plain-language audiobook experience (for the son)

The technical sections below are implementation notes, not instructions for the son.

1. **No laptop setup:** Chuck/homelab operates the Thor and Matrix services. The son does not install a TTS provider, model, worker, bridge, or manifest.
2. **Upload and choose:** In the Thor audiobook chat, the son uploads an authorized DRM-free ebook and selects a predefined voice. A narration-style request is available only with an explicit capability/limitation note; XTTS-v2 does not apply native style prompts.
3. **Preview and submit:** The son listens to a short voice preview when the existing preview path is available, then submits the book. Thor submits the Matrix audiobook job and tracks its status; the laptop does not run the render.
4. **Collect:** When Matrix finishes, Thor returns the chaptered M4B to the laptop through the existing signed-download mechanism. Interrupted Matrix jobs resume from their manifests without starting over.

The flow is **son's laptop → Thor MCP/chat → Matrix media pipeline → M4B returned to the laptop**. The chat/skill is the interface to the existing services; it is not a TTS installer.

## 1. Scope and non-goals

This document covers two related but separate requests:

1. Port the Reddit post's **overlapping-window continuity and prompt-planning techniques to the existing media pipeline**. The goal is a longer continuous shot without cuts, not a new H3 or Tela integration.
2. Build a **Matrix-hosted audiobook pipeline accessed through Thor MCP chat**: the son uploads books from his laptop, selects predefined voices and requests narration styles, and receives one M4B per book back on the laptop. Matrix performs ingestion, XTTS narration, and M4B creation; Thor provides the integration and user-facing surface. NAS-specific collection work and a general media/KB phase are not part of the current plan. After the core phases, Thor may use the resulting generation capabilities for infographics and similar one-off media tasks.

Explicitly out of scope until separately approved:

- Further GPU renders and Phase 1C scaling remain separately approval-gated; the single-render sample received owner acceptance, but no general continuity approval is inferred. Installing models or adding a new inference backend is not part of the current plan.
- Adding H3, Tela, ComfyUI H3 nodes, or a new video inference backend as part of this task.
- Giving AI write access to source media folders, or changing NAS mounts/output permissions.
- Changing the existing Thor/Matrix trust boundary, exposing Matrix port 8189 publicly, or giving the laptop direct access to Matrix.
- Adding a laptop TTS provider, worker, local bridge, or other laptop-side audiobook runtime.
- Bypassing Kindle/EPUB DRM or processing books without the user's rights/permission.
- Sending real book text to Matrix for TTS before Chuck's separate approval; cloud TTS also requires separate approval.

## 2. Confirmed requirements and remaining decisions

### Confirmed by Chuck

- **Video direction:** use the speed/continuity techniques on the existing pipeline. The Reddit author used a standalone Tela UI, not ComfyUI: ref2va int4, one image reference, 1120×640, four steps with AnyFlow, approximately 25 minutes for a 45-second shot on an RTX 3060. Those are reported results, not a validated Matrix benchmark.
- **Continuity technique:** Tela cuts the video into short overlapping windows. Each window starts where the previous one ended. The author repeats the full subject description in every window, describes the previous ending → new action → steady hold, and makes objects needed later visible early. The author re-rendered more than five times to resolve joins.
- **Video ownership:** Matrix owns rendering and continuity orchestration; Thor owns MCP tools, skills, and the user-facing submission/status surface. Live gateway discovery on 2026-12-23 confirmed the fast-path tool schemas; actual MCP smoke calls remain pending.
- **Client:** the son uses **Thor MCP chat** for uploads, voice/style choices, status, preview, and download. His laptop is only the client: it uploads the book and downloads the M4B; no separate GUI/CLI or laptop audiobook service is required.
- **Voice and style:** initial pilot scope is **predefined voice selection and reusable style text**. Add a dedicated research phase to evaluate a useful set of book-reading voices and reusable style prompts, with short previews and listening review. Reference-audio upload and custom voice cloning are not included in the initial pilot.
- **Style truthfulness:** style text is stored as a requested setting, not automatically an applied effect. XTTS-v2 has no native style-prompt parameter; actual style requires a provider with verified native support or a separate adapter. Keep source narration text separate from style instructions and record `style_application` in the manifest. Do not promise audible style control with XTTS-v2.
- **Audiobook intake priority:** **MOBI → single-file EPUB → multi-file EPUB → PDF**. Sample books are in `/home/chuck/workspace/audio-books/Examples`; “multi-file EPUB” means the **per-book folder structure in that Examples directory** (the `Fear Nothing/` fixture contains EPUB, OPF, and cover assets).
- **Audiobook output:** one **chaptered M4B per book**, returned to the son's laptop through Thor. Matrix retains job artifacts under its existing `media_jobs` conventions; no laptop working/output directory or local history service is part of this design. Multiple speakers are **deferred until after a single-narrator pilot**.
- **Processing:** Matrix performs book ingestion, XTTS narration, and M4B creation. Thor reuses the existing Matrix job, upload, polling, and retrieval mechanisms. Cloud TTS is not the preferred path and requires separate approval.
- **NAS direction:** hold off NAS-specific audiobook collection work. Do not plan a general media/KB phase. Later Thor generation tasks, such as infographics, will use the existing generation/media capabilities after the core audiobook and video work rather than building a KB.

### Remaining validation work

- Live Thor `/mcp-rest/tools/list` was checked read-only on 2026-12-23 with both required caller/media authorization headers: all 17 server outcomes were `ok`; `mcp_media` exposed 46 tools, including `media_audiobook` and `media_audiobook_upload`. A read-only `media_audiobook(action="history", limit=1)` MCP call succeeded with `count: 0`, directly verifying the live audiobook history path. No continuity wrapper is listed. Container start times alone do not establish stale code; full upload/render validation remains deferred.
- The owner-scoped audiobook wrapper is present; do not recreate it. The thin continuity wrapper and portable workflow are also implemented in harness source at `dcb9c6f`; only their authorized live Thor/Skill Hub cutover remains. Do not build a laptop-local bridge or provider. Audio submission/render testing is deferred until the combined audiobook + fast-video pilot.
- Validate the Matrix MOBI, single-file EPUB, per-book-folder EPUB, text-PDF, and scanned-PDF/OCR paths with authorized samples. Stage fixtures through the existing upload path because the running container does not mount `/home/chuck/workspace`.
- [x] Run short synthetic Matrix XTTS/M4B smoke jobs through JSON and multipart upload, verify AAC audio, duration, and chapter markers, and verify one-chapter resume (`ba1e326e68cf`, `resumed_chapters: 1`). These are not real-book or multi-chapter tests.
- [x] Implement and deploy the Matrix OCR runtime dependencies and `pypdf` decode fallback; the live container passed synthetic scanned-PDF OCR with Tesseract, Poppler, and Pillow.
- [x] Rebuild/restart the live Matrix image through the approved deployment gate and validate scanned-PDF OCR with a synthetic sample; authorized real-book validation remains separate.
- [ ] After Chuck approves real-book processing, run authorized real-book/multi-chapter Matrix renders and verify chapter order, audio, metadata, cover, manifest, and interruption/resume.
- [ ] Verify the complete laptop → Thor → Matrix → returned-M4B path, including preview behavior and `ffprobe` validation. No such end-to-end pilot is claimed yet.

### Provider capability research — 2026-12-23 (planning only)

| Provider / path | Verified capability | Consequence for this flow |
|---|---|---|
| Matrix XTTS-v2 (`workers/tts_worker.py`) | The current worker exposes `trailer`, `default`, and `--reference-audio`. Coqui's official API has speaker/language/reference controls; its generic `style_wav`/`style_text` arguments belong to GST/Capacitron paths, while the XTTS implementation conditions on reference audio and exposes sampling controls, not a native text style-prompt parameter. | Keep requested style as metadata with `applied: false`; never pass it to the worker as though it were narrated. Voice previews remain useful. Reference-audio upload/custom cloning stays deferred. XTTS sampling/pace controls would be a separate, tested control—not a style prompt. |
| Azure AI Speech (research candidate only) | Microsoft's official SSML documentation supports voice-specific `mstts:express-as` `style` and `styledegree` (0.01–2), plus rate/pitch/volume. Its REST voice list exposes `StyleList`; documented styles include `narration-professional`, `narration-relaxed`, and `documentary-narration`. Azure also documents asynchronous batch synthesis for long audio. | Best documented candidate for a later native-style evaluation, not an enabled provider. It requires a specific voice/style allowlist, an adapter, cloud privacy/cost approval, and preview/listening review. No Azure call or credential was used. |
| Edge TTS (research only) | The official README supports voice, rate, volume, and pitch, and explicitly says custom SSML is unsupported. | It could provide delivery controls only after separate cloud approval; it is not an arbitrary narration-style-prompt solution. |
| Coqui Studio emotion/speed | The official Coqui API describes the Studio emotion/speed path as discontinued. | Do not treat it as an available fallback for this deployment. |

**Recommended style decision:** ship the initial pilot with predefined XTTS voices and truthful requested-style metadata. If audible narration style is a hard requirement, open a separately approved native-style spike rather than silently changing providers. That spike must start with synthetic text (not a real book), select a specific Azure voice and supported style from its live voice list, verify region/privacy/cost terms, and prove the actual SSML parameter reaches the provider. Only after short-preview listening review may the manifest mark a native style as applied. Full-book cloud processing requires its own approval; do not send a whole book to a real-time endpoint by default.

The Thor contract should expose four distinct concepts: `voice_id`, `requested_style`, provider-declared native style parameter (if any), and `style_application` execution evidence. A requested style is never source narration text. With XTTS, preview copy must say “voice preview; requested style not applied.” A native-style preview requires a real provider adapter and the same listening gate as full rendering.

## 3. Current architecture and reusable assets

### Matrix / Thor

- **Matrix** (`192.168.4.55`) runs the FastAPI `media_pipeline` service on **port 8189**.
- Matrix drives ComfyUI (`:8188`), vLLM (`:8000`), TTS/music/SFX workers, and ffmpeg.
- GPU 0 is an **RTX PRO 5000 72 GB** for vLLM; GPU 1 is an **RTX PRO 4000 24 GB** for media generation.
- **Thor** hosts LiteLLM, MCP servers, and the `mcp_media` application boundary. It is the integration layer between the laptop client and Matrix, not the audiobook renderer.
- The authoritative `mcp_media` implementation is in `homelab-ai-harness` under `mcp/servers/media`; the local `media-mcp-client` snapshot is not the authoritative implementation.
- Existing `mcp_filesystem_readonly` provides list/search/read tools under configured allowed roots; its current roots do **not** include `store/Books`. NAS access remains deferred and would need a separate, explicitly approved read-only design if later requested.
- Existing `mcp_media` provides generic media/job/file tools plus owner-scoped `media_audiobook` and `media_audiobook_upload` tools. The live 2026-12-23 check with both required authorization headers confirmed 46 tools; generic media must not expose audiobook jobs or artifacts. No continuity wrapper is listed live; the harness source implementation from `dcb9c6f` awaits the authorized cutover. The earlier separate `mcp_audiobooks` internal entry is not present in this response.
- Thor MCP chat is the confirmed son-facing client pattern. The laptop uploads through the existing Thor chat/staging path or authenticated Thor upload relay and downloads through Thor; it does not run conversion or call Matrix directly.
- The media API is intentionally **LAN-only and unauthenticated by design**. Matrix port 8189 must not be exposed publicly or accessed directly by the laptop. Off-LAN clients use the Thor MCP gateway, the existing authenticated Thor upload relay, and the existing signed-download path; no new public endpoint is proposed.

### Existing job and storage conventions

- Pipeline jobs are asynchronous: `POST /<flow>` returns a job ID; `GET /jobs/{job_id}` reports `queued`, `running`, `done`, `error`, `timeout`, or `killed`.
- Serial queue convention: **1 running + 5 queued**; a full queue returns HTTP 503 with `retry_after_seconds`.
- Durable ledger and client tagging already exist; artifacts currently have a 14-day retention convention.
- Canonical creative projects are under **`/mnt/lego-media-store/creative-studio/projects`**.
- `/mnt/lego/media_projects` is a stale legacy copy, not the live store.
- NAS mounts observed:
  - `/mnt/lego/` → `//lego.local/backup`
  - `/mnt/lego-media-store/` → `//lego.local/workspace`
- **`store/Books` is not currently mounted** at that path. NAS access remains on hold; no mount or permission change is planned. Existing CIFS mounts do not grant AI write permission to book inputs.
- `media-pipeline/projects.py` uses NAS-wins hydration and guarded `rsync -rt` operations, never `--delete`, with pending/hourly retry behavior.
- The existing creative-project write/sync path is **not** authorization to write book inputs or arbitrary NAS media folders. Read-only book access and approved output writes must remain separate storage domains.

### Existing TTS and orchestration

- `media-pipeline/workers/tts_worker.py` is an **XTTS-v2** worker supporting `trailer`, `default`, and `--reference-audio` voices.
- Reference clips are documented as **3–10 seconds**; models are under `/basedir/models/tts/XTTS-v2/`.
- The Matrix `/audiobook` flow (commit `bb3dc94`) is implemented with asynchronous jobs, manifests, chapter resume, and M4B finalization; the last session reported it deployed. This is the selected Matrix execution path, subject to live real-book validation and Chuck's approval before processing real book text.
- The shared provider/style contract records `provider`, requested `style_prompt`, and `style_application`. XTTS-v2 reports `supports_style_prompt: false`; requested style remains metadata and `applied: false`. A native-style provider is only `planned_native_parameter` until the executor confirms application.
- The **media-film** skill already supplies crash-resistant submission, on-disk state, retries, timeboxed orchestration, and resume through the durable job ledger / `media_list_jobs`.
- Reuse the Matrix durable ledger and `mcp_media` mechanisms for the audiobook flow. Thor may add thin audiobook wrappers and a skill, but it must not duplicate Matrix job state or create a second rendering queue.

## 4. Reddit workflow and translation to the existing pipeline

### Confirmed from the user-supplied post and comments

- The author used **Tela through a standalone UI they built**, with **no ComfyUI involved**. The reported render was **45 seconds, ref2va int4, one image reference, 1120×640, four steps with AnyFlow, about 25 minutes on an RTX 3060**.
- The 45-second shot was made from **short overlapping windows**, not one native 15-second H3 generation. Each window began at the previous window's ending and had its own prompt.
- The author's join rules were:
  - repeat the full subject description in every window because each window is encoded independently;
  - describe the previous ending, then the new action, then a steady hold for the next window;
  - make anything the next window will reach visible early, even if small or distant;
  - re-render until the joins hold rather than accepting cuts, fades, or popping objects.
- Comments mention **NikoDemon80 ComfyUI-H3-Motion-Context**, **roychodraws/geiru_context_suite**, **chanon/comfyui-obvpm-timeline**, and Wan-based boundary blends as possible approaches. These are research leads only; compatibility with the existing Wan pipeline has not been tested.
- The author described joins as latent joins that avoid MP4 decode/re-encode compression burn. Other commenters disputed that degradation is avoided. The plan therefore treats the claim as unverified and tests actual rendered seams.

### Design translation for the existing pipeline

- Keep the existing Wan/LTXV inference paths and `/polish`; add orchestration for **timeline windows, continuity prompts, boundary overlap/bridging, and final assembly** rather than adding H3 or Tela.
- Start with a two- or three-window proof of concept. The existing Wan fast path's 81 frames at 16 fps is approximately 5.1 seconds per window, making it a practical initial unit.
- Carry the previous last frame forward; where the selected graph supports it, also use first/last-frame conditioning and the original reference. Do not rely on the last frame alone for identity.
- Give each window the full subject description, a previous-end → action → steady-hold brief, and early visibility for objects needed later.
- Evaluate an overlap/bridge using boundary frames or a dedicated seam pass. Do not assume that OBVPM, motion-context, or H3-specific nodes can be reused unchanged.
- Benchmark on Matrix and compare against simple last-frame chaining. The Reddit 25-minute/3060 result is not a guaranteed Matrix timing or quality target.

### Immediate continuity increment (2026-12-23 planning refinement)

- **Shipped capability boundary:** the current Matrix `/shots` API accepts a start `keyframe` and optional `end_keyframe` for `wan14b`/`wan14b_fast`; the fast Wan FLF2V graph is present. LTXV rejects `end_keyframe`, and neither path exposes previous-video/latent conditioning. Thus the Reddit author's latent overlap cannot be claimed as an existing feature. `/polish` only interpolates frames and upscales; it is not continuity orchestration.
- **Phase 1A deterministic contract:** define a versioned window manifest with frame counts, fps, dimensions, seed, prompts, start/end assets, overlap/trim rule, and per-window job IDs. Include dependency invalidation: changing a window's boundary invalidates that window and every later window that consumed its output. Dry-run frame math and prompt composition before any GPU render.
- **Phase 1B measured baseline:** use two Wan-fast windows for simple previous-last-frame chaining, then an FLF2V variant only when an approved target end keyframe exists. Use duplicate-frame removal or an explicit bridge as separate alternatives; do not assume a latent join. Keep the original reference identity in the approved keyframe/prompt package and record that the current API cannot pass a separate reference video.
- **Phase 1C scale gate:** a useful arithmetic example is nine 81-frame Wan windows at 16 fps with one duplicate boundary frame removed: 721 frames = 45.0625 seconds. Treat this as a test plan, not a rendered result. Compare LTXV I2V (without FLF2V) and Wan-fast on the same sample, review every seam with extracted frames/`qc_montage`, and test final versus per-window `/polish` before choosing a finishing order.
- **Thor readiness:** the live gateway exposes `media_generate_shot` (including `model` and `end_keyframe`), `media_polish`, `media_extract_frame`, `media_qc_montage`, and `media_assemble`. Verify actual smoke calls before building orchestration on those schemas. Add thin continuity submission/resume tools for the approved combined test after rechecking the live schemas; no new inference backend or public endpoint.

### Existing pipeline coverage and audit result

The existing Matrix pipeline already supplies the inference and finishing baseline:

- Commit `8e02ec8` added **`wan14b_fast`** and **`/polish`**, inspired by a community MiniMax-H3 workflow.
- `wan14b_fast` uses the existing Wan 2.2 A14B experts plus lightx2v 4-step distilled LoRAs.
- Measured on Matrix GPU 1 at 832×480×81f:
  - base `wan14b`: **1034.8 s**
  - fast cold: **170.4 s**
  - fast warm: **123.1 s** (approximately 7× faster)
- `/polish` uses NVIDIA VFX frame-rate interpolation and Video Super Resolution:
  - 81 frames, 832×480 @ 16 fps → 161 frames, 1664×960 @ 32 fps in **14 s**.
- SageAttention 2.2.0 and KJNodes are installed, but SageAttention is deliberately **not wired into shipped graphs**. Warm A/B testing showed approximately **+10% to +17.5%** speed with trajectory drift, so it was rejected for the current fast Wan path.
- The current harness `origin/main` (`87a0bd0`) merges `909cbe8`, which adds fast-model and `media_polish` support to the MCP client/server and skills in source. The 2026-12-23 live gateway discovery confirms the relevant tool schemas are exposed; actual MCP smoke calls and Thor continuity/audiobook exposure remain pending. Matrix continuity orchestration itself is implemented, with visual QA still partial.
- The 2026-12-22 audit found five `spaceship-battle` fast-Wan shot jobs, per-shot QC, assembly, and final QC. The recorded final cut is **25.3125 s / 405 frames / 832×480 @ 16 fps**. A separate QA fast-shot → polish run produced **1664×960 @ 32 fps / 161 frames**. No `spaceship-battle` polish job or overlapping-window/seam validation was found.
- The reusable building blocks are `/shots` (including fast FLF2V), `/extract_frame`, `/assemble`, `/qc_montage`, `/polish`, and durable job tracking. Matrix now has the window manifest, automatic frame/handoff orchestration, continuity prompts, per-window resume, and seam-specific acceptance artifacts. Remaining gaps are visual seam approval, overlap/bridge evaluation, longer-form comparison, and Thor exposure.
- Historical fast-shot ledger rows can label the model as `ltxv-2b-0.9.6-distilled` even when `params.model` is `wan14b_fast`; the current `_model_for()` maps the fast model correctly. Phase 1A must determine whether these are stale pre-deployment records or a deployed labeling regression before using them as metering or comparison evidence.

### What is worth pursuing now versus what is model-specific

**Worth pursuing because it is model-independent:** window/timeline planning, overlapping boundaries, continuity prompt templates, previous-last-frame plus original-reference conditioning where supported, early object setup, seam/bridge handling, per-window job orchestration, resume, and seam QC. These ideas can improve the existing **LTXV and Wan** paths without H3 or Tela.

**Use the existing models according to the use case:** `ltxv2b` is the fast draft path (documented around 15 s/clip at 768×512 and 18 s at 720p-class settings), while `wan14b_fast` is the faster Wan quality path (approximately 2 min/clip at 480p in the recorded test). `/polish` remains the RTX finishing step. Benchmark the same continuity sample on both rather than assuming one model is always best.

**Defer unless a measured need appears:** Tela's UI/engine, AnyFlow, H3 ref2va/int4 settings, H3-specific motion-context/OBVPM nodes, and the exact RTX 3060/25-minute recipe. They are model/engine-specific and are not required to realize the continuity ideas. SageAttention on the current fast Wan path was already tested and rejected because of trajectory drift; do not reopen it as part of this task.

**Assessment:** pursue the orchestration and continuity techniques on the existing models first. Tela/H3 acceleration is a separate model-specific evaluation, not a prerequisite for better long-shot generation.

## 5. Audiobook implementation and validation scope

The selected target is authorized DRM-free **MOBI → single-file EPUB → per-book-folder EPUB → PDF → Matrix XTTS narration → one chaptered M4B per book**, returned through Thor to the laptop. Multiple speakers, reference-audio upload, and custom voice cloning are later options. The earlier external converter candidates were research only; they are not additional laptop runtimes and are not part of the selected architecture.

### Sample fixtures and support checks

Read-only structural inspection of `/home/chuck/workspace/audio-books/Examples` found:

- `1 Wool - Hugh Howey.mobi`: valid Mobipocket header; no obvious DRM marker in the inspected header. Matrix includes a built-in MOBI/PalmDOC reader; live format validation is still required.
- `Fahrenheit 451 - Bradbury_ Ray.epub`: ZIP EPUB, 18 entries and 9 XHTML files; no `META-INF/encryption.xml`.
- `Fear Nothing/`: the per-book folder fixture contains the EPUB, a sibling OPF, and a cover JPG. The EPUB itself is a ZIP with 63 entries and 51 XHTML files and no `META-INF/encryption.xml`; this is the folder-intake case.
- `Steve Jobs - Walter Isaacson.pdf`: 914 page-object markers and no `/Encrypt` marker found; `Suzanne Collins - The Hunger Games.pdf`: 190 page-object markers and no `/Encrypt` marker found. These are structural observations, not text-extraction/OCR tests.

The Matrix implementation includes MOBI/PalmDOC parsing, EPUB/folder ingestion, pypdf/pdftotext PDF extraction, and optional local Tesseract/pdftoppm OCR. Unit/synthetic tests and supplied-fixture checks have been run; format/tool-dependent failures still need explicit live validation.

| Format | Matrix implementation | Validation still required |
|---|---|---|
| MOBI | Built-in PalmDB/MOBI text reader; unsupported compression fails cleanly | Parse the supplied MOBI and verify reading order/metadata on Matrix |
| Single-file EPUB | OPF/container parsing, spine order, metadata, cover, multi-XHTML books | Verify a real authorized EPUB and chapter order |
| Per-book-folder EPUB | Reads the EPUB without modifying the folder; sibling cover fallback | Test the `Fear Nothing/` structure and cover handling |
| PDF | pypdf/pdftotext extraction plus optional Tesseract/pdftoppm OCR | Test both text-based and scanned PDFs; OCR dependencies must be present |

### Important distinctions

- **M4B** is the required single-file audiobook target with chapter markers and metadata. This is an audiobook workflow, not an automatically produced podcast with intro/outro music.
- Multiple speakers are deferred until after the single-narrator pilot; when later enabled, test per-chapter/segment voice assignment, consistent identities, and clean transitions.
- Matrix performs TTS. There is no laptop offline-mode requirement and no laptop model/voice cache to maintain.
- Cloud Edge/OpenAI/Azure providers send book text to an external service and remain out of scope unless Chuck separately approves them.
- Only DRM-free or otherwise authorized inputs should be used. No DRM-circumvention path is proposed.

## 6. Recommended phased approach

### Phase 0 — Audiobook requirements and sample intake

**Owner:** Chuck + agent
**Status:** requirements captured; NAS-specific and general-KB work are on hold. Real-book processing on Matrix still requires separate approval; the OCR deployment was separately approved and completed on 2026-12-23.
- Use Thor MCP chat as the son-facing intake/status/download pattern.
- Use predefined voice selection + reusable style settings with truthful capability notes; reference-audio upload/custom voice cloning are not in the initial pilot.
- Keep Matrix job artifacts under the existing Matrix storage conventions; the laptop only uploads and downloads.
- Use the supplied sample fixtures to verify authorization/DRM status and define MOBI, single-file EPUB, per-book-folder EPUB, and text/scanned PDF test cases.
- Obtain Chuck's separate approval before sending real book text to Matrix for TTS; do not wait for or change NAS access to define the test cases.

**Exit criteria:** intake requirements, format fixtures, and the approval path for a Matrix-hosted pilot are confirmed.

### Phase 1A — Matrix: continuity foundation and baseline reconciliation

**Owner:** Matrix / media-pipeline

**Status:** completed for the planner and deployed technical baseline; prompt contract v3 is deployed and visual QA remains partial.

- Reconcile the current Matrix deployment and ledger; record the existing independent-shot and `/polish` baselines. Determine whether historical fast-shot LTXV model labels are stale records or a deployed metering regression before using them for spend or quality comparisons.
- Define a versioned continuity manifest containing scene identity/reference assets; window index, duration, fps, and dimensions; the full subject description; previous-end → action → steady-hold brief; early object setup; start/end keyframe references; overlap/bridge settings; model/seed/polish settings; and per-window job IDs/status.
- Implement deterministic helpers for frame extraction/handoff, continuity prompt composition, manifest validation, and per-window state/resume. Reuse `/shots`, `/extract_frame`, `/assemble`, and `/qc_montage`; preserve existing `/shots` behavior and model defaults.
- Decide whether the orchestration belongs in a dedicated Matrix flow or a reusable internal service. Do not add H3, Tela, AnyFlow, SageAttention, or a new inference backend.

**Exit criteria:** a validated manifest schema, prompt templates, deterministic dry-run/handoff tests, and a documented API/orchestration contract are ready for rendering.

### Phase 1B — Matrix: two-window render and seam comparison

**Owner:** Matrix / media-pipeline

**Depends on:** Phase 1A.

**Status:** baseline two-window render deployed; visual QA failed the seam review. Prompt contract v3 was also tested with the approved 2026-12-24 single continuous 161-frame Wan-fast render; it passed technical QC and received owner acceptance for that synthetic QA round. The earlier two-window seam remains not approved. Further renders remain approval-gated. See `docs/matrix_video_continuity_motion_qa_2026-12-24.md`.

- Render a simple last-frame-chaining baseline with `wan14b_fast`, then a continuity-prompt/reference-aware variant. Use fast FLF2V where the selected graph supports it; evaluate overlap/bridge using only existing ffmpeg/ComfyUI primitives.
- Apply `/polish` deliberately and record whether it is per-window or final, including its fps change. Compare simple chaining against the continuity variant, and compare LTXV versus Wan fast on the same sample where their conditioning models permit.
- Verify duration, frame rate, resolution, and every seam with `ffprobe`, extracted boundary frames, and visual review for cuts, fades, identity drift, motion discontinuity, and object pops.

**Exit criteria:** a two-window sample has measured timings, a simple-chaining comparison, reviewed seams, and durable job/manifest evidence. Chuck approves the joins before scaling up.

### Phase 1C — Matrix: three-window and longer-form validation

**Owner:** Matrix / media-pipeline

**Depends on:** Phase 1B approval.

- Extend through additional windows toward the approximately 45-second target only after the two-window joins pass. The deliverable must be explicitly assembled from windows, not represented as a native 45-second single-model render.
- Verify final duration/fps/resolution and every continuation seam. Record render time, cost, retry behavior, and restart/resume at window level.
- Keep existing Wan/LTXV flows and model defaults unchanged unless separately approved.

**Exit criteria:** a representative continuous sample meets Chuck's visual review criteria, with measured LTXV-versus-Wan-fast results and reliable window-level resume.

### Phase 1D — Thor: MCP/client surface and live deployment verification

**Owner:** Thor / homelab-ai-harness, using the Matrix API contract

**Depends on:** live verification can start immediately; continuity tool additions depend on Phase 1A/1B contract stability.

- The 2026-12-23 live gateway schemas expose `wan14b_fast`, `end_keyframe`, `media_polish`, `media_extract_frame`, and `media_qc_montage`; perform actual MCP smoke calls rather than inferring reachability from the git merge or schema alone.
- Reconcile `media_pipeline_client.py`, `server.py`, README, and the registered `media-film`/`media-storyboard` skills with the Matrix contract, including the contradictory FLF2V documentation.
- The required continuity client/tool and portable workflow are implemented in harness source (`dcb9c6f`) with asynchronous job IDs, polling, `non_blocking`, client tags, path staging, validation errors, and job recovery. Live Thor exposure remains pending; do not create a new public endpoint or change the Thor/Matrix trust boundary.
- Deploy only separately approved Thor MCP/gateway components and verify the gateway tool list plus an actual MCP smoke call.

**Exit criteria:** live tool schemas and smoke tests prove that the fast path and required continuity primitives are reachable from Thor.

### Phase 1E — Thor: film/storyboard orchestration integration

**Owner:** Thor / homelab-ai-harness

**Depends on:** Phase 1D.

- Wire `chain_from_prev_shot`, `use_end_frame_anchor`, fast-model selection, and optional `/polish` into `chunk.js`, `resume.js`, shot cards, and durable state. The current templates document some of these concepts but do not execute them.
- Add reusable continuity prompt templates for full subject identity, screen direction, previous-end → action → steady hold, and early visibility of future objects.
- Integrate per-window status, bounded retries, cancellation/resume, and the existing QC review gates without bypassing Matrix queue policy or gateway timeout handling.

**Exit criteria:** a Thor-driven two-window job can be submitted, monitored, resumed after interruption, and reviewed using only the MCP tools and skills.

### Phase 1F — Thor: end-to-end validation and documentation closeout

**Owner:** Thor + Matrix + Chuck review

**Depends on:** Phases 1C and 1E.

- Run the representative sample through the Thor MCP/client path, including restart/resume and a failure path. Reconcile Matrix and Thor job IDs, artifacts, and status.
- Record the ffprobe results, timing/quality comparison, and Chuck's visual seam review. Publishing remains a separate approval; source collections and NAS permissions remain unchanged.
- Update the Matrix changelog/API contracts and harness README/skills, retire the stale fast-video path todo into `homelab-ai-harness/docs/operations/fast-video-path-plan-archive.md`, and run the required security review before any push or deployment.

**Exit criteria:** end-to-end evidence exists on both Matrix and Thor, the live tool surface is verified, and the documentation no longer claims continuity work is implemented when it is only planned.

### Phase 2 — Matrix/Thor voice, preview, and style validation

- Research a small, practical catalog of **predefined Matrix voices** and reusable **narration-style text** for book reading using short Matrix-rendered samples.
- Produce preview samples across representative text styles/genres and record voice ID, requested style text, language, pace, and observed quality. Do not include custom voice cloning or reference-audio upload in this phase.
- Select the initial predefined voice options and document them for the Thor pilot; keep the selections in per-book Matrix manifests so later experiments remain reproducible.
- There is **no Matrix `/audiobook/preview` route** in the current implementation. Use the existing `/tts` voice-preview path where suitable, or define a separately approved short-preview extension. Do not deploy or resurrect the laptop preview scaffold as part of this flow.
- XTTS-v2 cannot audibly apply native style prompts. A style preview or style claim requires a provider with verified native support and listening review; otherwise expose the request only as metadata with `applied: false`.

**Recommended implementation sequence for Phase 2 (no deployment yet):**
1. Build the predefined-voice catalog with short Matrix `/tts` previews and listening notes; keep language, voice ID, and any requested style in the per-book manifest.
2. Keep XTTS style requests explicitly unsupported/`applied: false`. Do not infer audible style from different random samples or from reference-audio timbre alone.
3. If Chuck approves a cloud/native-style evaluation, use synthetic preview text first, verify the exact provider voice/style support, and record request/response evidence plus listening results. Keep cloud credentials and book text out of logs.
4. Only then design the provider adapter, chapter chunking, retry/cost limits, and a native-style preview. Reuse the existing Matrix job ledger and Thor polling; do not create a second queue.

**Exit criteria:** a reviewed voice catalog and truthful preview behavior are available, with recommended defaults for the initial pilot. Audible style remains a separate approval-gated exit criterion, not an implicit part of the XTTS pilot.

**Thor-facing contract for the TTS/style piece:**
- Reuse `media_list_voices` and the existing Matrix TTS/job mechanisms for voice previews; add a thin audiobook preview integration only if a verified Matrix preview capability requires it.
- The proposed `media-audiobook` skill is orchestration only; it does not install a provider, model, voices, worker, or laptop bridge.
- Return voice/style IDs, requested prompt, provider capability, and `style_application` with preview/status/history so Thor cannot mistake a requested style for an applied one.
- Review real Matrix previews before selecting defaults. If XTTS-v2 is used, tell Thor and the user that style is requested only.

### Phase 3 — Thor MCP → Matrix audiobook pilot

- Let the son upload one short authorized DRM-free book from his laptop through the existing Thor chat attachment/staging path. If that path cannot accept the attachment, use the existing authenticated Thor `/media/pipeline/upload` relay; do not add a laptop app, new intake endpoint, or direct Matrix connection.
- Re-check the live Thor tools; the 2026-12-23 response already exposes `media_audiobook` and `media_audiobook_upload` (46 tools). The harness source now also contains `media_continuity`, but that wrapper is not live until the authorized Thor cutover. Reuse `media_put`, `media_job_result`, `media_list_jobs`, `media_fetch`, and `media_pull` where they already fit.
- Test formats in priority order on Matrix: MOBI, single-file EPUB, per-book-folder EPUB, then PDF; validate both PDF text extraction and scanned-page OCR. Tesseract, Poppler, and Pillow are deployed, and live synthetic scanned-PDF OCR passed; authorized real-book format/OCR tests remain open.
- Produce one Matrix-hosted M4B per book with chapter markers, metadata/cover, and validated voice/settings. Return it to the laptop through Thor's existing fetch or signed-pull mechanism.
- Keep per-book voice/style settings in the Matrix manifest. Do not write working/final outputs to a laptop workspace or send a real book to Matrix before Chuck's separate approval.

**Exit criteria:** a representative laptop-supplied sample completes upload → Thor → Matrix → returned M4B with format, voice, artifact, and reliability validation; multiple-speaker support remains a later phase.

### Phase 4 — Matrix resume and Thor recovery

- Start with one book at a time through Thor. Do not create a separate laptop batch queue; Matrix retains its existing 1-running/5-queued policy unless separately changed.
- Use the Matrix per-book manifest and per-chapter state. Record source hash/path, selected voice/style IDs and prompt text, settings, output paths, and validation status.
- On restart, retain and validate existing chapter audio with `ffprobe` and the manifest; skip valid units, regenerate missing or corrupt units, and never blindly restart the whole book. A one-chapter synthetic resume is already observed (`ba1e326e68cf`); multi-chapter interruption/resume remains to be tested.
- Retry a failed chapter/segment up to twice with bounded backoff, then mark the book failed for review rather than duplicating successful work.
- Write chapter files and manifests atomically; create the final M4B only after every required unit passes validation. A failed book must not produce an apparently complete output.
- Thor persists state after every submit/completion, re-polls known job IDs after interruptions, and uses `media_list_jobs` to recover lost IDs. A transport timeout means recover/poll, not duplicate submission.

**Exit criteria:** Matrix restart/resume, retry, cancellation where supported, and Thor recovery are repeatable and observable without a second rendering queue.

### Phase 5 — Hardening, documentation, and later Thor generation use cases

- Add deterministic Matrix audio ingestion, manifest, resume, M4B, and voice/style-preview checks, plus Thor integration/recovery tests; retain the video-seam QA from Phases 1B–1C.
- After the core audiobook and video phases are stable, use Thor and the existing media-generation tooling for infographics and similar generation tasks.
- Do not build a general media/KB phase; those later generation tasks are separate Thor use cases.
- Update `media-pipeline/CHANGELOG.md`, API/Thor contracts, and relevant skills when implementation lands; record documentation-only architecture corrections separately.
- Run security review before any push or publish; preserve the existing unrelated dirty files.

## 7. Security and storage contract

1. **Laptop uploads:** the son may supply authorized DRM-free books from his laptop through the existing Thor chat attachment/staging path or the existing authenticated Thor `/media/pipeline/upload` relay. Record source hashes and explicit provenance in the Matrix job; no NAS write is needed.
2. **Source media collections:** books, videos, images, RPGs, comics, and other source media remain read-only. No AI writes, deletes, moves, or permission changes to source collections; any future NAS access is separately approved.
3. **Creative projects:** the existing canonical write/sync path remains limited to `/mnt/lego-media-store/creative-studio/projects` and its approved project records.
4. **Audio outputs:** Matrix creates M4B files and working artifacts under its existing job/output roots. Thor returns the M4B to the laptop through the existing fetch or signed-pull mechanism. NAS-specific audiobook collection/publishing is on hold; no general KB writes are planned. Never write to source media.
5. **Network:** Matrix media API, ComfyUI, and vLLM remain LAN-only. Thor is the MCP/gateway boundary for off-LAN clients; the laptop must not be given direct access to Matrix port 8189. The existing signed-download route may be used without exposing Matrix directly.
6. **Rights and privacy:** use only DRM-free or otherwise authorized books; no DRM circumvention. Chuck must separately approve sending real book text to Matrix for TTS. Reference-audio/custom voice cloning is outside the initial pilot, and cloud TTS requires separate approval.
7. **Existing work:** preserve unrelated dirty files; do not commit or overwrite them.

## 8. Validation checklist for later implementation

### Audio — Matrix/Thor pilot **(deferred until the combined Thor pilot)**
- [x] Short synthetic TXT XTTS jobs produced valid one-chapter M4B files; `ba1e326e68cf` verified one-chapter resume. Real-book and multi-chapter coverage remains open.
- [ ] The son can upload a book from his laptop through the existing Thor-facing intake path and see job status without installing anything.
- [ ] The Phase 2 voice research produces a reviewed predefined-voice catalog using Matrix previews.
- [ ] Predefined voice selection and reusable style text are available with a truthful preview/capability explanation before full-book rendering.
- [ ] Thor can distinguish requested style from applied style; XTTS-v2 reports unsupported/`applied: false`, and any native-style claim is backed by provider evidence and listening review.
- [ ] Formats are tested in priority order on Matrix: MOBI, single-file EPUB, per-book-folder EPUB, then PDF; unsupported inputs fail cleanly.
- [ ] The `Fear Nothing/` EPUB + OPF + cover folder fixture is handled explicitly.
- [x] Live synthetic scanned-PDF OCR passed after deployment; authorized real-book scanned-PDF validation remains open.
- [ ] MOBI parsing, text-PDF extraction, and authorized real-book scanned-PDF OCR are explicitly validated rather than assumed from EPUB tool support.
- [ ] Inputs are confirmed authorized and DRM-free before processing, and Chuck has approved real-book Matrix processing.
- [ ] Chapter order and titles are preserved.
- [ ] Each book produces one valid Matrix-hosted M4B with the expected duration, audio stream, chapter markers, metadata, and cover where available.
- [ ] Voice/style settings are saved per book in the Matrix manifest; multiple speakers remain a later-phase test.
- [ ] The M4B is returned to the laptop through Thor and passes `ffprobe` validation after download.
- [ ] Thor uses the existing Matrix queue and durable job ledger; no laptop queue, worker, or provider is created.
- [ ] Interrupted Matrix jobs resume at chapter level without duplicating or corrupting completed audio, and Thor re-polls/recovers jobs without duplicate submission.
- [ ] The laptop receives the final M4B through Thor's existing fetch or signed-download mechanism; NAS/source collections remain unchanged.

### Video — acceptance checklist (Phases 1A–1F)

- [x] The existing baseline uses Wan/LTXV and does not wire H3, Tela, AnyFlow, or SageAttention into shipped graphs.
- [x] Independent-shot fast-Wan and separate `/polish` QA evidence exists; this is not continuity validation.
- [x] Live Thor gateway schema discovery and a read-only `media_audiobook` history call succeeded; the live schemas match the latest GitHub main parameters. This is not an audiobook render smoke test.
- [ ] Full Thor audiobook upload/submit/status/fetch/render smoke calls and continuity wrapper exposure/execution remain unverified.
- [x] The baseline continuity manifest, prompt templates, frame handoff, and window-level resume are implemented and tested on Matrix; prompt contract v3 is deployed.
- [ ] A longer shot is validated across multiple windows; the two-window/10.0625 s sample is technically assembled, but no 45-second continuity sample is claimed.
- [ ] Previous-last-frame chaining is implemented; explicit-end-keyframe/FLF2V comparison remains pending an approved target end image.
- [ ] Full subject, previous-end → action → steady-hold, and early-object-setup prompt rules are applied per window; the 2026-12-24 single-render sample received owner acceptance for that QA round, while broader prompt/handoff validation remains pending.
- [ ] Overlap/bridge handling and every continuation seam are reviewed for cuts, fades, identity drift, motion discontinuity, object pops, and audio synchronization; the inspected baseline seam failed review.
- [x] The two-window target duration, frame rate, resolution, and frame count are verified with `ffprobe`; longer-form targets remain pending.
- [ ] Windowed output is compared with simple last-frame chaining and the existing `wan14b_fast` + `/polish` baseline for quality and timing, including an LTXV-versus-Wan-fast comparison where supported.
- [ ] A Thor-driven end-to-end run, restart/resume, and failure path are verified; existing model defaults and the Thor/Matrix trust boundary remain unchanged unless separately approved.

## 9. Sources consulted

- User-supplied Reddit post body and comments for `1yo9l5l`, plus Reddit oEmbed for the title/author. Tela, AnyFlow, motion-context, OBVPM, and the other named tools are research leads; their claims have not been independently benchmarked here.
- MiniMax H3 model card: <https://huggingface.co/MiniMaxAI/MiniMax-H3> (background only; H3 is not the selected implementation path).
- ComfyUI H3 guide: <https://docs.comfy.org/tutorials/video/minimax/minimax-h3> (background only).
- Early external converter research only (not selected for the Matrix-hosted flow): `abogen` <https://github.com/denizsafak/abogen>, `epub2tts` <https://github.com/aedocw/epub2tts>, `epub_to_audiobook` <https://github.com/p0n1/epub_to_audiobook>, and `audiblez` <https://github.com/santinic/audiblez>.
- Coqui TTS primary source: `TTS/api.py`, `TTS/utils/synthesizer.py`, `TTS/tts/models/xtts.py`, and `TTS/tts/configs/xtts_config.py` at <https://github.com/coqui-ai/TTS/tree/dev> (inspected 2026-12-23; generic GST/Capacitron style arguments are not XTTS text-style support).
- Azure AI Speech primary source: [SSML voice/style documentation](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/speech-synthesis-markup-voice), [TTS REST API and voice StyleList](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/rest-text-to-speech), and [TTS overview/batch synthesis](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/text-to-speech) (inspected 2026-12-23; research only).
- Edge TTS primary source: <https://github.com/rany2/edge-tts> (voice/rate/volume/pitch; custom SSML unsupported; research only).
- Video primary sources: [ComfyUI LTXV guide](https://docs.comfy.org/tutorials/video/ltxv) and [LTX-Video legacy repository](https://github.com/Lightricks/LTX-Video). General model capabilities are not proof that the current Matrix graph exposes them; the local `workflows.py`/`server.py` capability boundary above is authoritative for this plan.
- Live Thor discovery: `GET http://192.168.4.54:4000/mcp-rest/tools/list` with the existing family key, read-only on 2026-12-23; no tool call or job submission was made.
- Local evidence: `media-pipeline/CHANGELOG.md`, `media-pipeline/workflows.py`, `media-pipeline/server.py`, `docs/matrix_media_pipeline_api.md`, `docs/matrix_thor_contract.md`, `media-pipeline/workers/tts_worker.py`, read-only sample/mount inspection, and Thor MCP inspection of `mcp/servers/filesystem_readonly/server.py` and `mcp/servers/media/README.md`.
- Audiobook implementation evidence: commit `bb3dc94`; `docs/audiobook_pipeline.md`; Chuck's separate Thor-side implementation; live read-only Matrix jobs `1068045917ed`, `466de4cccb26`, `ba1e326e68cf`, and `93d7c201292e` plus `ffprobe`/container-tool checks; `docs/audiobook_laptop_scaffold.md` is historical only. The obsolete Matrix handoff document was removed from main.
- Video audit evidence: Matrix commit `8e02ec8`; harness `origin/main` `87a0bd0` (merge of `909cbe8`); the Matrix job ledger's five `spaceship-battle` fast-Wan shots, assembly/QC records, and separate `8882b4f476fc` → `39c72899e305` polish QA. The older fast-video path todo was retired into `homelab-ai-harness/docs/operations/fast-video-path-plan-archive.md`; its durable tooling record is the harness media README History plus the Matrix API/changelog.

## 10. Current blockers and deferred questions

### Immediate continuity iteration

- The deployed two-window sample passed technical checks but failed visual seam review with a motion/position discontinuity. Prompt contract v3 adds explicit frame-0 and previous-end boundary instructions, disambiguates explicit-start keyframes, and invalidates old reusable windows when the prompt contract changes. The approved 2026-12-24 single continuous 161-frame render passed technical QC. The initial agent review flagged looping/reversing motion, but Chuck subsequently accepted the sample for that synthetic QA round with the feedback “doesn't actually look that bad.” No further render is authorized; see `docs/matrix_video_continuity_motion_qa_2026-12-24.md` for evidence.
- Remaining video validation: compare prompt-v3 I2V with an explicit-end-keyframe/FLF2V variant where an approved target end image exists; evaluate a real overlap/bridge rather than hiding the join with a crossfade; compare final versus per-window `/polish`; compare LTXV and Wan-fast where conditioning supports it; then validate a longer approximately 45-second/nine-window sample only after the two-window joins pass.
- Thor `chunk.js`/`resume.js` still need to execute the documented frame-chaining, end-keyframe, continuity, and polish behavior, with Fast-FLF2V documentation reconciled. Historical fast-shot ledger labels must be normalized from preserved `params.model` before spend/timing comparisons; do not rewrite history blindly.
- A fresh independent QA/security review and dependency CVE scanning remain outstanding; the session self-review is not independent sign-off.

### Thor preparation for the deferred combined pilot

- The Thor-side owner-scoped audiobook integration is live: with both required authorization headers, the 2026-12-23 gateway check reports 46 `mcp_media` tools, including `media_audiobook` and `media_audiobook_upload`; a read-only history MCP call returned `count: 0` without error. No continuity wrapper is listed live. Harness `main` includes the source implementation from `dcb9c6f`; live audiobook schemas matched that earlier source, and container timestamps alone are not evidence that a rebuild is needed.
- `mcp_media` and `skill-runner` are running, but the gateway's read-only `docker_ps` tool failed with a stale image reference. Use `service_status` and authenticated MCP calls for verification. Any future targeted rebuild requires separate authorization; no whole-stack restart or Thor reboot is authorized by that permission.
- Thin source exposure for the existing Matrix contracts is now present in harness `dcb9c6f`: audiobook upload/submission/result/retrieval and continuity submit/poll/resume use existing job IDs, `non_blocking`, client tags, durable ledger recovery, and signed retrieval. Live Thor cutover remains a separate step; do not create a second queue, laptop worker, public Matrix endpoint, or new trust boundary.
- **Audio-pipeline testing is deliberately on hold.** The later combined test should exercise audiobook narration/M4B retrieval together with the fast continuity path through Thor. Use synthetic fixtures until Chuck separately approves real-book processing; no audio job was submitted in this session.

### Audiobook validation and deferred scope

- Matrix audiobook ingestion, XTTS narration, chapter resume, and M4B creation are implemented; OCR dependencies and the `pypdf` decode fallback are deployed and passed a live synthetic scanned-PDF check. Real-book MOBI, single-file/per-folder EPUB, text-PDF, scanned-PDF OCR, multi-chapter interruption/resume, voice previews, and final M4B validation remain pending.
- Verify the complete laptop → Thor → Matrix → returned-M4B path with `ffprobe` only when the combined pilot is approved. No end-to-end laptop round trip is claimed.
- XTTS-v2 style text remains metadata with `applied: false`; native style requires a separately approved provider/adapter, synthetic provider evidence, and listening review. Multiple speakers, reference-audio upload, and custom voice cloning remain deferred.
- NAS-specific collection work and a general media/KB phase remain inactive. Later infographics/other generation tasks are separate Thor use cases after the core work.

The approved 2026-12-24 single continuous QA render was completed; Chuck provided owner feedback accepting it for that synthetic QA round. No further corrective render, real-book processing, Thor/laptop deployment, cloud TTS call, public publishing, model change, or NAS permission change is claimed by this plan.
