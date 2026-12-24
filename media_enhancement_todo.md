# Media enhancement — remaining validation

**Updated:** 2026-12-24

**Status:** Matrix audiobook ingestion/OCR and continuity orchestration are
implemented and have synthetic evidence. Real-book processing, further GPU
renders, and Thor deployment changes remain separately approval-gated. Completed
implementation tasks and superseded phase plans are not repeated here.

## Current capabilities

- **Audiobook:** Matrix accepts authorized DRM-free EPUB/folder, MOBI, PDF,
  TXT, and MD inputs, narrates with XTTS-v2, and writes a chaptered M4B with a
  durable manifest and resumable chapter state. Synthetic one-chapter
  smoke/resume jobs and a synthetic scanned-PDF OCR check passed. No authorized
  real-book or deployed laptop round-trip is claimed.
- **Voice/style boundary:** predefined voices are supported. XTTS-v2 does not
  expose a native text style-prompt parameter; requested style text is stored
  as metadata with `applied: false`, never as spoken style instructions.
- **Continuity:** Matrix has versioned window manifests, frame handoff,
  continuity prompts, per-window resume, assembly, and QC artifacts. The
  2026-12-24 single continuous 161-frame Wan-fast sample passed technical QC
  and received owner acceptance for that synthetic QA round. The earlier
  two-window seam failed visual review. No 45-second continuity sample is
  claimed.
- **Thor boundary:** the target flow is laptop → Thor MCP/chat → Matrix →
  returned M4B or media artifact. The laptop does not run a TTS provider,
  worker, or direct Matrix connection. Thor audiobook tool exposure and the
  continuity wrapper still need live verification after the authorized
  cutover; no deployed Thor round-trip is claimed.

## Active validation checklist

### Audiobook

- [ ] After Chuck approves real-book processing, validate authorized MOBI,
      single-file EPUB, per-book-folder EPUB, text-PDF, and scanned-PDF/OCR
      inputs. Verify reading order, chapter titles, audio, metadata, cover,
      manifest, and clean failures for unsupported/DRM inputs.
- [ ] Run the live synthetic three-chapter interruption/resume test in the
      Matrix environment. Verify that valid chapters are reused, missing or
      corrupt chapters are regenerated, retries are bounded, and no duplicate
      narration or premature final M4B is produced.
- [ ] Build and review a small predefined-voice catalog using short Matrix TTS
      previews. Record voice ID, language, requested style, and observed
      quality. Keep XTTS style requests explicitly unsupported/`applied:
      false`; any native-style provider requires a separate approved adapter
      and listening review.
- [ ] Verify the complete laptop → Thor → Matrix → returned-M4B path, including
      upload/status/download, preview behavior, and `ffprobe` validation after
      download. Do not create a laptop queue/worker or expose Matrix port 8189.

### Continuity and video QA

- [ ] With separate render approval, run multi-window and longer-form samples.
      Verify duration, fps, resolution, frame count, and every continuation
      seam with `ffprobe`, extracted frames, and visual review for cuts, fades,
      identity drift, motion discontinuity, object pops, and audio sync.
- [ ] Compare windowed output with simple last-frame chaining and the existing
      `wan14b_fast` + `/polish` baseline; include LTXV versus Wan-fast where
      the conditioning models permit. An explicit end-keyframe/FLF2V comparison
      needs an approved target end image.
- [ ] Verify the authorized Thor continuity wrapper and a Thor-driven run,
      including restart/resume and a failure path. Reconcile Matrix/Thor job
      IDs and artifacts without changing the existing trust boundary.

## Security and storage boundaries

- Use only books you are authorized to process; there is no DRM-removal path.
  Chuck must separately approve sending real book text to Matrix.
- Further GPU renders, model changes, cloud TTS, NAS permission changes, and
  public exposure require separate approval. Source collections remain
  read-only; canonical creative projects use the existing NAS creative store.
- Matrix media APIs remain LAN-only. Off-LAN clients use Thor's authenticated
  gateway and signed-download mechanisms, not direct Matrix access.

## Evidence and historical references

- `docs/audiobook_pipeline.md` — current API, deployment, and validation limits.
- `docs/matrix_video_continuity_qa_2026-12-23.md` — earlier technical QA.
- `docs/matrix_video_continuity_motion_qa_2026-12-24.md` — motion/seam review
  and the owner disposition for the single synthetic render.
- `docs/matrix_media_pipeline_api.md` and `docs/matrix_thor_contract.md` —
  current service and integration contracts.

The old Reddit/Tela/H3 research, completed planner implementation, and retired
phase checklists are historical. They are retained in
`docs/archive/media_enhancement_todo.pre-cleanup-2026-12-24.md`; they do not
authorize new renders or imply that a longer-form sample has passed.
