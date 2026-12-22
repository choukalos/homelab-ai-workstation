# Matrix Model Manager — Design Doc

> Created: 2026-07-03
> Status: Implemented. Current production daily is `main` (native Basalt on :8000, promoted 2026-12-21); qwen38 vLLM remains the `daily` rollback path.

## What It Is

A shell script at `/home/chuck/homelab/scripts/model-manager` that reads declarative
profile YAMLs and orchestrates safe mode switches, health checks, and rollbacks.

**It is NOT an automation daemon.** Every mode switch requires an explicit operator
command. The manager's job is to make that switch *safe*, *logged*, and *repeatable*.

## Command Interface

```text
model-manager status                    # Current active mode + running profiles
model-manager list                      # All available profiles (active + planned)
model-manager mode current              # Show current mode
model-manager mode switch <MODE>        # Switch to a mode (interactive confirmation)
model-manager mode rollback             # Rollback to last known good mode
model-manager profile show <PROFILE>    # Show a profile's full spec
model-manager profile validate <P>      # Validate a profile's compose/args/env
model-manager health                    # Check all running services
model-manager media <up|down|status>    # Start/stop/check media pipeline (+ ComfyUI)
model-manager preflight <MODE>          # Run preflight checks without switching
model-manager benchmark <PROFILE>       # Run benchmark harness against a profile
model-manager rebuild [SERVICE]        # Rebuild a service image from source + recreate (default: media-pipeline)
```

> **`rebuild`** (added 2026-08-27): rebuilds a service's Docker image from its build context and
> recreates the running container, so code changes go live without a manual `docker build`/`up`.
> `media-pipeline` is the default. ComfyUI stop uses `--profile image down` (profile services need the
> profile flag or a bare `down` silently no-ops).

> **`media <up|down|status>`** (added 2026-11-13): direct media-pipeline + ComfyUI controls. The
> services live under compose profile `"image"`, so a bare `docker compose up`/`down` without
> `--profile image` silently no-ops — these wrappers always pass the profile flag.

> **2026-11-13 reliability fixes** (after the flash-next experiment incident):
> - `experiment start` now stops the media pipeline + ComfyUI first (frees ~14 GB VRAM; a CPU-bound
>   experiment otherwise puts the host at the RAM wall and OOM-kills the image services) and unloads
>   loaded Ollama models so the GPU is fully free.
> - Rollback / mode switch / experiment switch now stop the **active experiment's own container**
>   (named experiments run under their own `launch.container`, e.g. `qwen38-flash-next` — not
>   `qwen38`). Previously the experiment was left running, held port 8000, and the post-switch
>   health check was answered by the stale experiment → fake "success" in the switch log.
> - Before starting vLLM, port 8000 must actually be free or the switch aborts (state NOT updated).
>   Health waits now require the expected **container** to be running AND the expected **model** to
>   be served — a bare port probe can be faked by a stale service.
> - After an experiment starts, its logs are scanned for "no usable GPU found" / "compiled without
>   GPU support" and a loud warning is printed (a CPU-only image build serves the model fine but
>   runs everything on CPU). The experiment compose files now pin `llama.cpp:server-cuda`
>   (the plain `server` tag is CPU-only).

## Architecture

```
/home/chuck/homelab/
├── scripts/
│   └── model-manager          # Main CLI (bash)
├── models/
│   └── profiles/              # Profile YAMLs (read by manager)
│       ├── matrix-main.yaml           # current Basalt daily
│       ├── matrix-coder.yaml          # legacy vLLM daily / rollback
│       ├── matrix-gemma4-moe.yaml
│       ├── embeddings.yaml
│       ├── experiment.yaml
│       └── comfyui.yaml
├── docs/
│   └── matrix_runtime_modes.md  # Mode definitions (read by manager)
├── .env                         # Shared env vars
└── state/                       # Runtime state (written by manager)
    ├── current_mode             # Current active mode name
    ├── last_mode                # Previous mode for rollback
    └── switch_log.md            # Append-only switch history
```

## State File Protocol

The manager maintains a `state/` directory under `/home/chuck/homelab/`:

| File | Content | Purpose |
|---|---|---|
| `state/current_mode` | Mode name (currently `main`) | What mode is active now |
| `state/last_mode` | Mode name (e.g. `qwen-coder`) | For `rollback` |
| `state/switch_log.md` | Append-only log | Every switch: timestamp, from, to, result |
| `state/active_profiles` | YAML list of running profiles | Current running state |

On first run, the manager initializes these from the live system state.

## Mode Switch Flow

