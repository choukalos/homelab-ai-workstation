# Matrix Backup — `/home/chuck/data` → Lego NAS

**Status: LIVE (2026-09-27); audited again 2026-12-24.** Both tracks are
running: weekly routine snapshots (cron Sun 03:00, keep 4) and on-demand model
snapshots (keep 2), all post-run-verified. The 2026-12-24 audit added a scope
gap review; no backup content was changed. Operational details (setup,
commands, CIFS quirks, privileged rsync wrapper) live in
[`scripts/backup/README.md`](../scripts/backup/README.md) — this doc is the
design rationale, scope decisions, and incident history.

## Design

### Target: "Lego" NAS

- `lego.local` → **192.168.5.100** (resolves via DNS/mDNS; no static
  `/etc/hosts` entry needed — verified 2026-09-27). SMB 445/139 open; SSH 22
  also open (fallback access).
- Access: **CIFS mount** at `/mnt/lego/` (fstab, `vers=2.1`, `soft`,
  `noauto` + `x-systemd.automount` so a downed NAS can't wedge boot or the
  backup script). Credentials in `~/.smbcredentials` (chmod 600,
  `username=backup`). Per-host subfolder `/mnt/lego/<hostname>/` so the same
  scripts onboard thor / future hosts unchanged.
- On-NAS layout: `<share>/matrix/{routine,models}/YYYY-MM-DD/`.
- **Second share (2026-11-29, P0 creative store):** the `workspace` share is
  also mounted at `/mnt/lego-media-store/` (same `backup` user +
  `~/.smbcredentials`, same automount pattern; setup:
  `scripts/m1_workspace_mount.sh`). It hosts the **canonical creative
  project store** at `creative-studio/projects/` (the media-pipeline
  `CREATIVE_STORE_ROOT`). The old backup-share mirror
  `/mnt/lego/media_projects/` is a **stale legacy copy** as of 2026-11-29;
  the pipeline no longer writes it. The canonical workspace store is on Lego
  itself, not in either Matrix snapshot track, and this audit did not verify a
  second copy of that store.

### Tool: rsync over the CIFS mount (not restic/borg)

Rationale: routine data is a few GB, while model data is several hundred GB
of large files that change rarely. rsync gives exactly the "only what changed since last week"
behavior we want; restore is a plain rsync back; no new daemon or repo format
to maintain. (Revisit restic if data ever leaves the LAN — see Decisions.)

### Snapshot scheme: hardlink rotation (`rsync --link-dest`)

Each run rsyncs into a new dated snapshot dir with `--link-dest` pointing at
the previous snapshot: unchanged files become hardlinks (zero extra disk),
changed/new files take real space. This gives **both** "N weeks of history"
**and** "only weekly changes consume space" — a full view per snapshot at
delta cost. Deletion of old snapshots is plain `rm -rf` (hardlink-safe).

### Privileged rsync

All backup/verify/restore rsyncs run **as root** through the
`lego-backup-rsync` wrapper (scoped NOPASSWD sudoers rule, root-owned
wrapper, path-validated). Reason: `/home/chuck/data` contains files owned by
other uids with restrictive modes — the ComfyUI container runs as uid 1024
(in-container `comfy` user) and saves some files 0600, unreadable by chuck.
On 2026-09-27 two such files broke the routine cron run (rsync code 23). A
root rsync reads everything, so ownership/mode quirks can never break a run
again. Full security model: `scripts/backup/README.md` → "Privileged rsync".

## Tracks

### Track 1 — routine data, automated weekly (cron Sun 03:00, keep 4)

| Path | Size | Why |
|---|---|---|
| `data/media/` | ~264 MB | projects, generated media, and audio deliverables |
| `data/comfyui/basedir/{input,output,user,config,custom_nodes}` | ~4 GB | inputs/outputs/settings/workflows/DB and custom workflow nodes |

Excluded (decisions): most of `data/comfyui/run/` and `basedir/temp/`
(runtime/14-day retention), `data/logs/`, the homelab repo (already on
GitHub), model weights (Track 2), and `/home/chuck/workspace` (temporary local
scratch). `run/media_jobs/` and `run/media_projects/` are a retention-review
exception: they contain potentially durable final artifacts, but also runtime
state. Selected deliverables should be promoted to `data/media/` or given a
separate approved scope rather than backing up the whole run tree. Cost: a
few GB on the first expanded run, then only the weekly delta.

