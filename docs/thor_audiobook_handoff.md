# Thor transfer/handoff — Matrix book-to-audiobook MCP integration

> Created: 2026-12-22 · Updated: 2026-12-23
> Status: **HANDOFF ONLY — no Thor, Matrix, or laptop changes deployed by this document**
> For: Thor (`mcp_media`/MCP gateway and the pi-native skills library)
> Matrix contract: `docs/audiobook_pipeline.md` and `docs/matrix_media_pipeline_api.md`
> Live read-only check: 2026-12-23 — generic `mcp_media` tools are present; no audiobook-named tools are listed

## 1. Purpose and target architecture

Matrix media-pipeline commit `bb3dc94` added `POST /audiobook` and
`POST /audiobook/upload`, with asynchronous jobs, EPUB/folder/MOBI/PDF/TXT
ingestion, chapter manifests, XTTS narration, resume, and chaptered M4B output.
The intended user flow is now:

```text
son's laptop
  → upload authorized book through the existing Thor-facing chat/intake path
  → Thor MCP wrapper or existing generic media tools
  → Matrix /audiobook job (ingestion + XTTS + M4B)
  → Thor job status/result
  → M4B fetched or signed-downloaded back to the laptop
```

**Matrix executes the audiobook pipeline. Thor integrates and exposes it. The
laptop is only an upload/download client.** Do not create a laptop TTS provider,
worker, local bridge, or separate laptop application for this flow.

The authoritative Thor MCP implementation is
`/home/chuck/workspace/homelab-ai-harness/mcp/servers/media/` (`server.py`,
`media_pipeline_client.py`, and `README.md`), not the pointer snapshot in
`media-mcp-client/`. The pi-native skill library is under
`/home/chuck/workspace/homelab-ai-harness/agents-skills/`.

This is an integration handoff, not approval to deploy. Sending real book text
to Matrix for TTS requires Chuck's separate approval. The harness checkout has
pre-existing dirty files; preserve them and do not clean unrelated work.

## 2. Non-negotiable constraints

- Accept only authorized, DRM-free books. There is no DRM-removal path.
- Keep source books and source media collections read-only. Do not write to NAS
  source collections or change their permissions.
- Matrix port **8189 remains LAN-only**. The laptop must not connect to it
  directly, and no new public Matrix endpoint is proposed.
- Use the existing Thor MCP/gateway, the existing authenticated
  `https://siri.choukalos.com/media/pipeline/upload` relay, and signed-download
  mechanisms for off-LAN upload/download. The upload relay is not a new Matrix
  endpoint; the laptop must never call port 8189 directly. Do not expose a new
  provider or laptop listener.
- Use predefined voices and reusable style text for the initial pilot. Multiple
  speakers, reference-audio upload/custom cloning, cloud TTS, and NAS publishing
  are deferred; cloud TTS requires separate approval.
- Preserve crash recovery: persist state after every submit, retry MCP calls,
  poll known job IDs rather than duplicating submissions, and resume valid
  Matrix chapters instead of restarting a whole book.
- XTTS-v2 has no native style-prompt parameter. Requested style text remains
  metadata with `style_application.applied: false`; never claim it was audibly
  applied without provider evidence and listening review.
- Matrix owns the job ledger and queue. Thor must not create a second rendering
  queue or a laptop-local batch queue.

## 3. What exists and what is missing

