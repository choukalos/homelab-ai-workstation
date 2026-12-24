# Matrix Monitoring & Health

> Created: 2026-07-03
> Scope: Health endpoints, metrics, and status reporting for the Matrix appliance

## Overview

Matrix exposes health endpoints and metrics through four categories:

| Tier | Audience | Content | Access |
|---|---|---|---|
| **Infrastructure** (node-exporter, dcgm-exporter) | Grafana / Prometheus / Admin | System + GPU metrics | Port-scraped by collector |
| **Service Health** (vLLM, Ollama, ComfyUI) | Model Manager / Preflight / CLI | Up/down + model status | HTTP endpoints |
| **Operational Status** (mode, profiles, VRAM) | Operator / CLI | What's running, what mode | File-based + CLI |
| **External Contract** (Thor, portal) | Thor LiteLLM / downstream clients | Service availability | HTTP health checks |

---

## Infrastructure Metrics (Admin)

These exporters feed Grafana/Prometheus. They are **not** exposed externally and are
not part of the Thor integration contract.

### node-exporter

| Property | Value |
|---|---|
| Container | `node-exporter` |
| Image | `prom/node-exporter:latest` |
| Port | `9100` |
| Compose | `compose/metrics.yml` |
| Health check | `curl -s http://localhost:9100/metrics` |

**Key metrics available:**
- `node_memory_MemTotal_bytes`, `node_memory_MemAvailable_bytes` — system RAM
- `node_filesystem_avail_bytes` — disk free
- `node_cpu_seconds_total` — CPU usage
- `node_network_receive_bytes_total` — network I/O

### dcgm-exporter

| Property | Value |
|---|---|
| Container | `dcgm-exporter` |
| Image | `nvidia/dcgm-exporter:latest` |
| Port | `9400` |
| Compose | `compose/metrics.yml` |
| Health check | `curl -s http://localhost:9400/metrics` |

**Key metrics available:**
- `DCGM_FI_DEV_GPU_TEMP` — GPU temperature (°C)
- `DCGM_FI_DEV_MEMORY_USED` — VRAM used (MB)
- `DCGM_FI_DEV_POWER_USAGE` — power draw (W)
- `DCGM_FI_DEV_SM_CLOCK`, `DCGM_FI_DEV_MEM_CLOCK` — clock frequencies
- `DCGM_FI_DEV_FB_FREE` — framebuffer free (MB)
- `DCGM_FI_DEV_ENC_UTIL`, `DCGM_FI_DEV_DEC_UTIL` — encode/decode utilization

### Exporter Data Consumer

**Grafana and Prometheus run on Thor, not Matrix.** The exporters on Matrix expose
Prometheus-format metrics for Thor's Prometheus to scrape. Grafana on Thor provides
dashboards. Matrix remains a compute-only appliance — no monitoring stack installed locally.

**Thor Prometheus should scrape:**
- `http://matrix:9100/metrics` (node-exporter)
- `http://matrix:9400/metrics` (dcgm-exporter)
- `http://matrix:8189/metrics` (media-pipeline — `media_*` job/cost metrics; only when the
  `image` profile is up and `MEDIA_METRICS_ENABLED=true`, else 404/absent)

---

## Service Health Endpoints

These are checked by `preflight.sh` and the model manager during mode switches.

### vLLM (Qwen3.8-27B NVFP4)

| Property | Value |
|---|---|
| Container | `qwen38` |
| Port | `8000` |
| Health endpoint | `GET /v1/models` |
| Compose | `compose/qwen-coder.yml` |

**Health check:**
```bash
curl -sf --max-time 3 http://localhost:8000/v1/models
```

**Response format:**
```json
{
  "object": "list",
  "data": [
    { "id": "qwen38-27b", "object": "model", "root": "unsloth/Qwen3.8-27B-NVFP4" }
  ]
}
```

**Non-standard vLLM metrics (when LiteLLM prometheus callback is active on Thor):**
- `litellm_llm_duration_ms` — per-request latency
- `litellm_total_requests` — request count by model

