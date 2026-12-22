# Thor handoff — book-to-audiobook MCP tooling + skill

> Created: 2026-12-22 · Status: **HANDOFF ONLY — no Thor or laptop changes deployed**
> For: Thor (`mcp_media`/MCP gateway and the pi-native skills library) and the
> son's laptop audiobook worker
> Matrix reference: `docs/audiobook_pipeline.md` and `docs/matrix_media_pipeline_api.md`

## 1. Purpose and architecture boundary

TODO 1 added a Matrix media-pipeline reference flow, `POST /audiobook` (plus
`/audiobook/upload`), with asynchronous jobs, EPUB/folder/MOBI/PDF/TXT ingestion,
chapter manifests, XTTS narration, resume, and chaptered M4B output. This handoff
describes the Thor-side work needed to expose book-to-audiobook capabilities to
the son through MCP chat.

**The requested pilot is laptop-local.** Thor MCP chat is the intake and status
surface; the son's laptop must perform ingestion/TTS and write the working files
and final M4B under `/home/chuck/workspace`. Do not send book text to Matrix for
TTS unless Chuck separately approves that change. The existing Matrix queue
policy (1 running + 5 queued) is not the laptop policy (1 running + 2 queued).

The authoritative Thor MCP implementation is
`/home/chuck/workspace/homelab-ai-harness/mcp/servers/media/` (normally pulled
from `choukalos/homelab-ai-harness`), not the pointer snapshot in
`media-mcp-client/`. The existing pi-native skill library is
`/home/chuck/workspace/homelab-ai-harness/agents-skills/`.

## 2. Non-negotiable constraints

- Accept only authorized, DRM-free books. There is no DRM-removal path.
- Keep source books and source media collections read-only. Do not write to NAS
  source collections or change their permissions.
- Keep TTS local to the laptop. Matrix port 8189 remains LAN-only; do not expose
  it publicly or give the laptop direct public access to it.
- Use predefined voices and reusable style text for the initial pilot. Multiple
  speakers, reference-audio upload/custom cloning, cloud TTS, and NAS publishing
  are deferred.
- Write one local M4B per book, with chapter markers, metadata, and cover when
  available. Keep per-book voice/style/settings in a durable manifest.
- Preserve crash recovery: persist state after every submit, retry MCP calls,
  poll rather than duplicate submissions, and resume valid chapters instead of
  restarting a whole book.
- XTTS-v2 has no native style-prompt parameter. The Matrix reference preserves
  requested style text in manifest metadata, records `applied: false`, and
  narrates source text without a style argument. The laptop provider must be
  evaluated separately; do not claim that a style instruction was applied merely
  because it appears in a manifest.

## 3. What exists and what is missing

| Existing asset | Reuse | Required change |
|---|---|---|
| Matrix `/audiobook` and `/audiobook/upload` | Reference API contract, job IDs, payloads, result fields | Rebuild/restart Matrix only if separately approved; this is not the local pilot executor |
| `mcp/servers/media/media_pipeline_client.py` | HTTP, multipart, polling, ledger, fetch/pull helpers | Add audiobook methods and audiobook result handling; see §4 |
| `mcp/servers/media/server.py` | FastMCP server, identity forwarding, `media_job_result`, `media_list_jobs`, `media_fetch`, `media_pull` | Add a Matrix wrapper only for approved Matrix use; a separate local bridge is required for the pilot |
| `media_put`, `media_download`, `media_fetch`, `media_pull` | Existing file staging/retrieval patterns | Their current routes/targets are Matrix-specific; do not mistake them for laptop-local storage or execution |
| `agents-skills/media-film/SKILL.md` | On-disk state, retry wrapper, timeboxed chunks, ledger resume, queue back-pressure | Reuse the reliability patterns in a new audiobook skill; do not overload the film-specific skill |
| `media_list_voices` | Reference for predefined voice IDs | Reuse the scaffold's proposed local catalog as a starting point and review real laptop previews; Matrix voice samples are not the pilot's narration engine |

There is currently no audiobook tool deployed in `mcp_media`, no deployed
laptop-local audiobook executor, and no audiobook history/status skill. The
repository now includes a **loopback-only, non-deployed worker scaffold** at
`media-pipeline/audiobook_laptop.py` with provider/style planning, a proposed
voice/style catalog, short-preview rendering through an optional local command,
WAV QC, and executor health detection; see `docs/audiobook_laptop_scaffold.md`.
It has no built-in model and does not replace the required bridge/provider
adapter. Its synthetic test previews are not a deployed Dylan laptop preview.
The existing `media_list_jobs` ledger describes Matrix jobs, not books processed
on a laptop.