| Existing asset | Reuse | Current gap / required verification |
|---|---|---|
| Matrix `/audiobook` and `/audiobook/upload` | JSON source or multipart book; asynchronous job ID; `voice`, `style_prompt`, `provider`, `max_chars`, `retries`, `ocr`, and `resume_job_id` | Short synthetic TXT XTTS/M4B and one-chapter resume are observed; live synthetic scanned-PDF OCR passed after the 2026-12-23 deployment, while authorized real-book formats and multi-chapter resume remain unverified |
| Matrix `/upload`, `/jobs/{id}`, `/dl_token`, `/dl/{token}` | File staging, polling, and signed artifact retrieval | Use the existing chat staging path or authenticated Thor upload relay; do not give the laptop direct Matrix access |
| `mcp/servers/media/media_pipeline_client.py` | HTTP, multipart, polling, ledger, fetch, and pull helpers | No audiobook submit method was found in the inspected source; add only a thin method if needed |
| `mcp/servers/media/server.py` | FastMCP server, identity forwarding, `media_job_result`, `media_list_jobs`, `media_fetch`, and `media_pull` | Live gateway check found the generic tools but no `media_audiobook`/`media_audiobook_upload`; add a thin wrapper only after reviewing the unresolved `mcp_audiobooks` entry below |
| `media_put`, `media_fetch`, `media_pull` | Existing staging and artifact retrieval patterns | `media_put` reads Thor-local staging, not an arbitrary laptop path; use chat staging or the existing authenticated relay for laptop intake. `_resolve_path()` currently lacks `m4b`/`audiobook`, so `media_pull(job_id)` needs explicit support for audiobook results |
| `media_list_voices`, `media_text_to_speech` | Existing predefined voice and short voice-preview mechanisms | These do not provide native XTTS style prompts; there is no Matrix `/audiobook/preview` route in the current implementation |
| `agents-skills/media-film/SKILL.md` | On-disk state, retry wrapper, timeboxed chunks, ledger recovery, and queue back-pressure | Reuse the reliability patterns in a new `media-audiobook` skill if needed; do not overload the film-specific skill |

Live verification on 2026-12-23: the Thor LiteLLM `/mcp-rest/tools/list`
request succeeded. `mcp_media` reported 43 tools, including `media_put`,
`media_fetch`, `media_pull`, `media_job_result`, and `media_list_jobs`; no
`media_audiobook` or `media_audiobook_upload` tool was listed. The response also
contained `mcp_audiobooks` with `status: "internal"` and no listed tools. That
entry is **not evidence of a working audiobook integration**; investigate its
configuration/health before deciding whether it can be reused. Do not create a
second server merely to work around an unexplained internal entry.

The old `media-pipeline/audiobook_laptop.py` and
`docs/audiobook_laptop_scaffold.md` describe a **superseded laptop-local
scaffold**. They are not part of the target architecture and must not be used as
the pilot executor or as evidence of a deployed preview.

## 4. Required Thor integration if the live deployment lacks it

### 4.1 Verify before changing code

1. Use the 2026-12-23 live tool-list result above; re-check it immediately before
   implementation rather than inferring support from a git merge or local checkout.
2. Investigate the `mcp_audiobooks` `internal` entry and confirm whether any
   audiobook wrapper exists under another name before adding a new one.
3. Verify the existing laptop-to-Thor attachment path. `media_put` only accepts
   files under Thor's configured staging directory; it does not magically accept
   an arbitrary laptop file path. Prefer the chat attachment/staging path when
   available. If the client cannot use it, evaluate the existing authenticated
   Thor Caddy route `POST https://siri.choukalos.com/media/pipeline/upload`
   (`X-Api-Key`: Chuck's or Dylan's LiteLLM key). That route already relays to
   Matrix and is not a new public endpoint; do not create a laptop listener or
   give the laptop direct Matrix access.
4. If those pieces already work, reuse them and make no redundant wrapper.

### 4.2 Thin Matrix wrappers

If a wrapper is missing, add it to the existing `mcp_media` server rather than
creating a second protocol or bridge:

| Proposed tool | Matrix endpoint | Required inputs/behavior |
|---|---|---|
| `media_audiobook` | `POST /audiobook` (JSON) | `source`, `voice="default"`, optional `style_prompt`, `provider`, `max_chars`, `retries`, `ocr`, optional `resume_job_id`, `user`, `client`, and `non_blocking`; return a Matrix `job_id` immediately in non-blocking mode |
| `media_audiobook_upload` | `POST /audiobook/upload` (multipart; `/audiobook` also accepts multipart) | Optional only if the existing staging + JSON path is insufficient; preserve the upload cap and clean 400/413 errors |

