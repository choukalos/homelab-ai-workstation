# Matrix — Thor Integration Contract

> Created: 2026-07-03
> Version: 1.8
> Maintainer: Chuck (homelab operator)
>
> **Current addendum (verified 2026-12-24):** Matrix `main` is the production
> daily: native Basalt serves `nemochonk-95b-mxfp4` on port 8000 and requires
> `BASALT_API_KEY`. The live Thor proxy lists exactly six aliases; `matrix-main`
> and `matrix-main-fast` return 200, while `matrix-coder`/`matrix-coder-fast`
> are blocked and return 403. `daily` is the retained qwen38 vLLM rollback path,
> but reviving it requires an unblocked config plus upstream re-homing. Legacy
> mode-specific alias references below are historical rollback material, not
> live guidance. See `docs/basalt_daily_swap_runbook.md`.

**This document defines the interface between Thor (application/orchestration layer)
and Matrix (compute appliance). Thor should call Matrix *only* through the endpoints
defined here. All other access requires explicit operator approval.**

---

## 1. Network Identity

| Property | Value |
|---|---|
| **Hostname** | `matrix` |
| **IP Address** | `192.168.4.55` |
| **Network** | LAN (homelab internal) |
| **DNS Resolution** | Matrix hostname resolvable from Thor via network DNS/hosts |
| **Access Control** | All ports LAN-only; no public exposure |

**How Thor should address Matrix:** Use the hostname `matrix` (e.g., `http://matrix:8000`),
not the IP address. The IP may change.

---

## 2. Published Endpoints

### Production Endpoints (Available in Normal Operation)

| Port | Service | Protocol | Purpose | Always Available? |
|---|---|---|---|---|
| `8000` | Basalt (daily) / vLLM (rollback) | HTTP/JSON (OpenAI-compatible) | Primary model inference (`matrix-main`; rollback requires full config restore) | ✅ Yes (except during mode switches); Basalt requires bearer auth |
| `11434` | Ollama | HTTP/JSON | Light model + embeddings (`matrix-copywriter`, `embeddings`) | ✅ Yes (all modes except `qwen-coder`) |

### Infrastructure Endpoints (Thor Prometheus Scrape)

| Port | Service | Protocol | Purpose |
|---|---|---|---|
| `9100` | node-exporter | Prometheus text format | System metrics (CPU, RAM, disk, network) |
| `9400` | dcgm-exporter | Prometheus text format | GPU metrics (temp, VRAM, power, utilization) |

**Thor Prometheus should scrape:** `http://matrix:9100/metrics` and `http://matrix:9400/metrics`.
**Grafana on Thor** provides dashboards. Matrix has no local monitoring stack.

### Optional Endpoints (Mode-Dependent)

| Port | Service | Protocol | Available In |
|---|---|---|---|
| `8188` | ComfyUI | HTTP/JSON | Concurrent with all modes (internal, not for Thor) |
| `8189` | media-pipeline | HTTP/JSON | Concurrent with all modes, when the `image` profile is up (internal; consumed by the MCP client via `MEDIA_PIPELINE_URL`, not by Thor LiteLLM) |
| `8189` | media-pipeline metrics | Prometheus text | `GET /metrics` — `media_*` job/cost metrics; **Thor Prometheus should scrape `http://matrix:8189/metrics`** when the `image` profile is up and `MEDIA_METRICS_ENABLED=true` (else 404 — scrape config should tolerate the absence) |

---

## 3. Model Aliases (Thor LiteLLM)

Thor's `thor.litellm.config.yml` defines these aliases that route to Matrix:

| Alias | Thor LiteLLM Config | Matrix Endpoint | Valid In Modes |
|---|---|---|---|
| `matrix-main` / `matrix-main-fast` | `openai/nemochonk-95b-mxfp4` → `http://matrix:8000/v1` | Basalt port 8000; bearer key required | `main` (current daily) |
| `matrix-coder` / `matrix-coder-fast` | legacy `openai/qwen38-27b` → `http://matrix:8000/v1`; `blocked: true` | YAML retained only as rollback material; qwen38 must be re-homed after an unblocked restore | None while blocked — hidden from `/v1/models`; direct calls return 403 |
| `embeddings` | `ollama/nomic-embed-text` → `http://matrix:11434` | Ollama port 11434 | `daily`, `llms`, `qwen-coder`, `experiment` |
| `matrix-copywriter` | `ollama/gemma4:31b` → `http://matrix:11434` | Ollama port 11434 (GPU 1) | `daily`, `llms` — XOR-tenant with media-gpu1; configured fallback → `matrix-main` |

