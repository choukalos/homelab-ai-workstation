# media-pipeline CHANGELOG

## 2026-12-13 — SageAttention experiment: NOT wired in (verdict recorded)

Tested the Reddit-workflow trick (SageAttention via KJNodes'
`PathchSageAttentionKJ`) on the new `wan14b_fast` path. **No code change —
intentionally not integrated.**

- Build: SageAttention **2.2.0 from source** in the comfyui venv
  (`thu-ml/SageAttention`, `TORCH_CUDA_ARCH_LIST=12.0`, nvcc 12.8, ~3 min);
  `sageattn_qk_int8_pv_fp16_cuda` kernel verified on GPU 1 (sm_120).
  **KJNodes** installed in `/basedir/custom_nodes` (same dir rule as the VFX
  nodes). Both stay installed, unused by any shipped graph.
- Do NOT use ComfyUI's `--use-sage-attention` flag: it selects the Triton
  backend, which black-frames some Wan/Qwen models (ComfyUI discussion
  #11583). The KJNodes patch node with an explicit backend is the safe route.
- Speed (wan14b_fast 832×480×81f, same seed, warm — ComfyUI node cache makes
  identical-graph reruns instant, so A/B needs a fresh seed):
  no-Sage 120.1 s → fp16-PV 108.1 s (**+10%**) → fp8-PV 99.1 s (**+17.5%**).
  Far below the ~30% community figures, which were measured on 40-step
  sampling; at 4-step distilled sampling the fixed load/VAE/decode share is
  much larger.
- Quality: sharpness preserved (6.5–6.7 vs 6.5 proxy), no artifacts — but
  trajectories drift (mean |pixel diff| vs no-Sage grows ~7→13/255 over the
  clip).
- Verdict: 10–17% is not worth the dependency + drift on an already-7×-faster
  path. Revisit only for high-step models (e.g. a future MiniMax H3 eval,
  where attention share is larger).

## 2026-12-13 — Fast Wan path (wan14b_fast) + RTX polish (/polish)

Inspired by a community MiniMax-H3 workflow (few-step distillation + NVIDIA
RTX finishing). Strictly additive — base models and existing flows unchanged.

- `workflows.py`: `wan22_i2v_fast()` / `wan22_flf2v_fast()` — same GGUF A14B
  dual experts + lightx2v 4-step self-forcing distillation LoRAs
  (`wan2.2_i2v_lightx2v_4steps_lora_v1_{high,low}_noise.safetensors`),
  4 steps / cfg 1.0 / euler-simple / shift 8.0 (env: `WAN_FAST_STEPS`,
  `WAN_FAST_SHIFT`, `WAN_FAST_LORA_{HIGH,LOW}`). `rtx_polish()` —
  `RTXVideoFrameGeneration` + `RTXVideoSuperResolution` (Comfy-Org
  ComfyUI_Nvidia_VFX_Nodes + nvidia-vfx 0.2.0.0, installed under
  /basedir/custom_nodes — the BASE_DIRECTORY custom-node load path).
- `server.py`: `wan14b_fast` in `SHOT_MODELS` (same 480p/720p + 4k+1 gates,
  FLF2V via `end_keyframe`); new `POST /polish` (multipart; `fps_in`,
  `multiplier` 2–16, `scale` 1–4, `quality`, `fg_mode`; submit-time 400s).
- `metering.py`: `wan14b_fast` label `wan2.2-14b-i2v-fast-4step`
  (env `WAN_FAST_METERING_LABEL`); `polish` → `nvidia-vfx-rtx` (no work
  units — SDK-level work).

Measurements (2026-12-13, GPU 1 RTX PRO 4000 24 GB, 832×480×81f, same
keyframe/seed): base 1034.8 s vs fast 170.4 s cold / 123.1 s warm (~7×);
final-frame Laplacian variance 8.9 (fast) vs 3.7 (base) — distillation keeps
or increases motion amplitude; shift 5.0 ≈ 8.0. Polish: 81f 832×480@16 →
161f 1664×960@32 in 14.0 s.

QA: graph sanity (py_compile + graph asserts), 3/3 negative submit tests
(clean 400s), live E2E `/shots model=wan14b_fast` 176 s → `/polish` →
ffprobe 1664×960@32/161f PASS. Caveat: nvvfx prefers torch cu130 (running
cu128) — re-test after torch upgrades.

## 2026-12-04 — Kind-agnostic durable-record asset paths (takes.json, state.json)

Project-store asset registration (`POST /projects/{slug}/assets`) now accepts
the two project-root durable-record files — `takes.json` (GPU job ledger)
and `state.json` (crash-proofing state) — for **every** project kind
(`film`, `comic`, `song`, `album`, `art`, `story`, `presentation`).

- `projects.py`: new `DURABLE_RECORD_PATHS = frozenset({"takes.json", "state.json"})`.
- `server.py` (`api_projects_assets`): the per-kind content-prefix check is
  skipped only for those two exact root paths. Per-kind prefix rules are
  otherwise **unchanged** (additive change; film was already unvalidated).
- Re-registration overwrites (full-file mirror — the media-film F5 /
  comic-book convention) and flows through the normal `nas_sync` path.
- No change to the store's own auto-registration of `takes.json`
  (`/shots` form fields).

Origin: `proposals/2026-11-30-tier2-creative-store-takes-all-kinds.md`
(matrix handoff `matrix_creative_store_takes_all_kinds_handoff.md`).
Fixes the 2026-11-30 400 (`path for kind 'comic' must be under one of: ...`)
that left the M1 comic smoke run's 104 GPU job IDs unrecorded.

Deploy: `model-manager rebuild media-pipeline` (GPU queue idle at restart —
`gpu_locked: false`, 0 running/queued). Rollback image:
`media-pipeline:pre-takes-all-kinds-20261204`.

Acceptance (all 21 checks passed, 2026-12-04):

| # | Check | Slug | Result |
|---|-------|------|--------|
| 1 | comic root `takes.json` → 200, `nas_sync` ok (M1 failure case) | `qa_akk_comic` | 200, nas_sync ok=True pending=False |
| 1 | comic root `state.json` → 200 | `qa_akk_comic` | 200 |
| 2 | full mirror: re-register `takes.json` w/ new content → 200, size updated, content replaced | `qa_akk_comic` | 200, size 48→95, content verified on disk + NAS |
| 3 | regression: comic `panels/p1.png` → 200; `bogus/x.png` → 400 with the exact prefix-list error | `qa_akk_comic` | 200 / 400 (`path for kind 'comic' must be under one of: characters, art-direction, panels, pages, exports`) |
| 4 | regression: film root `takes.json` + `state.json` → 200 (unchanged) | `qa_akk_film` | 200 / 200 |
| 5 | spot check: story root `takes.json` + `state.json` → 200; story `bogus/x.png` → 400 | `qa_akk_story` | 200 / 200 / 400 |
| 6 | existing projects unaffected: M1 `static_saints_comic` auto-created `takes.json` still `{}` | `static_saints_comic` | GET 200, takes `{}` |
