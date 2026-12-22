# Laptop audiobook executor scaffold

**Status:** non-deployed scaffold with an optional local command renderer; no laptop voice provider or Thor bridge is deployed.
**Related:** `docs/audiobook_pipeline.md`, `docs/thor_audiobook_handoff.md`.

The laptop pilot must keep narration on Dylan's laptop. The repository therefore
contains a small, stdlib-only worker/bridge foundation in
`media-pipeline/audiobook_laptop.py`; it does not forward book text or narration
to Matrix. No laptop executor was present when this foundation was added.

## What the scaffold provides

- `GET /health` identifies the service as `audiobook-laptop-worker`, declares
  `tts_location: "laptop"`, and reports that it is a scaffold with no TTS run.
- `GET /audiobook/providers` exposes provider style capabilities.
- `GET /audiobook/catalog` exposes proposed predefined voice and style entries,
  including each style's provider capability and `applied: false` metadata.
- `POST /audiobook/narration-plan` validates a short text/style request and
  returns the exact provider input plan. It does **not** synthesize audio.
- `POST /audiobook/preview` renders one short WAV through an injected local
  renderer, writes a preview `manifest.json`, and gates the final WAV on
  automated mono/24 kHz/16-bit/non-silent QC. With no renderer configured it
  returns HTTP 503 rather than claiming a preview is available.
- `detect_laptop_executor()` / `python3 audiobook_laptop.py --detect` detect an
  explicitly configured executor by its health response. With no
  `AUDIOBOOK_EXECUTOR_URL`, the result is `not_configured`; it does not pretend
  that a worker is running. An unhealthy configured endpoint is `unavailable`,
  never an automatic fallback to another TTS service.

The listener defaults to `127.0.0.1:8197` and refuses non-loopback binds. It is
intentionally not an authenticated public API. A Thor connection requires an
approved authenticated gateway/proxy or a separately reviewed laptop-LAN
deployment; do not expose it publicly or use Matrix port 8189.

## Run and detect (local only)

From `media-pipeline/`:

```bash
python3 audiobook_laptop.py --serve
# In another local shell:
curl -s http://127.0.0.1:8197/health
curl -s http://127.0.0.1:8197/audiobook/providers
curl -s http://127.0.0.1:8197/audiobook/catalog
curl -s http://127.0.0.1:8197/audiobook/narration-plan \
  -H 'content-type: application/json' \
  -d '{"provider":"xtts-v2","style_prompt":"Warm narration",
       "text":"A short synthetic sentence."}'
```

A preview request uses a catalog voice/style and at most 280 characters:

```bash
curl -s http://127.0.0.1:8197/audiobook/preview \
  -H 'content-type: application/json' \
  -d '{"voice":"default","style":"warm_measured",
       "text":"A short synthetic sentence."}'
```

The scaffold has no built-in model. To use its command-renderer hook, set
`AUDIOBOOK_LAPTOP_PREVIEW_COMMAND` to an operator-provided **local** argument
template containing `{out}` (and optionally `{text}`, `{voice}`, `{language}`,
`{provider}`, `{style_prompt}`, and `{style_parameter}`). The command runs without
a shell. It must write a non-empty mono 24 kHz 16-bit PCM WAV to `{out}`.
`AUDIOBOOK_PREVIEW_DIR` selects the local output root (default
`/home/chuck/workspace/audiobook-previews`); known NAS mount roots are rejected.
XTTS-v2 style placeholders are empty;
requested style text is never sent as an XTTS style argument.

For an existing executor, set `AUDIOBOOK_EXECUTOR_URL` to its approved
loopback/private-LAN HTTP(S) endpoint and run `--detect`. The health response
must identify the audiobook laptop service and `tts_location: "laptop"`.
Matrix hostnames, the Matrix address, and port 8189 are rejected. DNS hostnames
must resolve entirely to loopback/private-LAN addresses; unresolved or public
endpoints are unavailable rather than silently falling back to another service.

## Provider/style contract

The manifest and plan use `provider` plus `style_application` metadata. The
built-in `xtts-v2` capability has `supports_style_prompt: false` and no style
parameter. For XTTS-v2:

- `style_prompt` remains the requested style text for reproducibility;
- `style_application.status` is `unsupported` when style was requested;
- `style_application.applied` is `false` and `narration_input` is `text`;
- chapter `text/` and `prompts/` contain source narration, not the style
  instruction; and
- the narration worker receives no `--style-prompt` argument.

A declared native-style capability is different: `narration_plan()` keeps source
text separate and returns `style_prompt` plus the declared `style_parameter`.
Its status is `planned_native_parameter`, and `applied` remains false until an
executor confirms application after synthesis. A capability declaration alone
is never a claim that a style effect occurred.

Each preview manifest records the provider, executor location, voice/style IDs,
requested style, exact provider input, source-text hash, execution state, output,
QC result, and `manifest_path`. `provider_input.style_prompt` is null for XTTS-v2. Automated QC
checks the WAV container and signal; `review.listening_status` remains `pending`
because container checks do not establish narration quality. Failed QC leaves an
error manifest and no apparently complete `preview.wav`.

## Deployment remainder

This scaffold is not a deployed laptop executor. Before a real preview or book
render, the deployment must:

1. Add and test a laptop-local provider adapter using cached laptop models and
   voices. The Matrix container's XTTS paths are not a laptop adapter; do not
   send jobs to Matrix for the pilot.
2. Deploy the authenticated Thor/local bridge, bounded async job contract,
   local intake/artifact confinement, preview retrieval, and durable per-book
   state. The scaffold's preview endpoint is synchronous and is not book
   submission or a deployed MCP tool.
3. Keep the listener loopback-only unless an authenticated proxy or explicitly
   reviewed LAN boundary is deployed. Never publish Matrix port 8189 or change
   NAS/source permissions.
4. Review the proposed voice/style catalog with real laptop previews and complete
   listening QC. Record actual provider style application only from
   provider/executor evidence; automated WAV QC is not a substitute.

No deployment, real laptop TTS render, Thor change, or NAS operation is performed
by this scaffold. Tests use a synthetic local WAV renderer; they do not claim a
deployed Dylan laptop voice preview.