vLLM itself does NOT expose a `/metrics` endpoint in the `vllm/vllm-openai:latest`
image. Latency/request metrics flow through LiteLLM on Thor.

### Ollama

| Property | Value |
|---|---|
| Container | `ollama` |
| Port | `11434` |
| Health endpoint | `GET /` |
| Model list | `GET /api/tags` |
| Compose | `compose/gemma4-moe.yml` |

**Health check:**
```bash
curl -sf --max-time 3 http://localhost:11434
```
Expected response: `Ollama is running`

**Loaded models:**
```bash
curl -sf http://localhost:11434/api/tags | python3 -c "
import sys, json
data = json.load(sys.stdin)
for m in data.get('models', []):
    print(f\"  {m['name']} — {m['size'] / 1024 / 1024:.0f} MB, {m['details']['parameter_size']} params\")
"
```

**Current models:**
| Model | Size | Params | Quantization |
|---|---|---|---|
| `nomic-embed-text:latest` | 274 MB | 137M | F16 |
| `gemma4:31b` | 20 GB | 31B | Q4_K_M (copywriter, GPU 1; 64K ctx default — 128K verified) |
| `gemma4:26b` | 17 GB | 26B | Q4_K_M (fast option) |

(`qwen3.6:27b` dropped 2026-11-21 — 16 GB disk freed; no live references.)

**Note:** Ollama has no `/metrics` endpoint. GPU memory used by Ollama models
is tracked via `nvidia-smi` / dcgm-exporter.

### ComfyUI + media-pipeline

| Property | Value |
|---|---|
| Container | `comfyui_backend` |
| Port | `8188` |
| Health check | `GET /` (HTTP 200 on any response) |
| Compose | `compose/comfyui.yml` (profile: `image`) |

**Health check:**
```bash
curl -sf --max-time 5 http://localhost:8188 > /dev/null
```

ComfyUI has no standardized health endpoint. Port responsiveness is the best indicator.

| Property | Value |
|---|---|
| Container | `media_pipeline` |
| Port | `8189` |
| Health endpoint | `GET /health` → `{"ok": true, ...}` |
| Compose | `compose/comfyui.yml` (profile: `image`) |

**Health check:**
```bash
curl -sf --max-time 5 http://localhost:8189/health
```

The media-pipeline runs in the same `image` profile and starts/stops with ComfyUI.
See `docs/matrix_media_pipeline_api.md` for the full API.

### media-pipeline metrics (Prometheus, since 2026-09-06)

| Property | Value |
|---|---|
| Container | `media_pipeline` |
| Port | `8189` |
| Metrics endpoint | `GET /metrics` (Prometheus text format) |
| Kill switch | `MEDIA_METRICS_ENABLED` in `/home/chuck/homelab/.env` (`false` → 404, no JSONL, zero behavior change) |
| Durable log | `/home/chuck/data/comfyui/run/media_jobs/metrics/jobs.jsonl` (one line per job; 10 MB cap, keep-newest rotation) |

**Metrics** (full contract: `docs/matrix_media_pipeline_api.md` §5):
- `media_jobs_total{user,client,stage,status}` — job count by status (`done`/`error`/`timeout`)
- `media_job_duration_seconds{user,stage}` — histogram (running time; queue wait is in `jobs.jsonl`)
- `media_tokens_total{user,stage,kind}` — real primary-LLM tokens (storyboard only; `kind=prompt|completion`)
- `media_cost_usd_total{user,stage}` — full-cost USD (electricity + GPU amortization)
- `media_work_units_total{user,stage,kind}` — `mpix_steps` / `mpix_frames` / `audio_seconds`
- `media_queue_depth`, `media_jobs_active`, `media_up` — gauges

**Pricing** (calibrated 2026-09-06 against 1 Hz `nvidia-smi power.draw`):
`$0.000053`/mpix_step, `$0.0000058`/mpix_frame, `$0.000031`/audio_s; storyboard at the
live `matrix-main` / `nemochonk-95b-mxfp4` LiteLLM rate ($3/M in / $15/M out).
Rates live in `/home/chuck/homelab/.env` (`MEDIA_PRICE_*`,
`MEDIA_MATRIX_MAIN_*_USD`; the legacy `MEDIA_MATRIX_CODER_*_USD` aliases are
also accepted, with MAIN taking precedence when both are set).