```
model-manager mode switch <MODE>
  │
  ├── 1. Read target mode definition from docs/matrix_runtime_modes.md
  │     (or derive from profile compatible_modes)
  │
  ├── 2. Run preflight checks (Phase 5):
  │     ├── GPU available?
  │     ├── Sufficient free VRAM?
  │     ├── Required model files present?
  │     ├── Target ports free?
  │     ├── Compose files valid?
  │     └── Docker network exists?
  │
  ├── 3. Calculate delta:
  │     ├── Profiles to STOP (not in target mode)
  │     ├── Profiles to START (in target mode, not running)
  │     └── Profiles to RESTART (same profile, different args)
  │
  ├── 4. Display plan to operator:
  │     ├── "Will stop: matrix-coder"
  │     ├── "Will start: matrix-coder-partial"
  │     ├── "Will restart: ollama (no change)"
  │     ├── "Aliases affected: gemma4-moe offline"
  │     └── "Expected downtime: ~5-10 min"
  │
  ├── 5. Operator confirmation (interactive):
  │     "Proceed? [y/N] "
  │
  ├── 6. Execute switch (ordered):
  │     ├── Stop containers (vLLM first, then others)
  │     ├── Unload Ollama models if needed
  │     ├── Start/restart containers
  │     └── Wait for health checks
  │
  ├── 7. Health check all active profiles:
  │     ├── Primary Basalt/vLLM: authenticated GET /v1/models
  │     ├── Ollama: GET /
  │     └── ComfyUI: GET /
  │
  ├── 8. Update state files:
  │     ├── Write current_mode
  │     ├── Write last_mode
  │     └── Append to switch_log.md
  │
  └── 9. Report:
        ├── "Switched to <MODE>"
        ├── "Active profiles: ..."
        ├── "Aliases: ..."
        └── "Downtime: X seconds"
```

## Rollback

```
model-manager mode rollback
  │
  ├── 1. Read last_mode from state/last_mode
  ├── 2. Run preflight for last_mode
  ├── 3. Execute mode switch to last_mode
  └── 4. Update state
```

## Safety Rules

1. **No silent switches.** Every mode change requires explicit operator confirmation.
2. **State is always consistent.** The manager writes `last_mode` *before* starting the switch,
   so even a failed switch leaves a valid rollback target.
3. **No LiteLLM changes.** The manager never touches Thor's LiteLLM config. Port 8000
   is stable; `matrix-main` is the current daily alias and `matrix-coder` is the legacy alias.
   Thor-side upstream authentication is a separate contract item.
4. **The primary engine is the critical path.** Basalt `main` or vLLM `daily` is stopped
   *before* starting ComfyUI, an experiment, or another primary instance.
   The manager enforces this ordering.
5. **Metrics never stop.** node-exporter and dcgm-exporter are always running. The manager
   never stops them.
6. **Ollama stays up unless the mode explicitly stops it.** Even in `qwen-coder`,
   Ollama keeps running for embeddings; the manager just unloads gemma4.

## Profile Validation

`model-manager profile validate <PROFILE>` checks:

| Check | For vLLM profiles | For Ollama profiles |
|---|---|---|
| Compose file exists | ✅ | ✅ |
| Compose file is valid YAML | ✅ | ✅ |
| Container image available locally | ✅ | ✅ |
| Model files on disk | ✅ | ✅ (ollama list) |
| Port not in use by another profile | ✅ | ✅ |
| Expected VRAM fits available GPU | ✅ | ✅ |
| Compatible modes listed | ✅ | ✅ |
| Health endpoint defined | ✅ | ✅ |
| Env vars from `.env` available | ✅ | ✅ |

Output: `PASS` / `FAIL` with per-check results.

## Experiment Mode Special Handling

`experiment` is not a static mode — it's a slot. The manager supports:

```text
model-manager experiment start <MODEL_PATH> [--gpu-mem 0.70] [--max-len 128000] ...
```

This:
1. Stops the current primary (Basalt `main` or vLLM `daily`)
2. Starts the specified experiment on the primary slot (port 8000 for vLLM, :8001 for native Basalt)
3. Sets `current_mode=experiment`
4. Logs which model is live
5. `model-manager mode rollback` restores the original Qwen

## Metrics Policy

The manager never stops node-exporter or dcgm-exporter. They are considered
infrastructure, not profiles. They are documented but not managed by the tool.

## Implementation Notes

- Written in bash with `yq` for YAML parsing (or `python3` + `yaml` if needed)
- No external dependencies beyond `docker`, `curl`, `yq`/`python3`
- All state is in `/home/chuck/homelab/state/`
- Mode changes are CLI-only; the production Basalt daily additionally runs as the
  `basalt-daily` systemd user unit (managed by the operator, not a manager daemon)
- Logs to `state/switch_log.md` (append-only)

## Future (Phase 14+)

Once the manager is proven reliable:
- Auto-detect `main` mode on boot and restore the Basalt daily
- Integrate with Thor's LiteLLM for graceful "I'm switching" notifications
- Add a `watch` mode that monitors GPU health and alerts
