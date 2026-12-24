# Lego backup (matrix → 192.168.5.100)

rsync-over-CIFS snapshots of `/home/chuck/data` onto the Lego NAS. Design,
decisions, and incident history: [`../../docs/matrix_backup.md`](../../docs/matrix_backup.md).

## Layout

The `backup` share on Lego (192.168.5.100) holds one subfolder **per host**
(named after the hostname, derived automatically — the same scripts work
unchanged on matrix, thor, or any future host):

```
Lego share "backup"
├── matrix/                  # this host (hostname-derived)
│   ├── routine/YYYY-MM-DD/  # Track 1 — weekly, keep 4
│   └── models/YYYY-MM-DD/   # Track 2 — on-demand, keep 2
├── thor/                    # (when thor is onboarded)
└── ...
```

Track 1 covers all of `data/media` plus ComfyUI input/output/user/config and
`custom_nodes`. Track 2's manifest covers the production rollback, retained
Basalt/Qwen4/GGUF **model packs**, the Basalt v0.10/v0.9 engine runtimes,
`cuda-libs`, the v0.9 archive, the live Ollama model store, and all ComfyUI
model categories. Parent directories in the manifest ensure future downloads
in those trees are picked up automatically. Regular-file manifest entries are
supported for archives. Basalt logs and the external `start-basalt.sh` symlink
are excluded; the wrapper source is versioned in the homelab Git repository.

Temporary/runtime trees are not backup sources: ComfyUI `run/` caches and
`temp/`, logs, Hugging Face caches, Ollama private keys/partial downloads, and
the local `/home/chuck/workspace` scratch tree. Per Chuck's 2026-12-24 decision,
`run/media_jobs/` and `run/media_projects/` are ignored for this backup work.
The canonical NAS `workspace` creative store is also out of scope and will have
its own backup path. The local workspace has a separate daily 30-day cleanup
cron (`scripts/workspace-cleanup.sh`).

Each snapshot mirrors the source path under `/home/chuck/data/`
(e.g. `routine/2026-09-27/comfyui/basedir/models/tts/`), so restore is a
plain rsync back. Snapshots use `rsync --link-dest` hardlink rotation:
unchanged files are hardlinks to the previous snapshot (zero extra disk),
only the delta consumes space. Pruning is a plain `rm -rf` (hardlink-safe).

## Files

| File | Purpose |
|---|---|
| `backup.conf` | config: share, paths, retention, free-space guards |
| `backup-lib.sh` | shared logic (logging, mount, snapshot, prune, verify, lock) |
| `backup-routine.sh` | Track 1: `media` + comfyui `input/output/user/config/custom_nodes` |
| `backup-models.sh` | Track 2: manifest-driven durable model-weight set |
| `backup-restore.sh` | restore a snapshot (dry-run by default, `--apply` to execute) |
| `backup-setup.sh` | **one-time root setup**: fstab + mount + capacity check + wrapper install |
| `lego-backup-rsync` | privileged rsync wrapper (installed to `/usr/local/sbin`, root-owned) |
| `model_manifest.txt` | the durable model list (directories and regular-file archives) |
| `test_backup_lib.sh` | mocked regression tests for dry-run, verification, and file sources |

## First-time setup (once, as root)

1. Put the real Lego password in `~/.smbcredentials` (template already there,
   `username=backup`; keep `chmod 600`).
2. `sudo /home/chuck/homelab/scripts/backup/backup-setup.sh <share-name>`
   (writes the share into `backup.conf`, installs the fstab entry, installs a
   scoped sudoers rule, mounts, verifies the configured model-track free-space
   guard, and write-tests).
3. `./backup-routine.sh --dry-run` then `./backup-routine.sh` (first snapshot).
4. `./backup-models.sh --dry-run` then `./backup-models.sh` (first expanded
   model-set transfer; see `docs/matrix_backup.md` for scope and capacity).

