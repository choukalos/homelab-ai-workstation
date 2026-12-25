# Matrix Backup — `/home/chuck/data` → Lego NAS

**Status: LIVE (2026-09-27); audited 2026-12-24; model snapshot refreshed
and verified 2026-12-25.** Both tracks are running: weekly routine snapshots
(cron Sun 03:00, keep 4) and on-demand model snapshots (keep 2), all
post-run-verified. The 2026-12-24 audit added a scope gap review; the
2026-12-25 run added the approved Basalt entries and verified the new snapshot. Operational details (setup,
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
packs, the Basalt v0.10/v0.9 engine runtimes and v0.9 archive, `cuda-libs`,
the live Ollama model store, and all ComfyUI model categories:

| Path | Contents |
|---|---|
| `data/models/hub/models--unsloth--Qwen3.8-27B-NVFP4` | production rollback / legacy daily |
| `data/models/hub/models--cyankiwi--gemma-4-26B-A4B-it-AWQ-4bit` | live Ollama light model cache |
| `data/models/basalt/models` | all downloaded Basalt packs and metadata |
| `data/models/basalt/basalt-v0.10.0-linux-x64/` | current Basalt engine/runtime |
| `data/models/basalt/basalt-v0.9.0-linux-x64/` | retained rollback engine/runtime |
| `data/models/basalt/basalt-v0.9.0-linux-x64.tar.gz` | rollback archive (regular-file manifest entry) |
| `data/models/basalt/cuda-libs/` | runtime dependency bundle |
| `data/models/qwen4-35b-a3b-fp8` | retained FP8 experiment / former daily |
| `data/models/qwen4-35b-a3b-q8_0` | retained Q8 experiment weights pending deletion decision |
| `data/models/gguf` | retained GGUF/Flash-Next experiment weights |
| `data/ollama/models` | live Ollama manifests and blobs (not the top-level key/partial-download files) |
| `data/comfyui/basedir/models` | all image, video, audio, TTS, LoRA, VAE, checkpoint, and other ComfyUI models |

Parent directories are intentional: future downloads in these trees are
picked up automatically. Regular-file entries are supported for archives;
file sources do not use directory `--link-dest` optimization. The source is
approximately 700 GB before HF-hub snapshot symlinks are dereferenced; rsync
`-L` can make the NAS footprint larger because CIFS cannot store those
symlinks. `MODELS_MIN_FREE_GB=1000` provides conservative headroom. Retention
is confirmed as the last 2 model snapshots (`MODELS_KEEP=2`), with routine
retention unchanged at 4 (`ROUTINE_KEEP=4`), per Chuck on 2026-12-25. The
current model snapshots are `2026-12-22` and `2026-12-25`.

**Excluded / temporary:** the re-downloadable Hugging Face cache
(`data/huggingface/` and non-manifest hub entries), top-level Ollama private
keys and partial downloads, ComfyUI `run/` caches/virtualenvs and `temp/`,
logs, and the local `/home/chuck/workspace` scratch tree. Per Chuck's
2026-12-24 decision, `run/media_jobs/` and `run/media_projects/` are ignored
for this backup work. Basalt logs and the external `start-basalt.sh` symlink
are also excluded; the wrapper source is versioned in the homelab Git repo.
The canonical NAS `workspace` creative store is out of scope and will have a
separate backup path. The local workspace is cleaned by the daily
`scripts/workspace-cleanup.sh` cron after 30 days.

## Verification

- Every run logs rsync exit codes and per-source itemized dry-run counts to
  `~/.local/state/backup/backup.log` (+ `cron.log` for the cron run).
- Post-run verify uses a **forced** rsync dry-run with `--itemize-changes`.
  Any mismatch fails the run; pruning happens only after a zero-change verify,
  so a bad new snapshot cannot cause older snapshots to be deleted.
  Directory-only `.d..t` records caused by CIFS nanosecond rounding are
  ignored; any file/content/deletion mismatch still fails the run.
- `--dry-run` creates no destination directories or files and reports
  per-source and total `changed_lines`. It compares with the latest existing
  snapshot, or previews a new set when no snapshot exists.
- Monthly: restore drill into a temporary local target, never over live data;
  sha256-compare a small file against source. The mocked regression suite is
  `scripts/backup/test_backup_lib.sh`.
- **2026-12-24 verifier correction:** the earlier `changed_lines=0` output is
  not valid read-only evidence. The old wrapper's `verify` mode did not force
  `-n` and did not request itemized output, so it could perform a real rsync
  when called without `--dry-run`. SHA-256 spot checks matched at the time, but
  they do not cure that defect. The corrected wrapper is now installed and
  matches the repo; the preflight rejects old/unknown wrapper versions instead
  of risking a false zero-change verification.
- **Dry-run fix:** the repo implementation no longer calls `mkdir` in dry-run
  mode. The two empty 2026-12-24 trees created by the earlier audit were
  confirmed empty and removed. A live dry-run also exposed and fixed a
  date-versus-full-path bug in previous-snapshot/link-dest handling; the
  corrected dry-run compared against `models/2026-12-22`, reported zero changes
  for existing sources, and left the new destination absent.

### 2026-12-24 scope decisions and 2026-12-25 closeout

| Area | Decision / status |
|---|---|
| `data/models/basalt/basalt-v0.10.0-linux-x64/` | **INCLUDED** in Track 2 for the current deployment. |
| `data/models/basalt/basalt-v0.9.0-linux-x64/` + v0.9.0 archive | **INCLUDED** for rollback; the archive is a regular-file manifest entry. |
| `data/models/basalt/cuda-libs/` | **INCLUDED** as part of the approved runtime scope. |
| `data/comfyui/run/media_jobs/` and `run/media_projects/` | **IGNORED** per Chuck's 2026-12-24 decision; no wholesale backup. |
| Canonical NAS `workspace` creative store | **OUT OF SCOPE**; it will have its own backup path. |
| HF caches, Ollama partials, runtime caches/virtualenvs, logs | **EXCLUDED** as re-downloadable/runtime data. |
| `data/models/basalt/start-basalt.sh` | **EXCLUDED** external symlink; its source is versioned in the homelab Git repo. |

The corrected root-owned wrapper is installed. Chuck confirmed
`ROUTINE_KEEP=4` and `MODELS_KEEP=2` on 2026-12-25. The `2026-12-25` model
snapshot passed post-run verification and a temporary-target restore drill;
the older `2026-09-27` snapshot was pruned only after verification.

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
- **2026-12-25** — the first real model run created `models/2026-12-25` but
  verification counted 46 CIFS directory-mtime-only records and correctly
  stopped before pruning. The verifier now ignores only `.d..t` directory-time
  records; regression tests cover the distinction. The rerun passed all 12
  sources with zero content changes, then pruned `2026-09-27`. Retained model
  snapshots are `2026-12-22` and `2026-12-25`. A temporary `/tmp` restore
  drill restored `models/basalt/models/SHA256SUMS`, matched SHA-256
  `86790244753ccf7d8e9e1017575ce3294ee66c96802835e557415ce9a5540a15`, and
  left the live source unchanged.