**Identity:** every job POST accepts optional `user`/`client` fields (forwarded by the
media-mcp server); omitted → `unknown`. Per-job durable detail (work units, tokens,
queue wait, params) is in `jobs.jsonl` — the Prometheus metrics are the aggregate view.

---

## Operational Status (CLI)

### Active Mode

**File:** `state/current_mode`

Plain text file containing the active mode name (`daily`, `qwen-coder`,
`llms`, `experiment`). Set by the model manager during mode switches.

> The old `images` mode is retired (2026-08-27) — image generation runs concurrently
> with every mode; see `docs/matrix_runtime_modes.md`.

```bash
cat /home/chuck/homelab/state/current_mode
# → main (current Basalt/NemoChonk deployment)
```

### Active Profiles

**File:** `state/active_profiles`

Space-separated list of profile names currently running.

```bash
cat /home/chuck/homelab/state/active_profiles
# Profile names vary by mode; live LiteLLM aliases are listed separately in the
# Thor contract. Current aliases include matrix-main, matrix-main-fast,
# matrix-copywriter, and embeddings; legacy aliases are blocked.
```

### Switch Log

**File:** `state/switch_log.md`

Append-only log of mode transitions (from model manager):

```markdown
| Timestamp | From | To | Result | Duration |
|---|---|---|---|---|
| 2026-07-03T00:34:15 | daily | daily | success | 0s (restart) |
```

### Rollback Target

**File:** `state/last_mode`

The previous mode, written *before* a switch begins (guarantees valid rollback target).

---

## GPU Status

### Quick Check

```bash
nvidia-smi --query-gpu=name,temperature.gpu,memory.used,memory.total,utilization.gpu,power.draw --format=csv,noheader
```

**Historical example output (pre-Basalt daily mode; not a live measurement):**
```
NVIDIA RTX PRO 5000 72GB Blackwell, 84, 56575 MiB, 73415 MiB, 92 %, 300.63 W
```

### VRAM Budget by Mode

| Mode | vLLM | Ollama | ComfyUI + media-pipeline | Total | Headroom |
|---|---|---|---|---|---|
| `daily` | ~55 GB (0.75 util) | ~17 GB + 0.3 GB | ~12 GB cap (concurrent) | ~72 GB (peak) | tight — gemma4 loads on demand, 5m keep-alive |
| `qwen-coder` | ~55 GB (0.75 util) | ~0.3 GB | ~12 GB cap (concurrent) | ~67 GB | ~5 GB |
| `experiment` | varies | varies | ~12 GB cap (concurrent) | varies | varies |

> ⚠️ **Pre-2-GPU table** — the `qwen-long` row was retired 2026-11-21 (mode deleted;
> the daily serves 256K natively) and the single-GPU co-location no longer applies:
> since Phase 1 (2026-11-21) the media stack runs on **GPU 1** and the daily vLLM is
> bumped to 0.95 util on **GPU 0**. Current per-GPU budgets:
> `docs/matrix_runtime_modes.md` (VRAM Budget section).

> Current ComfyUI media runs with GPU-1 device pinning and no `--reserve-vram`.
> The old `--reserve-vram 60` cap is historical. GPU-1 memory remains the
> media/copywriter XOR budget documented in `matrix_runtime_modes.md`.

### VRAM Warning Thresholds

| Metric | Warning | Critical |
|---|---|---|
| VRAM headroom | < 4 GB | < 1 GB |
| GPU temperature | > 85°C | > 95°C |
| Power draw | > 280 W | > 300 W (limit) |

---

## Sanitized Status for Portal / Remote Check

When exposing Matrix status to external consumers (Thor portal, status page),
use this sanitized view — no admin ports or sensitive paths:

```bash
#!/usr/bin/env bash
# matrix_status.sh — Sanitized status for portal consumption
# Output: JSON suitable for external status pages

cat /home/chuck/homelab/state/current_mode 2>/dev/null || echo "unknown"
# Current mode on 2026-12-24: main (Basalt/NemoChonk)
```