### Track 2 — durable model-weight set, on-demand (keep 2)

Manifest-driven: `scripts/backup/model_manifest.txt` lists the durable model
paths; the script rsyncs exactly those, same `--link-dest` rotation. The 2026-12-22
refresh covers the production rollback, retained Basalt/Qwen4/GGUF experiment
packs, the live Ollama model store, and all ComfyUI model categories:

| Path | Contents |
|---|---|
| `data/models/hub/models--unsloth--Qwen3.8-27B-NVFP4` | production rollback / legacy daily |
| `data/models/hub/models--cyankiwi--gemma-4-26B-A4B-it-AWQ-4bit` | live Ollama light model cache |
| `data/models/basalt/models` | all downloaded Basalt packs and metadata |
| `data/models/qwen4-35b-a3b-fp8` | retained FP8 experiment / former daily |
| `data/models/qwen4-35b-a3b-q8_0` | retained Q8 experiment weights pending deletion decision |
| `data/models/gguf` | retained GGUF/Flash-Next experiment weights |
| `data/ollama/models` | live Ollama manifests and blobs (not the top-level key/partial-download files) |
| `data/comfyui/basedir/models` | all image, video, audio, TTS, LoRA, VAE, checkpoint, and other ComfyUI models |

Parent directories are intentional: future downloads in these trees are
picked up automatically. The source is approximately 700 GB before HF-hub
snapshot symlinks are dereferenced; rsync `-L` can make the NAS footprint
larger because CIFS cannot store those symlinks. `MODELS_MIN_FREE_GB=1000`
provides conservative headroom. Retention remains the last 2 model snapshots.

**Excluded / temporary:** the re-downloadable Hugging Face cache
(`data/huggingface/` and non-manifest hub entries), top-level Ollama private
keys and partial downloads, ComfyUI `run/` caches/virtualenvs and `temp/`,
logs, and the local `/home/chuck/workspace` scratch tree. The Basalt engine
and runtime directories are also outside the current Track 2 manifest; see
the audit below. The local workspace is cleaned by the daily
`scripts/workspace-cleanup.sh` cron after 30 days; it is distinct from the
NAS `workspace` share used for canonical creative projects.

## Verification

- Every run: rsync exit code + dry-run diff count logged to
  `~/.local/state/backup/backup.log` (+ `cron.log` for the cron run).
- Post-run verify: a dry-run re-rsync must report **0 files that would
  change** (WARN otherwise — CIFS mtime granularity can false-positive;
  re-run is cheap thanks to hardlink rotation).
- Monthly: restore drill — pull one small file from a snapshot,
  sha256-compare against source. (Done 2026-09-26 and 2026-09-27: MD5 match
  on routine + models spot-checks, incl. a 3.5 GB safetensors file.)
- **2026-12-24 audit:** the read-only privileged `verify` command against the
  2026-12-22 snapshots reported `changed_lines=0` for all six routine sources
  and all eight model manifest sources. SHA-256 spot checks matched for
  `media/audio/style_refs_pd/PROVENANCE.md` (routine) and
  `models/basalt/models/SHA256SUMS` (models). These checks cover the existing
  tracks; they do not prove coverage of the exclusions below.
- **Dry-run issue found and contained:** the backup scripts' own `--dry-run`
  exits 0 but `sync_source` still calls `mkdir -p`, creating empty destination
  directories despite the “nothing written” message. The two empty 2026-12-24
  trees created by the audit were confirmed to contain no files/symlinks and
  were removed. The read-only `verify` results above are the valid comparison;
  a code fix and regression test for dry-run destination creation remain
  approval-gated.

### 2026-12-24 uncovered-data review

