# Matrix Inventory

> Captured 2026-07-03. Do not edit — append only.

## Host

| Field | Value |
|---|---|
| **Hostname** | matrix |
| **LAN IP** | 192.168.4.55 |
| **Docker bridges** | 172.17.0.1, 172.18.0.1 |
| **OS** | Ubuntu (LVM on NVMe) |
| **Disk** | 1.7 TB total, 208 GB used (14%) |
| **RAM** | 62 GiB total, 7.3 GiB used, 54 GiB available |
| **Swap** | 8 GiB (unused) |

## GPU

| Field | Value |
|---|---|
| **Model** | NVIDIA RTX PRO 5000 72GB Blackwell |
| **Driver** | 595.71.05 |
| **CUDA** | 13.2 |
| **VRAM total** | 73,415 MiB |
| **VRAM used** | ~48,760 MiB (vLLM) |
| **VRAM free** | ~24,049 MiB |
| **Temp** | 85°C |
| **Power** | 300W / 300W |
| **GPU util** | 100% |

## Strategic Boundaries

**Matrix is a compute-only appliance.** It has spare CPU, RAM, and disk, but that is
**not** a reason to move services here. The boundaries are:

| What Matrix Owns | What Matrix Does NOT Own |
|---|---|
| vLLM inference (primary) | Reverse proxy / Caddy |
| Ollama (Gemma MoE + embeddings) | LiteLLM |
| Model storage & caching | Qdrant / Redis |
| ComfyUI image generation | Grafana / Prometheus (on Thor) |
| GPU metrics export | Postgres / databases |
| Runtime mode switching | Open WebUI |
| Preflight & benchmarking | User management |
| Model profiles | Public-facing APIs |

- **Thor owns orchestration and applications.** Matrix ports are LAN-only and consumed
  by Thor through LiteLLM. No client should talk to Matrix ports directly.
- **Grafana and Prometheus run on Thor.** Matrix exporters (node-exporter :9100, dcgm-exporter :9400)
  expose Prometheus-format metrics for Thor to scrape.
- **No exceptions** unless Chuck explicitly approves them in `matrix_manual_tasks.md`.
- **Matrix ports must never be publicly exposed.**

---

## Running Containers

| Container | Image | Port(s) | Role | Status |
|---|---|---|---|---|
| `qwen38` | vllm/vllm-openai:qwen4 | 8000 | Primary inference (Qwen4-35B-A3B FP8) | Running |
| `ollama` | ollama/ollama:latest | 11434 | Light inference + embeddings | Running |
| `node-exporter` | prom/node-exporter:latest | 9100 | Metrics (CPU, disk, etc.) | Running |
| `dcgm-exporter` | nvidia/dcgm-exporter:latest | 9400 | GPU metrics | Running |
| `vllm-gemma` | vllm/vllm-openai:latest | 8001 | Gemma vLLM (deprecated — see notes) | **Stopped** |
| `vllm-qwen` | vllm/vllm-openai:latest | 8000 | Old Qwen vLLM container | **Stopped** |
| `comfyui_backend` | mmartial/comfyui-nvidia-docker:latest | 8188 | Image generation | **Stopped** |
| `ollama-model-puller` | curlimages/curl:latest | — | One-off model pull | **Stopped** |

### vLLM-Qwen4 (active)

