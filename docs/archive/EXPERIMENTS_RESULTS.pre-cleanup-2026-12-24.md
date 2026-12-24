# Experiment Results — PRE-CLEANUP HISTORICAL SNAPSHOT

> **Not active work or current deployment guidance.** Retained only for
> history; see the current `EXPERIMENTS_RESULTS.md`.

## 🔬 Experiment 15: Basalt engine validation — Qwen3.8-27B (2026-12-19)

2026-12-21: **Swap complete.** `main` mode is live with native Basalt v0.10.0
serving `nemochonk-95b-mxfp4` on port 8000 through the `basalt-daily` user unit.
The qwen38 vLLM daily remains the rollback path. See
`docs/basalt_daily_swap_runbook.md` for verification, authentication, and rollback.

> Current status: **DAILY PROMOTED 2026-12-21.** Pair A/B validation and the
> Basalt daily promotion are complete. Original goal: validate Basalt's perf
> claims against our vLLM numbers, same card and model, then adopt Basalt for
> the daily or for Exp 13/14 candidates. The vLLM rollback remains available.

### Why

Basalt (basaltllm.com, github.com/jesdga95/basalt) is purpose-built for
**SM120 Blackwell — our exact cards** — and its v0.9.0 (2026-12-18) release
notes confirm it officially supports **both** Exp 13/14 candidates (Muse
Glimmer 1.5, Mistral 5 Nano incl. second-card expert tiering, 64 slots, MTP
drafting, 1M ctx verified). If its claims hold on our hardware, it changes the
serving picture for everything in the queue. Validate on a model we already
have deep vLLM baselines for before trusting it with new ones.

⚠️ **Note (2026-12-19):** the *live* daily container (`qwen38`) was serving
`/data/models/qwen4-35b-a3b-fp8` under the legacy alias `qwen38-27b`
(Qwen4-35B-A3B FP8 — user swap 2026-12-05, commit `fcc9fd0`; 27B NVFP4
rollback config preserved in `compose/legacy/`). **Addendum (2026-12-19
19:21):** the qwen4 daily was demoted the same day (ungated — no benchmark
run) and 27B NVFP4 restored as daily. Pair A is now the decision-relevant
A/B vs the *current* daily; pair B is the engine check for the qwen4
experiment (`experiment-qwen4-35b-fp8`). The experiment therefore covers
**two A/B pairs in one window**:

| Pair | Basalt pack | vLLM reference | Purpose |
|---|---|---|---|
| A | `Qwen3.8-27B-QUASAR-NVFP4.basalt` (21.1 GB, on disk ✅) | recorded 27B baselines: 123.95 / 136.7 tok/s decode (Phase-4 config, MTP incl.) | engine claim vs deep history |
| B | `jesdga/Qwen4-35B-A3B-Basalt` → `Qwen4-35B-A3B-NVFP4.basalt` (downloading 2026-12-19) | **the live daily** (Qwen4-35B-A3B FP8, MTP 3, kv nvfp4, 256K, seqs 5) | engine claim vs what's *actually* running |

Pair B is the decision-relevant one. Quant caveat applies to both (Basalt
NVFP4/QUASAR vs daily FP8): perf A/B valid, quality deltas confounded — any
quality judgment needs the workbench suite. `Qwen4-35B-A3B-MXFP8.basalt`
exists in the same repo as the quant-fairer variant if quality comparison
ever matters (not downloaded). Basalt also exercises its MoE
expert-tiering on pair B — the feature Exp 14 (NemoChonk) would depend on.

### Host prerequisites (verified 2026-12-19)

| Need | Have | Verdict |
|---|---|---|
| Linux x86-64, glibc ≥ 2.38 | Ubuntu 24.04 (glibc 2.39) | ✓ |
| Driver R580+ | 595.112.07 | ✓ |
| GCC 13+ / Python 3.10+ (source build only) | gcc 13.3 / Python 3.12.3 | ✓ |
| CMake 3.30+ / Ninja | absent — **only needed for source builds**; release archive path avoids them | n/a |
| CUDA 13 cuBLAS at runtime | not confirmed — `basalt doctor` names it; fix = `apt install libcublas` (CUDA 13 repo) | ⚠ check in Phase A |
| Disk for pack + archive | 638 GB free | ✓ |

Repo cloned for reference: `/home/chuck/workspace/basalt-eval/basalt` (shallow).

### Phase A — prep (no downtime) — ✅ DONE 2026-12-19

1. ✅ v0.9.0 Linux x64 release archive → `/home/chuck/data/models/basalt/basalt-v0.9.0-linux-x64/`; `uv sync` clean.
2. ✅ `bin/basalt doctor`: driver 595.112.07 (CUDA 13.2) ✓, **both GPUs seen as SM 12.0** (RTX PRO 5000 72GB + RTX PRO 4000) ✓. Only gap was cuBLAS 13 → fixed **without sudo**: `libcublas-13-1_13.2.2.2` .deb extracted to `/home/chuck/data/models/basalt/cuda-libs/`, loaded via `LD_LIBRARY_PATH` (see `start-basalt.sh`). Doctor now fully green.
3. ✅ Pack downloaded: `models/Qwen3.8-27B-QUASAR-NVFP4.basalt`, 21,149,505,930 bytes (complete, hf-verified).
4. ✅ Config `/home/chuck/data/models/basalt/basalt_config.json` (v2): GPU 0, `max-context: 262144` (matches daily), `kv: int8` (daily uses nvfp4 KV — difference to note; `kv: nvfp4` is a Phase B variant to try), port **8001**, host 127.0.0.1 (bench-local; daily is 0.0.0.0:8000).
5. ✅ `basalt config check` → exit 0. Server **not started** — the daily owns the 72 GB card.

Launch (Phase B only, daily stopped): `/home/chuck/data/models/basalt/start-basalt.sh`.

### Phase B — A/B window (~1–2 h downtime)

1. Stop the daily: `docker stop qwen38` (model-manager cannot manage the
   native basalt process; `mode switch` would start a different model).
2. **Pair A:** start Basalt with the Qwen3.8-27B pack (`start-basalt.sh`);
   record startup VRAM; run the measurements below; stop.
   **Pair B:** swap the config's `model` to the Qwen4 NVFP4 pack; restart;
   same measurements. (Both pairs in the same window — the daily stays down.)