> **Note (applied repo config reviewed 2026-12-24):** `matrix-copywriter` is
> declared to fall back to `matrix-main`; `matrix-main` to
> `studio-inkling-mini`. A normal copywriter probe used `ollama/gemma4:31b`
> with zero attempted fallbacks, so it did not verify failover. Admin
> fallback/router reads returned 401 with the available key, and Thor's actual
> mounted config remains unreviewed. The legacy aliases are blocked at LiteLLM,
> not merely failing upstream with 401. The removed `matrix-gemma4-moe` alias
> is not part of the live six-alias set.
>
> **Current primary rate contract (verified 2026-12-21):** both
> `matrix-main` and `matrix-main-fast` use these live LiteLLM rates:
>
> ```yaml
> input_cost_per_token: 0.000003
> output_cost_per_token: 0.000015
> cache_creation_input_token_cost: 0.0000003
> cache_read_input_token_cost: 0.00000003
> ```
>
> Their upstream is `openai/nemochonk-95b-mxfp4` at
> `http://matrix:8000/v1` with `api_key: "os.environ/BASALT_API_KEY"`.
> On 2026-12-24, a default `matrix-main-fast` chat returned
> `reasoning_content` despite `supports_reasoning: false`; an explicit
> `reasoning_effort: "none"` request returned zero reasoning tokens. The desired
> alias contract is still an open decision; see
> `docs/basalt_daily_swap_runbook.md` step 5. The actual Thor mounted config
> must still be checked before a consumer rebuild.

### Critical Rule: The Primary Endpoint Is Stable

Port 8000 **always** points to the primary slot. `matrix-main` is the current
Basalt daily alias; `matrix-coder` remains blocked YAML rollback material. The
port never changes during mode switches, but the served model and upstream auth
can. Thor clients should use `matrix-main` for the current daily; the legacy
aliases cannot be revived by key or knob changes alone.

| Mode | Primary alias → | Gemma/copywriter alias → | `embeddings` → |
|---|---|---|---|
| `main` | NemoChonk 95B MXFP4 (Basalt :8000, authenticated) ✅ | `matrix-copywriter` Gemma4-31B (Ollama :11434) ✅ | nomic-embed-text (Ollama :11434) ✅ |
| `daily` (legacy rollback) | Qwen3.8-27B NVFP4 (vLLM :8000) ✅ | Gemma4-26B (Ollama :11434) ✅ | nomic-embed-text (Ollama :11434) ✅ |
| `qwen-coder` | Qwen3.8-27B NVFP4 @ higher VRAM ✅ | ❌ OFFLINE (gemma4 unloaded) | ✅ |
| `llms` | Qwen3.8-27B NVFP4 ✅ | Gemma4-26B ✅ | ✅ |
| `experiment` | *Candidate model* on :8000 ✅ | Depends on candidate size | Depends on candidate size |

> **Note (v1.1):** the old `images` mode is retired. Image generation (ComfyUI + media-pipeline) runs **concurrently** with the primary model in every mode at a ~12 GB VRAM budget; the primary alias does not go offline for image work.

---

## 4. Health Checks

Thor should monitor Matrix service availability via these endpoints:

### Primary Model Health (Basalt or vLLM)

```
GET http://matrix:8000/v1/models
Authorization: Bearer $BASALT_API_KEY   # required for the Basalt daily
Expected: HTTP 200, JSON {"object":"list","data":[...]}
Timeout: 3s
```

For the current daily, the expected served id is `nemochonk-95b-mxfp4`; the
legacy vLLM rollback reports `qwen38-27b`.

### Ollama Health