- **Model:** `Qwen/Qwen4-35B-A3B-FP8` (official FP8 checkpoint; local `/data/models/qwen4-35b-a3b-fp8`)
- **Served as:** `qwen38-27b` (name kept for LiteLLM compat; rename is a follow-up)
- **Image:** `vllm/vllm-openai:qwen4` (day-0 Qwen4 support)
- **Compose file:** `compose/qwen-coder.yml`
- **GPU memory util:** 0.95
- **Max model len:** 262,144 tokens
- **Max num seqs:** 5
- **Max batched tokens:** 8192
- **KV cache dtype:** nvfp4 (QAT-trained; 3.6× smaller than BF16) + fp8 QSA indexer
- **Weights/PLE:** 39.7 GB FP8 weights on GPU; 20.5 GB N-gram table offloaded to pinned host RAM
- **Prefix caching:** enabled
- **Chunked prefill:** enabled
- **Tool call parser:** qwen4
- **Reasoning parser:** qwen4 (`preserve_thinking`, `reasoning_effort=high`)
- **MTP:** 3 speculative tokens + `index_share_for_mtp_iteration`
- **Auto tool choice:** enabled
- **Vision:** enabled (image + video)
- **Multimodal limit:** `--limit-mm-per-prompt {"image": 5, "video": 2}` — vLLM
  400-rejects any prompt with >5 images (error kills the calling session).
  Guard layers:
  1. **Hard client guardrail (2026-11-30):** pi extension
     `~/.pi/agent/extensions/image-budget.ts` enforces the per-model budget
     declared in `~/.pi/agent/models.json` as `inputLimits.images.maxPerRequest`
     (set to 5 on `matrix-coder` + `matrix-coder-fast`; unset = unlimited).
     Layer A: `tool_call` gate blocks `read` of an image file when it would
     push the live context over budget (counts images already in context +
     image reads approved this turn). Layer B: `context` safety net prunes the
     oldest image blocks before every LLM call so the outgoing request can
     never exceed the limit — makes the 400 unreachable even for images
     entering via other paths. Budget is on total live-context images (images
     persist and are re-sent every request), not a single turn.
  2. **Hard proxy guardrail (handoff 2026-12-10, pending Thor deploy):**
     `image_budget_guard.py` `pre_call` `CustomGuardrail` in Thor's LiteLLM
     proxy counts image parts per request and fail-fasts with an actionable
     400 for >5 images on `matrix-coder`/`matrix-coder-fast` — the only layer
     that covers non-pi clients. Fail-fast, not truncate (truncation would
     let the model hallucinate over unseen frames). Handoff: `docs/thor_litellm_image_budget_handoff.md` §4.
  3. **Soft rule:** `~/.pi/agent/AGENTS.md` on Matrix (≤5 images per turn,
     ≤5 total in live context, deterministic checks over eyeballing).
  4. **Soft prompt layer for all LiteLLM clients:** `system_prompt` on the
     matrix-coder alias — same handoff as the guardrail (staged deploy A→B):
     `docs/thor_litellm_image_budget_handoff.md` §3 (pending Thor deploy).
- **HF model cache:** `/home/chuck/data/models`
- **shm_size:** 16 GB

### Ollama (active)

- **Configured models:** `nomic-embed-text:latest` (274 MB), `qwen3.6:27b` (17 GB), `gemma4:26b` (17 GB)
- **Active in LiteLLM:** `gemma4:26b` (as `matrix-gemma4-moe`), `nomic-embed-text` (as `embeddings`)
- **OLLAMA_KEEP_ALIVE:** 5m (aligned)
- **OLLAMA_MAX_LOADED_MODELS:** 2
- **OLLAMA_MAX_QUEUE:** 8
- **Data dir:** `/home/chuck/data/ollama` (34 GB)

## Docker Compose Project

| Project | Status | Config Files |
|---|---|---|
| `homelab` | running(4) | `compose/metrics.yml`, `compose/qwen-coder.yml`, `compose/gemma4-moe.yml` |

### Compose Files Present

| File | Service(s) | Role |
|---|---|---|
| `compose/qwen-coder.yml` | `qwen38` | vLLM Qwen4-35B-A3B FP8 (primary) |
| `compose/qwen-long.yml` | `qwen38` | vLLM Qwen3.6-27B INT4 (long-context mode, 240K ctx) |
| `compose/gemma4-moe.yml` | `ollama` | Ollama (Gemma4 MoE + embeddings) |
| `compose/metrics.yml` | `node-exporter`, `dcgm-exporter` | Monitoring |
| `compose/comfyui.yml` | `comfyui` (profile: `image`) | ComfyUI (Qwen-Image create + edit) |
| `compose/experiment.yml` | — | vLLM template for candidate models (copy & edit) |

## Docker Networks

| Network | Driver | Scope |
|---|---|---|
| `bridge` | bridge | local |
| `homelab_default` | bridge | local |
| `host` | host | local |
| `none` | null | local |

## Docker Volumes

None (all state is bind-mounted from host).

## Metrics / Observability

| Exporter | Port | Status | Consumer |
|---|---|---|---|
| node-exporter | 9100 | Running | Thor Prometheus |
| dcgm-exporter | 9400 | Running | Thor Prometheus |

**Grafana and Prometheus run on Thor.** Matrix only exposes the exporter endpoints
for Thor to scrape. No monitoring stack installed locally.

## LiteLLM Config (on Thor)

| Alias | Model | Backend | Host:Port |
|---|---|---|---|
| `matrix-main` / `matrix-main-fast` | NemoChonk 95B MXFP4 | Basalt | matrix:8000 |
| `matrix-coder` / `matrix-coder-fast` (legacy) | Qwen3.8-27B | vLLM rollback | matrix:8000 |
| `matrix-gemma4-moe` | Gemma4 26B MoE | Ollama | matrix:11434 |
| `embeddings` | Nomic Embed Text | Ollama | matrix:11434 |
| `studio-gemma4-4b` | Gemma-4b | LMStudio | macstudio:1234 |