The fstab entry is `noauto` + `x-systemd.automount`: the mount is triggered
on first access by the backup script (systemd does the root mount); a downed
NAS can never wedge boot or other services.

The setup script also installs a scoped sudoers rule
(`/etc/sudoers.d/lego-backup`) so the backup user can `mount`/`umount -l`
`/mnt/lego` without a password — needed for the self-heal below — and a
second one (`/etc/sudoers.d/lego-backup-rsync`) for the privileged rsync
wrapper (below).

## Operations

```bash
./backup-routine.sh                 # weekly (cron Sun 03:00); manual OK
./backup-models.sh                  # on-demand, monthly max
./backup-restore.sh routine         # dry-run: newest routine snapshot
./backup-restore.sh models 2026-09-27 --apply   # real restore
```

- Logs: `~/.local/state/backup/backup.log` (every run), `cron.log` (cron).
- Every run logs: free-space check, per-source rsync, a **post-run verify**,
  then pruning. Verification uses forced dry-run rsync with `--itemize-changes`;
  any mismatch fails the run and leaves all older snapshots untouched.
- `--dry-run` creates no destination directories or files and logs per-source
  plus total `changed_lines`. It compares with the latest existing snapshot;
  with no snapshot, it previews a new set without writing. For a new regular-file
  archive with no destination file, it reports one changed entry directly because
  rsync cannot target a missing parent directory in file-source dry-run mode.
- Monthly restore drill: use a temporary local restore target, never overwrite
  live data, and `sha256sum` a small file against the source. Run the mocked
  regression suite with `./test_backup_lib.sh`.
- **Deployment note (2026-12-24):** the repo wrapper is updated, but the
  root-owned `/usr/local/sbin/lego-backup-rsync` must be replaced before live
  runs. Install it with:
  `sudo install -m 755 -o root -g root scripts/backup/lego-backup-rsync /usr/local/sbin/lego-backup-rsync`.
  Do not run live backup/verify commands until that installation is complete.
  The preflight now requires the `lego-backup-rsync-2` version handshake and
  fails closed for an old or unknown wrapper.
- **Retention:** `MODELS_KEEP=2` is unchanged pending Chuck's confirmation of
  whether “one copy” means one current model set or one retained snapshot.
  Changing it to `1` prunes the previous snapshot after a successful verify.
- Locking: `flock` prevents overlapping runs of the same track.
- Restore is **additive** (no `--delete`): it never removes live files that
  are absent from the snapshot.

### Privileged rsync (root, via wrapper)

All backup/verify/restore rsyncs run **as root** through the
`lego-backup-rsync` wrapper (source of truth in this directory; installed
root-owned 755 at `/usr/local/sbin/lego-backup-rsync` by `backup-setup.sh`).
Why: `/home/chuck/data` contains files owned by other uids with restrictive
modes — the ComfyUI container runs as uid 1024 (in-container `comfy` user)
and saves some files 0600, unreadable by chuck. On 2026-09-27 two such files
broke the routine cron run (rsync code 23). A root rsync reads everything,
so ownership/mode quirks can never break a run again.

Security model: the sudoers rule grants **no arguments** and the wrapper is
root-owned (the backup user cannot modify it), so the wrapper is the only
enforcement — it validates src/dest roots (backup/verify:
`/home/chuck/data` → `/mnt/lego`; restore: the reverse), rejects `..`
components, resolves symlinks before the root check, and fixes the rsync
flags (callers pass none). `check_setup` probes it with `sudo -n ... ping`
each run. Side benefit: restore also runs as root, so root-owned local files
(e.g. the HF model hub dirs) can be overwritten on restore.

## CIFS / macOS SMB quirks (measured 2026-09-26)

Lego is a macOS box; its SMB server has four quirks that shaped the design:

1. **SMB 2.1 only.** SMB3 negotiation → `EOPNOTSUPP`, SMB 2.0.2 → `EINVAL`.
   The fstab entry pins `vers=2.1`.
