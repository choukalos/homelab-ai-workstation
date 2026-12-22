# TODO

Consolidated open work across the homelab repo. Sources are listed per item.
Last consolidated: 2026-11-29 (add-card plan closed — all phases done, QNF experiment
closed 2026-11-29 with the bumped 27B kept as daily; **2026-12-21: Basalt NemoChonk promoted to the daily (`main` mode)**; Phase 6/7 media QoL + Films
B1–B5 + copywriter + key pass-through + M1–M5 all closed; P0 creative store,
missing-media-tooling T1–T4, and the R10 media-skills gap all closed 2026-11-29;
completed plan/todo/handoff files retired — see Done below).

## Active

### Experiment 15: Basalt engine validation — Qwen3.8-27B + live daily Qwen4 (2026-12-19)

Validate Basalt's perf claims vs our vLLM baselines, same card. **Two A/B pairs
in one window:** pair A = Qwen3.8-27B QUASAR pack vs recorded 27B baselines
(123.95/136.7 tok/s); pair B = Qwen4-35B-A3B-NVFP4 pack vs the **live daily**
(Qwen4-35B-A3B FP8 — the actual daily since the 2026-12-05 user swap, commit
`fcc9fd0`; 27B rollback config in `compose/legacy/`). Full plan + prereq table
+ decision rule: `EXPERIMENTS_RESULTS.md` (Experiment 15). Repo cloned:
`/home/chuck/workspace/basalt-eval/basalt`.

- [x] Phase A (no downtime) — **DONE 2026-12-19**: v0.9.0 archive + `uv sync` + cuBLAS 13.2.2 (sudo-free, `cuda-libs/` + `LD_LIBRARY_PATH`) + 21.1 GB Qwen3.8 pack + config (GPU 0, 256K ctx, kv int8, port 8001) + `config check` exit 0. Launch: `/home/chuck/data/models/basalt/start-basalt.sh` (Phase B only — daily must be stopped)
- [x] Qwen4-35B-A3B-NVFP4 pack downloaded 2026-12-19 (33 GB; MXFP8 variant left undownloaded — quant-fairer option only)
- [x] Phase B (downtime window) — DONE 2026-12-20: pair A/B measurements completed; see `EXPERIMENTS_RESULTS.md` Exp 15.
- [x] Decision — Basalt adopted for the daily 2026-12-21 (`main`, NemoChonk 95B MXFP4); qwen38 vLLM retained for rollback. Quant caveat still applies to quality comparisons.

### Experiment 13: Muse-Glimmer-1.5-30B-NVFP4 (2026-12-19)

**PARKED — waiting for upstream engine support to settle.** Phase 0 research
2026-12-19: vLLM support is draft PR vllm-project#75696 (opened 2026-12-18,
post-v0.35.0 — not in any release); llama.cpp draft PRs #35153/#35154; Meta's
own guide says "do not expect optimal speed until the upstream changes have
landed". NVFP4 weights 17.4 GB (+1.9 GB DFlash-2 drafter) → many slots on the
72 GB card. Design + bench plan: `benchmark_todo.md` (workbench suite) — run
the new benchmark, not the old quality files.

- [ ] **Basalt path (preferred first try):** `jesdga/Muse-Glimmer-1.5-Basalt` pack exists (verified 2026-12-19) — SM120-native engine, sidesteps the vLLM PR; build + download + smoke test
- [ ] Watch: vllm-project#75696 merge status (+ llama.cpp PRs) — fallback path when merged/released
- [ ] Then: build/run on full 72 GB card (downtime window), max-slots sizing, workbench suite

### Experiment 14: Mistral 5 Nano / NemoChonk 95B-A7B Preview (2026-12-19)

**Update 2026-12-21: PROMOTED as the production daily through Basalt (`main` mode).** The parked vLLM-fork research below is historical; the live config is `basalt/configs/nemochonk-95b-daily.json`.