## Switch Script

| Field | Value |
|---|---|
| **Status** | **DELETED** — removed in Phase 1, replaced by model manager design (Phase 4) |

## Env File

| Variable | Value |
|---|---|
| `HF_TOKEN` | *(set — used by vLLM to pull gated models)* |
| `QWEN_VLLM_MODEL` | `Lorbus/Qwen3.6-27b-int4-AutoRound` (legacy — compose hardcodes the model path) |
| `QWEN_GPU_MEM` | `0.56` (legacy — compose hardcodes `0.75`) |

## Model Storage

| Path | Size | Contents |
|---|---|---|
| `/home/chuck/data/models/hub/` | 34 GB | HuggingFace cache (vLLM model weights) |
| `/home/chuck/data/models/xet/` | 1.2 MB | HF Xet cache |
| `/home/chuck/data/ollama/` | 34 GB | Ollama models (3 models: 17+17+0.3 GB) |
| `/home/chuck/data/comfyui/` | *(exists but not measured)* | ComfyUI workspace |

## Discrepancies Found

1. ~~`switch.sh` references non-existent compose files~~ — **RESOLVED**: `switch.sh` deleted in Phase 1, replaced by model manager design.
2. **vLLM container runs at gpu-memory-utilization 0.75** but `.env` has `QWEN_GPU_MEM=0.56`. The compose file hardcodes 0.75, so the env var is ignored (legacy value).
3. ~~`OLLAMA_KEEP_ALIVE` differs between compose and runtime~~ — **RESOLVED**: aligned to `5m` across compose and profiles.
4. **Two old stopped vLLM containers** (`vllm-gemma`, `vllm-qwen`) from prior modes. Stale containers take up disk.
5. ~~Grafana/Prometheus not running on Matrix~~ — **RESOLVED**: Grafana/Prometheus run on Thor. Matrix exporters are scraped by Thor.
6. ~~`switch.sh` mode names don't match the plan~~ — **RESOLVED**: `switch.sh` deleted; model manager uses plan mode names.

---

## Snapshot 2026-08-28 (supersedes the 2026-07-03 snapshot for current state)

> Captured 2026-08-28 after the Qwen3.8 promotion (2026-08-24), the media-pipeline
> launch (2026-08-26/27), and the ComfyUI legacy-model cleanup (2026-08-28).

## Host

| Field | Value |
|---|---|
| **Hostname** | matrix |
| **LAN IP** | 192.168.4.55 |
| **OS** | Ubuntu (LVM on NVMe) |
| **Disk** | 1.7 TB total, 540 GB used (34%) |
| **RAM** | 62 GiB total, ~7.4 GiB used, 54 GiB available |

## GPU

| Field | Value |
|---|---|
| **Model** | NVIDIA RTX PRO 5000 72GB Blackwell |
| **Driver** | 595.71.05 |
| **VRAM total** | 73,415 MiB |
| **VRAM used (steady, qwen-coder mode)** | ~56 GB (vLLM ~55 GB + ComfyUI idle ~0.7 GB) |

## Running Containers

| Container | Image | Port(s) | Role | Status |
|---|---|---|---|---|
| `qwen38` | vllm/vllm-openai:qwen4 | 8000 | Primary inference (Qwen4-35B-A3B FP8) | Running |
| `ollama` | ollama/ollama:latest | 11434 | Light inference + embeddings | Running |
| `comfyui_backend` | mmartial/comfyui-nvidia-docker:latest | 8188 | Image/video generation (Qwen-Image, LTXV, **Wan 2.2 I2V A14B**, SeedVR2, MMAudio, ACE-Step, XTTS) | Running |
| `media_pipeline` | media-pipeline:latest | 8189 | Media orchestrator API (storyboard→shots→assemble) | Running |
| `node-exporter` | prom/node-exporter:latest | 9100 | Metrics | Running |
| `dcgm-exporter` | nvidia/dcgm-exporter:latest | 9400 | GPU metrics | Running |

### Stopped (experiment leftovers — optional cleanup)

`qwen36`, `qwen38-fp8`, `qwen38-nvfp4`, `qwen36-long`, `qwen3-next-80b`, `qwen36-perf`, `qwen36-mtp`

## vLLM (active)

- **Model:** `Qwen/Qwen4-35B-A3B-FP8`, served as `qwen38-27b`
- **Image:** `vllm/vllm-openai:qwen4`
- **Compose:** `compose/qwen-coder.yml`
- **Context:** 262,144 tokens · **GPU mem util:** 0.95 · **Max seqs:** 5
- **KV cache:** nvfp4 + fp8 QSA indexer · **Prefix caching:** on · **Chunked prefill:** on
- **MTP:** 3 speculative tokens + `index_share_for_mtp_iteration`
- **Tool parser:** `qwen4` · **Reasoning parser:** `qwen4` (`preserve_thinking`)
- **Vision:** enabled (image + video) · **Throughput:** TBD (Qwen4 FP8 — benchmark pending)