```
GET http://matrix:11434
Expected: HTTP 200, body "Ollama is running"
Timeout: 3s
```

### Metrics Health

```
GET http://matrix:9100/metrics   (node-exporter)
GET http://matrix:9400/metrics   (dcgm-exporter)
Expected: HTTP 200, Prometheus text format
Timeout: 5s
```

### Health Check Summary for Thor

| Service | Endpoint | Expected Status | Retry |
|---|---|---|---|
| Primary (Basalt/vLLM) | `http://matrix:8000/v1/models` | 200 with bearer auth for Basalt | LiteLLM `num_retries: 2` |
| Ollama | `http://matrix:11434` | 200 | LiteLLM `num_retries: 2` |
| node-exporter | `http://matrix:9100/metrics` | 200 | Prometheus scrape timeout 10s |
| dcgm-exporter | `http://matrix:9400/metrics` | 200 | Prometheus scrape timeout 10s |

---

## 5. Failure Behavior

### Primary model (port 8000) is Down

- **Cause:** Mode switch (Basalt unit or vLLM restart), manual stop, or crash
- **Thor impact:** `matrix-main` and `matrix-main-fast` fail after `num_retries: 2` (~3-6 seconds) unless a configured router fallback handles the error.
- **Client sees:** HTTP 503/504 from LiteLLM when no fallback succeeds.
- **Thor behavior:** the repo declares `matrix-main → studio-inkling-mini`, but live failover has not been verified; without a successful fallback, errors propagate to the client.
- **Recovery:** operator restores the appropriate primary (`basalt-daily` for `main`, qwen38 for `daily`); the alias recovers when the authenticated health check passes.

### Ollama (port 11434) is Down

- **Cause:** Crash or manual stop
- **Thor impact:** `matrix-copywriter` and `embeddings` aliases fail after retries unless a configured fallback handles the copywriter error.
- **Client sees:** HTTP 503/504 from LiteLLM when no fallback succeeds.
- **Recovery:** Ollama container has `restart: unless-stopped`; auto-recovers unless explicitly stopped.

### Primary model and Ollama Down

- **Cause:** Matrix reboot, power event, or comprehensive mode switch
- **Thor impact:** All Matrix aliases return errors
- **Duration:** ~2-10 minutes depending on mode
- **Thor behavior:** Clients receive errors; no automatic recovery on the Matrix side beyond container auto-restart.

### Metrics Exporters Down

- **Cause:** Container restart, crash
- **Thor impact:** Prometheus scrape failures; gaps in dashboards
- **Auto-recovery:** Both have `restart: unless-stopped`
- **Action:** Operator investigates if not auto-recovering

### Network Partition Between Thor and Matrix

- **Symptom:** All Matrix endpoints unreachable from Thor
- **Thor behavior:** LiteLLM retries exhaust, clients see 503/504
- **Diagnosis:** Check network, ping, routing
- **Recovery:** Fix network; Matrix services recover once connectivity restored

---

## 6. Mode Switching Impact

Mode switches are **operator-initiated on Matrix**. Thor is NOT notified in advance.

| Transition | Duration | Impact on Thor |
|---|---|---|
| `daily` → `qwen-coder` | ~2-5 min | `matrix-copywriter`/Ollama may be offline during/after; legacy `matrix-coder` is blocked |
| `daily` → `experiment` | ~2-5 min | the experiment changes the served model; legacy `matrix-coder` remains blocked |
| `daily` → `llms` | ~0 min | No change (same as daily) |

**Thor should expect brief outages (~30 sec) for any mode switch that involves restarting
a service. Image generation never causes an outage — ComfyUI + media-pipeline run
concurrently with vLLM (see `docs/matrix_comfyui_media_api.md`).**

---

## 7. Rollback

### From Thor's Perspective

Thor does not initiate rollbacks. The operator on Matrix handles mode switches.
If a mode switch causes problems:

1. **Operator action on Matrix:** Use `scripts/basalt-daily-rollback.sh` to return
   from Basalt `main` to the qwen38 `daily` rollback, or use the normal mode-switch path
2. **Effect on Thor:** Services recover after the primary is healthy; Basalt aliases
   must present the Basalt upstream key
