# Laptop audiobook executor scaffold — superseded historical note

**Status:** superseded; not deployed and not part of the current audiobook pilot.
**Current architecture:** `docs/audiobook_pipeline.md` and
`docs/matrix_thor_contract.md` describe **laptop upload → Thor MCP → Matrix
`POST /audiobook` → M4B returned to the laptop**. Thor-side integration is
maintained separately.

The earlier design in `media-pipeline/audiobook_laptop.py` proposed a
loopback-only laptop worker with a local command renderer, provider/style
planning, and short WAV previews. That approach is no longer the target. Do not
deploy it, connect Thor to it, or treat its synthetic tests as evidence of a
real laptop TTS preview.

## Why it is no longer the pilot

- The laptop does not need a TTS provider, model cache, worker, local bridge, or
  audiobook application. It only uploads the authorized book and downloads the
  resulting M4B.
- Matrix already implements book ingestion, XTTS narration, chapter manifests,
  resume, and chaptered M4B creation through `/audiobook` and `/audiobook/upload`.
- Thor should reuse the existing Matrix job, upload, polling, ledger, fetch, and
  signed-pull mechanisms. Any missing audiobook wrapper or skill should be a thin
  integration change, not a second rendering system.
- There is no current Matrix `/audiobook/preview` route. Voice previews must use
  the existing Matrix `/tts` path where suitable, or a separately approved
  Matrix/Thor extension. XTTS-v2 style text is metadata only, not an audibly
  applied style.
- Real book text must not be sent to Matrix for TTS until Chuck separately
  approves that processing. Matrix port 8189 remains LAN-only, and source/NAS
  collections remain read-only.

The scaffold code and its historical tests remain in the repository for reference
only. See `docs/audiobook_pipeline.md` and the separate Thor-side integration
for the current contract and verification checklist.