## Ollama (active)

- **Configured models:** `gemma4:26b` (18 GB), `qwen3.6:27b` (17.4 GB), `nomic-embed-text:latest` (0.3 GB)
- **Active in LiteLLM:** `gemma4:26b` (as `matrix-gemma4-moe`, loaded on demand), `nomic-embed-text` (as `embeddings`)
- **Data dir:** `/home/chuck/data/ollama` (34 GB)

## Media Stack (new since 2026-07-03)

| Component | Location | Role |
|---|---|---|
| `media-pipeline` service | `media-pipeline/` (repo) | FastAPI orchestrator, port 8189; builds ComfyUI workflows programmatically (no JSON workflow files) |
| `metering` (in media-pipeline) | `media-pipeline/metering.py` (repo) | Work-unit metering since 2026-09-06: `GET /metrics` (Prometheus `media_*`), `jobs.jsonl` durable log, `user`/`client` attribution, `timeout` status; contract `docs/matrix_media_pipeline_api.md` §5 |
| `comfyui_backend` | `compose/comfyui.yml` (profile `image`) | ComfyUI + custom nodes (GGUF, SeedVR2, MMAudio, VideoHelperSuite, Manager) |
| `media-mcp-client` | `media-mcp-client/` (repo) | Pointer doc — the `mcp_media` MCP server (thin stdlib HTTP client + 22 FastMCP tools, forwards `user`/`client` identity for metering) lives in the homelab-ai-harness repo (`mcp/servers/media`) |
| Model data | `/home/chuck/data/comfyui/basedir/models/` | ~77 GB after 2026-08-28 cleanup (was ~110 GB); total comfyui workspace 109 GB (was 152 GB) |

**Cleanup 2026-08-28:** removed ~55 GB of obsolete models (SD1.5/SDXL/SVD checkpoints,
old LTXV 0.9.8 + SeedVR2 int8 builds, duplicate XTTS dir, junk VAEs), 6 legacy workflow
JSONs (1 kept as reference), 4 obsolete custom nodes, scratch/venv caches. All 25
pipeline models verified intact. See `docs/matrix_comfyui_media_api.md` changelog.

## Docker Compose Project

| Project | Status | Config Files |
|---|---|---|
| `compose` | running(6) | `compose/comfyui.yml`, `compose/qwen-coder.yml`, `compose/gemma4-moe.yml`, `compose/metrics.yml` |

## Model Storage

| Path | Size | Contents |
|---|---|---|
| `/home/chuck/data/models/hub/` | 168 GB | HuggingFace cache (vLLM model weights incl. Qwen3.8 NVFP4 + experiment candidates) |
| `/home/chuck/data/ollama/` | 34 GB | Ollama models (gemma4 + qwen3.6 + embeddings) |
| `/home/chuck/data/comfyui/` | ~156 GB | ComfyUI workspace (models ~118 GB — incl. Wan 2.2 I2V A14B Q5_K_M 2×10.8 GB + UMT5-XXL fp8 + Wan 2.1 VAE, 2026-10-31 — + run/ venvs + media_jobs) |

## Discrepancies / Notes (2026-08-28)