2. **Idle sessions are killed quickly** (observed: dead within ~18 s–3 min of
   idle; the client's `has not responded in 180 seconds` dmesg message is
   just its detection threshold, not the server's timeout). Continuous I/O
   keeps the session alive (verified with a 5-min sustained-write test), so
   a running rsync is safe — but any stale mount must be remounted first.
   **A dead session on a `hard` mount is fatal**: all I/O blocks forever,
   processes pile up in unkillable D-state (zombie rsync/containers + stuck
   `umount -l` + stuck `cifsd` kernel threads), and `timeout`/`kill` cannot
   rescue a D-state process — only a reboot clears it. This is why the fstab
   entry uses `soft`: I/O fails with an error instead of hanging, the
   verify step catches any partial snapshot, and the next run resumes
   (hardlink rotation makes re-runs cheap).
3. **No real Unix modes.** The server reports mode 755 for every file, so
   original permissions cannot be preserved through the share.
4. **The server rate-limits logins after session churn.** Rapid
   umount/mount cycles (or many dead sessions) make new `mount`s block for
   minutes (transient `NT_STATUS_LOGON_FAILURE` with correct credentials).
   It clears on its own in a few minutes — the scripts bound the remount
   with a 10-min timeout rather than hanging forever.

Mitigations baked into the scripts:

- `ensure_mounted` (backup-lib.sh) probes the mount with `timeout 15 ls`;
  on a hung/missing mount it does `timeout 30 sudo -n umount -l` +
  `timeout 600 sudo -n mount` (the scoped sudoers rule), checks
  `/proc/mounts` after the umount (a stale attachment means wedged CIFS
  state → reboot), and re-probes. Same bounded self-heal runs in
  `backup-setup.sh`. **Both steps are timeout-bounded** because `umount -l`
  can hang while processes hold I/O to a dead superblock (reboot clears it)
  and the server's rate-limit can make `mount` take minutes.
- fstab uses `soft` (not `hard`) — see quirk 2. A `soft` mount can abort a
  backup mid-run on a transient server hiccup; that is safe because the
  post-run verify re-diffs the snapshot and fails the run (no silent
  partial snapshots), and the next run resumes from the previous snapshot.
- rsync uses `-rt` (NOT `-a`): with `-a`, rsync would try to fix the
  (unfixable) permission mismatch and re-transfer every file on every run;
  it also defeats `--link-dest` hardlinking. **Permissions are not
  preserved in backups** (restored files land as 644/755).
- rsync uses `--modify-window=1`: CIFS truncates mtime to 100 ns; without
  this, rsync's nanosecond mtime comparison defeats `--link-dest` hardlinks
  (verified: with the flag, unchanged files share inodes across snapshots).
- **Operational rule**: do mount + work in one continuous invocation. The
  session only survives continuous I/O; any gap of ~1 min risks a dead
  session. Run the backup scripts (which self-heal) rather than ad-hoc I/O.
  If the kernel wedges (D-state `cifsd`/`umount` in `ps`), reboot the host.

## Known edge cases / decisions

- **rsync quick check is mtime+size.** A file modified within the same second
  as the previous snapshot with identical size would be treated as unchanged.
  The itemized verifier uses the same quick-check semantics; adding
  `--checksum` would provide content comparison at a full-read cost on the
  current model set and requires a separate performance decision.
- **checkpoints (6 GB) are INCLUDED** in the model manifest as a safe-side
  decision from 2026-09-26. Remove its manifest line to exclude.
- **Plaintext on a LAN-only NAS** was accepted as a risk on 2026-09-27. If Lego
  ever becomes reachable off-LAN, revisit encryption/restic rather than
  treating the current setup as an off-LAN backup.
- The Inferact NVFP4 duplicate (25 GB) was a re-downloadable copy of the live
  unsloth model; it was **deleted 2026-09-27** and is not in any model snapshot
  taken after that date.