Required implementation checks:

1. Add `audiobook()` and, only if used, `audiobook_upload()` methods to
   `media_pipeline_client.py`; forward `user`/`client` identity and preserve
   `non_blocking` behavior.
2. Reuse `media_job_result(job_id, wait_seconds<=25)` and
   `media_list_jobs(flow="audiobook", client=...)` for polling/recovery. Resume
   is a field on the audiobook submit; no separate resume endpoint is needed.
3. Preserve the complete done result: `audiobook`/`m4b`, `manifest`, `provider`,
   `style_application`, `chapters`, `chapter_markers`, `duration_s`,
   `resumed_chapters`, `cover_embedded`, and optional `local_output`.
4. Extend `_resolve_path()` to recognize `m4b` and `audiobook` when a job ID is
   passed to `media_pull`. Explicit host paths and `media_fetch` already provide
   a retrieval path; add tests rather than assuming job-ID resolution works.
5. If adding multipart upload, assess bounded-memory/streaming behavior. The
   current generic multipart helper reads the whole file into memory; do not
   claim large-book upload safety without a test or fix.
6. Update FastMCP instructions and `mcp/servers/media/README.md`, and add focused
   client/server tests for JSON, multipart (if used), resume, non-blocking
   polling, identity forwarding, result shape, HTTP errors, and M4B path
   resolution.

### 4.3 Preview and style contract

- Use the existing Matrix voice library and `/tts`/`media_text_to_speech` path for
  a short **voice** preview where suitable.
- There is currently no Matrix `/audiobook/preview` endpoint. If a dedicated
  audiobook preview is required, define it as a separately approved Matrix/Thor
  extension; do not deploy the old laptop preview scaffold.
- With XTTS-v2, return the requested style as metadata and explicitly report
  `applied: false`. A native-style claim requires a provider that actually
  supports and applies the parameter, plus listening review.

### 4.4 Return the M4B to the laptop

Use the existing Thor retrieval mechanisms:

- `media_fetch(host_path)` downloads an explicit Matrix artifact path to the Thor
  local media library for operator/client retrieval.
- `media_pull(path_or_job_id)` returns the existing signed public download URL
  for laptop pickup. The token is the credential; this does not expose Matrix
  port 8189 directly.

Verify the returned file on the laptop with `ffprobe`: positive duration, an
audio stream, expected chapter count/markers, metadata, and cover where
available. Do not publish the book to a website or NAS as part of this pilot.

## 5. Required Thor skill update if the skill is missing

Add a pi-native skill at
`agents-skills/media-audiobook/SKILL.md` only if the live integration needs it;
register and enable it with the existing skill-hub process. A new skill is
preferable to expanding `media-film` because ingestion, voice preview, Matrix
resume, and M4B delivery are a distinct workflow.

Suggested frontmatter description (quote it to keep strict YAML valid):

> Upload authorized DRM-free EPUB, MOBI, PDF, TXT, and Markdown books through
> Thor to the existing Matrix audiobook pipeline, select predefined voices,
> track asynchronous jobs, resume valid chapters, and return chaptered M4B
> files to the client.

The skill workflow should be:

1. **Intake and provenance** — confirm authorization/DRM status and format;
   stage through the verified Thor-facing intake path; record source path/hash,
   title/author/language, and a stable client tag. Never modify the source.
2. **Voice/style preview** — select a reviewed predefined voice and provide any
   style request explicitly. State the provider's actual style capability;
   XTTS style text is not a native XTTS control.
3. **Submit with durable state** — use the verified audiobook wrapper (or the
   existing upload + submit sequence) with `non_blocking=true` where supported.
   Write the state file immediately after every submit and completion. Start
   with one book at a time; do not inherit a laptop queue policy.