3. **Thor sees:** Health checks pass again, current `matrix-main` aliases respond normally

### Manual Recovery Steps (for Operator on Matrix)

```bash
cd /home/chuck/homelab

# Emergency: restore the legacy qwen38 vLLM daily (preview first)
./scripts/basalt-daily-rollback.sh --dry-run
./scripts/basalt-daily-rollback.sh

# Verify with the shared authenticated probe
source scripts/basalt-auth.sh && load_basalt_env .env
basalt_http_get http://localhost:8000/v1/models 5
curl -s http://localhost:11434                 # Ollama
```

---

## 8. What Thor Should NEVER Do

| Action | Reason |
|---|---|
| **Stop or restart Matrix containers directly** | Bypasses mode tracking; may leave system in inconsistent state |
| **Write to `/home/chuck/homelab/state/`** | State files are managed by the Matrix model manager/operator |
| **Modify `compose.*.yml` files on Matrix** | Compose files define the appliance configuration — only the operator changes them |
| **Edit `thor.litellm.config.yml` to change Matrix ports** | Ports are fixed by contract; changing them breaks the model manager |
| **Assume Matrix models are available for direct inference** | All inference should go through Thor's LiteLLM proxy, not direct to Matrix ports |
| **Deploy application services on Matrix** | Matrix is a compute-only appliance. No apps, DBs, or proxies belong here |
| **Change the primary port or alias mapping** | Port 8000 is stable by design; changing it breaks experiment mode and the model manager |

### What Thor CAN Do

| Action | Notes |
|---|---|
| Read Matrix endpoints for inference | Via LiteLLM aliases (`matrix-main`, `matrix-main-fast`, `matrix-copywriter`, `embeddings`; legacy aliases are blocked) |
| Scrape metrics from ports 9100 and 9400 | Prometheus scraping for dashboards |
| Health-check ports 8000 and 11434 | To detect availability changes |
| Log Matrix service outages | For alerting and incident tracking |

---

## 9. API Contracts

### Basalt / vLLM (OpenAI-Compatible, port 8000)

```
POST http://matrix:8000/v1/chat/completions
Content-Type: application/json
Authorization: Bearer $BASALT_API_KEY  # required for the current Basalt daily

{
  "model": "nemochonk-95b-mxfp4",  # legacy rollback: qwen38-27b
  "messages": [{"role": "user", "content": "..."}],
  "max_tokens": 4096,
  "temperature": 0.7
}
```

```
GET http://matrix:8000/v1/models
→ {"object": "list", "data": [{"id": "nemochonk-95b-mxfp4", ...}]}
```

### Ollama (port 11434)

Thor LiteLLM handles the Ollama protocol translation. Thor should never call Ollama
directly — use the LiteLLM aliases.

---

## 10. Authentication & Security

| Endpoint | Auth Required? | Notes |
|---|---|---|
| Basalt :8000 (current daily) | **Yes — bearer `BASALT_API_KEY`** | LAN-only; LiteLLM upstream must use the key, never `unused` |
| vLLM :8000 (legacy rollback) | No (internal LAN only) | Legacy `api_key: "unused"` remains valid only for vLLM |
| Ollama :11434 | No (internal LAN only) | `api_key: "unused"` in LiteLLM config |
| node-exporter :9100 | No (internal LAN only) | No auth on node-exporter |
| dcgm-exporter :9400 | No (internal LAN only) | No auth on dcgm-exporter |
| ComfyUI :8188 | No (internal LAN only) | `SECURITY_LEVEL=weak` — never expose publicly |
| media-pipeline :8189 | No (internal LAN only) | Job API + `GET /jobs` + `/metrics` + sync endpoints (`/info`, `/upload*`, `/dl_token`, `/dl/{token}`); never expose the Matrix port directly — off-LAN upload uses the existing authenticated Thor `/media/pipeline/upload` relay and pulls use signed `dl_token` URLs (see `docs/matrix_media_pipeline_api.md`) |

