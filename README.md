# Matrix — AI Compute Appliance

> Matrix is a dedicated GPU inference appliance. Thor is the stable platform layer. Matrix is the model engine.

## Architecture

```
Thor clients & tools
  → Thor LiteLLM (stable API surface)
    → Matrix model profiles
      → Basalt (daily) / vLLM (rollback) / Ollama / ComfyUI runtimes
        → GPU 0: RTX PRO 5000 72 GB (primary LLM: Basalt `main` / vLLM `daily`)
        → GPU 1: RTX PRO 4000 24 GB (media pipeline XOR Ollama copywriter)
```

> 2-GPU since 2026-11-14: GPU 0 is dedicated to the primary LLM; GPU 1 runs the
> media pipeline (ComfyUI) XOR the Ollama copywriter (gemma4:31b), both pinned
> via `device_ids: ['1']`. See [Runtime Modes](docs/matrix_runtime_modes.md).

## Runtime

| Component | Service | Port | Role |
|---|---|---|---|
| **Basalt** | native `basalt-daily` | 8000 | Production daily (`nemochonk-95b-mxfp4`, GPU 0; promoted 2026-12-21) |
| **vLLM rollback** | qwen38 (stopped) | 8000 | Legacy Qwen3.8-27B NVFP4 daily / rollback target |
| **Ollama** | ollama | 11434 | Copywriter (Gemma4 31B, GPU 1, XOR media) + fast option (Gemma4 26B MoE) + embeddings |
| **node-exporter** | node-exporter | 9100 | System metrics |
| **dcgm-exporter** | dcgm-exporter | 9400 | GPU metrics (per-GPU index, both cards) |
| **ComfyUI** | comfyui_backend | 8188 | Image generation + editing (Qwen-Image; GPU 1, dedicated 24 GB) |
| **Media pipeline** | media_pipeline | 8189 | Media orchestrator (storyboard→shots→TTS/music/SFX→upscale→assemble + film projects); drives ComfyUI, runs in a Docker container managed by model-manager |

All ports are LAN-only. Never exposed publicly.

## Current Mode: `main`

> Check live mode with `cat state/current_mode` (source of truth). The Basalt daily swap completed 2026-12-21; see [the swap runbook](docs/basalt_daily_swap_runbook.md).

- **matrix-main / matrix-main-fast** — NemoChonk 95B-A7B Preview MXFP4 via native Basalt on GPU 0 (production primary; served id `nemochonk-95b-mxfp4`)
- **matrix-coder / matrix-coder-fast** — legacy qwen38 vLLM aliases retained for rollback; they require a Thor-side auth cleanup before use against Basalt
- **embeddings** — Nomic Embed Text via Ollama (GPU 1)
- **matrix-gemma4-moe / copywriter** — Gemma4 31B on GPU 1 (on demand, XOR the media pipeline — the headroom guard stops it for GPU work); Gemma4 26B MoE kept as the fast option
- **media pipeline** — ComfyUI + media-pipeline on the dedicated GPU 1 (24 GB; image/video/music generation, film projects)

## Modes

| Mode | vLLM (GPU 0) | Ollama (GPU 1) | Media stack (GPU 1) | Use Case |
|---|---|---|---|---|
| `main` | Basalt NemoChonk 95B MXFP4 (`nemochonk-95b-mxfp4`) | Gemma4 31B copywriter + embeddings | ✅ (XOR copywriter) | Current production daily |
| `daily` | Qwen3.8-27B NVFP4 (0.95/seqs5/256K) | Gemma4 31B copywriter + embeddings | ✅ (XOR copywriter) | Legacy vLLM daily / rollback |
| `qwen-coder` | Qwen3.8-27B NVFP4 (0.95/seqs5/256K) | embeddings only | ✅ | Max coding performance |
| `llms` | Qwen3.8-27B NVFP4 | Gemma4 + embeddings | ✅ | Multi-model tool experiments |
| `experiment` | Candidate model | embeddings | ✅ (full 72 GB GPU 0) | Test new models |
| `legacy-daily` | Qwen3.8-27B NVFP4 (0.75/seqs3/192K — partial) | Gemma4 26B + embeddings | ✅ (GPU 0, pre-2-GPU layout) | Rollback target (single-card-era config) |

