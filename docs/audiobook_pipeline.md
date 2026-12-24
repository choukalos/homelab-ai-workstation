# Matrix Audiobook Pipeline

**Status:** implemented on Matrix and covered by synthetic checks. Real-book
processing, deployed laptop/Thor integration, and multi-chapter live resume are
not yet validated. This page distinguishes implemented behavior from remaining
approval-gated validation; see `media_enhancement_todo.md`.

## Flow and trust boundary

The intended flow is:

```
authorized book on laptop
  → Thor MCP / authenticated chat
  → Matrix media API (LAN only)
  → OCR when needed → XTTS-v2 chapter narration
  → resumable chapter files → M4B + manifest + cover
  → signed download through Thor
```

The laptop does **not** run a TTS provider or worker and does not connect
directly to Matrix. Matrix media APIs remain LAN-only. Thor provides the
authenticated gateway and signed-download path for off-LAN use.

Use only DRM-free books you are authorized to process. The pipeline has no
DRM-removal path. Chuck must separately approve sending real book text to
Matrix. Source collections are read-only; canonical creative projects belong
in the existing NAS creative store.

## Input support

| Input | Handling |
|---|---|
| DRM-free EPUB file | Extracted with the EPUB parser; reading order and chapters are preserved. |
| EPUB folder | The matching extracted-book folder is accepted for local validation. |
| MOBI | Converted through the existing Kindle-unpack path; unsupported/DRM inputs fail cleanly. |
| Text PDF | Pages are read in order and chapter metadata is inferred where possible. |
| Scanned PDF | OCR is requested before narration; recognition quality depends on the source scan. |
| TXT / MD | Plain text is chaptered using explicit markers or a deterministic fallback. |

The input service checks the book and returns a job ID. Chapter narration and
M4B assembly use the existing Matrix media-job store, so interruption and resume
are based on durable chapter artifacts rather than in-memory state.

## Main API examples

Start a book job with multipart input and job options:

```bash
curl -sS -X POST 'http://192.168.4.54:8189/audiobook/books' \
  -F 'book=@/path/to/authorized-book.epub' \
  -F 'voice_id=bm|en' \
  -F 'language=en' \
  | jq .
```

Check job state and chapter artifacts:

```bash
curl -sS 'http://192.168.4.54:8189/audiobook/jobs/<job-id>' | jq .
curl -sS 'http://192.168.4.54:8189/audiobook/jobs/<job-id>/chapters' | jq .
```

The implementation also exposes the existing media job status/resume and
signed-download routes used by the pipeline. Do not expose these routes publicly
or substitute a direct Matrix URL for the Thor gateway in an off-LAN client.

## Narration and voice behavior

- XTTS-v2 is the current Matrix narration provider.
- Predefined voice IDs are supported and should be reviewed with short previews.
- XTTS-v2 does not expose a native text style-prompt parameter. A requested
  style is stored as job metadata with `applied: false`; it is not sent as an
  unintended spoken instruction and is not represented as an applied effect.
- A native-style provider would require a separately approved adapter, security
  review, and listening review. It is not silently substituted here.

## Output and resume contract

Each book job produces:

- chapter audio files and a durable manifest;
- chapter/order metadata and cover handling where available;
- a final M4B only after required chapters are present and valid;
- resumable state that reuses valid chapters and regenerates missing or corrupt
  chapters with bounded retries.

Validate downloaded output with `ffprobe` (duration, streams, and chapter count)
and inspect metadata/cover and preview behavior. A job status of “complete” is
not a substitute for checking the returned artifact.

## Verification evidence

The 2026-12-23 implementation pass recorded focused audiobook tests and
synthetic smoke/resume checks, including a synthetic scanned-PDF OCR check. The
Matrix flow was implemented without creating a laptop queue/worker or exposing
Matrix port 8189. Historical laptop scaffold files are not evidence of a deployed
laptop round-trip. The pre-cleanup implementation notes are retained in
`archive/audiobook_pipeline.pre-cleanup-2026-12-24.md`.

The following remain unverified and are intentionally not marked complete:

- authorized real-book ingestion and content handling;
- the complete laptop → Thor → Matrix → returned-M4B path;
- live synthetic three-chapter interruption/resume;
- predefined-voice catalog and truthful style-preview review;
- deployed Thor cutover and end-to-end failure-path checks.

## Security and operational limits

- Real-book content, cloud TTS, new providers, and further media renders require
  Chuck's separate approval.
- No public exposure, NAS permission changes, or source-collection mutation is
  authorized by this document.
- Keep OCR output and book text out of logs and public artifacts. Use Thor's
  authenticated access and signed downloads for remote consumers.
- See `docs/matrix_thor_contract.md` for the gateway contract and
  `docs/matrix_media_pipeline_api.md` for the shared media-job conventions.