1. **`.env` `HF_TOKEN` is empty** — latent; only matters for future gated downloads (see `docs/matrix_manual_tasks.md`).
2. **`.env` legacy vars** `QWEN_VLLM_MODEL` / `QWEN_VLLM_GPU_MEM` are ignored (compose hardcodes values).
3. **ComfyUI venv/uv_cache live in `run/` (bind-mounted)** — the container entrypoint self-heals and rebuilds the venv on restart (verified 2026-08-28: restart repopulated venv + uv_cache in ~15 min). **After any venv rebuild**, run `scripts/comfyui_venv_deps.sh restart` — the fresh venv lacks custom-node deps (numba/librosa/gguf/imageio-ffmpeg) and resolves numpy 2.5, which breaks numba (comfyui-mmaudio import failure).
4. **`state/current_mode` = `qwen-coder`** (since 2026-08-23 experiment → qwen-coder switch).
5. **Metering live (2026-09-06)**: `media_pipeline` exposes `:8189/metrics` (Thor Prometheus scrape target) + `jobs.jsonl` at `/home/chuck/data/comfyui/run/media_jobs/metrics/`. Calibrated rates in `.env`: `MEDIA_PRICE_MPPIX_STEP_USD=0.000053`, `MEDIA_PRICE_MPPIX_FRAME_USD=0.0000058`, `MEDIA_PRICE_AUDIO_SEC_USD=0.000031`; storyboard at the current matrix-main / nemochonk-95b-mxfp4 rate ($3/M in / $15/M out). Kill switch `MEDIA_METRICS_ENABLED` (currently `true`). DCGM still frozen on driver 595.71.05 — power sampling uses `docker exec comfyui_backend nvidia-smi`.
6. **Wan 2.2 I2V A14B (2026-10-31)**: `Wan2.2-I2V-A14B-{HighNoise,LowNoise}-Q5_K_M.gguf` (2×10.8 GB) + `umt5_xxl_fp8_e4m3fn_scaled.safetensors` + `wan_2.1_vae.safetensors` added (+28.6 GB). `/shots model=wan14b`, 480p only (720p OOMs the 14 GB media gate), ~10–12 min/clip; server default via `MEDIA_SHOT_MODEL=wan14b` in `.env`. VRAM headroom guard in `server.py` auto-restarts `comfyui_backend` before music/tts when free VRAM < 8/2 GiB (post-wan-shot resident model). Docs: `docs/matrix_media_pipeline_api.md` §2/§4/§6/§9.

## Addendum (2026-09-07) — media-pipeline Part 1 build

Supersedes the `media_pipeline` role cell above ("storyboard→shots→assemble") and the
`media-mcp-client` row in §Media Stack:

- **`media_pipeline` (:8189)** now runs **12 job flows** (original 9 + `trim`, `freeze`,
  `caption` — CPU ffmpeg, no generative model, metered as model `ffmpeg` at 0 GPU work
  units) and **6 sync endpoints** (`info`, `upload_local`, `download`, `upload`,
  `dl_token`, `dl/{token}`). `/assemble` gained object shots, timestamped SFX list,
  `vo_start`, `loudnorm` (backward compatible). **No auth on :8189** (LAN trust; public
  auth is the Caddy layer on thor) — off-LAN pulls use signed `dl_token` URLs
  (HMAC-SHA256, path-bound, time-limited; `MEDIA_DL_SECRET` in `.env`). Canonical
  contract: `docs/matrix_media_pipeline_api.md`; change log:
  `/home/chuck/data/comfyui/run/media_jobs/PIPELINE_CHANGES.md`.
- **`media-mcp-client`** now exposes **17 MCP tools** (was 9): added `media_trim`,
  `media_freeze`, `media_caption`, `media_info`, `media_upload_local`,
  `media_download_url`, `media_upload_file`, `media_dl_token`, `media_fetch_dl`.
- **QA:** `media-pipeline/qa_part1.py` — 38/38 checks passing (fixtures in
  `media_jobs/qa_tests/`). Plan: `media_pipeline_gaps.md` (Part 1 complete;
  Part 2 = thor).

## Snapshot 2026-11-14 — 2-GPU (add_card_plan.md Phase 1/2)

Supersedes the GPU / Media / Ollama rows above for current state.

### GPUs

| GPU | Model | VRAM | PCIe | Tenant |
|---|---|---|---|---|
| 0 | NVIDIA RTX PRO 5000 72GB Blackwell | 73,415 MiB | Gen5 x8 (x16 pre-install) | vLLM `qwen38` daily driver (unchanged, `count: 1` → GPU 0) |
| 1 | NVIDIA RTX PRO 4000 Blackwell | 24,467 MiB | Gen5 x8 (link idles at Gen1) | Media pipeline (ComfyUI + media_pipeline) XOR Ollama copywriter, both `device_ids: ['1']` |

- Driver 595.91.07 (already Blackwell-capable; no driver change needed — verified).
- Both cards dropped to x8 on 2nd-card install (mobo manual; confirmed by
  `pcie.link.width.current = 8` on both). No impact on media/copywriter/vLLM
  (all-in-VRAM workloads); Flash-Next x8 delta measured in Phase 5 vs the Phase 0b
  x16 baseline.
- GPU pinning (verified in-container 2026-11-14): `comfyui_backend` and `ollama`
  see **only** the RTX 4000; `qwen38` sees **only** the RTX PRO 5000.

### Compose layout (Phase 1)

| File | Role |
|---|---|
| `compose/comfyui.yml` | **Active** media compose — GPU 1, `device_ids: ['1']`, no `--reserve-vram` (full 24 GB) |
| `compose/gemma4-moe.yml` | **Active** Ollama compose — GPU 1, `device_ids: ['1']`, copywriter gemma4:31b (26B MoE kept as fast option) |
| `compose/legacy/compose.comfyui-gpu0.yml` | Archived pre-Phase-1 GPU 0 media variant — `legacy-daily` rollback (Phase 3) |
| `compose/legacy/compose.gemma4-moe-gpu0.yml` | Archived pre-Phase-1 GPU 0 Ollama variant — `legacy-daily` rollback (Phase 3) |