> The media stack runs on the **dedicated GPU 1** (24 GB) — no VRAM sharing with the
> primary LLM. The Ollama copywriter and the media pipeline are **XOR tenants** on GPU 1
> (idle-unload + headroom guard + `model-manager gpu1 swap`). The **media-pipeline**
> service (port 8189) orchestrates the full media flow on top of ComfyUI and is managed
> as a unit with ComfyUI (see [ComfyUI Media API](docs/matrix_comfyui_media_api.md) and
> `media-pipeline/`).

### Switching Modes

```bash
# Check current mode
./scripts/model-manager status

# Switch modes (interactive)
./scripts/model-manager mode switch <MODE>

# Switch non-interactively
./scripts/model-manager mode switch --yes <MODE>

# Roll back to previous mode
./scripts/model-manager mode rollback

# --- Experiments ---
# List available experiment profiles
./scripts/model-manager experiment list

# Start a named experiment (uses pre-configured profile)
./scripts/model-manager experiment start --profile <PROFILE>

# Start an ad-hoc experiment with a model path
./scripts/model-manager experiment start <MODEL_PATH>

# Switch between experiments (no rollback needed)
./scripts/model-manager experiment switch <EXPERIMENT>

# View experiment profile details
./scripts/model-manager experiment show <PROFILE>

# View experiment history log
./scripts/model-manager experiment archive
```

### Experiment Profiles

Named experiments are defined by a YAML profile and a Docker Compose file:

| Profile | Model | VRAM | Notes |
|---|---|---|---|
| `experiment-qwen4-35b-fp8` | Qwen4-35B-A3B FP8 (official) | full 72 GB GPU 0 | **Former daily 2026-12-05..19, demoted 2026-12-19** (ungated — no benchmark run). vLLM qwen4 image, port 8128, `--endpoint` auto-resolved by `benchmark.sh`. THE only Qwen4 experiment (Q8 variant retired 2026-12-20, never run). |
| `experiment-muse-glimmer-30b-nvfp4` | Muse-Glimmer-1.5-30B-NVFP4 | ~19 GiB | **PARKED (Experiment 13)** — listing placeholder, no compose; vLLM support = draft PR. Basalt trial first (Experiment 15). |
| `experiment-mistral5-nemochonk-95b-mxfp4` | Mistral 5 Nano / NemoChonk 95B-A7B | ~58 GiB + host/SSD expert tiering | **PROMOTED to the production daily 2026-12-21** through `matrix-main` / Basalt; the experiment profile remains as the candidate record. |
| *(none else — 2026-12-20)* | — | — | Qwen4 Q8_0 GGUF (Experiment 12) **retired 2026-12-20, never run** — profile + compose + bench script removed; 59 GiB weights retained on disk. The Qwen3.8-Flash-Next candidate (Experiments 7/8/10) was **closed 2026-11-29 without promotion** (VRAM wall on the 72 GB card; needs the 128 GB RAM upgrade — revisit then; ~175 GB QNF weights retained). The bumped 27B NVFP4 daily (0.95/seqs5/256K) stays. |

> **Note:** The `--profile` flag lets you jump between experiments without rolling back to production. Use `mode rollback` to return to the previous production mode.

