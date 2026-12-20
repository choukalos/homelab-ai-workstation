# Basalt engine — configs & tooling (Experiment 15+)

Git-managed home for the **Basalt** native inference engine (v0.9.0,
github.com/jesdga95/basalt — purpose-built for SM120 Blackwell). Everything
operational about Basalt that is small enough for git lives here; the big
binary artifacts stay host-side.

## Protocol (non-negotiable — see EXPERIMENTS_RESULTS.md Exp 15)

- Experiments run **only on GPU 0 (RTX PRO 5000, 72 GB)**. The daily vLLM
  container (`qwen38`) is stopped for the window; the card is dedicated to
  the experiment. **No peer-GPU usage** (the RTX PRO 4000 stays out of it).
  **GPU 1 tenants stay up** (media pipeline, ComfyUI, ollama copywriter —
  second card; chuck keeps copywriter access during the window, 2026-12-20).
  If a specific experiment hits the host RAM wall, stop GPU 1 tenants
  manually for that window (`model-manager media down`).
- MoE models that outgrow VRAM use Basalt's expert tiering:
  **VRAM → host RAM → SSD** if the engine supports it. A 95B-class model is
  a single-card problem, not a multi-GPU problem.
- Basalt serves on **127.0.0.1:8001** (bench-local). The daily owns :8000.
- **GATE rule (2026-12-20 incident):** before any benchmark, prove the served
  pack matches the candidate — `model-manager basalt start` enforces this
  automatically; manual starts must `curl :8001/v1/models` and verify the
  model name before benchmarking. A run whose served pack doesn't match its
  label is moved, not kept.

## Layout

| Path | What | Tracked? |
|---|---|---|
| `basalt/configs/*.json` | One serving config per candidate model (absolute pack paths) | ✅ git |
| `basalt/start-basalt.sh` | Launch wrapper (env + `basalt serve`) — the ONLY start path | ✅ git |
| `basalt/packs.json` | Pack registry: HF repo, filename, local path, size, status | ✅ git |
| `/home/chuck/data/models/basalt/basalt-v0.9.0-linux-x64/` | Engine release archive | ❌ host |
| `/home/chuck/data/models/basalt/cuda-libs/` | cuBLAS 13 (extracted .deb, see below) | ❌ host |
| `/home/chuck/data/models/basalt/models/` | `.basalt` packs (20–60 GB each) | ❌ host |

## Commands (model-manager — the single entry point)

```
model-manager basalt status                # is :8001 up? what's served? which config?
model-manager basalt prepare <PROFILE>     # NO DOWNTIME: verify pack + config,
                                           #   basalt config check, record state
model-manager basalt start <PROFILE> [--yes]  # downtime window: stop daily +
                                           #   media/comfyui + ollama, prepare,
                                           #   launch, wait, GATE, set experiment state
model-manager basalt stop [--yes]          # kill basalt, restore daily, clear state
```

`model-manager experiment start --profile <NAME>` / `experiment switch <NAME>`
dispatch to the Basalt flow automatically when the profile's `backend:` is
`basalt` — the compose path is unchanged for vLLM profiles.

Benchmark after start (see profile runbooks):

```
./scripts/benchmark.sh --endpoint http://localhost:8001/v1 \
  --candidate <candidate> --wb-tier full --variant <variant>
```

## Configs

Each config in `configs/` is a v2 Basalt config for ONE candidate, with
**absolute pack paths** (so it works from any CWD). Fields we standardize on:

- `gpu: "0"` — always GPU 0 (protocol above)
- `max-context: 262144` — matches the vLLM experiment configs so A/B is
  like-for-like (raise per-model once validated)
- `kv: "int8"` — Basalt default; `nvfp4` is a variant to try (daily uses
  nvfp4 KV)
- `alias` — the served model name; MUST match the profile's
  `health.expected_model_name` (that's what the GATE checks)

Validate any config without starting:

```
LD_LIBRARY_PATH=/home/chuck/data/models/basalt/cuda-libs/usr/local/cuda-13.1/targets/x86_64-linux/lib \
  /home/chuck/data/models/basalt/basalt-v0.9.0-linux-x64/bin/basalt \
  config check basalt/configs/<name>.json
```

## cuBLAS 13 (the "cuda-libs" question)

Basalt v0.9.0 is a **native binary built against CUDA 13**; the host distro
ships cuBLAS 12 only. We do NOT install system-wide CUDA 13 and we do NOT
touch the vLLM containers — they bundle their own CUDA runtime (cuBLAS/cuDNN)
inside the image and never use host libraries, so there is nothing to
"update" there. The fix is scoped to the one process that needs it:

- `libcublas-13-1_13.2.2.2` .deb (NVIDIA CUDA 13 repo) extracted to
  `/home/chuck/data/models/basalt/cuda-libs/` (no sudo needed)
- `start-basalt.sh` exports `LD_LIBRARY_PATH` for the basalt process only

If Basalt later needs a newer cuBLAS, bump the .deb in that one directory and
update this note. The host **driver** (595.112.07, CUDA 13.2 generation) is
the only shared piece and is already current.

## State

- `state/basalt_active` — `<profile> <config> <timestamp>` (written by
  prepare/start; cleared by stop/rollback)
- Basalt experiments also set the normal experiment state
  (`state/active_experiment`, mode=experiment) so `benchmark.sh`
  auto-targeting and `model-manager status` work unchanged.
- Launch log: `/home/chuck/data/models/basalt/basalt-<profile>.log`
