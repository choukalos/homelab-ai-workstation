# Basalt daily swap runbook

> **Status: MATRIX VERIFIED 2026-12-21; PROBES RECORDED 2026-12-24; Thor mounted-config and live failover checks remain open.**
> Matrix is in `main` mode. The production primary on port 8000 is native
> Basalt v0.10.0 serving `nemochonk-95b-mxfp4` (Mistral 5 Nano /
> NemoChonk 95B-A7B Preview, MXFP4). The former qwen38 vLLM daily is retained
> as the rollback path. The Thor default-switch and legacy-blocking commits
> are applied; a Thor consumer rebuild is not claimed verified until the
> post-rebuild checks in step 5 pass.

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

### Verified model matrix (2026-12-24)

| Probe | Result |
|---|---|
| Authenticated Basalt `GET /v1/models` | `200`; only `nemochonk-95b-mxfp4` |
| Harness LiteLLM `GET /v1/models` on LAN and public endpoints | `200`; includes `matrix-main`, `matrix-main-fast`, and `matrix-copywriter`; excludes both legacy aliases |
| Harness `matrix-main` / `matrix-main-fast` one-token chat on both endpoints | `200` for each alias on each endpoint; the one-token `matrix-main` response had null content because of the token budget |
| Harness `matrix-copywriter` chat | `200`; upstream `ollama/gemma4:31b`, with `x-litellm-attempted-fallbacks: 0` — this verifies the primary path, not failover |
| Harness `matrix-main-fast` default versus explicit reasoning | Default returned `reasoning_content` (15 reasoning tokens in the small probe) despite `supports_reasoning: false`; explicit `reasoning_effort: "none"` returned zero reasoning tokens |
| Harness legacy `matrix-coder` / `matrix-coder-fast` chat on both endpoints | `403` `permission_error` / `Model is blocked` |

No failover was forced. The available key receives `401` on the LiteLLM admin
fallback/router metadata endpoints, and SSH to Thor (`192.168.4.54`) rejects the
available credentials. The live proxy is authoritative. The Matrix checkout contains applied commits
`2ba2e9d` (default switch) and `81c4250` (legacy blocking); its
`litellm/config.yml` and `config.proposed.yml` are identical. Use live proxy
metadata plus the actual mounted config on Thor when preparing a rebuild.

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
      Matrix checkout contains the applied commits, but SSH to Thor was
      unavailable from Matrix for a direct mounted-config review.
- [x] Basalt authentication is working through Thor LiteLLM: both current
      aliases returned 200 on both proxy endpoints on 2026-12-24 (the key value
      was not exposed).
- [ ] Confirm the live copywriter fallback is `matrix-main`. Normal copywriter
      requests returned 200 from the Ollama primary with zero attempted
      fallbacks; that does not test failover. The repo config declares the
      fallback, but `/fallback/matrix-copywriter` and `/router/settings` returned
      401 with the available key. Verify in an approved failure window after
      reviewing Thor's mounted config.
- [ ] Resolve or explicitly accept the `matrix-main-fast` reasoning behavior:
      a default request emitted `reasoning_content` despite
      `supports_reasoning: false`, while explicit `reasoning_effort: "none"`
      returned zero reasoning tokens. Do not advertise a universal
      zero-reasoning/fast contract until the desired behavior is chosen.
- [ ] After the approved Thor rebuild, repeat `/v1/models`, `/model/info`, and
      chat probes for both current aliases; verify rates, auth, fallback, and
      reasoning usage before declaring the rebuild complete.

This is a Thor-side change. The Matrix model manager does not modify Thor's
LiteLLM configuration.