**Portal-friendly JSON shape (illustrative, not a live measurement; updated
for the 2026-12-24 Basalt deployment):**

```json
{
  "appliance": "Matrix",
  "mode": "main",
  "gpu": {
    "name": "NVIDIA RTX PRO 5000 72GB Blackwell",
    "temperature_c": 84,
    "vram_used_gb": 55.2,
    "vram_total_gb": 72.0,
    "utilization_pct": 100
  },
  "services": {
    "matrix-main": { "status": "up", "port": 8000, "model": "nemochonk-95b-mxfp4" },
    "matrix-main-fast": { "status": "up", "port": 8000, "model": "nemochonk-95b-mxfp4" },
    "matrix-copywriter": { "status": "up", "port": 11434, "model": "gemma4:31b" },
    "embeddings": { "status": "up", "port": 11434, "model": "nomic-embed-text" }
  },
  "disk": {
    "available_tb": 1.4,
    "total_tb": 1.7
  },
  "last_switch": "2026-07-03T00:34:15Z"
}
```

---

## Health Check Script

A consolidated health check is available via the preflight script and can be
summarized for quick CLI use:

```bash
# Full preflight for current mode
bash scripts/preflight.sh $(cat state/current_mode 2>/dev/null || echo daily)

# Quick health summary (future model-manager health command)
bash scripts/matrix_health.sh
```

### Planned `matrix_health.sh` Output

```
Matrix Health — 2026-07-03T14:30:00
Mode: daily

  vLLM  : UP   (qwen38-27b, port 8000)
  Ollama: UP   (gemma4:26b, nomic-embed-text, port 11434)
  ComfyUI: UP (port 8188) + media-pipeline: UP (port 8189)
  node-exporter: UP (port 9100)
  dcgm-exporter: UP (port 9400)

  GPU: 55.2 GB / 72.0 GB (77%), 84°C, 300W
  Disk: 1.4 TB free / 1.7 TB

  Status: HEALTHY
```

---

## Grafana Dashboard Plan (On Thor)

These panels should be created on Thor's Grafana instance, scraping Matrix exporters
via Thor's Prometheus:

| Panel | Source | Metric |
|---|---|---|
| VRAM Usage | dcgm-exporter | `DCGM_FI_DEV_MEMORY_USED` |
| GPU Temperature | dcgm-exporter | `DCGM_FI_DEV_GPU_TEMP` |
| Power Draw | dcgm-exporter | `DCGM_FI_DEV_POWER_USAGE` |
| GPU Utilization | nvidia-smi / dcgm | `DCGM_FI_DEV_GPU_UTIL` |
| System RAM | node-exporter | `node_memory_MemAvailable_bytes` |
| Disk Free | node-exporter | `node_filesystem_avail_bytes` |
| Active Mode | File-based | `state/current_mode` |
| LiteLLM Latency | LiteLLM prometheus callback (Thor) | `litellm_llm_duration_ms` |

---

## Monitoring Architecture

| Component | Location | Rationale |
|---|---|---|
| **Exporters** (node-exporter, dcgm-exporter) | Matrix | Must run close to the hardware |
| **Prometheus** | Thor | Centralized scraping of Matrix exporters |
| **Grafana** | Thor | Dashboards alongside application monitoring |
| **LiteLLM metrics** | Thor | Callback is in `thor.litellm.config.yml` |
| **Service health** | Matrix | HTTP endpoints on each service |

---

## Files & References

| File | Purpose |
|---|---|
| `compose/metrics.yml` | node-exporter + dcgm-exporter compose |
| `scripts/preflight.sh` | Health checks during mode validation |
| `state/current_mode` | Active mode name |
| `state/active_profiles` | Running profile list |
| `state/last_mode` | Rollback target |
| `state/switch_log.md` | Mode switch history |
| `docs/matrix_manual_tasks.md` | Resolved tasks (Grafana/Prometheus on Thor, KEEP_ALIVE=5m) |
| `thor.litellm.config.yml` | LiteLLM prometheus callback config (on Thor) |