> **Agent-job key pass-through (2026-11-27):** Matrix *agent* work (pi sessions +
> pi-long-task worker subagents) bills to the **caller's LiteLLM virtual key**, passed
> at launch via `scripts/run-with-key.sh` — see `docs/matrix_key_passthrough.md`.
> This does **not** change the media-pipeline client authentication model: the
> media API remains LAN-trust, while its storyboard and transcription-polish
> flows make direct Basalt calls with `BASALT_API_KEY`. The LiteLLM proxy remains
> the client auth boundary for agent/model traffic. **The native Basalt daily on
> Matrix :8000 requires its own `BASALT_API_KEY`; Ollama and legacy vLLM remain
> keyless.**

> **T1 transport LIVE (2026-11-28, T4-verified end-to-end):** the Thor→Matrix
> **agent-job transport** is now live. Thor holds a dedicated restricted ed25519
> keypair (`~/.ssh/id_ed25519_matrix`; ssh alias `matrix-agent`; the Matrix
> `authorized_keys` line carries `from="192.168.4.54"` and is command-restricted
> to `/home/chuck/homelab/scripts/run-with-key.sh` — no-pty/no-forwarding, **no
> shell**). Jobs ride ssh **stdin** as a 2-line envelope: line 1 = the caller's
> LiteLLM virtual key, line 2 = pi args as a JSON array (e.g.
> `["-p","Reply OK"]`). The wrapper's stdin mode plus the T4 fixes are live on
> Matrix: `export PATH="$HOME/.pi/agent/bin:$PATH"` (the forced-command context has
> no `~/.pi/agent/bin` on PATH) and `LITELLM_BASE_URL` pinned to the LAN proxy
> `http://192.168.4.54:4000` — the public route `https://llm.choukalos.com` is
> Caddy-gated to family keys, so caller keys can only traverse the LAN. Step-2
> cutover is done (2026-11-28): chuck's stored `auth.json` credential removed,
> `models.json` env-interpolated, `~/.pi/agent/litellm.key` present (chmod 600).
> Launch from Thor via `scripts/matrix-agent-launch.sh`
> (`MATRIX_CALLER_KEY=… scripts/matrix-agent-launch.sh -- <pi args…>`). Key
> hygiene: the key is never in argv (never in `ps` on either host), never
> persisted, and all launch output is redacted. Live wrapper sha256 (2026-11-28,
> verified over the transport): `684cc3fe97e0b2ce37f362e5b6cdd9db026b928dff1796f8c8d52fc5c648e171`.
> Evidence: `docs/matrix_validation_log.md` (Run 2026-11-28 final) + Thor
> `docs/thor_validation_log.md` (part 18). **No endpoint auth change** — the
> LiteLLM proxy remains the sole auth boundary.

**Network-level security:** All Matrix ports are bound to `0.0.0.0` but are only
reachable on the homelab LAN. No ports are exposed to the internet.

---

## 11. Cross-References

| Document | Content |
|---|---|
| `docs/matrix_runtime_modes.md` | Mode definitions and alias availability per mode |
| `docs/matrix_optimization_profiles.md` | vLLM arg rationale and VRAM budgets |
| `docs/matrix_images_mode.md` | ComfyUI operational details (runs alongside vLLM; see also `docs/matrix_comfyui_media_api.md`) |
| `docs/matrix_media_pipeline_api.md` | Media-pipeline :8189 API contract + metering |
| `docs/audiobook_pipeline.md` | Matrix `/audiobook` ingestion, XTTS, resume, and M4B contract |
| `docs/matrix_monitoring_health.md` | Health endpoints and metrics |
| `docs/matrix_model_manager.md` | Model manager CLI (operator tool, not Thor-facing) |
| `docs/matrix_key_passthrough.md` | Agent-job key pass-through contract (caller-key launch via `scripts/run-with-key.sh`; T1 transport + T4 verification) |
| Thor's `thor.litellm.config.yml` | Thor's LiteLLM proxy config — **lives on Thor, not in this repo** (repo copy removed 2026-09-06 to avoid stale mirrors) |

---

## 12. Version History

