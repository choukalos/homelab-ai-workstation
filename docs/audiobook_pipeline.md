# Book-to-audiobook pipeline

**Status:** additive Matrix media-pipeline flow, implemented 2026-12-22.
**Related:** `docs/matrix_media_pipeline_api.md`,
`docs/audiobook_laptop_scaffold.md`, and `docs/thor_audiobook_handoff.md`; the
laptop-local/Thor deployment remains separate from this Matrix reference flow.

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
kill behavior, and 14-day job-artifact retention are unchanged. In particular,
this Matrix flow does **not** silently adopt the laptop pilot's proposed 1-running
+ 2-queued policy; that policy belongs to the local-worker deployment.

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
silent empty narration. Install `pypdf` (included in `requirements.txt`) for PDF
text extraction. For scanned PDFs, install `tesseract`; `pdftoppm` is additionally
needed when pypdf cannot extract page images directly. EPUB member count,
per-member size, and actual total expanded-size limits are enforced to prevent
archive expansion from exhausting the pipeline container. Book input is capped
at 500 MiB, narration at 5,000,000 characters and 10,000 chapters, PDFs at 5,000
pages, and book-tool captured output at 16 MiB; excessive input fails cleanly.

By default the M4B and all working files are under the job's `media_jobs/<id>/`
directory, so the existing `/files`, `/dl_token`, history, and retention conventions
apply. An operator may set `AUDIOBOOK_OUTPUT_DIR` to a separate local pickup
directory; the flow copies the final M4B there atomically and returns
`local_output`. It never syncs or publishes to a NAS and rejects source collections
and known NAS/public-media roots. A failed pickup preserves any previous good M4B.
`/home/chuck/workspace/audio-books` is the default read-only source collection;
`AUDIOBOOK_SOURCE_ROOT` can designate another read-only source directory for
folder-based intake. Otherwise sources must be under `media_jobs`, the ComfyUI run
directory, or basedir. Resume manifests, chapter paths, covers, and writable job
directories are confined to their approved roots, all symlinks in reused
source/work trees are rejected, and a failed render preserves any previous good
M4B. JSON/multipart request bodies (including chunked uploads) are bounded
before routing; uploads and generated outputs use randomized partial files and
atomic replacement. Short previews have bounded WAV/output handling, and a
failed preview replacement preserves the previous good WAV where possible.

The running `media_pipeline` container must be rebuilt/restarted after these
code changes. If `AUDIOBOOK_SOURCE_ROOT` or `AUDIOBOOK_OUTPUT_DIR` is outside
the existing run/basedir bind mounts, add the appropriate host bind mount to
the `media-pipeline` service (source root read-only, output root writable);
otherwise the job will fail cleanly because that path is not visible. No
workspace or NAS mount is enabled by this change.

## API examples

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

## Laptop short-preview scaffold

The laptop scaffold in `docs/audiobook_laptop_scaffold.md` adds a proposed
voice/style catalog and `POST /audiobook/preview`. A preview accepts at most 280
characters, uses a predefined voice/style (or explicitly unreviewed style text),
runs only through the configured local renderer, and writes `preview.wav` plus a
serialized `manifest.json`. It does not invoke the Matrix audiobook flow or start
a full-book render.

The preview manifest records provider/executor location, voice and style IDs,
requested style, exact provider input, source hash, execution state, output, and
QC. XTTS-v2 preview input has no style field and `style_application.applied` is
false. Automated QC requires a non-silent mono 24 kHz 16-bit PCM WAV; listening
review remains pending. With no local renderer configured, the endpoint returns
503 and the scaffold does not claim an available preview. The command-renderer
hook and synthetic WAV tests are scaffolding, not a deployed Dylan laptop voice
provider or Thor tool.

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
this flow. The Matrix implementation is not a claim that books are sent to Matrix
for the laptop-local pilot. That deployment must keep TTS local to the laptop and
use the separate [laptop scaffold](audiobook_laptop_scaffold.md) and Thor handoff;
no public exposure of port 8189 is introduced.

## Verification

From `media-pipeline/`:

```bash
python3 -m unittest test_audiobooks.py test_audiobook_laptop.py test_audiobook_preview.py -v
python -m pytest test_audiobooks.py test_audiobook_laptop.py test_audiobook_preview.py \
  test_audiobook_flow.py test_t1_t4.py test_extract_frame_validation.py -q
```

The server tests mock TTS/ffprobe for deterministic unit coverage. The implementation
was also exercised with a synthetic EPUB and generated WAV narration using the real
ComfyUI ffmpeg/ffprobe: two chapters produced two M4B markers and AAC audio, and a
second smoke job verified an embedded JPEG cover. Additional read-only fixture
checks parsed both supplied EPUB forms and the MOBI book, and verified text-PDF
ingestion plus clean scanned-PDF errors when OCR is unavailable. No live XTTS
full-book render or laptop/Thor deployment is claimed here. The laptop scaffold
has deterministic loopback HTTP/detection/preview tests using synthetic WAV
renderers, but no deployed provider adapter or real laptop voice preview; see
`docs/audiobook_laptop_scaffold.md` for the remaining work.

Deterministic verification for the hardening cycle: `124 passed` plus `18`
subtests across the audiobook, flow, preview, laptop, and legacy suites. This is unit/
synthetic coverage, not a live XTTS or laptop deployment claim.
