# Book-to-audiobook pipeline — PRE-CLEANUP HISTORICAL SNAPSHOT

> **Not current operational guidance.** Retained only for history; see the
> current `docs/audiobook_pipeline.md`.

**Status:** additive Matrix media-pipeline flow, implemented 2026-12-22; OCR runtime/fallback changes were deployed and verified with a live synthetic scanned PDF on 2026-12-23; synthetic interrupted multi-chapter resume and retry hardening coverage was added on 2026-12-23 (test-only), while live Matrix multi-chapter validation, authorized real-book validation, and the Thor/laptop integration remain pending.
**Related:** `docs/matrix_media_pipeline_api.md` and
`docs/matrix_thor_contract.md`. The target flow is laptop upload → Thor MCP →
Matrix rendering → M4B returned to the laptop. Thor-side audiobook integration
is maintained separately; live gateway and end-to-end validation remain pending.
`docs/audiobook_laptop_scaffold.md` is retained only as a superseded historical
scaffold.

## Flow

`POST /audiobook` accepts either JSON or multipart form data and returns the usual
asynchronous job ID. The worker:

1. Extracts authorized, DRM-free book text in reading order and writes a durable
   `manifest.json` plus per-chapter `text/` and `prompts/` files.
2. Resolves the existing XTTS voice library (`/voices`) and narrates chapters
   through the existing `tts_worker.py` and VRAM-headroom guard.
3. Normalizes each chapter to mono 24 kHz WAV, validates it with ffprobe, and
   saves the manifest after every unit. A failed unit is retried up to twice by
   default; a failed book never gets a final M4B.
4. Concatenates the validated chapters with ffmpeg and writes one M4B with AAC
   audio, global title/author metadata, chapter markers, and an embedded cover
   when one is available. The final file is renamed into place only after
   ffprobe verifies its audio, duration, and chapter count.

The existing FIFO job queue, job identity fields, durable job ledger, queued-job
kill behavior, and 14-day job-artifact retention are unchanged. The Thor pilot
starts with one book at a time and uses this Matrix queue; it does not create a
separate laptop queue or rendering worker.

## Input and output

| Input | Support |
|---|---|
| Single-file EPUB | OPF/container parsing, spine order, metadata, cover, multi-XHTML books |
| Per-book folder containing an EPUB | The EPUB is read without modifying the folder; a sibling cover is used when the EPUB has none |
| MOBI | PalmDB/MOBI parsing with uncompressed and PalmDOC-compressed text; EXTH title/author and cover records where present |
| PDF | pypdf text extraction, with `pdftotext` fallback; scanned pages use local `tesseract` and pypdf images or `pdftoppm` |
| TXT / MD | UTF-8 text with bounded chapter segmentation |

DRM/encrypted EPUB, MOBI, and PDF inputs are rejected. There is no DRM-removal
path. Only use books you are authorized to process.

MOBI Huffman/CDIC compression and PDF OCR are format/tool dependent: unsupported
compression or a missing OCR executable produces a clean job error rather than a
silent empty narration. `pypdf` and Pillow are included in `requirements.txt`
for PDF text extraction and embedded-image decoding. The Dockerfile installs
Tesseract with English data and Poppler utilities (`pdftotext` and `pdftoppm`)
for text/OCR fallbacks. If `pypdf` cannot decode an embedded image, the OCR path
renders the page with `pdftoppm` before running Tesseract.

**Deployment status (2026-12-23):** the OCR changes were merged to `main` and
the live `media_pipeline` container was rebuilt/restarted with
`model-manager rebuild media-pipeline`. A live synthetic scanned-PDF check passed;
authorized real-book validation remains pending. EPUB member count,
per-member size, and actual total expanded-size limits are enforced to prevent
archive expansion from exhausting the pipeline container. Book input is capped
at 500 MiB, narration at 5,000,000 characters and 10,000 chapters, PDFs at 5,000
pages, and book-tool captured output at 16 MiB; excessive input fails cleanly.