3. Measure, same shapes as our probes (`scripts/bench_sse.py` / `benchmark.sh`):
   - **Prefill:** PP tok/s @ 16K prompt (Basalt ships `bin/basalt-bench`).
   - **Decode:** greedy tok/s, c=1 (with and without its MTP/draft if the pack
     supports one — the daily's 136.7 baseline *includes* MTP).
   - **TTFT** + concurrency ladder 1 / 4 / 5+ (daily runs `--max-num-seqs 5`).
   - Optional: workbench quick-tier suite once `benchmark_todo.md` tasks exist.
4. Restore the daily; verify health.

#### Phase B, first window — 2026-12-20 04:28–04:33Z (partial)

- **Pair A done:** `basalt-qwen38-27b/20261220T042845Z` — workbench full, 12/12
  tasks, **31 s total** (~267 tok/task at ~310 tokens each; daily does the
  suite in ~10–14 min). Deterministic scores: 7× 1.0, service_chain 0.9821,
  copy/plan tasks pending judge. Promising speed signal — full perf shapes
  (PP @16K, decode c=1, TTFT, concurrency ladder) still to run.
- **Pair B mislabeled (caught by the manifest):** a second run started
  04:32:49Z as `basalt-qwen4-35b` **served the 27B pack again** — the config
  swap was never done (`basalt_config.json` still pointed at the 27B pack;
  both manifests record `engine.model = "Qwen3.8-27B QUASAR NVFP4"`). The
  run was moved to `basalt-qwen38-27b/20261220T043249Z` (legitimate repeat —
  outputs byte-identical, temp 0). **Pair B (Qwen4 pack) is still pending.**
- **model-manager gaps found + fixed (2026-12-20):** (1) native Basalt is
  invisible to model-manager — `status` now probes :8001 and reports it;
  (2) after a manual stop/start window the state was stuck at `unknown` and
  `mode switch --yes daily` aborted on the port-8000 guard — the vLLM start
  phase is now idempotent (skips start when qwen38 already serves the
  expected model). Runbooks in the basalt profiles now use `docker
  stop/start qwen38` (not mode switch) and a mandatory `curl :8001/v1/models`
  GATE before each benchmark to prove the served pack matches the candidate.

#### Tooling + process cleanup — 2026-12-20 (post-window)

- **Configs + tooling checked into the repo** under `basalt/` (protocol:
  git is the source of truth for anything operational that fits): `configs/`
  (one v2 config per candidate, absolute pack paths, GPU 0, ctx 262144,
  kv int8, port 8001, alias = the profile's expected_model_name),
  `start-basalt.sh` (the only start path), `packs.json` (pack registry: HF
  repo, filename, local path, size, status), `README.md` (protocol +
  commands + cuBLAS note). Host-side (too big for git): engine archive,
  `cuda-libs/`, packs. Old live configs at
  `/home/chuck/data/models/basalt/basalt_config*.json` retired (superseded by
  the repo configs).
- **model-manager now owns Basalt experiments** (compose OR basalt — the
  `backend:` field dispatches): `basalt status | prepare <P> | start <P>
  [--yes] | stop [--yes]`. `prepare` = no-downtime verification (pack on
  disk, config present, `basalt config check` green, state recorded). `start`
  = the full window: stops the daily (GPU 0 dedicated to the experiment;
  GPU 1 tenants — media/comfyui/ollama copywriter — stay up, 2026-12-20),
  launches :8001, waits, and **enforces the GATE** (served model must match
  the profile's expected name — the 04:32 mislabel failure mode is now
  impossible through model-manager). `stop` kills Basalt,
  restores the daily, clears state. `experiment start/switch --profile` and
  `mode rollback` dispatch/tear down Basalt correctly; `profile validate`
  has a basalt branch (pack + config checks).
- **Protocol correction (Chuck, 2026-12-20):** experiments run **only on the
  RTX PRO 5000 72 GB card** (GPU 0) — the daily is stopped and the card is
  dedicated to the experiment. **No peer-GPU usage** (the earlier
  "peer-GPU config for the 95B" plan for NemoChonk is withdrawn); MoE
  models outgrowing VRAM use Basalt expert tiering **VRAM → host RAM → SSD**
  if the engine supports it. NemoChonk stays a single-card problem.
- **Glimmer pack downloaded + verified 2026-12-20** (19,307,681,408 bytes =
  HF API size); `basalt/configs/muse-glimmer-30b.json` checked in and
  `basalt config check` green. Exp 13 is unblocked except the Exp 15 engine
  validation gate.
- **NemoChonk pack downloaded + verified 2026-12-20** (63,164,235,796 bytes;
  full-file SHA256 `3044bc42…` matches the pack repo's LFS hash and its
  `SHA256SUMS` — 4/4 after fetching the missing `quality.json`, revision
  `f0f82406` = repo HEAD). `basalt/configs/nemochonk-95b.json` authored the
  same day: the pack's tuned `nemochonk-72x512.prof` expert profile (the
  pack's ABBA report shows it beats round-robin placement) and the built-in
  MTP drafter (`spec: 4`, the model guide's default — the daily baseline
  includes MTP, so the A/B stays fair). Both configs: `basalt config check`
  + `basalt doctor` green; `model-manager basalt prepare` passed for Exp 13
  (glimmer) and Exp 14 (nemochonk).
- **First load attempt FAILED (2026-12-20 17:11Z) — engine/pack adapter
  mismatch, diagnosed + fixed:** `basalt serve` refused both packs —
  "architecture is 'museglimmer'/'nemochonk', no model adapter is registered
  for it". Research (upstream releases + the pack repos): (a) the
  `museglimmer` adapter landed in **v0.10.0** (2026-12-19) — we were on
  v0.9.0; (b) the rapidraid NemoChonk pack self-identifies as architecture
  `nemochonk` and **requires the getraid fork engine** (built with
  `-DBASALT_MODELS=nemochonk`); its README states it is incompatible with
  upstream Basalt (different weight layout vs the `mistral5` loader).
  **Fix:** upgraded the engine to **v0.10.0** (release archive
  sha256-verified against `release.json`; `uv sync` for the server `.venv`,
  which the 0.10.0 archive no longer ships; `start-basalt.sh` +
  model-manager `BASALT_BIN` updated; v0.9.0 tree kept for rollback) and
  switched Exp 14 to the **official author pack**
  `jesdga/Mistral-5-Nano-Preview-MXFP4.basalt` (architecture `mistral5`,
  59.2 GB, built from Mistral's own checkpoint, quality-verified by the
  engine author in the 0.10.0 notes: KLD 0.00601 / top-1 97.32% vs Mistral's
  vLLM fork). The rapidraid pack stays on disk (sha256-verified) for a
  future fork build. Config updated: official pack path, engine-default
  `mistral5-72x512.prof` expert profile, `spec: 4`, `kv: int8`, ctx 262144.
  Glimmer: `basalt config check` + `doctor` green on v0.10.0 (adapter
  registered, model file reads). Official pack landed 2026-12-20 (size
  59,214,119,810 + full-file sha256 `a4112e81…` verified vs HF API); `doctor`
  green — the `mistral5` adapter reads it. Both profiles `model-manager
  basalt prepare`-ed; ready for the benchmark window.
- **cuBLAS 13 clarification:** the `cuda-libs/` extraction is scoped to the
  Basalt process only (LD_LIBRARY_PATH in start-basalt.sh) — NOT a system
  CUDA update. vLLM containers bundle their own CUDA runtime inside the
  image and never use host cuBLAS, so there is nothing to "update" there;
  the host driver (595.112.07, CUDA 13.2 generation) is the only shared
  piece and is current. See `basalt/README.md` (cuBLAS section).

#### Phase B, second window — 2026-12-20 15:09–15:12Z (pair B done)

- **Pair B (Qwen4 pack) complete:** `basalt-qwen4-35b/20261220T151124Z` —
  workbench full 12/12, suite v1.1, served alias `qwen4` from the repo
  config `basalt/configs/qwen4-35b.json` (GATE held — no mislabel). Det
  scores: 8/8 deterministic tasks ≥0.95 (service_chain 0.9821 — the v1.1
  fix held on Qwen4 too); copy/planning 4 tasks pending judge. Perf shapes
  (`results/20261220_151100__basalt-q4`): TTFT 9.3 ms (27B run: 26.7),
  filler 8556 tok/s (27B: 3475), stress 80/80; engine log shows ~400–483
  t/s decode per stream at 57% MTP acceptance. VRAM ~21 GB at load — MoE
  expert tiering put the rest in host RAM (single-card protocol).
- **model-manager bug found + fixed (same window):** `basalt stop`'s pkill
  pattern (`bin/basalt serve`) missed Basalt's actual process — it runs as
  `python -m serve.server --engine-bin .../bin/basalt` — so stop killed the
  engine child but left a hollow python wrapper serving :8001 (model
  unloaded) and reported success. Pattern now matches both forms
  (`serve.server --engine-bin|bin/basalt serve`); leftover shell cleaned up
  manually, :8001 verified free, daily healthy.

### Comparisons & caveats

- vs recorded vLLM 27B baselines (123.95 / 136.7 tok/s decode, Phase-4 config).
- **Quant caveat:** the Basalt pack is **QUASAR-NVFP4 (FP8 head)**, our daily
  weights are **unsloth NVFP4** — same base model, different quant lineage.
  Perf A/B is valid (same arch/size class); *quality* deltas are confounded —
  any quality judgment needs the workbench suite, not vibes.
- Engine is young, single-author — this experiment is the local verification
  of the marketing numbers; treat website figures as hypotheses.
- **Repo verification (README fetched 2026-12-20, github.com/jesdga95/basalt):**
  the model table confirms official support + HF packs for all four queued
  targets — Qwen3.8-27B (262K, DFlash-2 drafter), Qwen4-35B-A3B (1M, DFlash-2
  + MTP, STQ community packs), Mistral 5 Nano (1M, MTP), Muse Glimmer 1.5
  (1M, DFlash-2). OpenAI + Anthropic APIs; MoE experts tier VRAM → host RAM →
  peer GPUs; `kv` int8/nvfp4 configurable; per-model `alias` in the config.

### Decision rule

Adopt Basalt (at least for Exp 13/14 candidates) **iff**: decode/prefill
materially beats the vLLM baselines on our card AND a workbench quick-tier
run shows no quality regression vs expectations. Otherwise log results, keep
vLLM, revisit at the next release.

- [x] Phase A: archive + doctor + pack download + config (done 2026-12-19 — see above)
- [x] Qwen4 pack download (complete 2026-12-19 15:18 — `Qwen4-35B-A3B-NVFP4.basalt`, 34.4 GB)
- [x] Queued as experiments (2026-12-20): `experiment-basalt-qwen38-27b` +
      `experiment-basalt-qwen4-35b` profiles (queued placeholders with runbooks;
      native engine, port 8001, both packs on disk). Glimmer + NemoChonk parked
      profiles point at this experiment as the trial engine.
- [x] Phase B: downtime A/B window — **pair A done 2026-12-20** (2× 27B runs,
      workbench full 12/12 in 31 s); **pair B done 2026-12-20 15:11Z**
      (Qwen4, workbench full 12/12 + perf shapes); judge scoring of all
      three runs pending (`model-manager judge score`)
- [x] Decision — Basalt adopted for the production daily 2026-12-21
      (`main`, NemoChonk 95B MXFP4); qwen38 vLLM retained for rollback. The
      quant/quality caveats above remain applicable.

## ⏸️ Experiment 13: Muse-Glimmer-1.5-30B-NVFP4 — PARKED, phase 0 done (2026-12-19)

**Status: parked until upstream engine support lands** (Chuck's decision,
2026-12-19). Bench with the new workbench suite (`benchmark_todo.md`), not the
old quality files.

Phase 0 findings (2026-12-19):
- **vLLM: not in any release.** Support = draft PR [vllm-project#75696](https://github.com/vllm-project/vllm/pull/75696) (Meta, opened 2026-12-18, after v0.35.0). SGLang draft PR #59492; llama.cpp draft PRs #35153 (vision/video) + #35154 (hybrid SWA KV). Meta's GETTING_STARTED: "do not expect optimal speed until the upstream changes have landed."
- **Fit:** NVFP4 weights 17.4 GB + DFlash-2 drafter 1.9 GB → ~50 GB KV headroom on the 72 GB card = the "many slots" candidate. Blackwell-native NVFP4 path (SM120 OK).
- **Recommended sampling:** temp 1.0 / top_p 0.95 / top_k 64; `reasoning_effort` high|xhigh for agentic.
- **Alt engine:** Basalt (SM120-native, basaltllm.com) — no Muse `.basalt` pack found yet; check the HF org.

## ✅ Experiment 14: Mistral 5 Nano / NemoChonk 95B-A7B Preview — PROMOTED 2026-12-21

**Status: promoted to the production daily through Basalt (`main` mode).** The
original parked vLLM-fork research below is historical; see `TODO.md` for the
retired experiment checklist.

Phase 0 findings (2026-12-19):
- **Engine:** Mistral-maintained vLLM fork `mistral/Mistral5-NemoChonk-Preview` (source build; not upstream vLLM). Wants Py 3.11–3.14, CUDA 13.x, torch 2.14, FlashInfer 0.7.6.
- **🚩 Hardware matrix excludes our cards:** README lists Blackwell SM100/SM103 (B200/GB200/B300/GB300) + Hopper SM90 only. RTX PRO 5000/4000 = SM120 — unlisted. Fast path uses FlashMLA SM100 + CuTe-DSL kernels; Triton fallbacks exist but SM120 support is unconfirmed. Cheap probe (precompiled wheel, no downtime) before any window.
- **Fit:** ~58 GiB MXFP4 on the 72 GB card leaves ~12–14 GiB KV/compute (few slots, moderate ctx — not the 1M headline). RTX PRO 4000 (24 GB) as peer GPU is the attractive config (Basalt's expert-tiering or the fork's multi-GPU loader).
- **Built-in MTP** (3-token) speculative decoding in the checkpoint; `reasoning_effort` low/high/max; sampling temp 1.0 / top_p 1.0 / min_p 0.005.
- **Update 2026-12-19:** Basalt v0.9.0 release notes confirm Mistral 5 Nano runs on Basalt — 59.2 GB MXFP4 pack from Mistral's own checkpoint, expert tiering VRAM→peer-GPU→RAM (up to 3 peer cards, `--gpu-mode peer`), 64 concurrent slots, MTP drafting, 1M ctx verified end-to-end. On a 32 GB card ~270/512 experts/layer stay VRAM-resident; our 72+24 GB should hold far more. See Experiment 15 (validate Basalt first).

## ❌ Experiment 12: Qwen4-35B-A3B Q8_0 GGUF · llama.cpp b13019 (2026-12-05) — RETIRED 2026-12-20, never run

> **Retired before first run (2026-12-20).** Decision: the FP8 variant
> (which served as daily 2026-12-05..19) is the ONLY Qwen4 experiment —
> `experiment-qwen4-35b-fp8`. Artifacts removed: compose + profile +
> bench script. The 59 GiB Q8_0 weights remain on disk
> (/home/chuck/data/models/qwen4-35b-a3b-q8_0) pending a deletion decision.
> Original plan retained below for the record.
>
> (Was: **PREPARED 2026-12-05 — NOT YET RUN.** Artifacts were:
> `compose/experiments/qwen4-35b-q8.yml` + `models/profiles/experiment-qwen4-35b-q8.yaml`
> + `scripts/qwen4_q8_bench.sh`. Weights downloaded (59 GiB, unsloth Q8_0 GGUF +
> MTP sidecar), llama.cpp b13019 CUDA binaries + CUDA-runtime bundle on disk,
> GPU load verified end-to-end (generation + reasoning stream on the 72 GB card).
> Awaiting a downtime window — the daily vLLM must be stopped for the full card.)

### Why Q8 GGUF, not the NVFP4 vLLM path

Experiment 11 (NVFP4 + vLLM qwen4 image) was **abandoned before its first run**:
user verdict — the NVFP4 candidate is judged **worse than the daily 27B NVFP4**,
and the 42.5 GiB checkpoint was deleted from disk (2026-12-05). The remaining
Qwen4-35B-A3B path is the **Q8_0 GGUF** (unsloth, 2026-12-04) on **llama.cpp**
(vLLM cannot load GGUF). llama.cpp merged qwen4exp support 2026-12-03 (PR
#33626); build **b13019** is the first release with it — and with native MTP
speculative decoding (`--spec-type draft-mtp`).

### Measured facts (fit tests 2026-12-05 — `homelab/tmp/q8_fit_gpu{0,1}.log`)

- **Weights:** 35,578 MiB (shard 1) + 20,752 MiB (shard 2 = the PLE/engram
  n-gram table, **lazy-read by default** — paged from disk on touch, not VRAM
  resident). Main model resident ≈ **35 GiB** + embedding/output layers.
- **KV cache is tiny per token:** only the 10 full-attn layers store K/V —
  2 KV heads × 256 dim × 2 (K+V) × 2 B (f16) = 2 KiB/token/layer = **20 KiB/token**
  (+~1 KiB QSA indexer). **200K ctx ≈ 4.2 GiB/slot.**
- **GDN (recurrent) state is FIXED per slot** — measured 60.6 MiB/slot (40
  layers × 4 cells), not context-scaled.
- **llama.cpp has no vLLM-style slot queue:** `-np N` pre-allocates N slots
  sharing ONE `-c` context. N sessions × 200K each ⇒ `-c 200000×N`. That's the
  sizing wall.

### Sizing — max concurrent sessions at 200K (whole 72 GB card, daily stopped)

Budget: 72 GB − ~56 GiB resident weights (PLE lazy) − ~2.5 GiB compute − ~1 GiB
graphs ⇒ **~13–15 GiB for KV** ⇒ **3 × 200K sessions** (12.6 GiB KV + 0.2 GiB
GDN states). 4 × 200K needs 16.8 GiB KV — over budget; llama.cpp's `-fit`
auto-demotion (n_gpu_layers) is the failure signal if we overshoot. Bench plan:
start `np=3`, probe `np=4` only if the startup log shows headroom.

### Config

`compose/experiments/qwen4-35b-q8.yml` (full math + flag rationale in its header):
b13019 binaries + CUDA-12.8 runtime libs volume-mounted into the
`ghcr.io/ggml-org/llama.cpp:server-cuda` image (no registry image has qwen4exp
yet — verified the mount works and the binaries see the GPU inside the
container). `-c 600000 -np 3 -ngl 99 -fa on --device CUDA0 --jinja`, port
**8127** (NOT 8000 — the LiteLLM matrix-coder alias keeps pointing at the vLLM
production model; bench against :8127 directly).

### Runbook

1. **Window:** `scripts/qwen4_q8_bench.sh start` — stops the daily vLLM +
   media/comfyui, brings the experiment up, waits for `/health` (model load at
   `-c 600000` can take minutes).
2. **Verify startup:** `scripts/qwen4_q8_bench.sh status` — container health,
   GPU memory, recent log. Check the log for `-fit` demotion warnings.
3. **Smoke:** one chat completion, one tool call, one long-context needle.
4. **Bench:** `scripts/qwen4_q8_bench.sh bench 32768,65536,131072,200000 3`
   (QSA probe ladder + 3×200K concurrency; results in `data/benchmarks/daily_candidate/`).
5. **Quality pass (manual):** coding agent work, tool-calling — same bar as the
   27B daily.
6. **Phase 2 (optional):** MTP speculative decoding — `--spec-type draft-mtp
   --model-draft /models/MTP/mtp-Qwen4-35B-A3B-Q8_0.gguf` (sidecar already
   downloaded). Verify it works on qwen4exp first, then measure the speedup.
7. **Restore:** `scripts/qwen4_q8_bench.sh stop` — experiment down, daily vLLM
   back up.
8. **Record:** fill in results below; decision = keep 27B or promote Qwen4.

### Open items

- [x] Download Q8_0 GGUF (59 GiB) + MTP sidecar + mmproj (2026-12-05)
- [x] llama.cpp b13019 binaries + CUDA runtime bundle on disk; GPU verified
- [x] Compose + profile + bench script written; syntax + container-mount verified
- [x] Delete the NVFP4 checkpoint (43 GiB) — 2026-12-05
- [ ] Downtime window + launch + startup verify (check `-fit` didn't demote layers)
- [ ] Bench run (QSA ladder + 3×200K concurrency; probe np=4 if headroom)
- [ ] Quality pass (coding / tool-calling) vs the 27B daily
- [ ] Phase 2: MTP draft decode measurement
- [ ] Decision: keep 27B or promote Qwen4

### Results

(none yet — not run)

## ❌ Experiment 11: Qwen4-35B-A3B NVFP4 (local-inference-lab) — CLOSED 2026-12-05, never run

> **Abandoned before first run.** User verdict: the NVFP4 candidate is judged
> worse than the daily 27B NVFP4. The 42.5 GiB checkpoint was deleted from
> disk; compose + profile + prep script removed. Superseded by Experiment 12
> (Q8_0 GGUF + llama.cpp). Original plan retained below for the record.

> Status (was): **PREPARED 2026-12-04 — NOT YET RUN.** Artifacts were:
> `compose/experiments/qwen4-35b-nvfp4.yml` + `models/profiles/experiment-qwen4-35b-nvfp4.yaml`
> + `scripts/qwen4_exp_prep.sh`. Awaiting a good downtime window (the 72 GB card
> is held by the 27B daily at 0.95 mem-util; the 24 GB card is too small —
> 23.4 GiB weights + KV won't fit).

### Why

Qwen4-35B-A3B (Alibaba Qwen, HF blog 2026-12-04, Apache-2.0): natively multimodal
MoE — ~35B main params, **~3.8B active per token**, + 20.5B PLE n-gram embedding
table (~56B total), 1M-token native context. 40 layers: 30 Gated DeltaNet
linear-attention + 10 Qwen Sparse Attention (every 4th) — only the 10 full-attn
layers grow a KV cache; GDN state is fixed-size per sequence. Native MTP/NextN
layer. HF blog benchmarks: **beats Qwen3.8-27B on most community benchmarks**,
comparable to the larger Qwen3.8-Flash-Next.

**No official NVFP4** (official: BF16, FP8, OMLX, GGUF). Community NVFP4, both via
NVIDIA Model Optimizer:

| Repo | Runtime | Recipe | Notes |
|---|---|---|---|
| **local-inference-lab/Qwen4-35B-A3B-NVFP4** (10 likes) | **vLLM** | `vllm/vllm-openai:qwen4`, `--quantization modelopt_mixed`, TP=1, MTP 3 | 42.5 GiB total = 23.4 GiB GPU weights + 19.1 GiB FP8 PLE (host-RAM offload). **Chosen — matches our stack.** |
| RadixArk/Qwen4-35B-A3B-NVFP4 (60 likes) | SGLang | experts-only NVFP4 W4A4 + FP8 PLE; attention/routers/embeddings/MTP kept BF16 | 46.9 GB; validated 2×GB300. Published: GSM8K 98.5% (BF16 99.0%), AIME 88.33% (=BF16), Terminal-Bench 2.1 67.42% → **NVFP4 degrades quality ~0**. SGLang eval out of scope; noted for the report if vLLM under-performs. |

### Sizing — max concurrent sessions at 200K context (whole 72 GB card)

Per 200K-token session: 10 full-attn layers × 2 KV heads × 256 head_dim, NVFP4 KV
(0.5625 B/elem) + fp8 QSA indexer = 7,040 B/token → 1.31 GiB KV + ~61.5 MiB fixed
GDN state (30 × 32 v_heads × 128 × 128 fp32) ≈ **1.37 GiB/session**.
Budget: 71.69 GiB × 0.95 = 68.1 − 23.4 GiB weights − ~10.6 GiB overhead (anchored
to the 27B run: 68.1 − 42.47 KV − ~15 weights) → **KV pool ≈ 34.1 GiB** →
**34.1 / 1.37 ≈ 24 concurrent 200K sessions** (`--max-num-seqs 24`). Method check:
same math on the 27B gives 4.65 → the deployed 5 seqs. The vLLM startup log prints
the actual "Maximum concurrency for 200,000 tokens per request: N" — verify N ≥ 24
there and with the N×200K bench before trusting it.

### Config

`compose/experiments/qwen4-35b-nvfp4.yml` (full math + flag rationale in its header):
qwen4 image, `VLLM_USE_RUST_FRONTEND=1`, modelopt_mixed, **native NVFP4 KV cache**
(~3.6× smaller than BF16 KV), fp8 indexer KV, MTP 3 drafts (`index_share_for_mtp_iteration`),
qwen4 tool/reasoning parsers, `--max-model-len 200000 --max-num-seqs 24`,
0.95 mem-util, 8192 chunked prefill, prefix caching, mm limits 5/2 (keeps the Thor
image-budget guardrail valid), sampling kept identical to the 27B daily
(0.7/0.95, reasoning_effort high, preserve_thinking) for a drop-in comparison.

### Runbook

1. **Prep (anytime, no downtime):** `scripts/qwen4_exp_prep.sh` — pulls the qwen4
   image (11 GB) + downloads the 42.5 GiB checkpoint to
   `/home/chuck/data/models/qwen4-35b-a3b-nvfp4` (local dir — the HF cache is
   root-owned and sudo needs a password); idempotent, verifies shards.
2. **Window:** `scripts/model-manager experiment start --profile experiment-qwen4-35b-nvfp4`
   (stops qwen38 + media/comfyui + Ollama; saves mode for rollback; serves as
   `qwen38-27b` on :8000 — no Thor LiteLLM changes).
3. **Verify startup:** `curl localhost:8000/v1/models`; startup log KV pool +
   max-concurrency line; smoke: text chat, one image, one tool call.
4. **Bench:**
   ```
   scripts/daily_candidate_bench.sh --label qwen4-nvfp4 \
     --ctx 32768,65536,131072,200000 --n256k 24 --n256k-ctx 200000
   scripts/benchmark.sh --profile experiment-qwen4-35b-nvfp4 --category all
   ```
   (24 × 200K = 4.8M prefill tokens — if too long, run the concurrency ladder in
   stages: `--n256k 2`, `8`, `16`, `24`. QSA probe ctx list tops out at 200K =
   the configured max-model-len.)
5. **Quality pass (manual):** coding agent work, tool-calling, vision — same bar
   as the 27B daily (benchmark plan quality table).
6. **Restore:** `scripts/model-manager mode rollback`.
7. **Record:** fill in results below; decision = keep 27B or promote Qwen4
   (promotion = separate follow-up, same shape as the 2026-08-24 27B promotion).

### Open items

- [ ] Run `scripts/qwen4_exp_prep.sh` (image + 42.5 GiB download)
- [ ] Downtime window + launch + startup verify (KV pool, max concurrency ≥ 24)
- [ ] Bench run (daily_candidate + benchmark.sh + staged 2/8/16/24 concurrency)
- [ ] Quality pass (coding / tool-calling / vision) vs the 27B daily
- [ ] Optional second run with the Qwen4 recipe sampling (temp 1.0 / top_p 0.95 /
      top_k 20) if quality looks off at the 27B-matched sampling
- [ ] Decision: keep 27B or promote Qwen4 (follow-up task if promoted)

### Results

(none yet — not run)

## ❌ Experiment 10: Qwen3.8-Flash-Next via Strata (2026-11-28) — PIVOT from the llama.cpp x8 run

**Status: CLOSED 2026-11-29 (UTC) — NOT PROMOTED. Decision (Chuck): keep the bumped 27B
daily driver.** On 62 GB RAM no QNF path meets the daily-driver bar WITH the media
pipeline running on GPU 1: the llama.cpp path hit the VRAM wall (2 × 200K unachievable —
weights+overhead ≈ 70 GB, see the KV-quant research pass below), and Strata IQ3_XXS
(~49 GB RAM) fits only with the media pipe stopped. Running QNF as a daily alongside the
GPU 1 media stack requires the **128 GB RAM upgrade** (Strata NVFP4: 93.6% top-1 match
with Q8_0, 177–191 tok/s on the 5090 anchor; Unsloth 4–8 bit tiers). The Strata first
launch + bench were never run — the 76 GB IQ3_XXS pre-download was skipped. Experiment
artifacts removed per convention (3 experiment compose files + 4 profiles, all
recreatable from this record); the ~175 GB QNF weights on disk are RETAINED (reusable
after a 128 GB upgrade — Swift 1.5 IQ4_XS 91 GB runs on Strata with all experts in RAM
at that tier). Full record below.

### 2026-11-28 — the llama.cpp x8 run (Phase 5, first attempt)

Window 14:43–15:43 UTC (switch log): `qwen-coder` → `experiment-qwen38-flash-next-gguf`
(IQ4_XS, `--ctx-size 196608 --parallel 4`) → `qwen-coder`.

- **Short context: 292.0 tok/s** (512 tok × 20, `data/benchmarks/results/20261128_151104/`) —
  **at parity with the Phase 0b x16 baseline (291.4 tok/s)**: the PCIe x8 downgrade did not
  hurt short-context decode (expert reads served from the GPU-resident weights).
- **Long context: FAILED.** The ~445K-char needle test (≈110K+ tokens) ERRORed — the server's
  actual per-slot context was **~46K, not the configured 196608**: VRAM was at 70.6/71.1 GB
  before the bench (IQ4_XS 97.7 GB weights + 4 × 196K k8v4 KV + mmproj does not fit the 72 GB
  card), so llama.cpp auto-shrank the slot ctx. The intended 4 × 196K config never materialized.
- `daily_candidate_bench.sh` (15:32) then produced **garbage QSA numbers** ("2.8M tok/s, TTFT
  0.0s, GOOD sign") — every probe was an instant 10-word error response (wedged slots / ctx
  overflow) counted as tokens. **Root causes fixed 2026-11-28:**
  1. `N x 256K` section crashed with `TypeError: 'str' object cannot be interpreted as an
     integer` (`n` passed to `range()` uncast) — fixed.
  2. Both sections now use `scripts/bench_sse.py`: HTTP status + SSE body checked (a rejected
     server reports FAILED runs, never fake tok/s), token counts from `usage.completion_tokens`
     (word-count fallback flagged), `reasoning_content` counted, `iter_lines()` parsing (a
     chunk-size socket read overstates TTFT on slow-streaming servers). Verified against mock
     servers (success + failure paths).
  3. New `--n256k-ctx` flag: the concurrency test's per-session ctx (default 262144) — set it to
     the server's ACTUAL slot ctx.

**Conclusion: the llama.cpp path cannot deliver the 2 × 200K requirement on this hardware**
(VRAM wall → ctx auto-shrink; the 97.7 GB IQ4_XS quant simply does not fit with 4-way
long-context KV). Pivoting to **Strata**.

### Strata — what it is and why it fits

Strata (github.com/Niko1221/Strata, MIT, v0.2.2x) is an inference engine purpose-built for
Qwen3.8-Flash-Next on consumer hardware — the "SSD offload, read-only" design:

| Tier | Holds | Notes |
|---|---|---|
| GPU (72 GB) | attention + GDN + shared experts + **KV cache** + hot expert cache | KV quantizable (`int8`/`q4_0`/`k8v4`/`fp16`); `--kv-resident N` offloads all but N tokens of KV to RAM |
| RAM (pinned) | **all 24,576 routed experts** | CPU computes cold experts in parallel (AVX2/AVX-512); the 72 GB card's expert cache covers most of the set → decode mostly GPU-served |
| SSD (read-only) | the 51B n-gram **PLE lookup table** | a few rows per token via the OS page cache — NOT pinned, reclaimable |

**The 2 × 200K requirement is not the hard part**: 400K KV tokens × ~11.5 KB (k8v4) ≈
**4.6 GB of VRAM** — trivial for the 72 GB card, even at PARALLEL=4. **RAM is the binding
constraint** (62 GB host):

| Quant (Swift 1.5) | Experts in RAM | Total RAM | Fits 62 GB? |
|---|---|---|---|
| IQ2_XS | 35.5 GB | ~41.5 GB | ✅ comfortable |
| **IQ3_XXS (chosen)** | 43 GB | ~49 GB | ✅ with media pipe stopped + Ollama unloaded |
| IQ3_S | 50 GB | ~54.8 GB | ⚠️ at the wall |
| NVFP4 | 63 GB | ~69 GB | ❌ needs a 128 GB RAM bump |

**No RAM bump is required for the stated requirement.** A 128 GB upgrade would unlock the
NVFP4 tier (93.6% top-1 match with Q8_0, 177–191 tok/s on the 5090 anchor) — optional, not
blocking. (Q2_0 is excluded: needs AVX-512, the 265KF has AVX2 only.)

### Config (IQ3_XXS Swift 1.5, first launch)

- Image `ghcr.io/niko1221/strata:0.2.23-cuda13` (driver 580+; host 595.91.07), GPU 0, port
  8000:8080, `API_KEY=unused` (Thor LiteLLM contract), `KV=k8v4`, `PARALLEL=4`,
  `CONTEXT=256k`, `DRAFTING=auto` (MTP), `VISION=on` (Phase 5 decision keeps vision).
- **Pre-download (~76 GB):** `huggingface-cli download
  ukisai/Swift-1.5-Qwen3.8-Flash-Next-GSQ-RCO-GGUF --include
  "Swift-Qwen3.8-Flash-Next-GSQ-RCO-IQ3_XXS-*" --local-dir
  /home/chuck/data/models/gguf/strata-swift-iq3xxs` (shard 1 = 39.8 GB experts, shard 2 =
  36.2 GB PLE table); the MTP draft layer (~6 GB) + vision reader (~0.9 GB) are fetched by the
  container on first launch.
- **Model name:** Strata serves any model name in non-strict mode (default) → `qwen38-27b`
  requests work out of the box; the `/v1/models` listing needs the `aliases` runbook step
  (compose header) for the health checks.
- **Launch:** `model-manager experiment start --profile experiment-qwen38-flash-next-strata`
  (stops the vLLM daily driver + media pipeline, unloads Ollama — same preconditions as the
  other experiments). **Rollback:** `model-manager mode rollback`.

### Bench plan (once up)

```
scripts/daily_candidate_bench.sh --label strata-iq3xxs \
  --ctx 32768,65536,131072,229376 --n256k 2 --n256k-ctx 200000
```

- QSA probe: tok/s flat across 32K→229K ctx ⇒ QSA sparse attention holds at long context
  (the #1 unknown — the llama.cpp run could not test it).
- Concurrency: 2 × 200K sessions (the stated requirement); PARALLEL=4 allows 4 × 200K.
- Compare to: Phase 0b x16 baseline (291.4 tok/s short ctx), the 2026-11-28 x8 llama.cpp run
  (292.0 tok/s short ctx), and the NVFP4 27B baseline (123.95 tok/s).

### Open items — CLOSED 2026-11-29 (decision: keep the 27B daily)

- [x] ~~Pre-download the 76 GB IQ3_XXS shards~~ — skipped (experiment closed before launch)
- [x] ~~First launch + aliases runbook + /v1/models verify~~ — not run
- [x] ~~Bench run (above) + long-context needle test~~ — not run
- [x] ~~Quality pass (coding agent work, tool-calling, vision) vs the IQ4_XS 4/5~~ — not run
- [x] Decision: **keep the bumped NVFP4 27B** — QNF not promotable on 62 GB RAM with the
      media pipeline running on GPU 1; revisit only after a 128 GB RAM upgrade. Archived
      to `state/experiment_archive.md`; experiment compose + profile artifacts removed.

### 2026-11-28 — KV-quant research pass (what to try with QNF)

**Clarification: "IQ3_XXS" is a WEIGHTS quant, not a KV quant.** It is the Strata-tier
weight quant (experts pinned in RAM). llama.cpp KV-cache types are a separate axis
(`--cache-type-k/v`): f16, q8_0, q4_0, q4_1, iq4_nl, q5_0, q5_1 (+f8_e4m3 in newer
builds). `iq4_xs` is NOT a supported KV type, and `iq4_nl` is effectively unusable on
CUDA (no flash-attention kernel compiles for it — prefill 104 tok/s vs ~4,600; sotaaz
2026-10-04, llama.cpp b11390).

**Measured VRAM wall (from the 11-28 x8 run):** 70.6–71.1 GB used with weights +
overhead + 4×~46K k8v4 KV (~0.85 GB) + mmproj ⇒ IQ4_XS weights + overhead alone ≈
69.7–70.2 GB (the ~66 GB GPU-resident is ~7 GB above the 57.5–64 GB paper estimate in
the compose header). Consequences:

| Config (llama.cpp) | 2×200K KV | Total VRAM | Fits 72 GB? |
|---|---|---|---|
| IQ4_XS + k8v4 (current) | 4.6 GB | ~74.3 GB | ❌ ~2.5 GB over |
| IQ4_XS + k4v4 | ~2.7 GB | ~72.4 GB | ❌ over / zero headroom |
| IQ4_XS + iq4_xs-K (hypothetical) | ~2.2 GB | ~71.9 GB | ❌ at the wall, no margin |

**KV quant alone cannot rescue the IQ4_XS llama.cpp path** — the binding constraint is
weights-on-GPU, not KV. KV quant on QNF is also worth less on speed than on dense
models: QSA sparse attention bounds per-token KV reads to the ~2048-token budget, so
the depth-scaling decode penalty measured for dense attention (sotaaz: q8_0 at 56% of
f16 speed at 64K depth) likely does not apply the same way. Its value here is memory,
not speed.

**KV-quant quality/speed reference (sotaaz, Qwen3-8B, A100, b11390):** q8_0 =
perplexity within 0.1% of f16, ~56% of f16 decode at 64K depth; q4_0 = +0.5–1.1%
perplexity, ~53% (nearly same speed as q8_0, ~1.1 GiB less at 32K); mixed q8_0/q4_0
(k8v4) measured SLOWER than either equal pair (33.8 vs 44.3/42.4 tok/s) — the k8v4
choice in our compose predates that measurement; q5_1 (35% speed), bf16 (same memory
as f16, half speed), f8_e4m3 (8–10× worse quality than q8_0, 12–13% slower) all
unfavorable.

**Options ranked for the 2×200K requirement:**
1. **Strata IQ3_XXS (Swift 1.5) — chosen pivot.** RAM-bound (43 GB pinned experts,
   ~49 GB total), VRAM trivial (2×200K k8v4 ≈ 2.3 GB; 72 GB card caches most experts
   on-GPU). Precondition: media pipe stopped (see media RAM check below).
2. **llama.cpp Swift IQ3_S GSQ-RCO (83.7 GB) — fallback, weights ALREADY DOWNLOADED**
   (`/home/chuck/data/models/gguf/Swift-Qwen3.8-Flash-Next-GSQ-RCO-IQ3_S-*.gguf`,
   `compose/experiments/qwen38-flash-next-gsq-rco.yml` ready). ~64 GB GPU + ~20 GB
   RAM: 2×200K k8v4 ≈ 69–70 GB (tight) or k4v4 ≈ 67–68 GB (comfortable). Simpler than
   Strata; CPU-computed cold experts over PCIe x8 cost speed (anchor: coworker runs
   IQ4_XS at ~75% RAM-resident, 2×256K, ~70 tok/s).
3. **llama.cpp IQ4_XS + `--n-cpu-moe N`** — force ~5–8 GB of experts to CPU to free
   VRAM for 2×200K k8v4. Works but hacky; Strata does this tiering properly.
4. **vLLM** — not viable single-card (122 GB on-GPU even with PLE CPU offload).

**New options from Strata docs (v0.2.23, checked 2026-11-28):**
- **Coder variant** (ISTA-DASLab `Qwen3.8-Flash-Next-GSQ-RCO-Coder-GGUF`, IQ1_M):
  256 of 512 experts/layer kept, chosen on code data; shard 1 = 29.6 GB, ~32 GB RAM
  total — fits WITH the media stack running. Authors: 91% of full model's SWE-bench
  Verified, 99% LiveCodeBench; weaker outside code. Candidate if the daily driver is
  mostly coding work.
- **Gyro-M** (agentionai): 35 GB VRAM+RAM, "about IQ3_XXS quality with about 20% less
  GPU memory"; slower than Q2_0 (16–21% on small cards).
- **NVFP4 (Strata)**: ~80 GB RAM for all experts — needs the 128 GB RAM bump.
- Vision on ≥24 GB cards runs on-GPU (~1–1.4 GB VRAM) — matches our VISION=on plan.

**Media-pipeline system-RAM check (2026-11-28 20:40, live):**
- ComfyUI (comfyui_backend) idle: 1.65 GB RSS, 334 MiB VRAM — the copywriter
  (gemma4:31b, 21.7 GB of the 24 GB GPU 1) is holding the card; ComfyUI gets the
  remainder.
- T5 text encoder is CPU-pinned by design (`WAN_T5_DEVICE=cpu` in compose) →
  ~5–11 GB system RAM during Wan video generation. This is the "spill into system
  RAM" — expected, not a fault.
- Copywriter: 21.7 GB VRAM + 4.4 GB RSS (mostly reclaimable mmap page cache);
  unloads after 5 min idle (`OLLAMA_KEEP_ALIVE=5m`).
- Host: 62 GiB total, 50.1 GiB available, 51.7 GB page cache (reclaimable — mostly
  the 91 GB IQ4_XS shards + model files).
- **Conclusion:** media stack ≈ 2 GB RAM idle, ≈ 12–15 GB during active video
  generation. The Strata IQ3_XXS launch precondition (media pipe stopped) already
  accounts for this: 43 GB pinned experts + active-media ~13 GB + OS/other > 62 GB ⇒
  OOM. No config change needed; keep the precondition and don't run video jobs during
  a Strata window.

---

## Experiment 9 (CLOSED, 2026-11-27): Inkling-2-Mini — Thinking Machines

> Status: **CLOSED 2026-11-27 without running** — the model is running on the M1
> Mac Studio as the backup model (~30 tok/s, ~64k total context ≈ 2×32k threads),
> so the GPU experiment is no longer needed. Compose file + profile deleted;
> the 19 GB weights at `/home/chuck/data/models/inkling2-mini` removed
> (re-downloadable from HF). Research table kept for the record.

New-model research pass 2026-11-25 (three candidates, one fits):

| Candidate | Params (active/total) | Min footprint | Verdict |
|---|---|---|---|
| tencent/Hy4-flash | 11.3B / 220B MoE | NVFP4 161 GB; Q4_K_M GGUF ~135 GB; smallest (IQ2_AH) ~135 GB | ❌ ~2x the 72 GB card — MoE active params cut compute, not the weight footprint; all 220B (incl. 63.5B Engram table) must be resident |
| thinkingmachines/Inkling-2-Mini | 5.4B eff / 26.4B looped MoE | ~20 GB single checkpoint (NVFP4+MXFP8 native) | ✅ fits with wide margin — **Experiment 9** |
| thinkingmachines/Inkling-2-Small | 17B / 594B MoE | 500 GB+ aggregated VRAM (NVFP4, vendor-min 2xB300/4xH200); 800 GB MXFP8 | ❌ cluster-scale, not a single card |

Plan: fresh `docker pull vllm/vllm-openai:latest` first (new model — local image almost certainly predates looped-transformer / mixed-precision support), then vLLM (`compose/experiments/inkling2-mini.yml`, alias `qwen38-27b` on :8000, 256K ctx, 0.95 mem-util, fp8 KV) → `benchmark.sh --profile experiment-inkling2-mini` → quality review (tool-calling manually — no Qwen parsers) → rollback. If the fresh image still can't load the mixed-precision looped-transformer checkpoint, use the SGLang recipe.

## Round 2026-07-05 — Summary

Ran 5 experiments on vLLM 0.24.0 (latest) against the daily driver. **2 succeeded, 3 failed** due to a vLLM CLI change.

| # | Experiment | Model | Result | Notes |
|---|---|---|---|---|
| 1 | INT4 + MTP | Lorbus/Qwen3.6-27b-int4-AutoRound | ✅ SUCCESS | ~3-7x throughput gain, zero quality loss |
| 2 | Gemma 4 31B FP8 | google/gemma-4-31b-it | ✅ SUCCESS | Loaded fine, ~29 tok/s, lower quality tier |
| 3 | Qwen3-Next-80B FP8 | Qwen/Qwen3-Next-80B-A3B-Thinking-FP8 | ❌ FAILED | `--chunked-prefill-size` no longer recognized |
| 4 | Qwen3.6-27B W8A16 128K | 88plug/Qwen3.6-27B-W8A16 | ❌ FAILED | `--chunked-prefill-size` no longer recognized |
| 5 | Qwen-long W8A16 262K | 88plug/Qwen3.6-27B-W8A16 | ❌ FAILED | `--chunked-prefill-size` no longer recognized |
| 6 | Nemotron-3-Puzzle-75B NVFP4 | nvidia/Nemotron-3-Puzzle-75B-A9B | ⏳ PLANNED | MoE 75B total / 9B active, NVFP4, single GPU |

All 3 failures are fixed (see below).

---

## Fixes Applied

### 1. `--chunked-prefill-size` removed (all 3 failed experiments)

**vLLM 0.24.0 removed `--chunked-prefill-size` entirely.** Chunked prefill is now controlled by `--max-num-batched-tokens` alone.

| File | What was removed |
|---|---|
| `compose/experiments/qwen3-next-80b-thinking-fp8-mtp.yml` | `--chunked-prefill-size 16384` |
| `compose/experiments/qwen36-27b-w8a16-128k-mtp.yml` | `--chunked-prefill-size 32768` |
| `compose/experiments/qwen-long-w8a16-mtp.yml` | `--chunked-prefill-size 32768` |

Chunk size is now governed by `--max-num-batched-tokens` which was already set on all three.

### 2. `qwen3_next_mtp` → `mtp` (all experiment configs)

vLLM 0.24.0 deprecated the `qwen3_next_mtp` method name in favor of just `mtp`. The warning appeared in the MTP experiment logs:

```
WARNING: method `qwen3_next_mtp` is deprecated and replaced with mtp.
```

Fixed in all 4 experiment compose files and model profiles.

### 3. `num_speculative_tokens > 1` warning (noted)

vLLM 0.24.0 warns:

```
WARNING: Enabling num_speculative_tokens > 1 will run multiple times of forward on same MTP layer, which may result in lower acceptance rate
```

This is informational — the MTP experiment still hit 83%+ acceptance, so the 2-token draft is working well. Noted for future tuning.

---

## Detailed Results

### ✅ Experiment 1: Qwen3.6-27B INT4 + MTP (qwen36-mtp)

**The clear winner.** Same model as the daily driver, same quantization, same context — just adds MTP speculative decoding.

#### Throughput: Massive gain

| Metric | Daily Driver | +MTP | Gain |
|---|---|---|---|
| Generation throughput | 25-62 tok/s | **172-207 tok/s** | **3x-7x faster** |
| Prompt throughput | 667 tok/s | 23-30 tok/s | *(bench used /completions, not /chat)* |

The daily driver numbers come from the running `qwen36` container logs (post-warmup). The MTP numbers are from the benchmark run on `qwen36-mtp`.

#### MTP Efficiency

| Metric | Value | What it means |
|---|---|---|
| Draft acceptance rate | **82.8-83.9%** | 83% of draft tokens accepted without re-computation |
| Mean acceptance length | **2.66-2.68** | Of 2 speculative tokens, ~2.68 accepted per step |
| Per-position acceptance | **86.8% (1st), 78-80% (2nd)** | Both draft positions highly accurate |
| Accepted throughput | 105-127 tok/s | Tokens saved from spec. decoding per second |

#### Resource Impact: Negligible

| Resource | Daily Driver | +MTP | Delta |
|---|---|---|---|
| Model memory | 17.45 GiB | 17.73 GiB | +0.28 GiB (shared weights) |
| KV cache | 27.01 GiB | 27.07 GiB | +0.06 GiB |
| KV cache tokens | 841,791 | 760,583 | -8% (MTP head layers) |
| Max concurrency | 4.21x | 3.80x | -0.41x (at 200K context) |
| Init time | 75.8s | 82.8s | +7s (extra compilation) |
| GPU util target | 0.66 | 0.66 | Same |

**Key insight:** MTP shares embedding and lm_head weights with the target model. The draft model adds ~zero VRAM overhead. The 8% KV cache reduction is at 0.66 GPU util — you're barely using 48GB of 72GB. There's plenty of headroom.

#### Pro / Con

| Pro | Con |
|---|---|
| 3-7x faster generation throughput | KV cache reduced ~8% (negligible at 0.66 util) |
| Zero quality loss (same model, same quant) | Concurrency drops 4.21x → 3.80x (still 3 seqs) |
| Zero additional VRAM for model weights | Init +7s (one-time cost) |
| `preserve_thinking` retains reasoning across turns | `num_speculative_tokens > 1` triggers vLLM warning (cosmetic) |

**Verdict: Add this to the daily driver. The tradeoff is essentially 3-7x speed for nothing.**

---

### ✅ Experiment 2: Gemma 4 31B FP8 (gemma4-31b)

**Interesting but not competitive with Qwen3.6 for daily driving.**

#### Specs

| Field | Detail |
|---|---|
| Model | google/gemma-4-31b-it |
| Quantization | `--quantization fp8` (runtime load-time quant) |
| Context | 128K |
| GPU util | 0.70 |
| Max seqs | 4 |
| KV cache | 27 GiB, ~841K tokens |

#### Performance

| Metric | Value |
|---|---|
| Generation throughput | ~29 tok/s (from daily driver comparison) |
| Prompt throughput | 667 tok/s |
| Prefix cache hit rate | 32-64% |

#### Pro / Con

| Pro | Con |
|---|---|
| 31B params — different model family to test | Significantly **slower** than Qwen3.6 INT4 (29 vs 62 tok/s) |
| Loaded and ran fine on vLLM 0.24.0 | No MTP support tested |
| Runtime FP8 quant brings 31B down to ~15.5 GB weights | Runtime FP8 quant is lossy — not pre-quantized like INT4-AutoRound |
| Comfortably fits on 72 GB GPU | Benchmark scores generally lower than Qwen3.6 27B |

**Verdict: Not a daily driver candidate.** It's slower than the current setup, runtime FP8 is lower quality than INT4-AutoRound, and the benchmark scores are behind. Could be worth keeping as a secondary model for specific tasks where Gemma's training data gives an edge.

---

### ⏳ Experiment 3: Qwen3-Next-80B Thinking FP8 MTP

**Dropped 2026-09-27** (old model; Flash-Next is the next candidate) — config + profile removed in the 2026-09-27 cleanup. Never tested — config was broken. Fixed, was ready to rerun.

| Field | Detail |
|---|---|
| Model | Qwen/Qwen3-Next-80B-A3B-Thinking-FP8 |
| Architecture | 80B total, ~3B active/token (MoE, 512 experts, 10 activated) |
| Quantization | Native FP8 |
| vLLM image | `latest-cu129-ubuntu2404` (nightly) |
| Context | 64K |
| GPU util | 0.75 |
| Max seqs | 2 |
| Benchmarks | MMLU-Pro 82.7, AIME25 87.8, LiveCodeBench 68.7 |

**Note:** Uses the nightly vLLM build. Requires FP8 hardware support (Blackwell = check). This is the most ambitious experiment — a 80B MoE with thinking mode and MTP. High potential reward, high risk of instability on nightly.

---

### ❌ Experiment 4: Qwen3.6-27B W8A16 128K MTP

**Not yet tested — config was broken. Fixed, ready to rerun.**

| Field | Detail |
|---|---|
| Model | 88plug/Qwen3.6-27B-W8A16 |
| Quantization | W8A16 (INT8 weights, BF16 activations) via compressed-tensors |
| vLLM image | `v0.21.0-cu129-ubuntu2404` |
| Context | 128K |
| GPU util | 0.92 |
| Max seqs | 3 |

**Note:** W8A16 is higher quality than INT4 (8-bit weights vs 4-bit). If this runs, it could give better quality + MTP speed. Uses older vLLM 0.21.0 for compressed-tensors support.

---

### ❌ Experiment 5: Qwen-long W8A16 262K MTP

**Not yet tested — config was broken. Fixed, ready to rerun.**

| Field | Detail |
|---|---|
| Model | 88plug/Qwen3.6-27B-W8A16 |
| Quantization | W8A16 via compressed-tensors |
| vLLM image | `v0.21.0-cu129-ubuntu2404` |
| Context | **262K** (full native context) |
| GPU util | 0.92 |
| Max seqs | 4 |

**Note:** Most aggressive config — 262K context at 0.92 GPU util. Claims ~12 concurrent sequences at full context with FP8 KV cache. Risk of OOM under heavy load.

---

## Daily Driver Recommendation (2026-07-05) — SUPERSEDED

> ✅ **Applied 2026-08-14** — INT4+MTP became the daily driver, then **superseded 2026-08-24** by the Qwen3.8-27B NVFP4 promotion (see below).

Add these 3 lines to `compose/qwen-coder.yml` (between `--enable-chunked-prefill` and the existing flags):

```yaml
      --reasoning-parser qwen3
      --speculative-config '{"method":"mtp","num_speculative_tokens":2}'
      --default-chat-template-kwargs '{"preserve_thinking":true}'
```

Remove:
```yaml
      --enable-auto-tool-choice
      --tool-call-parser qwen3_xml
```
(`reasoning-parser qwen3` replaces both of these)

**Expected result:** 3-7x faster generation for zero cost.

---

## ⏳ Experiment 6: Nemotron-3-Puzzle-75B-A9B NVFP4

**Dropped 2026-09-27** (old model; Flash-Next is the next candidate) — config + profile removed in the 2026-09-27 cleanup. Never tested — config created, was ready to launch.

| Field | Detail |
|---|---|
| Model | nvidia/Nemotron-3-Puzzle-75B-A9B |
| Architecture | 75B total, ~9B active/token (MoE, hybrid Mamba/attention) |
| Quantization | NVFP4 (native on Blackwell, Marlin fallback for Ampere) |
| vLLM image | `vllm/vllm-openai:latest` (needs **v0.22.1+** for NVFP4) |
| Context | 128K (131072, reduced from 256K for safe single-GPU fit) |
| GPU util | 0.90 |
| Max seqs | 3 |
| Source | [Reddit r/LocalLLaMA](https://www.reddit.com/r/LocalLLaMA/comments/1uru9ja/) |

**⚠️ BEFORE FIRST RUN — pull the latest vLLM image:**
```bash
docker pull vllm/vllm-openai:latest
```
NVFP4 Marlin fallback was merged in v0.22.1; your current local image may be older.

**Reddit poster's results (3×3090 pipeline-parallel):**

| Metric | Value |
|---|---|
| Decode throughput | 132 t/s across 3 streams (~65 t/s single) |
| Prefill throughput | 1,949 t/s |
| Power draw | ~500W for the whole box (3×3090 capped at 200W each) |

**Adaptation notes for single RTX PRO 5000 (72GB Blackwell):**

- Pipeline parallel removed (single GPU)
- Context reduced from 256K → 128K for safe VRAM fit
- GPU memory utilization set to 0.90 (poster used 0.96 on 3 GPUs with PP)
- `--reasoning-parser nemotron_v3` for the model's native reasoning format
- `--enable-auto-tool-choice --tool-call-parser qwen3_coder` for tool calling
- `--quantization nvfp4` — Blackwell has native NVFP4 hardware support
- Hybrid Mamba keeps KV cache tiny, enabling long context
- **No `--max-num-batched-tokens`** — poster didn't set this; vLLM auto-manages chunked prefill
- **No MTP** — poster didn't test speculative decoding on this model

**VRAM Budget (72GB RTX PRO 5000):**

| Component | Estimate |
|---|---|
| NVFP4 weights (75B) | ~37.5 GB |
| Activations (9B active) | ~4-6 GB |
| GPU overhead (0.90 util) | ~3-4 GB |
| Remaining for KV cache | ~22-25 GB |
| KV cache at 128K, fp8, 3 seqs | fits comfortably with Mamba hybrid |

**Launch:**
```bash
# Pull latest image first
docker pull vllm/vllm-openai:latest
# Then launch
model-manager experiment start --profile experiment-nemotron-puzzle-75b-nvfp4
# Or direct compose:
docker compose -f compose/experiments/nemotron-puzzle-75b-nvfp4.yml up -d
```

**Pro / Con:**

| Pro | Con |
|---|---|
| 75B MoE — larger active param space than 27B dense | Higher VRAM usage (near-max GPU util) |
| Excellent instruction-following (IFBench 71.9% vs Qwen 65.1%) | NVFP4 is 4-bit — may lose quality vs INT4 AutoRound |
| Great in-context grounding (0.26 → 0.97 with reference doc) | No MTP tested on this model yet |
| Strong coding ability (per Fable CC assessment) | Only one model in this size band |
| 128K context with hybrid Mamba | Single GPU = lower total throughput vs 3-GPU PP |

**Rollback:**
```bash
docker compose -f compose/experiments/nemotron-puzzle-75b-nvfp4.yml down
# Restore daily driver (qwen-coder mode)
```

---

## Qwen3.8-27B Round (2026-08-14 → 2026-08-24)

Three Qwen3.8-27B candidates were tested against the INT4+MTP daily driver (baseline `20260814_233938`: 137.4 tok/s, TTFT 30.9 ms, ~50 GB VRAM):

| Date | Experiment | Model | Config | tok/s | TTFT (ms) | VRAM (GB) | Notes |
|---|---|---|---|---|---|---|---|
| 2026-08-15 | `experiment-qwen38-27b-nvfp4` | Inferact/Qwen3.8-27B-NVFP4 | MTP (2 tokens) | 92.1 | 43.5 | 62.7 | First NVFP4 run |
| 2026-08-15 | `experiment-qwen38-27b-fp8` | Qwen/Qwen3.8-27B-FP8 | MTP (3 tokens) | 95.4 | 44.1 | 62.9 | Official FP8 |
| 2026-08-23 | `experiment-qwen38-27b-nvfp4` | Inferact/Qwen3.8-27B-NVFP4 | No MTP, 196K ctx, 75% VRAM, `--enforce-eager` | 58.0 | 66.6 | 58.0 | Final config, stress 80/80 OK |
| 2026-08-23 | `matrix-coder` (post-promotion) | unsloth/Qwen3.8-27B-NVFP4 | No MTP, 196K ctx, 75% VRAM, `--enforce-eager` | 63.2 | 72.5 | 56.8 | Pre-fix verification run (`20260823_210603`) |

Final NVFP4 quality review (`20260823_160055`): proper thinking blocks on all coding prompts, valid code output, working tool calls (`qwen3_coder` parser), vision enabled.

### ✅ Promotion: qwen38-27b-nvfp4 → matrix-coder (2026-08-24)

The final NVFP4 config (`unsloth/Qwen3.8-27B-NVFP4`, 196K ctx, 75% VRAM) was promoted to the main coding setup, with MTP (3 speculative tokens) added at promotion:

- `compose/qwen-coder.yml` now serves `unsloth/Qwen3.8-27B-NVFP4` as `qwen38-27b` (container renamed `qwen36` → `qwen38`; model-manager + all primary-slot compose files updated to match)
- `models/profiles/matrix-coder.yaml` updated accordingly
- MTP (3 speculative tokens) added to the daily config — later tuned to 2 on 2026-08-25 (see speed fix below)
- Served model name changed `qwen36-27b` → `qwen38-27b` — the Thor LiteLLM `matrix-coder` entry points to `openai/qwen38-27b` (updated 2026-08-25)
- Supersedes the INT4+MTP recommendation above

**Tradeoff accepted:** raw decode throughput dropped from ~137 tok/s (INT4+MTP) to ~58-63 tok/s (NVFP4 with `--enforce-eager`, measured without MTP), in exchange for Qwen3.8 quality, native vision, and 196K context. **Resolved 2026-08-25:** the speed fix below recovered most of the gap — 123.95 tok/s, within ~10% of the INT4 baseline.

### ⚡ Speed fix: 2026-08-25 (benchmark `20260825_222844`)

Post-promotion runs (`20260823_210603`: 63.2 tok/s @ 59% GPU util) showed decode was CPU-launch-bound: `--enforce-eager` disabled torch.compile + CUDA graphs. Fix applied to `compose/qwen-coder.yml`:

- **Removed `--enforce-eager`** — restores torch.compile + CUDA graphs (92 tok/s @ 97% util on the same model without it, benchmark `20260815_011859`)
- **MTP 3 → 2 tokens** — the 3rd speculative token was only accepted ~55% of the time (live metrics); vLLM warns that multi-forward on the same MTP layer lowers acceptance

**Result (2026-08-25, verified in production):**

| Metric | Before fix | After fix |
|---|---|---|
| Throughput (mean) | 58-63 tok/s | **123.95 tok/s** (117-131) |
| TTFT (mean) | 66-73 ms | 35.5 ms |
| GPU util (under load) | 56-59% | 92% |
| Stress (4 concurrent × 20) | 80/80 | 80/80, 0.837 s/req |
| VRAM | ~57-58 GB | ~55.2 GB |

Fallback if CUDA graph capture OOMs: `--compilation-config '{"cudagraph_mode":"PIECEWISE"}'`.

---

## ⏳ Experiment 7: Qwen3.8-Flash-Next 125B MoE — 4-bit GGUF via llama.cpp (2026-08-28)

**Not yet run — planned. New `qwen4_exp` architecture; vLLM path is not viable on a single 72 GiB GPU.**

| Field | Detail |
|---|---|
| Model | `Qwen/Qwen3.8-Flash-Next` (released 2026-08-26, open weights) |
| Architecture | 125B main (6B active/token) + 51B n-gram embedding (PLE) + 4B MTP; GDN+QSA hybrid attention; 262K native context; multimodal |
| Quantization | Unsloth `UD-Q4_K_XL` GGUF — 111.3 GB, 92.3% top-1 accuracy retention (KLD 0.047) |
| Runtime | llama.cpp `llama-server` (OpenAI-compatible API on port 8000) |
| Context | 32K start (hybrid attention keeps KV cheap; raise later if stable) |
| Compose | `compose/experiments/qwen38-flash-next-gguf.yml` |

### Why not vLLM

- Official FP8 checkpoint = **172.78 GiB** (BF16 = 335 GiB). vLLM's N-gram/PLE CPU offload
  (`VLLM_PLE_CPU_OFFLOAD=1`) moves the 51B table (~51 GiB) to host RAM, but still leaves
  **~122 GiB on the GPU** — more than 2x our 72 GiB VRAM.
- vLLM INT4/NVFP4 for the new `qwen4_exp` arch is unverified; the official recipe requires
  vLLM 0.29.0+ and a dedicated image (`vllm/vllm-openai:qwen38-flash-next`), and the
  validated minimum is TP2 (2x GB300).
- llama.cpp has day-0 support (text + vision) and degrades gracefully: `--n-gpu-layers 999`
  offloads what fits to GPU, keeps the rest mmap'd in RAM. The PLE table is designed for
  host-memory offload (async row prefetch), so RAM-resident weights are less punishing here
  than for a typical MoE.

### Memory math (fits)

| Component | Size | Where |
|---|---|---|
| Weights (Q4_K_XL) | 111.3 GB | ~64 GB GPU + ~47 GB RAM (mmap) |
| KV cache (32K, q8_0, 2 slots) | ~2–4 GB | GPU |
| System RAM | 62 GiB total | ~47 GB weights + OS + ollama (tight but OK) |
| **Total needed** | **~116 GB** | **vs ~134 GB available (72 GiB VRAM + 62 GiB RAM)** |

Fallback if OOM: `UD-IQ3_XXS` (82 GB, 85.4% retention) or smaller `--ctx-size`.

### Benchmarks (Qwen official, vs current daily driver Qwen3.8-27B)

| Task | Flash-Next | Qwen3.8-27B |
|---|---|---|
| DeepSWE 1.1 (agentic coding) | **58.7** | 42.2 |
| SWE-bench Pro | **62.5** | 61.7 |
| SWE-bench Multilingual | **81.0** | 73.8 |
| GPQA Diamond | **91.7** | 89.2 |
| LiveCodeBench v6 | **91.9** | 90.3 |

⚠️ The 4-bit quant gives up some of that headroom (Unsloth: 92.3% top-1 retention at Q4_K_XL).
If it holds up, this is the strongest candidate to replace the 27B daily driver.

## ✅ Experiment 8: Qwen3.8-Flash-Next 125B MoE — IQ4_XS GGUF via llama.cpp (2026-11-14) — VALID RERUN

**Status: valid GPU run. Strong candidate — 2.35× daily-driver throughput at 125B.
Promotion decision CLOSED 2026-11-29: NOT PROMOTED** (long-context 2×200K unachievable
on the 72 GB card — VRAM wall; the bumped 27B daily was kept; see the Experiment 10
header + Next Steps item 8).

> **⚑ PHASE 0b x16 BASELINE (add_card_plan.md, confirmed 2026-11-21):** this run is the
> pre-install x16 baseline for the Phase 5 x8 delta. It ran 2026-11-14 00:04–00:18 UTC,
> **before the RTX PRO 4000 was added** — the 5000 was at x16 (single-card system). Evidence:
> journalctl boot history — the experiment's boot (11-13 13:56 → 11-14 01:29) enumerated
> only `02:00.0` (the 5000); `03:00.0` (the 4000) was absent and appeared only after the
> 01:30 reboot (hot-plug; slots are `HotPlug+ Surprise+`), before the 04:10 Phase 1 pinning.
> **Anchor numbers for the Phase 5 delta: 291.4 tok/s (512 tok × 20, x16), TTFT 47.4/55.0 ms,
> stress 22.0 req/s @ 4 concurrent, quality 4/5.** The QSA sparse-attention question
> (link-width-independent) is deferred to the Phase 5 x8 run.

- Candidate: `ukisai/Swift-1.5-Qwen3.8-Flash-Next` IQ4_XS (97.7 GB, 3 shards) — supersedes
  Experiment 7 (UD-Q4_K_XL, never downloaded). Compose: `compose/experiments/qwen38-flash-next-gguf.yml`.
- Rerun launched 2026-11-14 00:05 UTC via `model-manager experiment start --profile
  experiment-qwen38-flash-next-gguf` (CUDA image), benchmarked 00:06–00:10. Full report:
  `data/benchmarks/results/20261114_001006/` (plus a partial latency/throughput-only run at
  `20261114_000605/`). Rolled back to `qwen-coder` via `model-manager mode rollback` — the fixed
  rollback correctly stopped the `qwen38-flash-next` container and freed port 8000.
- **GPU verified:** VRAM 71933→71945 MB (model loaded on GPU), GPU util 0%→94% — vs the invalid
  run's 22 MB / 0%.
- **Results vs NVFP4 27B baseline (2026-08-25, `data/benchmarks/baseline/`):**

  | Metric | Flash-Next IQ4_XS | Baseline (NVFP4 27B) |
  |---|---|---|
  | Throughput (512 tok × 20 runs) | **291.4 tok/s** (275.7–298.4) | 123.95 tok/s |
  | TTFT (mean / p95) | 47.4 / 55.0 ms | 35.5 / 39.1 ms |
  | Stress (4 concurrent, 80 req) | 80/80 ok, 0.909 s/req, 22.0 req/s | 80/80 ok, 0.837 s/req, 23.9 req/s |

  - **2.35× the daily driver's throughput** at 125B total / 6B active per token — consistent with
    MoE expert-read-bound decode. Short-context caveat: the harness only tests ~1K context; the
    compose header's 60–75 tok/s/session estimate applies at 2×256K where KV reads dominate.
- **Quality: 4 of 5 solid** (vs 4 of 5 timing out in the CPU run): tool calling (clean
  `tool_calls` JSON with correct args), code generation, debugging (correct root cause), and
  refactoring all good.
- **Long-context: inconclusive — likely a harness artifact, not a model failure.** Needle-in-haystack
  at ~445K chars returned empty `content`. Swift 1.5 is a reasoning model: the harness only reads
  `message.content`, ignoring `reasoning_content` (see the tool-calling output — `content: ""` with
  the full analysis in `reasoning_content`), and `max_tokens: 64` is too small to get past the
  thinking. Rerun with `reasoning_content` capture (or `enable_thinking: false`) + `max_tokens ≥ 512`.
- **Open items before promotion:**
  1. Rerun the long-context quality test after the harness fix above.
  2. Verify QSA sparse attention in llama.cpp at long context (2×256K concurrent decode) — if it
     falls back to dense 256K attention, the KV/throughput budget collapses (compose header caveat).
  3. If both hold: promote Flash-Next IQ4_XS as the daily driver; otherwise keep NVFP4 27B.

### 8a. First run (2026-11-13) — INVALID: CPU-only image

**Results invalid — model ran 100% on CPU. Superseded by the 2026-11-14 rerun above.**

- Launched 2026-11-13 17:02 UTC via `model-manager experiment start --profile`, benchmarked 17:16–18:05.
- **Root cause:** the compose pinned `ghcr.io/ggml-org/llama.cpp:server` — the **CPU-only** build.
  Server logs: `warning: no usable GPU found, --gpu-layers option will be ignored` / `llama.cpp was
  compiled without GPU support`. The full 97.7 GB model ran mmap'd from RAM on CPU; llama.cpp even
  reduced slot context 262144 → 131072 to fit system memory.
- **Evidence (benchmark report `data/benchmarks/results/20261113_171630/`):**
  - `VRAM before: 22 MB, VRAM after: 22 MB, GPU util before/after: 0% / 0%`
  - Throughput ~18 tok/s mean (7.9–19.3); stress 76/80 ok at 4 concurrent (16 s avg/request)
  - Quality tests: 4 of 5 **timed out** (120 s read timeout) — tool-calling test alone produced output
- **Collateral:** the model-manager rollback logged a fake "success (6s)" because it only looked for
  the `qwen38` container while the experiment ran as `qwen38-flash-next`; the experiment kept holding
  port 8000 and had to be stopped manually. The CPU run also put the host at the RAM wall and
  OOM-killed `comfyui_backend` (17:16). Fixed 2026-11-13 — see `docs/matrix_model_manager.md`.
- **Fix applied:** compose + profiles now pin `llama.cpp:server-cuda` (image pulled 2026-11-13);
  `model-manager` now stops the media pipeline/ComfyUI before experiments, stops the active
  experiment's own container on rollback/switch, verifies port 8000 is free + the right model is
  serving before logging success, and warns loudly if an experiment starts without a GPU.
- **Action (done 2026-11-14):** reran with the CUDA image — valid results above. The 20261113_171630
  numbers are CPU numbers and must not be compared to the NVFP4 vLLM baseline.

## Daily Config Change: Phase 4 bump (2026-11-21, add_card_plan.md)

Not a model experiment — a benchmarked config change to the daily driver
(same model: unsloth/Qwen3.8-27B-NVFP4). Media pipeline moved to GPU 1 in
Phase 1, so GPU 0 is dedicated to the daily LLM and the 0.75 PARTIAL config
(which left ~14 GB for the small GPU-0 media pipeline) is no longer needed.

| Arg | Before | After | Why |
|---|---|---|---|
| `--gpu-memory-utilization` | 0.75 | **0.95** | reclaim ~14 GB for KV cache |
| `--max-num-seqs` | 3 | **5** | user priority: concurrent seqs > context length |
| `--max-model-len` | 196608 | **262144** | 256K ("okay" per user; 192K was the good baseline) |

**Benchmark (same methodology as the 123.95 baseline — completions, streaming,
512 tok × 20):** baseline updated 2026-11-21 (`data/benchmarks/baseline/summary.json`,
run `20261121_171732`):

| Metric | Before (0.75/seqs3/192K) | After (0.95/seqs5/256K) | Δ |
|---|---|---|---|
| TTFT (mean) | 35.52 ms | **28.80 ms** | −19 % |
| Throughput (mean) | 123.95 tok/s | **136.47 tok/s** | +10 % |
| Stress 4-concurrent | 23.9 req/s | **36.7 req/s** | **+54 %** |
| VRAM (GPU 0) | 56.6 GB | 69.1 GB | (by design) |

The stress delta is the seqs bump paying off: under 4 concurrent requests
throughput jumped +54 % (single-stream decode is ~10 %). KV pool:
42.47 GiB = 1,218,373 tokens (4.65× at full 256K; 20–60× at typical 30–60K
agent contexts — the pool, not max-num-seqs, is the real concurrency limit).
The 0.97/seqs-6 step was evaluated and **held** (+~4 % KV for free headroom
dropping ~2 GB → ~0.6 GB, below the ~1 GB safety target).

**Rollback path (verified 2026-11-21 drill, `state/phase4_drill_20261121.log`):**
the pre-bump config is archived as `compose/legacy/compose.qwen-coder-075-14gb-media.yml`
(the PARTIAL config — ~14 GB GPU-0 headroom for the small media pipeline) +
new profile `models/profiles/matrix-coder-partial.yaml`. `legacy-daily` mode
now uses it:
`model-manager mode switch --yes legacy-daily` (drill: 187 s to the partial
config — max_model_len 196608, GPU 0 56.2 GB, gemma4:26b loaded — 147 s back
to the bumped config, media stack restored in ~15 s). The LiteLLM alias
`matrix-coder` serves `qwen38-27b` either way — the rollback is transparent
to clients.

---

## Next Steps

1. ~~Update daily driver with MTP~~ (applied 2026-08-14, superseded by the Qwen3.8 NVFP4 promotion on 2026-08-24)
2. ~~Rerun experiments 3, 4, 5~~ (2026-08-28: **dropped 4 & 5** — Qwen3.6 W8A16 128K and Qwen-long W8A16 262K superseded by Qwen3.8; 2026-09-27: **dropped 3** — Qwen3-Next-80B FP8, old model)
3. ~~Run experiment 6: Nemotron-3-Puzzle-75B NVFP4~~ (2026-09-27: **dropped** — old model; Flash-Next is the next candidate)
4. ~~Consider testing W8A16 + MTP as a potential quality upgrade~~ (2026-09-27: **dropped** — the W8A16 experiments were Qwen3.6, superseded by Qwen3.8; MTP is already in production on the NVFP4 daily driver (2 tokens, tuned 2026-08-25); no Qwen3.8 8-bit candidate identified — revisit only if 4-bit quality issues surface)
5. ~~Verify MTP (3 tokens) on the promoted NVFP4 model after the restart~~ (done 2026-08-25: MTP tuned to 2 tokens, benchmarked at 123.95 tok/s — see speed fix above)
6. ~~Run experiment 7: Qwen3.8-Flash-Next 4-bit GGUF (llama.cpp)~~ (2026-10-31: **superseded by Experiment 8** — Swift 1.5 IQ4_XS weights pre-downloaded; base-model UD-Q4_K_XL 111.3 GB never downloaded)
7. ~~Rerun experiment 8 (IQ4_XS, llama.cpp `server-cuda`)~~ (done 2026-11-14 — valid GPU run: 291.4 tok/s = 2.35× NVFP4 27B baseline, quality 4/5 solid; first 2026-11-13 run invalid, see Experiment 8 section)
8. ~~**Experiment 8 follow-up: long-context verification + promotion decision**~~ — **CLOSED 2026-11-29 (QNF experiment closed, not promoted):** (a) the long-context test ran at x8 on 2026-11-28 and FAILED at the VRAM wall (server auto-shrank to ~46K ctx × 4 — 2×200K unachievable on the 72 GB card); (b) the QSA/long-context question was folded into that run. **Decision (Chuck): keep the bumped 27B daily** — QNF needs the 128 GB RAM upgrade to run with the media pipeline on GPU 1 (see the Experiment 10 header + the 2026-11-29 note below). ~175 GB QNF weights retained for a post-upgrade revisit.

> **2026-11-21 (add_card_plan.md Phase 3 context):** item 8 is now executed as
> **Phase 5 (QNF experiment)** of `add_card_plan.md`, against the new 2-GPU mode
> machinery: `experiment` mode contract unchanged (candidate on :8000, daily
> driver stopped), but experiments now get the **full 72 GB** (media + copywriter
> live on GPU 1) — this unblocks the 4 × 256K config. The x16 Flash-Next baseline
> (Phase 0b, on hold for a Chuck-scheduled window) is the reference for the x8
> delta. Rollback target for the daily swap = `legacy-daily` mode (verified by the
> 2026-11-21 drill, `state/phase3_drill_20261121.log`).
>
> **2026-11-21 (Phase 4 complete):** the daily is now the **bumped 27B**
> (0.95/seqs5/256K — see the Phase 4 section above); the QNF experiment
> compares against this config, and its rollback target is `legacy-daily`
> (now = the smaller-footprint 0.75 PARTIAL config via
> `matrix-coder-partial`, verified by the Phase 4 drill,
> `state/phase4_drill_20261121.log`).

> **2026-11-29 (QNF closed):** the Phase 5 QNF experiment (Experiments 8/10) is CLOSED —
> decision (Chuck): keep the bumped 27B daily driver (see the Experiment 10 header).
> 2 × 200K concurrent with the GPU 1 media stack needs the 128 GB RAM upgrade; revisit
> QNF only after that hardware change.

> **2026-09-27 cleanup:** all artifacts for the done/superseded/dropped rounds were removed — 9 experiment compose files, 9 profiles, 7 stopped containers, ~88 GB re-downloadable weights (gemma-4-31b-it 59G, Qwen3.8-27B-FP8 29G, Qwen3-Next-80B 16M, 88plug W8A16 refs). This file is the permanent record of those results. Kept locally: Lorbus INT4 18G (live `qwen-long` mode — **mode retired + weights removed 2026-11-22**), cyankiwi gemma-4-26B AWQ 17G (live Ollama), unsloth NVFP4 22G (daily driver).