`scripts/model-manager` unchanged (it hardcodes the canonical paths, which now pin
GPU 1). `media-pipeline/qa_wan_phase1.py` gained `--gpu N` (default 1) — VRAM
sampling is per-GPU (`nvidia-smi -i`), required for 2-GPU.

### Observability (Phase 2)

- dcgm-exporter (:9400) re-verified after the driver bump: full DCGM field set
  (util, FB_USED/FREE, power, temp, clocks, XID) exported **per GPU index** for
  both cards. Thor Prometheus target `matrix:9400` UP; `DCGM_FI_DEV_GPU_UTIL`
  returns series for `gpu="0"` and `gpu="1"`.
- **Thor-side handoff (pending):** Grafana 2-GPU panels — split the single-GPU
  panels by the `gpu` label (0 = daily LLM, 1 = media/copywriter); suggested
  queries: `DCGM_FI_DEV_GPU_UTIL{gpu="0"}`, `DCGM_FI_DEV_GPU_UTIL{gpu="1"}`,
  `DCGM_FI_DEV_FB_USED{gpu="0"}`, `DCGM_FI_DEV_FB_USED{gpu="1"}`,
  `DCGM_FI_DEV_POWER_USAGE{gpu=~"0|1"}`, `DCGM_FI_DEV_GPU_TEMP{gpu=~"0|1"}`.
  (Grafana :3000 is not reachable from Matrix — LAN-only on Thor.)

### Phase 1 QA (GPU 1 parity)

- `qa_wan_phase1.py 480 --gpu 1` (Wan 2.2 I2V A14B Q5_K_M dual-expert, 832×480,
  81f, seed 42): **success** — peak 15,961 MiB / delta 15,617 MiB (15.2 GB) on the
  dedicated card vs GPU 0 baseline 2026-10-25 (peak delta 14,266 MiB; wall 615 s);
  GPU 1 wall 1055 s (1.7× — the 4000's lower memory bandwidth; expected per
  add_card_plan.md §4.3.9). 7.5 GB headroom at peak. Output verified identical
  specs to the GPU 0 clip: 832×480 h264 16 fps, 81 frames, 5.0625 s, 2.01 MB
  (`basedir/output/wan22_p1_832x480_00002.mp4`). Log: `state/qa_wan_phase1_gpu1_480.log`.
- vLLM steady state unchanged during the GPU 1 run: 56,158 MiB on GPU 0,
  responding on :8000 (~92 tok/s single-stream probe, x8 link).
- Ollama on GPU 1: `nomic-embed-text` (768-dim vectors) + `gemma4:31b` copywriter
  verified — 31B loads in ~46 s, 22,021 MiB resident at 32K ctx (2.4 GB headroom),
  ~30 tok/s decode. **Note:** gemma4:31b is a reasoning model — short `num_predict`
  budgets come back as empty `content` with the text in the `thinking` field; the
  copywriter alias (Phase 3/4) needs a generous budget.

## Snapshot 2026-11-21 — Phase 3 (modes + ops parity, add_card_plan.md)

### Mode machinery is now 2-GPU aware

- `scripts/model-manager` modes: **`daily` redefined** = `matrix-coder
  media-gpu1 ollama-copywriter-gpu1 embeddings` (the 2-GPU steady state — GPU 0
  daily driver + GPU 1 media XOR copywriter; the GPU 0 profile swaps in Phase 4/5).
  **`legacy-daily` added** = `matrix-coder matrix-gemma4-moe embeddings` (the
  single-card rollback target; media reachable via the `images` mode). Active mode
  remains `qwen-coder` until Phase 4 switches to the new `daily`.