By default the M4B and all working files are under the job's `media_jobs/<id>/`
directory, so the existing `/files`, `/dl_token`, history, and retention conventions
apply. For the Thor pilot, return that artifact through Thor's existing fetch or
signed-pull mechanism; the laptop does not connect to Matrix directly. An operator
may set `AUDIOBOOK_OUTPUT_DIR` to a separate local pickup directory; the flow copies
the final M4B there atomically and returns `local_output`. It never syncs or
publishes to a NAS and rejects source collections and known NAS/public-media
roots. A failed pickup preserves any previous good M4B.
`/home/chuck/workspace/audio-books` is the default read-only source collection;
`AUDIOBOOK_SOURCE_ROOT` can designate another read-only source directory for
folder-based intake. Otherwise sources must be under `media_jobs`, the ComfyUI run
directory, or basedir. Resume manifests, chapter paths, covers, and writable job
directories are confined to their approved roots, all symlinks in reused
source/work trees are rejected, and a failed render preserves any previous good
M4B. JSON/multipart request bodies (including chunked uploads) are bounded
before routing; uploads and generated outputs use randomized partial files and
atomic replacement.

The running `media_pipeline` container does not mount `/home/chuck/workspace`,
so local `Examples/` paths are not directly visible inside it. Stage authorized
fixtures through the existing upload path; a direct read-only source bind mount
would require separate deployment approval and must not modify source files.

Any future Matrix code changes require the normal reviewed rebuild/restart;
this documentation update does not perform one. If `AUDIOBOOK_SOURCE_ROOT` or
`AUDIOBOOK_OUTPUT_DIR` is outside the existing run/basedir bind mounts, add the
appropriate host bind mount to
the `media-pipeline` service (source root read-only, output root writable);
otherwise the job will fail cleanly because that path is not visible. No
workspace or NAS mount is enabled by this change.

## API examples

These are **LAN/operator examples only**. The son's laptop uses Thor's existing
chat attachment/staging path or authenticated Thor upload relay and receives the
M4B through Thor; it must not call Matrix port 8189 directly.

JSON source already staged in `media_jobs`:

```bash
curl -s http://matrix:8189/audiobook \
  -H 'content-type: application/json' \
  -d '{"source":"media_jobs/uploads/book.epub","voice":"narrator_f",
       "provider":"xtts-v2","style_prompt":"Warm, measured narration",
       "max_chars":6000}'
# {"job_id":"..."}
curl -s http://matrix:8189/jobs/<job_id>
```

Multipart upload (the same settings are form fields):

```bash
curl -s http://matrix:8189/audiobook \
  -F 'file=@book.epub' -F 'voice=default' \
  -F 'style_prompt=Warm, measured narration'
```

`/audiobook/upload` is an explicit multipart alias. `user` and `client` are
accepted like the other job flows. Optional settings are `provider`
(default `xtts-v2`), `max_chars` (20–100000, default 6000), `retries` (0–2,
default 2), and `ocr` (default true). Unknown providers are rejected rather than
being silently routed to a cloud or Matrix TTS service.

To resume a terminal audiobook job without repeating valid chapters:

```json
{"resume_job_id":"oldjobid123","voice":"default"}
```

The new job copies only the manifest, chapter text/prompts, chapter audio, TTS
intermediates, cover, and (when needed) the original uploaded source. It does not
copy a completed M4B or another job's ledger row. Manifest source/cover paths and
chapter IDs/text paths are validated before use. Source hash and narration
settings must match; otherwise ingestion fails instead of mixing versions.

A successful result includes:

```json
{
  "audiobook": "/.../media_jobs/<id>/audiobook.m4b",
  "m4b": "/.../media_jobs/<id>/audiobook.m4b",
  "manifest": "/.../media_jobs/<id>/manifest.json",
  "provider": "xtts-v2",
  "style_application": {"status": "not_requested", "applied": false},
  "chapters": 2,
  "chapter_markers": 2,
  "duration_s": 120.0,
  "resumed_chapters": 0,
  "cover_embedded": true,
  "local_output": null
}
```

## Historical laptop scaffold — not part of the target flow

`docs/audiobook_laptop_scaffold.md` and `media-pipeline/audiobook_laptop.py`
describe an earlier laptop-local experiment. That design is superseded: do not
deploy it as the Thor pilot, and do not use it as a laptop provider/worker/bridge.

There is currently **no Matrix `/audiobook/preview` route**. A short voice preview
can use the existing Matrix `/tts` path where suitable. Any dedicated audiobook
preview route requires separate design and approval. XTTS-v2 style text remains
requested metadata only; see the style boundary below.

## Voice, provider, and narration-style boundary

The manifest stores `voice`, `provider`, the requested `style_prompt`, and a
`style_application` record. New schema-2 chapter `prompts/<chapter>.txt` files
contain the source narration input; legacy prompt files are never used for
narration, so they cannot silently turn style instructions into spoken text.
Provider is part of resume identity, so changing providers
cannot reuse audio produced under different narration settings.