## 4. Required Thor MCP tooling for the laptop pilot

### 4.1 Add a laptop-local audiobook bridge

Add a small authenticated bridge, proposed as `mcp_audiobooks` (the name is a
proposal, not an existing tool), between Thor MCP chat and the laptop worker.
The bridge may run on Thor with an authenticated connection to the laptop, or on
the laptop behind the existing approved gateway. The loopback scaffold in
`docs/audiobook_laptop_scaffold.md` is the starting contract, not a deployed
bridge. It must not expose Matrix port 8189 or write to NAS/source collections.

The laptop worker should expose an async job contract compatible with the Matrix
reference where practical (`/audiobook`, `/jobs/{id}`, local manifest/history,
and local artifact retrieval). The bridge translates uploaded files into that
contract. If the worker uses a different API, keep the translation inside the
bridge rather than putting laptop-specific paths in skill prompts.

Proposed MCP tools (all asynchronous submits must return immediately with a
book/job ID):

| Proposed tool | Required behavior |
|---|---|
| `audiobook_submit` | Accept an authorized book through the authenticated intake channel plus `voice`, `style_prompt`, `max_chars=6000`, `retries=2`, `ocr=true`; return `{book_id, status:"queued"}`. Record source hash/provenance and a stable `client` tag. |
| `audiobook_status` | Return `queued`/`running`/`done`/`error`/`timeout`, chapter progress, current error, and result paths when done. Poll with bounded waits; never resubmit on a transport timeout. |
| `audiobook_history` | List the laptop's books and local outputs, with status, voice/style IDs, source hash, manifest path, M4B path, and timestamps. This is local history, not the Matrix ledger. |
| `audiobook_resume` | Resume a terminal/interrupted book from its durable manifest; validate existing chapter audio with `ffprobe` and regenerate only missing/corrupt units. |
| `audiobook_preview` | Generate a short local narration preview for a predefined voice/style choice and return it for user review before a full-book render. The scaffold has a local HTTP equivalent, but the authenticated MCP tool/deployment remains required. |
| `audiobook_fetch` | Retrieve a local M4B, manifest, or preview through an authenticated local-artifact route; confine paths to the approved laptop output/staging roots. |

The intake route must be laptop-local and authenticated. **Do not reuse the
existing public `https://siri.choukalos.com/media/pipeline/upload` route for this
pilot**: that route uploads to Matrix. Likewise, `media_pull` signed URLs are a
Matrix retrieval mechanism, not a substitute for local M4B history/retrieval.

### 4.2 Optional Matrix reference wrapper (separate approval required)

If Chuck later approves Matrix processing, add the thin wrapper to the existing
`mcp_media` rather than creating a second Matrix protocol:

| Proposed tool | Pipeline endpoint | Notes |
|---|---|---|
| `media_audiobook` | `POST /audiobook` (JSON) | `source`, `voice="default"`, `style_prompt`, `max_chars`, `retries`, `ocr`, optional `resume_job_id`, `client`, `non_blocking` |
| `media_audiobook_upload` | `POST /audiobook` or `/audiobook/upload` (multipart) | Stage through the approved file-intake path; preserve the 500 MB cap and return clean 400/413 errors |

Reuse `media_job_result(job_id, wait_seconds<=25)` and
`media_list_jobs(flow="audiobook", client=...)` for polling/recovery. Resume can
be a field on `media_audiobook`; a separate resume endpoint is unnecessary.

Required client/server updates for that wrapper:

1. Add `audiobook()` and `audiobook_upload()` methods to
   `mcp/servers/media/media_pipeline_client.py`, including `user`/`client`
   identity forwarding and `non_blocking` behavior.
2. Update `_resolve_path()`, `finalize_job()`, and submit/done logging to recognize
   `audiobook`/`m4b`; do not let an audiobook job fall through as an unknown
   result. Preserve `manifest`, `chapters`, `chapter_markers`, `duration_s`,
   `resumed_chapters`, `cover_embedded`, and optional `local_output` in the MCP
   result instead of discarding them.
3. Make multipart upload streaming/bounded-memory if practical. The current
   generic multipart helper reads the whole file into memory; full books can be
   large. Keep the server-side upload cap and avoid a long blocking MCP call by
   using `non_blocking=true`.
4. Update FastMCP instructions and `mcp/servers/media/README.md`; add focused
   client tests for JSON/multipart payloads, resume, non-blocking polling,
   audiobook result shape, and clean HTTP errors.

This optional wrapper must be labelled **Matrix reference**, not presented as
the laptop-local pilot.

## 5. Required Thor skill update