> **Removed profiles:** Nemotron-3-Nano (Mamba-2/Transformer not vLLM-compatible) and Qwen3-Next NVFP4 (TensorRT-LLM-only format) were removed during compatibility research. **2026-09-27:** all remaining round-1/Qwen3.8-round experiment profiles + compose files removed (results in EXPERIMENTS_RESULTS.md); experiments 3 & 6 dropped (old models), 4 & 5 superseded by Qwen3.8. **2026-11-29:** the Flash-Next candidate (Experiments 7/8/10) closed without promotion — its compose files + profiles removed; the `experiment.yaml` template remains. **2026-12-05:** the Qwen4 NVFP4 experiment 11 (never run, judged worse than the daily) closed — checkpoint + compose + profile + prep script removed; superseded by `experiment-qwen4-35b-q8` (Experiment 12). **2026-12-19:** the Qwen4 FP8 daily (2026-12-05..19) demoted — 27B NVFP4 restored as daily; FP8 retained as `experiment-qwen4-35b-fp8`. **2026-12-20:** the Q8 GGUF experiment 12 (never run) retired — compose + profile + bench script removed; the FP8 variant is the only Qwen4 experiment. Glimmer (Exp 13) remains parked; NemoChonk (Exp 14) was promoted to the Basalt `main` daily on 2026-12-21.

## Directory Layout

```
home/
  compose/              # Docker Compose configs (canonical)
    qwen-coder.yml      # vLLM Qwen3.8-27B NVFP4 (legacy daily / rollback)
    gemma4-moe.yml      # Ollama (gemma4 + embeddings)
    experiment.yml      # vLLM template (copy & edit)
    comfyui.yml         # ComfyUI (Qwen-Image create + edit) + media-pipeline orchestrator
    metrics.yml         # node-exporter + dcgm-exporter
    experiments/        # Named experiment compose files (empty since 2026-11-29 — QNF candidate closed; `experiment.yml` template is the starting point)
    legacy/             # Archived pre-migration files
  models/profiles/      # Declarative model profiles
    experiment-*.yaml   # Experiment profile definitions
  scripts/              # Operational tools
    model-manager       # Mode switching & state management
    preflight.sh        # Pre-launch validation
    benchmark.sh        # Unified benchmark wrapper (perf + workbench quality; see benchmark_todo.md)
    benchmark/          # Workbench suite v1: tasks, graders, collector (quality side)
    matrix_health.sh    # Quick health checks
    comfyui_venv_deps.sh # Reinstall custom-node deps after a ComfyUI venv rebuild (numpy<2.5 pin)
    backup/              # Lego NAS backup: rsync-over-CIFS snapshots (docs/matrix_backup.md + backup/README.md)
  docs/                 # Design docs & reference materials
  media-pipeline/       # Media orchestrator service (Docker build context: server.py, workflows.py, Dockerfile)
  media-mcp-client/     # Pointer to the mcp_media MCP server (source of truth: homelab-ai-harness repo, mcp/servers/media)
  data/benchmarks/      # Benchmark baseline + result snapshots
    workbench/          # Quality-suite collected runs + leaderboard.jsonl
  state/                # Runtime state (gitignored)
    experiment_archive.md  # Experiment start/end history
  EXPERIMENTS_RESULTS.md # Experiment round results & promotion history
  TODO.md               # Consolidated open work
  nas_backup_plan.md    # NAS backup plan: Lego → Athena (Synology) → USB/FireSafe (Phase 1/2 = user, Phase 3 = agent)
  .env                  # Environment vars (gitignored)
```

## Key Principles

- **Thor LiteLLM is the stable API** — clients never call Matrix ports directly
- **One primary endpoint** — port 8000 is stable; `matrix-main` is the current daily alias and `matrix-coder` is the legacy rollback alias
- **Experiment slot is transparent at the endpoint** — a new model on port 8000 does not require a Matrix port change; Thor alias auth/model settings still need review
- **Matrix is compute-only** — no orchestration, reverse proxy, or app hosting
- **Modes are manual** — operator decides when to switch; no auto-switching
- **Metrics never stop** — node-exporter and dcgm-exporter are always running

## Quick Reference