The book's language metadata is passed to XTTS (default `en` when absent); an
unsupported language fails the narration unit cleanly rather than silently
changing the book's text. **XTTS-v2 does not expose a native style-prompt parameter.**
When style text is requested, the manifest records `status: "unsupported"`,
`applied: false`, and `narration_input: "text"`. The Matrix worker narrates
`text/<chapter>.txt` and passes no style argument. Requested style text is kept
only as metadata, never represented as an applied XTTS effect.

For a provider that explicitly declares native style support, the shared plan
keeps source text separate and returns the declared `style_prompt` and
`style_parameter`. Its initial status is `planned_native_parameter`, with
`applied: false`; an executor must confirm application after synthesis. No such
unsupported claim is inferred from a capability declaration. The current Matrix
XTTS flow rejects a native-style provider until a provider-specific adapter is
available; it never invents an XTTS style argument.

Reference-audio upload, custom cloning, and multiple speakers are not added by
this flow. The intended deployment is Thor-mediated: the laptop uploads an
authorized book, Matrix performs ingestion/TTS/M4B creation, and Thor returns the
M4B to the laptop. Sending real book text to Matrix requires Chuck's separate
approval. No public exposure of port 8189 or direct laptop-to-Matrix connection
is introduced.

## Verification

From `media-pipeline/`:

```bash
python -m pytest test_audiobooks.py test_audiobook_flow.py \
  test_audiobook_preview.py test_audiobook_laptop.py -q
```

The server tests mock TTS/ffprobe for deterministic unit coverage. The implementation
was also exercised with a synthetic EPUB and generated WAV narration using the real
ComfyUI ffmpeg/ffprobe: two chapters produced two M4B markers and AAC audio, and a
second smoke job verified an embedded JPEG cover. Additional read-only fixture
checks parsed both supplied EPUB forms and the MOBI book, and verified text-PDF
ingestion plus clean scanned-PDF errors when OCR is unavailable.

The committed change includes a regression test for `pypdf` decode fallback.
The focused audiobook suites pass: **69 tests plus 18 subtests**, and the
additional flow/regression suites pass: **56 tests**. A separate
`media-pipeline:audiobook-ocr-check` image also passed the synthetic OCR check.
The change was merged to `main` as `ac04ff4` and deployed with
`model-manager rebuild media-pipeline`. The live container reports Tesseract
5.5.0, Poppler 25.03.0, Pillow 13.0.0, and pypdf 7.4.2; a synthetic scanned PDF
passed through the live `_extract_pdf()` with the expected OCR text. No real-book
or TTS job was used for that check.

Read-only checks of the live Matrix ledger on 2026-12-23 also found short
synthetic TXT XTTS jobs (`1068045917ed`, `466de4cccb26`, and `93d7c201292e`).
The pipeline logged `tts_worker.py: WROTE ...`; `ffprobe` confirmed mono 24 kHz
AAC audio and one chapter marker in each M4B. The `93d7c201292e` job used the
multipart `/audiobook/upload` route. The `ba1e326e68cf` resume job
reported `resumed_chapters: 1` and produced the same valid one-chapter M4B.
These are synthetic one-chapter smoke/resume checks, not real-book or
multi-chapter validation.

### Matrix follow-up — interrupted multi-chapter resume

- [x] Added `test_flow_resumes_only_missing_chapters_after_mid_book_failure`
  to `media-pipeline/test_audiobook_flow.py`. Its synthetic three-chapter EPUB
  and mocked TTS/ffmpeg/ffprobe verify selective chapter reuse, retry, and
  final chapter markers without duplicating narration.
- [x] Added synthetic missing/corrupt chapter-audio resume, transient retry
  success, and retry-exhaustion coverage. All four cases passed with mocked
  TTS/ffmpeg/ffprobe; no production fix was needed.
- [ ] **Matrix:** run the new regression test in the Matrix media-pipeline
  environment and record a live synthetic three-chapter interruption/resume
  result. This is a Matrix validation item, not a Thor dependency, and it does
  not require or authorize real-book processing.

The old laptop scaffold's synthetic tests are historical and are not evidence
for the Matrix-hosted flow. No real-book render or deployed Thor-to-laptop
audiobook pilot is claimed here. Remaining validation includes authorized real-book
MOBI/EPUB/folder/text-PDF/scanned-PDF tests, multi-chapter interruption/resume,
Thor wrapper/skill verification, and the complete laptop upload →
Thor → Matrix → returned-M4B path with `ffprobe`.