| Area | Approximate size | Classification / remaining action |
|---|---:|---|
| `data/models/basalt/basalt-v0.10.0-linux-x64/` | 338 MB | Basalt runtime needed for the current deployment; not in Track 2. Approve adding the runtime or explicitly accept re-download/rebuild. |
| `data/models/basalt/basalt-v0.9.0-linux-x64/` + v0.9.0 archive | 253 MB + 97 MB | Retained rollback runtime; currently uncovered. Decide whether to include with the Basalt runtime scope. |
| `data/models/basalt/cuda-libs/` | 532 MB | Runtime dependency bundle; currently uncovered. Include only with an approved runtime scope or document re-download/rebuild. |
| `data/comfyui/run/media_jobs/` | 7.5 GB | Contains job state and potentially final M4B/MP4 artifacts; not all durable. Review and promote selected deliverables or define a narrow backup. |
| `data/comfyui/run/media_projects/` | 824 MB | Legacy/local project records and caches; canonical projects live on the NAS workspace share. Confirm whether any local records are still needed. |
| `data/comfyui/run/venvs`, `uv_cache`, `venv`, `ACE-Step-1.5` | about 62 GB combined | Re-buildable runtime/cache data; intentionally excluded. |
| HF Lorbus Qwen3.6 cache | 17.7 GB | Retired/re-downloadable model cache, not a durable original; no backup expansion recommended without an explicit offline-retention decision. |
| Ollama top-level blobs | 8.9 GB across 17 files | Partial downloads, not completed model blobs; intentionally excluded. |
| `data/models/llama-bin/` | 1.8 GB | Re-downloadable runtime binaries; currently uncovered. Include only if rollback requires an offline copy. |

The remaining Lego-only backup decisions are therefore the Basalt
engine/runtime scope, the media-job retention decision, and any explicit
offline-retention choice for otherwise re-downloadable data. Do not add the
large cache/run trees wholesale. The canonical NAS `workspace` creative store
also needs a separate Lego-side protection decision if a second copy is
required; it is not covered by these Matrix→Lego tracks.

## Decisions

| # | Decision | When |
|---|---|---|
| checkpoints (6 GB) | **INCLUDED** in the model manifest (safe-side; one manifest line to remove if not wanted) | 2026-09-26 |
| encryption at rest | **DROPPED (accepted risk)**: LAN-only homelab NAS with credential-restricted access; plaintext keeps things simple. Revisit restic if Lego ever becomes reachable off-LAN | 2026-09-27 |
| Inferact NVFP4 duplicate (25 GB) | **DELETED** — re-downloadable copy of the live unsloth model. Safety checks before delete: live model confirmed as the unsloth copy three ways (process args, `docker inspect`, vLLM API root field), no open fds, unsloth copy verified intact + vLLM healthy after. Note was added to `models/profiles/experiment-qwen38-27b-nvfp4.yaml` (removed in the 2026-09-27 cleanup; this doc is the record) | 2026-09-27 |
| uid-1024 0600 files breaking the routine run | **Privileged rsync wrapper** (root rsync via scoped sudoers rule) + chown of the two files. The two files are the Qwen-Image-2512 infographic workflow — a media-pipeline reference intentionally kept during the 2026-08-28 legacy cleanup (`docs/matrix_comfyui_media_api.md`), so worth backing up | 2026-09-27 |
| static `/etc/hosts` entry | Not needed — `lego.local` resolves via DNS | 2026-09-27 |
| experiment cleanup | Historical cleanup is complete. Current retained packs, retired models, and the Basalt/NemoChonk deployment are recorded in `EXPERIMENTS_RESULTS.md`; re-downloadable caches and partial downloads are not backup sources. | 2026-12-24 |

## History / incidents

- **2026-07-15** — design conversation (thor conversation): rsync-over-CIFS,
  hardlink rotation, two tracks.
- **2026-09-21** — parked after the directory-layout audit (fix_todo F4).
- **2026-09-26** — built per the plan; first routine snapshot taken +
  verified (MD5 match vs source); credentials, sudoers, cifs module, cron
  installed.
- **2026-09-27 (pre-dawn)** — repeated idle-session deaths on Lego's SMB
  server had wedged the CIFS kernel state (D-state `cifsd`/`umount`/zombie
  rsync — unkillable; only a reboot clears it). Reboot cleared it. First
  models run: 00:34 pass didn't finish (6/10 sources); free-space guard
  raised 120→220 GB; 01:17 run completed all 10 sources at 01:32, post-run
  verify PASS + MD5 spot-checks.
- **2026-09-27 03:00** — routine cron run FAILED (rsync code 23): two
  uid-1024/0600 files unreadable by chuck aborted the run after the `user`
  source. Fixed 16:46 (privileged rsync wrapper + chown); re-run completed
  + verified (post-run verify PASS, MD5 match on both files, per-source file
  counts match). The failure only cost those two files — `config` was never
  rsynced but is an empty dir.