# Basalt daily swap runbook

> **Status: MATRIX VERIFIED — 2026-12-21; Thor rebuild checklist updated.**
> Matrix is in `main` mode. The production primary on port 8000 is native
> Basalt v0.10.0 serving `nemochonk-95b-mxfp4` (Mistral 5 Nano /
> NemoChonk 95B-A7B Preview, MXFP4). The former qwen38 vLLM daily is retained
> as the rollback path. Thor-side persistence and post-rebuild checks are
> listed explicitly in step 5; a Thor rebuild is not claimed verified until
> those checks pass.

## 1. Current topology

| Item | Value |
|---|---|
| Matrix mode | `main` (`state/current_mode`) |
| Primary endpoint | `http://matrix:8000/v1` |
| Served model id | `nemochonk-95b-mxfp4` |
| Engine | Basalt v0.10.0, native process (not a Docker container) |
| Config | `basalt/configs/nemochonk-95b-daily.json` |
| Service | `basalt-daily.service` (systemd user unit) |
| Context / slots | 262144 tokens / `max-running: 4` |
| Rollback | qwen38 vLLM, served id `qwen38-27b`, mode `daily` |

GPU 1 services (Ollama, ComfyUI, and media-pipeline) are unchanged. Port 8000
is the stable client endpoint; the model identity behind it changed.

## 2. Authentication

Basalt requires `Authorization: Bearer $BASALT_API_KEY`. The key is stored in
`/home/chuck/homelab/.env` and is loaded by `basalt-daily.service` through its
`EnvironmentFile`. Do not put the key in configs, logs, or this document.

For local probes, use the shared helper rather than an unauthenticated `curl`:

```bash
cd /home/chuck/homelab
source scripts/basalt-auth.sh
load_basalt_env .env
basalt_http_get http://localhost:8000/v1/models 5
```

The benchmark collectors/scorers and `bench_sse.py` read the same key through
`scripts/benchmark/http_auth.py`.

## 3. Verify the live daily

```bash
cd /home/chuck/homelab
systemctl --user status basalt-daily --no-pager
./scripts/model-manager status
./scripts/matrix_health.sh
./scripts/matrix_health.sh --json
```

Expected primary model: `nemochonk-95b-mxfp4`. A direct authenticated chat
probe and an unauthenticated probe should return `200` and `401`, respectively.

### Verified model matrix (2026-12-21)

| Probe | Result |
|---|---|
| Authenticated Basalt `GET /v1/models` | `200`; only `nemochonk-95b-mxfp4` |
| Thor LiteLLM `GET /v1/models` | `200`; includes `matrix-main`, `matrix-main-fast`, and the legacy aliases |
| Thor `matrix-main` chat | `200`, content `OK` |
| Thor `matrix-main-fast` chat | `200`, content `OK`; reasoning tokens are still emitted |
| Thor legacy `matrix-coder` / `matrix-coder-fast` chat | `401` against Basalt until their upstream auth/model configuration is cleaned up |

The local Thor checkout at `homelab-ai-harness/litellm/config.yml` is not
authoritative: it still contains the old Qwen entries, while the live proxy
has the new NemoChonk entries. Use the live proxy metadata and the actual
mounted config on Thor when preparing a rebuild.

## 4. Start after a reboot or incident

The unit is enabled for the `chuck` user and linger is enabled. Restore it with:

```bash
loginctl enable-linger chuck
systemctl --user enable basalt-daily
systemctl --user start basalt-daily
```

Ensure the legacy `qwen38` container is stopped and has `restart=no` before
starting Basalt; both want port 8000. The live container and
`compose/qwen-coder.yml` are configured accordingly. The wrapper
`basalt/start-basalt.sh` remains the fallback launch path, but the user unit
is the production path.

## Rollback to the qwen38 vLLM daily

Preview the actions first:

```bash
./scripts/basalt-daily-rollback.sh --dry-run
```

Then execute the rollback during an approved window:

```bash
./scripts/basalt-daily-rollback.sh
```

The script stops/disables Basalt, starts the retained `qwen38` container,
waits for `qwen38-27b` on port 8000, and re-syncs `current_mode`, `last_mode`,
and active profiles (`daily` current, `main` rollback target). After a
rollback, re-enable/start `basalt-daily` only when intentionally switching
back to `main`.

## Step 5 — Thor / LiteLLM follow-up and rebuild gate

### Verified live rates and media settings

For **both** `matrix-main` and `matrix-main-fast`, live `/model/info` reports
these rates (dollars per token):

```yaml
input_cost_per_token: 0.000003
output_cost_per_token: 0.000015
cache_creation_input_token_cost: 0.0000003
cache_read_input_token_cost: 0.00000003
```

That is **$3/M input, $15/M output, $0.30/M cache creation, and $0.03/M cache
read**. The active Matrix media lines are:

```dotenv
MEDIA_MATRIX_MAIN_IN_USD=0.000003
MEDIA_MATRIX_MAIN_OUT_USD=0.000015
```

The pipeline prefers these current `MEDIA_MATRIX_MAIN_*` names and also accepts
the legacy `MEDIA_MATRIX_CODER_*` aliases when the MAIN names are unset. If both
are present, MAIN takes precedence. In the active `.env`, the old Qwen values are
commented out as rollback rates.

### Matrix media verification (post-rebuild)

- [x] Rebuilt and recreated `media_pipeline`; live storyboard job
  `c60993411fde` completed on `nemochonk-95b-mxfp4`. Its durable metering row
  recorded 166 prompt + 2,162 completion tokens and `$0.032928`, exactly matching
  the new `$3/M` + `$15/M` rates.

### Required persistent Thor configuration

On Thor, update the **actual mounted** `litellm/config.yml` (not just a stale
checkout) so both current aliases have:

```yaml
litellm_params:
  model: openai/nemochonk-95b-mxfp4
  api_base: http://matrix:8000/v1
  api_key: "os.environ/BASALT_API_KEY"
model_info:
  input_cost_per_token: 0.000003
  output_cost_per_token: 0.000015
  cache_creation_input_token_cost: 0.0000003
  cache_read_input_token_cost: 0.00000003
```

Also ensure `BASALT_API_KEY` is present in Thor's LiteLLM container environment
and Thor `.env` (for example, `BASALT_API_KEY=${BASALT_API_KEY}` in
`compose/compose.ai-core.yml`). Never commit or print the key.

### Rebuild checklist / open gates

- [x] Matrix media defaults and active media-rate lines updated.
- [x] Live Matrix and Thor model listings and chat probes verified.
- [ ] Synchronize/review Thor's actual mounted config before rebuilding; the
      Matrix-side checkout is stale and SSH to Thor was unavailable from Matrix.
- [ ] Add the Basalt key to Thor's LiteLLM container environment without
      exposing its value.
- [ ] Update the copywriter fallback from `matrix-coder` to `matrix-main`, or
      otherwise provide a verified fallback. The legacy aliases currently
      return 401 against Basalt.
- [ ] Resolve or explicitly accept the `matrix-main-fast` behavior: it serves
      requests, but direct Basalt probes still return non-empty
      `reasoning_content` even with the old thinking-off fields. Do not call
      it a verified zero-reasoning/fast alias until this is fixed and tested.
- [ ] After the approved Thor rebuild, repeat `/v1/models`, `/model/info`, and
      chat probes for both current aliases; verify rates, auth, fallback, and
      reasoning usage before declaring the rebuild complete.

This is a Thor-side change. The Matrix model manager does not modify Thor's
LiteLLM configuration.