4. **Poll and back off** — use bounded polls (20–25 seconds where the gateway
   requires them), retry transport calls, and honor queue-full responses by
   stopping submissions and polling. A timeout means re-poll/recover, not
   duplicate submit.
5. **Resume** — on restart, read the state and Matrix ledger, re-poll known
   job IDs, adopt recoverable jobs, and use `resume_job_id` only after validating
   the source hash and narration settings. Retain successful chapters and
   regenerate only missing/corrupt units.
6. **Finalize and QC** — verify the Matrix result fields and the downloaded M4B
   with `ffprobe`; review the narration preview and record the actual style
   application. Return the M4B through `media_fetch` or `media_pull`.
7. **Fail cleanly** — after the bounded chapter retries (default two), report
   the failed book for review and leave no apparently complete M4B. Do not
   publish to NAS or expose the book/API publicly.

The state should include at least `job_id`, source path/hash, voice/style/prompt,
`max_chars`, `retries`, `ocr`, status, per-chapter status where available,
manifest path, and output/return paths. Reuse the `media-film` reliability rules
R1–R5 (disk state, retry wrapper, bounded chunks, adopt-or-resubmit resume, and
queue back-pressure), but use the Matrix book manifest and Matrix queue.

## 6. Verification and rollout checklist for Thor

1. Pull/inspect current `homelab-ai-harness` source without overwriting unrelated
   dirty files. The 2026-12-23 live tool-list check is recorded above; resolve
   the `mcp_audiobooks` internal entry and re-check the gateway before implementing
   any missing wrapper or skill.
2. Add only the approved thin integration, update README/tool schemas, and run
   focused tests for JSON/multipart payloads, resume, non-blocking polling,
   identity tags, result fields, errors, and M4B path resolution.
3. After Chuck approves real-book Matrix processing, exercise an authorized
   short book through the complete path: laptop upload → Thor → Matrix → poll →
   returned M4B → laptop `ffprobe`. Test MOBI, single-file EPUB, per-book EPUB
   folder, text PDF, and scanned PDF separately; verify OCR dependencies rather
   than assuming support.
4. Interrupt/restart a Matrix audiobook job mid-book and verify manifest/chapter
   resume without duplicate narration. Test a failed unit and a lost job ID;
   Thor must recover by job ID/ledger rather than resubmitting blindly.
5. Assert that no laptop TTS/worker/bridge is created, no source/NAS writes occur,
   Matrix port 8189 remains LAN-only, and no new public endpoint is introduced.
6. If a skill is added, register/enable it, run its trigger evaluation and a real
   pi session, and record evidence in the harness/homelab documentation. Run the
   required security review before any deployment or push.

## 7. Deferred items

- Multiple speakers and per-chapter speaker assignment.
- Reference-audio upload, custom voice cloning, and cloud TTS.
- Audible narration-style control until a provider with verified native support
  is selected and listening-reviewed.
- A dedicated Matrix audiobook preview route until separately designed/approved.
- NAS-specific audiobook collection/publishing and any general media/KB work.
- Public exposure of Matrix port 8189 or any change to the existing trust boundary.

## 8. References

- Matrix implementation contract: `docs/audiobook_pipeline.md`
- Matrix API/job conventions: `docs/matrix_media_pipeline_api.md`
- Existing Thor public upload/relay contract:
  `/home/chuck/workspace/homelab-ai-harness/docs/thor_public_access_model.md`
- Requirements and phased plan: `media_enhancement_todo.md`
- Superseded laptop scaffold (historical only): `docs/audiobook_laptop_scaffold.md`
- Thor MCP source of truth: `mcp/servers/media/` in `homelab-ai-harness`
- Reliability skill pattern: `agents-skills/media-film/SKILL.md`
- Skill authoring/registration: `agents-skills/skill-authoring/`