**Original status: PARKED — waiting for engine support to settle; SM120 viability unproven.**
Phase 0 research 2026-12-19: official path is the Mistral-maintained vLLM fork
(`mistral/Mistral5-NemoChonk-Preview`, source build). Supported matrix lists
SM100/SM103 (B200/GB200/B300/GB300) + SM90 (H100/H200) only — **our RTX PRO
5000/4000 are SM120, not listed**. ~58 GiB MXFP4 fits the 72 GB card but leaves
~12–14 GiB KV; the RTX PRO 4000 (24 GB) as peer GPU is the attractive config.

- [ ] **Basalt path (preferred first try):** `rapidraid/NemoChonk-Nano-95B-A7B-MXFP4-Basalt` pack exists, 35.7k downloads (verified 2026-12-19) — SM120-native, sidesteps the fork's SM100-only matrix; consider 72+24 GB multi-GPU expert tiering
- [ ] Fallback probe (no downtime): clone Mistral fork, precompiled-wheel install on SM120 — does it load/detect the GPU?
- [ ] Watch upstream (vLLM release notes / Mistral fork README) for SM120 support
- [ ] Then (downtime window): max-slots sizing, workbench suite (`benchmark_todo.md`)

### Experiment 12: Qwen4-35B-A3B Q8_0 GGUF · llama.cpp (2026-12-05)

Prepped + GPU-verified, **not yet run** — needs a downtime window (daily vLLM stopped,
full 72 GB card). Plan + runbook: `EXPERIMENTS_RESULTS.md` (Experiment 12); launch with
`scripts/qwen4_q8_bench.sh start`, bench with `... bench`, restore with `... stop`.
Supersedes the abandoned NVFP4 experiment 11 (checkpoint deleted — judged worse than
the daily 27B).

- [ ] Downtime window: launch + startup verify (watch for `-fit` n_gpu_layers demotion)
- [ ] Bench: QSA ladder + 3×200K concurrency (`qwen4_q8_bench.sh bench`); probe np=4 if headroom
- [ ] Quality pass (coding / tool-calling) vs the 27B daily; decision: keep or promote
- [ ] Phase 2 (optional): MTP draft decode (`--spec-type draft-mtp`, sidecar already on disk)

### Benchmark redesign — workbench suite (2026-12-19)

Design agreed (see **`benchmark_todo.md`**): workload-shaped task suite
(DevOps tool chains 25 / coding 30 / copywriting 20 / planning 25) with
auto-graders + deferred LLM-judge; headline = tasks-correct-per-minute at
per-model concurrency ladder; keeps existing perf/sizing metrics (PP/gen,
slots × ctx). Quick tier ~15 min, full tier ~30–45 min, unattended.

- [x] Judge profile + batch scorer — DONE 2026-12-19: `models/profiles/judge.yaml`
      (pointer: judge = current daily on :8000, follows promotions),
      `scripts/workbench_score.py` (batch-scores ALL collected runs in one pass,
      resumable, judge-fingerprint stamped, leaderboard.jsonl on full coverage),
      `model-manager judge show|score`. Verified end-to-end vs live Qwen4 daily
      (fixture run scored 5/5; reasoning-token budget fix included).
- [x] Author 12-task suite + deterministic graders + collector — DONE 2026-12-19:
      `scripts/benchmark/` (suite_v1: 5 devops mock-tool + 3 coding hidden-test +
      2 copy + 2 planning; graders; baked judge prompts), `scripts/workbench_collect.py`
      (quick 5-task / full 12-task tiers), selftest + stub-run verifier pass. E2E
      verified vs live daily: quick run 5/5, judged (copy 4/5, planning 4/5),
      leaderboard composite 88.8. First baseline row: qwen38-27b @ suite v1.
- [ ] Reference-model anchor + judge-change re-grade automation

### Backup chain: Lego → Athena + Lego data cleanup (2026-09-27)