| Version | Date | Change |
|---|---|---|
| 1.0 | 2026-07-03 | Initial contract document |
| 1.1 | 2026-08-28 | Retired `images` mode (image generation now concurrent with all modes); added media-pipeline :8189 to optional endpoints; updated `matrix-coder` to Qwen3.8-27B NVFP4 (qwen-long stays Qwen3.6-27B INT4) |
| 1.2 | 2026-09-06 | Media-pipeline metering live: added `http://matrix:8189/metrics` as a Thor Prometheus scrape target (`media_*` metrics; 404 when the `image` profile is down or metering disabled); :8189 added to the auth table; new cross-ref `docs/matrix_media_pipeline_api.md` |
| 1.3 | 2026-09-07 | Media-pipeline Part 1 build (matrix side of the gap-fill plan): 3 new job flows (`/trim`, `/freeze`, `/caption` — CPU ffmpeg), `/assemble` extensions (object shots, timestamped SFX, `vo_start`, `loudnorm`), 6 new sync endpoints (`/info`, `/upload_local`, `/download`, `/upload`, `/dl_token`, `/dl/{token}` — signed pull URLs for off-LAN clients). **No auth change** — :8189 stays unauthenticated (LAN trust); public auth remains the Caddy layer on thor. Contract updated in `docs/matrix_media_pipeline_api.md`; QA 38/38 (`media-pipeline/qa_part1.py`) |
| 1.4 | 2026-11-04 | Media-pipeline job visibility (post-incident): new read-only `GET /jobs` on :8189 (durable `jobs.jsonl` ledger + live registry; filters `status`/`client`/`user`/`flow`/`since`/`limit`), job IDs logged to `docker logs media_pipeline`, structured 404 on unknown job. **No auth change** — :8189 stays unauthenticated (LAN trust); `GET /jobs` stays LAN-only (off-LAN clients reach it via the thor MCP proxy). Thor-side MCP additions pending — `docs/thor_media_mcp_handoff.md`. Contract: `docs/matrix_media_pipeline_api.md` |
| 1.5 | 2026-11-26 | Added `matrix-copywriter` alias (`ollama/gemma4:31b` → `http://matrix:11434`, GPU 1 copywriter) with `model_group_fallbacks → [matrix-coder]` — live in Thor LiteLLM, verified end-to-end. Closes `docs/thor_copywriter_litellm_plan.md` |
| 1.6 | 2026-11-27 | Agent-job key pass-through contract: caller-launched pi sessions on Matrix carry the caller's LiteLLM virtual key (`scripts/run-with-key.sh` → `LITELLM_API_KEY` env → coordinator extension + worker `models.json` interpolation); step-2 cutover removes chuck's hard-copied key to force pass-through. **No endpoint auth change** — media-pipeline makes no LLM calls; LiteLLM proxy stays the sole auth boundary. Contract: `docs/matrix_key_passthrough.md` |
| 1.7 | 2026-11-28 | **T1 transport LIVE** (T4-verified end-to-end): dedicated restricted ed25519 keypair on Thor (ssh alias `matrix-agent`, `from="192.168.4.54"`, command-restricted to `scripts/run-with-key.sh`, no shell); 2-line stdin envelope (caller key + pi args JSON); wrapper stdin patch + T4 fixes live (PATH export for the forced-command context; `LITELLM_BASE_URL` pinned to LAN proxy `http://192.168.4.54:4000` — public route is Caddy-gated to family keys); step-2 cutover done 2026-11-28; launch via Thor `scripts/matrix-agent-launch.sh`. **No endpoint auth change** — LiteLLM proxy stays the sole auth boundary. Live wrapper sha256 `684cc3fe…` (verified over the transport) |
| 1.8 | 2026-12-21 | Basalt NemoChonk promoted to `main`: port 8000 now requires `BASALT_API_KEY` for the daily; `matrix-main` / `matrix-main-fast` are current aliases, `daily` is the qwen38 vLLM rollback, and legacy alias auth needs Thor-side cleanup |
| 1.9 | 2026-12-23 | Documentation-only audiobook handoff correction: target flow is laptop upload → Thor MCP → Matrix `/audiobook` → M4B returned to the laptop. The separate handoff file was later removed because Thor-side integration is maintained separately; see `docs/audiobook_pipeline.md` |