| Task | Command |
|---|---|
| Check all services | `./scripts/model-manager health` |
| List profiles | `./scripts/model-manager list` |
| Validate a profile | `./scripts/model-manager profile validate <NAME>` |
| Run preflight | `./scripts/model-manager preflight <MODE>` |
| Run benchmarks | `./scripts/benchmark.sh` (auto-targets the active experiment or daily) |
| Grade collected workbench runs | `./scripts/model-manager judge score` |
| Show profile details | `./scripts/model-manager profile show <NAME>` |
| List experiments | `./scripts/model-manager experiment list` |
| Start experiment | `./scripts/model-manager experiment start --profile <NAME>` |
| Switch experiments | `./scripts/model-manager experiment switch <NAME>` |
| Experiment history | `./scripts/model-manager experiment archive` |
| Health check (JSON) | `./scripts/matrix_health.sh --json` |
| Rebuild media-pipeline | `./scripts/model-manager rebuild media-pipeline` |

## Docs

Detailed design docs are in `docs/`:

- [Runtime Modes](docs/matrix_runtime_modes.md) — Per-mode operational guides
- [Basalt Daily Swap Runbook](docs/basalt_daily_swap_runbook.md) — current daily verification, auth, and rollback
- [Model Manager](docs/matrix_model_manager.md) — CLI design & mode switch flow
- [Thor Contract](docs/matrix_thor_contract.md) — Integration contract between Thor and Matrix
- [Optimization Profiles](docs/matrix_optimization_profiles.md) — Arg rationale & VRAM budget
- [vLLM Features](docs/matrix_vllm_features.md) — Feature status & eval plans
- [ComfyUI (Images)](docs/matrix_images_mode.md) — ComfyUI operational guide
- [ComfyUI Media API](docs/matrix_comfyui_media_api.md) — media pipeline tooling contract (images, video, TTS, music, SFX, upscale, assemble)
- [Media-Pipeline API](docs/matrix_media_pipeline_api.md) — port 8189 contract: endpoints, job model, queue, VRAM budget, metering (incl. TTS voice library, 2026-09-25)
- [Book-to-audiobook pipeline](docs/audiobook_pipeline.md) — EPUB/folder/MOBI/PDF intake, resumable chapter narration, and chaptered M4B output
- [MCP Media Client](media-mcp-client/README.md) — the `mcp_media` MCP server (thor): source of truth is [`mcp/servers/media`](https://github.com/choukalos/homelab-ai-harness/tree/main/mcp/servers/media) in the homelab-ai-harness repo (22 tools, submit-and-poll, voice library, Qwen-Image-2.1 defaults)
- [Monitoring](docs/matrix_monitoring_health.md) — Health endpoints & metrics
- [Benchmark redesign](benchmark_todo.md) — workbench quality suite + wrapper design (current); [Benchmark Plan](docs/matrix_benchmark_plan.md) — historical perf-harness design
- [Embeddings Decision](docs/matrix_embeddings_decision.md) — Matrix vs. Thor placement decision
- [Inventory](docs/matrix_inventory.md) — Append-only system snapshots
- [Backup](docs/matrix_backup.md) — `/home/chuck/data` → Lego NAS: design, scope decisions, incident history (operations: `scripts/backup/README.md`)
- [Backup Chain Plan](docs/backup_chain_plan.md) — Lego → Athena (Synology) + 3× USB drives: full inventory, Comcast cleanup, design reference (pending Athena access)
- [NAS Backup Plan](nas_backup_plan.md) — the execution plan: plain rsync mirror of Lego on Athena (no Hyper Backup — dropped 2026-09-27) + USB/FireSafe copies. Phase 1 (user: Lego cleanup), Phase 2 (user: Athena mirror share setup), Phase 3 (agent: mirror sync + USB/FireSafe scripts + failover runbook)
- [Manual Tasks](docs/matrix_manual_tasks.md) — Operator-approval tasks (resolved + open)
- [Validation Log](docs/matrix_validation_log.md) — Post-change validation evidence
- [TODO](TODO.md) — Consolidated open work
- [Experiment Results](EXPERIMENTS_RESULTS.md) — Experiment rounds, fixes, promotions