- `cmd_mode_switch` treats the `media-pipeline` backend as the ComfyUI family
  (media-gpu1 is the ComfyUI compose's companion service) — switching to `daily`
  **keeps** the running media stack instead of stopping it.
- New `model-manager gpu1 {status|swap <media|copywriter>}` — explicit swap of the
  two GPU 1 XOR tenants (the implicit case is Ollama idle-unload + headroom guard).
- `profile validate` now FAILs on a `gpu: 1` profile whose compose lacks the
  `device_ids` pin (mis-pin catch). Verified: `media-gpu1` + `ollama-copywriter-gpu1`
  both PASS (compose pins to GPU 1).
- `preflight.sh` 2-GPU aware: both-GPUs-visible check for modes containing `gpu: 1`
  profiles; per-GPU VRAM budget — GPU 0 additive (58 GB ≤ 71.7 GB for `daily`),
  GPU 1 XOR tenants checked individually (media 16 GB / copywriter 21.5 GB ≤ 23.9 GB
  card). `legacy-daily` / `qwen-coder` / `experiment` preflight all PASS (regression
  intact).
- **Pre-existing bug fixed:** `docker compose … --profile image --timeout 30 down`
  — `--timeout` is a `down` subcommand flag in Compose v5 (v5.8.0); the old position
  made every ComfyUI stop fail with `unknown flag` (silently swallowed by `|| true`).
  5 call sites fixed; caught by the Phase 3 drill.

### Rollback drill (timed, logged — `state/phase3_drill_20261121.log`)

- qwen-coder → legacy-daily: 35 s (media stack stopped, gemma4:26b loaded).
- legacy-daily → qwen-coder: 2 s (gemma4:26b unloaded).
- `media up` restore: 10 s. `gpu1 swap copywriter` → `gpu1 swap media` cycle
  verified (media down/up, healthy).
- **matrix-coder clients: zero disruption** — vLLM `qwen38` container untouched
  throughout (`State.StartedAt` 2026-11-21T03:35:03Z identical pre/post; vLLM
  "keep" path when both modes share the `matrix-coder` profile); :8000 served
  `qwen38-27b` at every check. Media pipeline down ~2 min during the drill
  (expected — `legacy-daily` has no media tenant), restored.
- `switch_log.md` gained the drill entries (all "success").

### homelab.sh (§7.1) — RESOLVED 2026-11-21

- **It is `scripts/model-manager`** (Chuck: no separate wrapper script exists —
  the mode-switch entry point is the model-manager script itself). The earlier
  "not found on matrix" search was looking for a script that doesn't exist.
- Integration contract verified: `model-manager mode switch --yes
  {legacy-daily|daily|experiment}` works for all three modes (drill exercised
  `legacy-daily`; `daily`/`experiment` via plan display + preflight). The script
  header documents this as the external call shape.

## Snapshot 2026-11-21 (later) — post-Phase-3 updates (add_card_plan.md v1.0)

### Copywriter context flexed 32K → 64K (measured)

- gemma4:31b on the 24 GB card: **22,021 MiB @ 32K, 22,047 @ 40K, 22,157 @ 64K,
  22,125 @ 128K** (all with ComfyUI's ~334 MiB context resident). Gemma 4's KV
  cache is tiny (~4 MiB/1K tokens — GQA), so context is nearly free on this card.
- **Default budget: 64K** (~2.3 GB headroom; ~2.0 GB with nomic-embed-text
  co-resident). **128K verified loadable** if a bigger budget is ever needed.
- `models/profiles/ollama-copywriter-gpu1.yaml` + `compose/gemma4-moe.yml`
  comments updated. (The LiteLLM alias entry, when added, should pass
  `num_ctx: 65536`.)

### Ollama model set (after dropping qwen3.6:27b)

| Model | Size | Role |
|---|---|---|
| `gemma4:31b` | 20 GB | copywriter (GPU 1, 64K ctx) |
| `gemma4:26b` | 17 GB | fast option (legacy-daily / swap) |
| `nomic-embed-text:latest` | 274 MB | RAG embeddings |

`qwen3.6:27b` (17 GB) dropped 2026-11-21 — 16 GB disk freed (771→755 GB used).
Docs-only references (no compose/profile/model-manager callers).

### PCIe / power answers (Chuck's questions)

- **Why "1x PCI speed"?** Idle state — ASPM drops the link to **Gen1** when the
  card is idle; **under load it negotiates Gen5 x8** (verified 2026-11-21 with a
  torch matmul load: `gen.current=5, width=8, util=100 %`). x8 is the slot's
  wired maximum (mobo manual); the card's port is x16-capable but the slot isn't.
  Nothing to fix. Card TDP 145 W on the 600 W PSU — ample margin.
- **Monitoring quirk:** after a short load burst, `utilization.gpu` (nvidia-smi
  + DCGM) can stick at 100 % while the card is actually idle (power ≈ 5 W,
  temp 49 °C, processes at 0 % CPU). Clears on CUDA context unload (tested:
  `ollama stop` → back to 0 %/180 MHz/Gen1) or reboot. Data-quality caveat for
  the Grafana GPU 1 util panel — power/temp are the reliable idle indicators.
- **4000 SKU:** RTX PRO 4000 Blackwell 24 GB (plan §7.3 settled).

### Phase 0b resolved — x16 baseline already captured

- The **Experiment 8 valid rerun (2026-11-14 00:04–00:18 UTC) is the Phase 0b
  x16 baseline** — it ran before the 4000 was added (boot-journal evidence: the
  experiment's boot enumerated only the 5000; the 4000 appeared after the 01:30
  reboot via hot-plug, before the 04:10 Phase 1 pinning).
- **Anchor for the Phase 5 x8 delta: 291.4 tok/s** (512 tok × 20, x16),
  TTFT 47.4/55.0 ms, stress 22.0 req/s @ 4 concurrent, quality 4/5.
- Remaining 0b question (QSA sparse attention at long context) is
  link-width-independent → folds into the Phase 5 x8 run.

### Grafana (Phase 2 closed)

- **2-GPU panels imported on Thor 2026-11-21 (Chuck)** per
  `docs/thor_2gpu_grafana_handoff.md` + dashboard JSON. Phase 2 is now fully
  complete (exporter + Prometheus + Grafana).

### Phase 4 — bumped 27B daily live (gate passed)

- **`qwen38` recreated 16:47 UTC** with the bumped config (agent-down window —
  the container serving the agent; ~4 min to healthy):
  `--gpu-memory-utilization 0.95` (was 0.75), `--max-num-seqs 5` (was 3 —
  user priority: concurrent seqs > context), `--max-model-len 262144`
  (was 196608 — 256K, "okay" per user).
- **Startup (clean):** KV pool **42.47 GiB = 1,218,373 tokens** —
  "Maximum concurrency for 262,144 tokens per request: 4.65x" (the pool, not
  max-num-seqs, is the real concurrency limit; at 30–60K agent contexts it's
  20–60x). Weights 22.54 GiB + activation 2.54 GiB + graphs 0.2 GiB.
  nvidia-smi ~69.1 GiB (pre-allocated KV pool + CUDA context — expected at
  0.95; idle usage is 0.0 %).
- **Gate:** tool call PASS (0.6 s); benchmark (same methodology as the
  123.95 baseline — completions, streaming, 512 tok × 10): **136.74 tok/s
  mean, 130.25–141.78** (`data/benchmarks/results/20261121_165352`) = +10.3 %.
  Idle 16.8 W / 56 °C / 0 % util; no preemption warnings; prefix cache ~88 %.
- **0.97/seqs-6 step: evaluated, held** — +~4 % KV for free headroom dropping
  ~2 GB → ~0.6 GB (below the ~1 GB safety target). Revisit only if 5
  concurrent sessions queue.
- **Rollback (partial 14 GB media config):**
  `compose/legacy/compose.qwen-coder-075-14gb-media.yml` — the 0.75 config
  that left ~14 GB on GPU 0 for the small queued media pipeline (pre-2-GPU).
  `docker compose -f compose/legacy/compose.qwen-coder-075-14gb-media.yml up -d`
  (mutually exclusive with the active `compose/qwen-coder.yml`).
- Draft `compose/qwen-coder-bumped.yml` promoted to canonical
  `compose/qwen-coder.yml` + `models/profiles/matrix-coder.yaml` (both modes —
  `daily` and `qwen-coder` — use the profile).

### Phase 4 — rollback path verified + baseline promoted (drill)

- **`legacy-daily` mode now = the smaller-footprint daily** (new
  `matrix-coder-partial` profile: 0.75/seqs3/192K, same model + served name
  `qwen38-27b`). `model-manager mode switch --yes legacy-daily` is the
  one-command rollback — transparent to clients (the LiteLLM alias serves
  `qwen38-27b` either way). Preflight 24 PASS / 0 FAIL.
- **Phase 4 drill (`state/phase4_drill_20261121.log`):** pre-freed GPU 1
  (`docker restart comfyui_backend` — ComfyUI models resident ~11 GB from the
  day's QA runs; the 17 GB gemma4:26b load needs the card mostly free).
  qwen-coder → legacy-daily **187 s**: partial verified (max_model_len
  **196608**, GPU 0 **56.2 GB**, gemma4:26b loaded 100 % GPU). → qwen-coder
  **147 s**: bumped verified (max_model_len **262144**, GPU 0 **70.8 GB**).
  Media stack restored ~15 s (the switch stops it — converge-to-target,
  intended per the Phase 3 drill procedure).
- **Baseline promoted** (`benchmark.sh --update-baseline`, run
  `20261121_171732`, `data/benchmarks/baseline/summary.json`): TTFT
  **28.8 ms** (was 35.52), **136.47 tok/s** mean (was 123.95), stress
  4-concurrent **36.7 req/s (was 23.9 — +54 %** — the seqs bump paying off
  under concurrency), 80/80 stress OK. VRAM 70.8 GB (by design at 0.95).