Add a new pi-native skill at
`agents-skills/media-audiobook/SKILL.md` (name and directory must match). A new
skill is preferable to expanding `media-film`: audiobook ingestion, voice/style
preview, local batching, and M4B QC are a distinct workflow. Register and enable
it with `scripts/skill-hub-register.sh`; adding the directory alone does not make
it visible to clients.

Suggested frontmatter description (quote it to keep strict YAML valid):

> Convert authorized DRM-free EPUB, MOBI, PDF, TXT, and Markdown books into local
> chaptered M4B audiobooks with predefined voices, narration-style previews,
> durable resume, and local output history through the laptop audiobook MCP bridge.

The skill workflow should be:

1. **Intake and provenance** — confirm authorization/DRM status and format;
   stage the book through the local authenticated intake channel; record source
   path, SHA-256, title/author/language, and client tag. Never modify the source.
2. **Voice/style preview** — select from the reviewed predefined catalog, provide
   the style text explicitly, and generate/review a short preview before committing
   to a full book. State the provider's actual style capability; XTTS style text
   is not a native XTTS control.
3. **Submit with durable state** — use `audiobook_submit` with a stable client tag
   such as `audiobook/<book_id>`. Write the state file immediately after every
   submit and completion. Enforce the approved laptop policy of one active book
   and at most two queued; do not inherit Matrix's queue depth.
4. **Poll and back off** — use bounded polls (20–25 seconds where the gateway
   requires it), retry transport calls, and honor queue-full responses by stopping
   submissions and polling. A timeout means re-poll/recover, not duplicate submit.
5. **Resume** — on restart, read the state and local manifest/ledger, re-poll known
   IDs, adopt recoverable jobs, and validate chapter audio with `ffprobe`. Resume
   only missing/corrupt chapters; retain successful units and never blindly restart
   the book.
6. **Finalize and QC** — verify one local M4B with `ffprobe`: positive duration,
   AAC/audio stream, expected chapter count, metadata, and cover where available.
   Review a narration preview and record voice/style/settings in the manifest and
   local history. Keep working/final outputs under `/home/chuck/workspace`.
7. **Fail cleanly** — after the bounded chapter retries (default two), report the
   failed book for review and leave no apparently complete M4B. Do not publish to
   NAS or expose the book/API publicly.

The state should include at least `book_id`, source path/hash, voice/style/prompt,
`max_chars`, `retries`, `ocr`, job/status, per-chapter status, manifest path, and
local output/history paths. Reuse the `media-film` reliability rules R1–R5 (disk
state, retry wrapper, bounded chunks, adopt-or-resubmit resume, queue
back-pressure), but use the local book manifest and local queue semantics.

## 6. Verification and rollout checklist for Thor

1. Pull current `homelab-ai-harness` main; implement only the approved bridge or
   Matrix wrapper, update its README/tool schemas, and add focused tests.
2. Rebuild/restart only the approved MCP service. Check the deployed tool list and
   schemas, including `non_blocking`, identity tags, resume, and result fields.
3. Exercise an authorized synthetic short book through the complete local path:
   intake → preview → submit → poll → local M4B → history/fetch. Test MOBI, single
   EPUB, per-book EPUB folder, text PDF, and scanned PDF separately; install and
   verify local OCR dependencies rather than assuming support.
4. Kill/restart the local worker mid-book and verify manifest/chapter resume without
   duplicate narration. Verify the 1-running + 2-queued policy and clean failed-book
   behavior.
5. Assert the pilot makes no Matrix TTS/book-text request, no source/NAS writes,
   and no public Matrix 8189 exposure. Verify local output remains under the
   approved workspace pickup area.
6. Register/enable `media-audiobook`, run its trigger evaluation and a real pi
   session, and record the verification in the harness/homelab documentation.

## 7. Deferred items

- Multiple speakers and per-chapter speaker assignment.
- Reference-audio upload, custom voice cloning, and cloud TTS.
- Reviewed voice/style catalog and provider-specific style application until the
  local previews are evaluated. The scaffold's native-style plan is not proof of
  application, and its provider adapter/Thor bridge remain deployment work.
- NAS-specific audiobook collection/publishing and any general media/KB work.
- Public exposure of Matrix port 8189 or any change to the existing trust boundary.

## 8. References

- Matrix implementation contract: `docs/audiobook_pipeline.md`
- Matrix API/job conventions: `docs/matrix_media_pipeline_api.md`
- Requirements and local-pilot policy: `media_enhancement_todo.md`
- Thor MCP source of truth: `mcp/servers/media/` in `homelab-ai-harness`
- Reliability skill pattern: `agents-skills/media-film/SKILL.md`
- Skill authoring/registration: `agents-skills/skill-authoring/`
