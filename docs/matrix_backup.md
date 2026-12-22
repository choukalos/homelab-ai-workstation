# Matrix Backup — `/home/chuck/data` → Lego NAS

**Status: LIVE (2026-09-27).** Both tracks running: weekly routine snapshots
(cron Sun 03:00, keep 4) and on-demand model snapshots (keep 2), all
post-run-verified. Operational details (setup, commands, CIFS quirks,
privileged rsync wrapper) live in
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
  `CREATIVE_STORE_ROOT`). **Note for the backup chain:** the old
  backup-share mirror `/mnt/lego/media_projects/` (the Films B1 append-only
  project mirror) is a **stale legacy copy** as of 2026-11-29 — the pipeline
  no longer writes it; the live store is on the workspace share. The old
  directory is left in place (the chain may still replicate it) until the
  backup config is updated.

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

Excluded (decisions): `data/comfyui/run/` and `basedir/temp/` (runtime/14-day
retention), `data/logs/`, the homelab repo (already on GitHub), model weights
(Track 2), and `/home/chuck/workspace` (temporary local scratch). Cost: a few
GB on the first expanded run, then only the weekly delta.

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
keys and partial downloads, ComfyUI `run/` and `temp/`, logs, and the local
`/home/chuck/workspace` scratch tree. The local workspace is cleaned by the
daily `scripts/workspace-cleanup.sh` cron after 30 days; it is distinct from
the NAS `workspace` share used for canonical creative projects.

## Verification

- Every run: rsync exit code + dry-run diff count logged to
  `~/.local/state/backup/backup.log` (+ `cron.log` for the cron run).
- Post-run verify: a dry-run re-rsync must report **0 files that would
  change** (WARN otherwise — CIFS mtime granularity can false-positive;
  re-run is cheap thanks to hardlink rotation).
- Monthly: restore drill — pull one small file from a snapshot,
  sha256-compare against source. (Done 2026-09-26 and 2026-09-27: MD5 match
  on routine + models spot-checks, incl. a 3.5 GB safetensors file.)

## Decisions

| # | Decision | When |
|---|---|---|
| checkpoints (6 GB) | **INCLUDED** in the model manifest (safe-side; one manifest line to remove if not wanted) | 2026-09-26 |
| encryption at rest | **DROPPED (accepted risk)**: LAN-only homelab NAS with credential-restricted access; plaintext keeps things simple. Revisit restic if Lego ever becomes reachable off-LAN | 2026-09-27 |
| Inferact NVFP4 duplicate (25 GB) | **DELETED** — re-downloadable copy of the live unsloth model. Safety checks before delete: live model confirmed as the unsloth copy three ways (process args, `docker inspect`, vLLM API root field), no open fds, unsloth copy verified intact + vLLM healthy after. Note was added to `models/profiles/experiment-qwen38-27b-nvfp4.yaml` (removed in the 2026-09-27 cleanup; this doc is the record) | 2026-09-27 |
| uid-1024 0600 files breaking the routine run | **Privileged rsync wrapper** (root rsync via scoped sudoers rule) + chown of the two files. The two files are the Qwen-Image-2512 infographic workflow — a media-pipeline reference intentionally kept during the 2026-08-28 legacy cleanup (`docs/matrix_comfyui_media_api.md`), so worth backing up | 2026-09-27 |
| static `/etc/hosts` entry | Not needed — `lego.local` resolves via DNS | 2026-09-27 |
| experiment cleanup | Dropped experiments 3 & 6 (old models; Flash-Next is the next candidate); removed round-1/Qwen3.8-round artifacts (9 compose files, 9 profiles, 7 containers) + ~88 GB re-downloadable weights (gemma-4-31b-it 59 GB, Qwen3.8-27B-FP8 29 GB, Qwen3-Next-80B 16 MB, 88plug W8A16 refs). Kept: Lorbus INT4 18 GB (live `qwen-long` mode), cyankiwi gemma-4-26B AWQ 17 GB (live Ollama), unsloth NVFP4 22 GB (daily driver) | 2026-09-27 |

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