Execution plan (human-readable, Phase 1/2 = user, Phase 3 = agent): **`nas_backup_plan.md`**.
Detailed reference: `docs/backup_chain_plan.md`.

- [x] **Lego cleanup: delete old Comcast work dirs** — DONE 2026-09-27 (executed in parallel via DSM while this was being planned): `Comcast - Jan 2023` (49.5 GB), `Comcast - March 2021` (25.4 GB), `Comcast - Dec 2023` (1.3 GB), `Comcast - March 2023` all deleted; `Comcast - Sept 2025` (68.9 GB) kept. Verified 19:23 UTC — only Sept 2025 remains, ~80 GB freed. *(nas_backup_plan.md §4, docs/backup_chain_plan.md §2.1)*
- [ ] **Phase 1 (user): Lego cleanup decisions** — `homes/chuck/#recycle` 966 GB (excluded from the mirror regardless; delete if you like), `chuck/backup` 488 GB, `chuck/iMac_Backup_Critical` 76 GB (2016 iMac), `margarethe/Backup` 121 GB (2008–2018), `margarethe/Margarethe Backup May 2020` 5.8 GB. Every GB deleted shrinks the mirror. *(nas_backup_plan.md §4)*
- [ ] **Athena power-on + drive details** — IP 192.168.5.110 (powered off 2026-09-27); ~4–5 TB free; USB drives ~12/8/6 TB (confirm sizes + which is which; is FireSafe a 4th drive?); how 4K movies are organized in `Multimedia/video` (12 TB vs 8 TB split rule); is Athena on 24/7? *(nas_backup_plan.md §7)*
- [ ] **Phase 2 (user): Athena setup (10 min)** — `lego/` mirror share + 8 per-share subfolders (no `video` — 15.1 TB excluded from Athena; goes to USB), cifs-utils, SSH + `chuck` user, static IP, Infuse library. No Hyper Backup (dropped 2026-09-27 — plain mirror only). *(nas_backup_plan.md §5)*
- [ ] **Phase 3 (agent): scripts** — Lego→Athena rsync mirror (Athena pulls via cifs as `backup` user, daily, `--delete`, excludes `#recycle`/snapshots, verify, logged, **10% free-space flag**); USB copy script replacing the old rsync script (drive map: 12 TB ← video, 8 TB ← 4K, 6 TB ← everything else; layout mirrors Lego's structure; auto drive detection, monthly + FireSafe modes, verify, safe unmount); failover runbook; health check. *(nas_backup_plan.md §6)*

## Dropped

- ~~Experiment 9: Inkling-2-Mini (Thinking Machines)~~ (2026-11-27) — closed without running: the model is running on the M1 Mac Studio as the backup model (~30 tok/s, ~64k context ≈ 2×32k threads), so the GPU experiment is no longer needed. Compose file + profile deleted; 19 GB weights removed from `/home/chuck/data/models/inkling2-mini` (re-downloadable from HF). Research table kept in EXPERIMENTS_RESULTS.md (Experiment 9).
- ~~Rerun experiments 4 & 5~~ (2026-08-28) — Qwen3.6 W8A16 128K and Qwen-long W8A16 262K superseded by Qwen3.8 (current NVFP4 daily driver + Qwen3.8-Flash-Next candidate). *(EXPERIMENTS_RESULTS.md, Next Steps)*
- ~~Run experiment 6: Nemotron-3-Puzzle-75B NVFP4~~ (2026-09-27) — old model; Experiment 7 (Qwen3.8-Flash-Next 125B) is a far better next candidate. *(EXPERIMENTS_RESULTS.md, Experiment 6)*
- ~~Qwen3-Next-80B FP8 experiment~~ (2026-09-27) — old model, never run; Flash-Next supersedes it. *(EXPERIMENTS_RESULTS.md, Experiment 3)*
- ~~Consider W8A16 + MTP as a quality upgrade~~ (2026-09-27) — the W8A16 experiments were Qwen3.6 (dropped 2026-08-28); MTP is already in production on the NVFP4 daily driver (2 tokens, tuned 2026-08-25); no Qwen3.8 8-bit candidate identified — revisit only if 4-bit quality issues surface. *(EXPERIMENTS_RESULTS.md, Next Steps)*

## Done

### Closed 2026-11-29 (add-card plan closeout)

- [x] **P0 creative store (matrix M1–M6 + thor kind pass-through)** — DONE 2026-11-29 (commit `8e843ed`): project store is **NAS-canonical** on the lego *workspace* share (`CREATIVE_STORE_ROOT`, hydrate-on-load + push-after-mutation; unset = legacy rollback path), `kind` schema (default `film`) + per-kind approval gates (film byte-for-byte unchanged), old backup-share mirror `/mnt/lego/media_projects` verified stale-legacy. Thor-side follow-up (`media_project_create` `kind` pass-through + per-kind approve gates) landed in the harness `760f1b8b` (2026-11-29). Todo retired — durable record: `docs/matrix_media_pipeline_api.md` (store section + 2026-11-29 changelog), `docs/thor_films_handoff.md`, `docs/matrix_backup.md` (workspace-share mount).
- [x] **Missing media tooling T1–T4 (matrix + thor)** — DONE 2026-11-29 (matrix `7dcaa01`): `media_montage_image` (T1), `media_upscale_image` (T2), `media_separate_stems` (T3), ACE-Step duration audit + cap advertisement (T4) — deployed + live-verified (incl. the two 2026-11-29 regression fixes `2058620`/`8826ab1`). Thor-side `mcp_media` companion tools landed in the harness `9cfbd1e7` (2026-11-29). T5 (CMYK/halftone) deferred — local PIL suffices for v1. Todo retired — durable record: `docs/missing_media_tooling_t1_t4.md`.
- [x] **R10 media-skills gap analysis (comics / memes / song creation)** — CLOSED 2026-11-29: all recommendations fulfilled — `comic-book`, `meme`, `song-create` skills live in the harness (`agents-skills/`), pipeline gaps #1–#4 = T1–T4 above, SearXNG research-infra fix landed (engine pinning + key-based API backend + `time_range` fallback; Brave API key optional). Research note retired — durable records: the skills themselves + `docs/missing_media_tooling_t1_t4.md`.
- [x] **Add-card plan (RTX PRO 4000 → GPU 1): all phases complete** — Phases 0a/0b/1/2/3/4 done 2026-11-13…21 (2-GPU pinning, observability, `legacy-daily`/`daily` modes + rollback drills, daily bumped to 0.95/seqs5/256K — 136.7 tok/s vs 123.95 baseline); Phase 5 (QNF experiment) **CLOSED 2026-11-29**: llama.cpp x8 run hit the VRAM wall (long-ctx 2×200K unachievable; short-ctx 292.1 tok/s = x16 parity), Strata pivot (Experiment 10) never launched — **decision (Chuck): keep the bumped 27B daily; QNF needs the 128 GB RAM upgrade** (revisit post-upgrade; ~175 GB QNF weights retained). Phase 6 (720p gate + Q8_0 promotion + headroom guard) + Phase 7 (LTXV 720p promoted, 129f experimental, qwen21 keyframes kept) done 2026-11-21/22. Last open item (mcp_media rebuild on Thor) **verified live 2026-11-29** (Phase 7 QoL doc updates in the deployed `media_generate_shot` description; Films B1 `media_project_*` tools live). Plan file retired — durable record: `EXPERIMENTS_RESULTS.md` (Exp 8/10), `docs/matrix_inventory.md` (2026-11-14/21 snapshots), `docs/matrix_media_pipeline_api.md` (changelog), `docs/matrix_runtime_modes.md` (2-GPU modes).
- [x] **Films plan (B1–B5)** — CLOSED 2026-11-27: NAS-durable project store + storyboard approve gate (B1, QA 35/35), FLF2V `end_keyframe`/`/animatic`/`/extract_frame`/`/assemble` LUT+grain (B2, QA 24/24 + FLF2V 5/5), `/qc_montage` (B3, 19/19), `/lipsync` MuseTalk (B4, gate 9,079 MiB, QA 23/23), `/montage` grid (B5, 22/22); final regression 26/26; NAS mirror verified append-only. Thor-side: B1 `media_project_*` tools **live on the deployed mcp_media (verified 2026-11-29** via `/mcp-rest/tools/list` — note: not yet in the harness `mcp/servers/media` source — source drift, see `docs/thor_films_handoff.md`). Plan file retired — durable record: API contract + changelog, `docs/matrix_validation_log.md` (B1–B5 runs).
- [x] **Phase 6 quant experiments (wan14b Q5_K_M → Q8_0)** — DONE 2026-11-22: Q6_K/Q8_0/FP8 all passed the 720p gate; Q8_0 promoted on quality (decision, Chuck); T5-on-GPU + both-experts-resident rejected by math; losers deleted. Task doc retired — durable record: API changelog 2026-11-22.
- [x] **Phase 7 media QoL (129f clips, Qwen-Image-2512 Q6_K keyframes, LTXV 720p)** — DONE 2026-11-22: 129f rejected as recommended (documented experimental), qwen21 kept as keyframe default (Q6_K staged opt-in), LTXV 1280×720 promoted (18 s/clip, 18,335 MiB peak). Workspace hygiene shipped (`/home/chuck/workspace/<task>/` convention + `scripts/workspace-cleanup.sh` daily cron). Task doc retired — durable record: API changelog 2026-11-22.
- [x] **Wan 2.2 14B I2V `/shots` model** — COMPLETE 2026-10-31 (QA passed; default `wan14b`); 720p cap lifted 2026-11-21; Q8_0 quant 2026-11-22; thor MCP `model` param delivered (verified live 2026-11-21). Plan + handoff snippet retired — durable record: API contract §2/§4/§6 + changelog.
- [x] **Copywriter via Thor LiteLLM (`matrix-copywriter`)** — LIVE 2026-11-26 (plan CLOSED; 7-point verification passed; contract v1.5). Plan file retired — durable record: `docs/matrix_thor_contract.md` §3.
- [x] **Agent-job LiteLLM key pass-through (T1–T4)** — COMPLETE 2026-11-28 (T4 verified end-to-end, checks 1–4 PASS). Handoff retired — durable record: `docs/matrix_key_passthrough.md` (contract of record) + `docs/matrix_thor_contract.md` v1.7 §10.
- [x] **Grafana 2-GPU panels (thor)** — imported on Thor 2026-11-21 (Chuck). Handoff retired — durable record: `docs/thor_2gpu_grafana_dashboard.json` (re-importable dashboard) + `docs/matrix_inventory.md` 2026-11-14 snapshot.
- [x] **M1–M5 media-pipeline client layer** — COMPLETE 2026-11-21 (acceptance PASS; deadlock bug found + fixed during acceptance). Handoff retired — durable record: API contract + changelog, `media-pipeline/qa_m1_m5.py`.
- [x] **mcp_media post-incident improvements (T1–T5)** — LIVE (verified 2026-11-21). Handoff retired — durable record: harness `mcp/servers/media` (source of truth) + API contract §7.1.
- [x] **`media-film` orchestration skill** — IMPLEMENTED in the harness repo (`agents-skills/media-film/`), extended 2026-11-19 (C1–C14, A2, D1) + 2026-11-21 (M1–M5 contract). Spec retired (superseded by the skill itself).
- [x] **2-GPU mode definitions draft** — APPLIED 2026-11-21 (Phase 3: `legacy-daily` + redefined `daily`, `gpu1 {status|swap}`, 2-GPU-aware preflight; rollback drill `state/phase3_drill_20261121.log`). Draft retired — durable record: `scripts/model-manager` + `docs/matrix_runtime_modes.md`.
- [x] **Qwen3.8 validation scripts (`qwen3.8-experiment/`)** — retired 2026-11-29 (one-off image-analysis + tool-calling tests from the Aug promotion round; results in `EXPERIMENTS_RESULTS.md`).
- [x] **Stale root experiment logs** — removed 2026-11-29 (`qwen36-perf-w8a16-128k-mtp-v2.log`, `qwen3-long-exp5-v2.log`, `qwen3-next-80b-vllm2.log` — July logs for dropped experiments 3/4/5; results in `EXPERIMENTS_RESULTS.md`).

### Closed 2026-11-21 (previous consolidation)

- [x] **Experiment 8 follow-up: Flash-Next long-context verification + promotion decision** — **CONSOLIDATED into the add-card plan Phase 5 (2026-11-21)** and **closed with the plan 2026-11-29** (27B kept — see above). *(EXPERIMENTS_RESULTS.md Experiments 8/10)*
- [x] **vLLM deferred features** — **CLOSED 2026-11-21 (all 3 rejected — not interesting):** external draft-model speculative decoding, NVFP4 KV cache, and TensorRT-LLM are all dropped (user decision). Recorded in the rejection log; the candidate list is now empty. *(docs/matrix_vllm_features.md — Rejection Log + Next Evaluation Priority)*
- [x] **MCP tool calls abort at ~30 s while pipeline jobs keep running** — **FIXED (thor `mcp_media` tool, 2026-09-25): submit-and-poll** — every job tool takes `non_blocking` (returns `{job_id}` in ~1 s; `false` = legacy blocking behavior) and a new `media_job_result(job_id, wait_seconds≤25)` polls under the 30 s client abort, so no tool call can exceed it. Retested live 2026-09-25: image job `14802a5b1eee` (qwen21, 25 steps) submitted non-blocking and polled to `done` over 2 polls (~50 s total) with no client abort. *(docs/matrix_validation_log.md, Run 2026-09-25, Findings)*
- [x] **`media_pull` rejects `media_jobs/<job_id>/<file>` paths (404)** — **FIXED (thor `mcp_media` tool, 2026-09-25):** `media_pull` now accepts `media_jobs/<job_id>/<file>` paths (verified: signed URL minted for `media_jobs/8fb134a2ea1b/mp_8fb134a2ea1b_00001_.png`). *(docs/matrix_validation_log.md, Run 2026-09-25, Findings)*
- [x] **Pipeline is a single-worker queue** — **DROPPED 2026-11-21 (decision: keep single-worker).** Jobs run strictly serially (`MAX_CONCURRENT_JOBS=1`); a CPU ffmpeg freeze queues behind a GPU job. User confirmed this is fine — no per-flow worker pools. *(docs/matrix_validation_log.md, Run 2026-09-25, Findings — the finding stands as documented behavior)*
- [x] **Matrix: lost job IDs unrecoverable** — **FIXED 2026-11-04 (matrix `media-pipeline`):** `GET /jobs` (durable `jobs.jsonl` ledger + live registry; filters `status`/`client`/`user`/`flow`/`since`/`limit`), job IDs logged to `docker logs media_pipeline` (submit + finish), structured 404 on unknown job. Verified live incl. ledger durability across a container restart. Evidence: `docs/matrix_validation_log.md` (Run 2026-11-04); contract: `docs/matrix_media_pipeline_api.md` §2 + §7.1. SQLite registry evaluated + deferred (ledger covers it at current volume).
- [x] **Thor: mcp_media additions (T1–T5)** — **LIVE (verified 2026-11-21)**: SUBMIT/DONE log lines, `media_list_jobs` tool + `client` passthrough, 60 s MCP timeout in tool descriptions, `media_fetch` basename-collision fix, mcp_vision permission fix — all in the deployed `mcp_media` server (harness repo commit `23a2e79` records "thor_media_mcp_handoff T1-T5 live"; deployed tool list confirms `media_list_jobs` + submit-and-poll). Spec: `docs/thor_media_mcp_handoff.md` (retired 2026-11-29). M1–M5 additions (`media_kill_job`, `media_queue_status`) shipped 2026-11-21 (harness `7f2d0d3`, 24/24 live acceptance).
- [x] **Mac: `media-film` orchestration skill** — **IMPLEMENTED** in the harness repo (`agents-skills/media-film/`: SKILL.md + references + templates + tools) — state file after every submit, retried MCP calls, timeboxed chunks, resume protocol on the durable ledger, QC gates, publish checklist. Extended 2026-11-19 with the SW Holiday Spoof production lessons (C1–C14, A2, D1) and the M1–M5 contract (2026-11-21). Spec: `docs/media_film_skill_spec.md` (retired 2026-11-29 — superseded by the skill itself).
- [x] **Verify `qwen-long` mode switch end-to-end** — **DROPPED 2026-11-21 (mode retired, never verified):** the bumped 27B daily serves 256K natively (Phase 4), covering the long-context use case on the retired model. `compose/qwen-long.yml` + `models/profiles/qwen-long.yaml` deleted; mode removed from `model-manager` / `preflight.sh` / `matrix_health.sh`; operational docs updated (historical records untouched). The 18 GB `Lorbus/Qwen3.6-27b-int4-AutoRound` weights were removed 2026-11-22 (re-downloadable; root-owned HF cache, deleted via the `qwen38` container). *(docs/matrix_runtime_modes.md — retirement note)*
- [x] **Embeddings decision review** — **REVIEWED 2026-11-21, decision stands**: the "before Phase 15" trigger was stale (Phase 15 shipped months ago) and no revisit condition met (still nomic-embed-text 274 MB; <100 MB VRAM on GPU 1; no Ollama bottleneck). Disambiguation recorded: the decision covers the RAG **embedding** model only — the daily driver **LLM** has been multimodal (native image + video) since 2026-08-24, a different component. *(docs/matrix_embeddings_decision.md, Review 2026-11-21)*
- [x] **Clean up stale containers** — `vllm-gemma`, `vllm-qwen`, `ollama-model-puller` no longer exist (removed earlier); `comfyui_backend` is a live service. The 7 remaining stopped experiment containers were removed 2026-09-27 (experiment cleanup). *(docs/matrix_manual_tasks.md, resolved 2026-08-28; containers resolved 2026-09-27)*
- [x] **Set `HF_TOKEN` in `.env`** — verified set (2026-08-28). *(docs/matrix_manual_tasks.md, resolved 2026-08-28)*

### Earlier consolidations

- [x] **Media pipeline job visibility (matrix, 2026-11-04)** — post-incident hardening for the 2026-11-02 film run (9 lost job IDs, ~1 h GPU + ~1 h recovery): `GET /jobs` (durable `jobs.jsonl` ledger + live registry, filterable, survives pipeline restarts), job-ID logging to the container log, structured 404 with hint. `improve_mediapipeline_todo.md` removed — consolidated into `docs/matrix_media_pipeline_api.md` (contract + §7.1 client guidance), `docs/thor_media_mcp_handoff.md` (thor T1–T5 spec, retired 2026-11-29), `docs/media_film_skill_spec.md` (Mac skill spec, retired 2026-11-29). Evidence: `docs/matrix_validation_log.md` (Run 2026-11-04).

- [x] **`media-mcp-client/` resync (2026-09-27)** — resolved by referencing the official repo instead of keeping a snapshot: the authoritative `mcp_media` implementation is [`mcp/servers/media`](https://github.com/choukalos/homelab-ai-harness/tree/main/mcp/servers/media) in `github.com/choukalos/homelab-ai-harness` (all 2026-09-25 updates checked in + pushed: tool renames, `media_job_result`/`media_put`/`media_fetch`, `non_blocking`, `{path, location}` shapes — 22 tools). The stale pre-2026-09-25 snapshot (`mcp_tools.py`, `media_pipeline_client.py`, `HANDOFF.md`) was deleted; `media-mcp-client/` is now a pointer doc. Contract: GitHub README + `docs/matrix_media_pipeline_api.md`. *(TODO.md, 2026-09-25 verification)*

- [x] **Experiment cleanup (2026-09-27)** — dropped experiments 3 (Qwen3-Next-80B FP8) & 6 (Nemotron-3-Puzzle-75B NVFP4) as old models; Experiment 7 (Flash-Next 125B) is the next candidate. Removed: 9 experiment compose files + 9 profiles (round-1 + Qwen3.8-round), 7 stopped experiment containers, ~88 GB re-downloadable weights (gemma-4-31b-it 59G, Qwen3.8-27B-FP8 29G, Qwen3-Next-80B 16M, 88plug W8A16 refs). Kept: Lorbus INT4 18G (live `qwen-long` mode — weights removed 2026-11-22 with the mode retirement), cyankiwi gemma-4-26B AWQ 17G (live Ollama), unsloth NVFP4 22G (daily driver). Results archived in EXPERIMENTS_RESULTS.md.
- [x] **Media MCP auth + `media_pull` path fix (thor, 2026-09-25)** — auth for the `mcp_media` tool updated (key = user, key passed to the pipeline); finished files exposed publicly via `siri.choukalos.com` / `choukalos.com/files`. `media_pull` now accepts `media_jobs/<job_id>/<file>` paths (verified: signed URL minted). `auth_todo.md` deleted post-completion. The 30 s MCP tool-call abort was fixed the same day (submit-and-poll on the `mcp_media` tool side — see Done above).
- [x] **Media MCP client + TTS voice library (matrix + thor, 2026-09-25)** — Qwen-Image-2.1 client defaults + `model`/`references` pass-through, voice library (`trailer`/`default`/`narrator_f`/`deep_m`), and the three voice MCP tools (`media_list_voices` / `media_add_voice` / `media_delete_voice`) deployed on the MCP host and verified end-to-end (15 checks: gen/edit/legacy/image-refs, TTS by name + by path + unknown-voice 400, add/delete round-trip, freeze/assemble smoke, pull/info). Evidence: `docs/matrix_validation_log.md` (Run 2026-09-25); contract: `docs/matrix_media_pipeline_api.md` + the `mcp_media` GitHub README (MCP side — `mcp/servers/media` in the homelab-ai-harness repo; the local `HANDOFF.md` snapshot was removed 2026-09-27). Working docs `update_media_mcp_todo.md`, `voices_todo.md`, `voices_thor_handoff.md` deleted post-completion.
- [x] **Experiment system: manual testing** — the system has been exercised end-to-end in production: MTP experiment (2026-07-05), Qwen3.8-27B NVFP4 candidate round (2026-08-14 → 2026-08-24), promotion to `matrix-coder`, MTP 3→2 tuning + speed fix (2026-08-25, 123.95 tok/s). *(TODO.md, originally "Manual Testing")*
- [x] **Pre-git-commit cleanup** — `.gitignore` covers `__pycache__/` and `*.pyc`; zero tracked pyc files. *(TODO.md, originally "Pre-Git Commit Cleanup")*
- [x] **ComfyUI legacy model/workflow cleanup (2026-08-28)** — removed ~55 GB of obsolete models (SD1.5/SDXL/SVD checkpoints, old LTXV/SeedVR2 builds, dup XTTS dir), 6 legacy workflow JSONs, 4 obsolete custom nodes, and scratch/venv caches. All 25 pipeline models verified intact; pipeline + ComfyUI healthy. See `docs/matrix_comfyui_media_api.md` changelog.
- [x] **Fresh inventory snapshot (2026-08-28)** — appended to `docs/matrix_inventory.md` (append-only): current containers, Qwen3.8 vLLM config, media stack, model storage sizes, post-cleanup notes.
