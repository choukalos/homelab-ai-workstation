#!/usr/bin/env bash
# backup-lib.sh — shared logic for the Lego backup scripts.
# Sourced by backup-routine.sh / backup-models.sh / backup-restore.sh.
#
# Design (see docs/matrix_backup.md):
#   - rsync over a CIFS mount of the Lego NAS (fstab, systemd automount)
#   - dated snapshots with --link-dest hardlink rotation (delta cost, full view)
#   - prune by count, post-run dry-run verify, flock against overlap

set -euo pipefail

LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=backup.conf
source "$LIB_DIR/backup.conf"

STATE_DIR="${STATE_DIR:-$HOME/.local/state/backup}"
LOG_FILE="${LOG_FILE:-$STATE_DIR/backup.log}"
mkdir -p "$STATE_DIR"

ts() { date '+%Y-%m-%d %H:%M:%S'; }
log() {
  local line="[$(ts)] $*"
  echo "$line"
  echo "$line" >> "$LOG_FILE"
}
die() {
  log "FATAL: $*"
  exit 1
}

# ── setup preflight ────────────────────────────────────────────────────────
check_wrapper_version() {
  # Fail closed if the root-owned wrapper is old: its verify mode did not
  # itemize changes and could be mistaken for a valid zero-change check.
  local wrapper_version
  if ! wrapper_version=$(sudo -n "$RSYNC_PRIV" version 2>/dev/null); then
    die "privileged rsync wrapper does not provide version 2; install scripts/backup/lego-backup-rsync with sudo before backup or restore"
  fi
  [[ "$wrapper_version" == "lego-backup-rsync-2" ]] || die "unexpected privileged rsync wrapper version '$wrapper_version'; install scripts/backup/lego-backup-rsync with sudo before backup or restore"
}

check_setup() {
  [[ -f "$CRED_FILE" ]] || die "credentials file $CRED_FILE missing — create it (username=/password=) and chmod 600"
  if grep -qE '^password=CHANGE_ME' "$CRED_FILE"; then
    die "credentials $CRED_FILE still contain the CHANGE_ME placeholder — set the real Lego password, then run: sudo $LIB_DIR/backup-setup.sh <share-name>"
  fi
  [[ "$LEGO_SHARE" != "CHANGE_ME" ]] || die "LEGO_SHARE in backup.conf is still CHANGE_ME — run: sudo $LIB_DIR/backup-setup.sh <share-name>"
  command -v mount.cifs >/dev/null || die "mount.cifs missing — install cifs-utils"
  # privileged rsync wrapper + its sudoers rule (root reads everything under
  # DATA_ROOT — see lego-backup-rsync for the why)
  [[ -x "$RSYNC_PRIV" ]] || die "privileged rsync wrapper $RSYNC_PRIV missing — install it: sudo $LIB_DIR/backup-setup.sh $LEGO_SHARE"
  sudo -n "$RSYNC_PRIV" ping >/dev/null 2>&1 || die "sudo -n $RSYNC_PRIV ping failed — the /etc/sudoers.d/lego-backup-rsync rule is missing or broken (re-run: sudo $LIB_DIR/backup-setup.sh $LEGO_SHARE)"
  check_wrapper_version
}

# ── mount handling ─────────────────────────────────────────────────────────
# noauto + x-systemd.automount: a downed NAS can't wedge boot; first access
# can trigger the systemd automount (no sudo needed).
# Lego's macOS SMB server kills IDLE sessions aggressively (observed 18 s –
# 3 min of idle; active I/O keeps them alive) and rate-limits new sessions
# after churn. A dead session on a `hard` mount blocks all I/O forever —
# that wedges the kernel (zombie D-state processes + stuck umount -l), so
# the fstab line uses `soft`: I/O fails with an error instead of hanging;
# the script's verify step catches any partial snapshot and the next run
# resumes (hardlink rotation makes re-runs cheap). A hung cifs mount would
# block `ls` forever anyway — hence the timeout guards. Recovery: lazy
# umount + remount via the scoped NOPASSWD sudoers rule installed by
# backup-setup.sh. Both steps are bounded: umount -l can hang while
# processes hold I/O to a dead superblock (only a reboot clears that), and
# the server's rate-limit can make mount take minutes — but neither may
# hang forever (a forever-hold would wedge the lock and all later runs).
ensure_mounted() {
  if timeout 15 ls "$MOUNT" >/dev/null 2>&1; then
    return 0
  fi
  log "mount of $MOUNT missing or unresponsive — lazy-remounting (sudo)"
  timeout 30 sudo -n umount -l "$MOUNT" 2>/dev/null || true
  sleep 1
  if grep -qE "^[^ ]+ $MOUNT " /proc/mounts 2>/dev/null; then
    die "stale mount of $MOUNT still attached (umount -l timed out) — wedged CIFS state, reboot the host to clear it"
  fi
  if ! timeout 600 sudo -n mount "$MOUNT" >>"$LOG_FILE" 2>&1; then
    die "remount of $MOUNT failed after 10 min (sudo -n mount $MOUNT) — check share/credentials/network, and that the sudoers rule exists (sudo $LIB_DIR/backup-setup.sh $LEGO_SHARE)"
  fi
  timeout 15 ls "$MOUNT" >/dev/null 2>&1 || die "$MOUNT still unresponsive after remount — check the NAS (sudo dmesg | grep -i cifs)"
  log "remounted $MOUNT"
}

require_free_space() { # $1=dir $2=min GB $3=track
  local dir="$1" min_gb="$2" track="$3"
  local avail_kb avail_gb
  avail_kb=$(df -Pk "$dir" | awk 'NR==2 {print $4}')
  avail_gb=$((avail_kb / 1024 / 1024))
  if (( avail_gb < min_gb )); then
    die "insufficient free space for $track: ${avail_gb}GB free, need >= ${min_gb}GB"
  fi
  log "free-space check OK: ${avail_gb}GB free (need >= ${min_gb}GB)"
}

# ── snapshot core ──────────────────────────────────────────────────────────
# Latest dated snapshot strictly older than $2 (empty string if none).
prev_snapshot() { # $1=snap_root $2=today
  local root="$1" today="$2"
  [[ -d "$root" ]] || { echo ""; return 0; }
  ( cd "$root" && ls -1 2>/dev/null | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | sort | awk -v t="$today" '$0 < t' | tail -1 ) || true
}

# Latest dated snapshot (empty string if none). Used by restore when no date
# is supplied; keep this separate from prev_snapshot, which excludes today.
latest_snapshot() { # $1=snap_root
  local root="$1"
  [[ -d "$root" ]] || { echo ""; return 0; }
  ( cd "$root" && ls -1 2>/dev/null | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | sort | tail -1 ) || true
}

# Convert a date returned by prev_snapshot/latest_snapshot to the full path
# expected by sync_source. The restore script intentionally keeps using dates.
snapshot_path() { # $1=snap_root $2=date-or-empty
  [[ -n "$2" ]] || return 0
  printf '%s/%s\n' "$1" "$2"
}

# CIFS rounds directory mtimes to 100 ns, so rsync can report ".d..t......"
# for an unchanged directory even when every file matches. Ignore only that
# metadata-only class; file, content, and deletion entries still count.
count_backup_changes() { # $1=itemized rsync output file
  awk '!/^\.d\.\.t\.+[[:space:]]/ { n++ } END { print n + 0 }' "$1"
}

# Rsync one source into the snapshot, mirroring its path under DATA_ROOT.
# $4 = dry-run (0/1). With --link-dest, unchanged files become hardlinks to
# the previous snapshot (zero extra disk); changed/new files take real space.
# Runs as ROOT via $RSYNC_PRIV (lego-backup-rsync) so files owned by other
# uids with restrictive modes (e.g. ComfyUI's uid-1024 0600 files) are
# readable — 2026-09-27: two such files broke the routine cron run (rsync
# code 23). The wrapper validates src/dest roots and fixes the flags:
#   -rtL --delete --modify-window=1 --timeout=60 [--link-dest=prev] [-n]
# Flags (tuned for this CIFS mount, verified 2026-09-26):
#   -rt (NOT -a): the share can't represent real Unix modes (macOS SMB server
#     reports 755 for everything), so -a would re-transfer every file on every
#     run trying to fix permissions. Permissions are NOT preserved in backups.
#   -L: dereference symlinks. The share can't store symlinks at all (ln -s
#     fails with I/O error), and rsync 3.2.x SILENTLY SKIPS symlinks when
#     neither -l nor -L is given ("skipping non-regular file"), which would
#     drop the HF-hub snapshot views of the Qwen model (22 GB) from the
#     backup. -L copies the resolved contents instead. (Discovered 2026-09-27:
#     the first models backup had silently backed up blobs/ without snapshots/.)
#   --modify-window=1: CIFS truncates mtime to 100ns; without this, rsync's
#     nanosecond mtime comparison defeats --link-dest hardlinking.
sync_source() { # $1=src $2=dest_root $3=prev_root_or_empty $4=dry_run
  local src="$1" dest_root="$2" prev="$3" dry="${4:-0}"
  local rel="${src#"$DATA_ROOT"/}"
  local dest="$dest_root/$rel"
  local prevsub="" src_is_dir=0 link_sub=""
  [[ -d "$src" ]] && src_is_dir=1
  if [[ -n "$prev" && ( -e "$prev/$rel" || -L "$prev/$rel" ) ]]; then
    prevsub="$prev/$rel"
    link_sub="$prevsub"
  fi
  # A file archive does not benefit from directory link-dest optimization.
  (( src_is_dir )) || link_sub=""

  if [[ "$dry" == "1" ]]; then
    # Never mkdir in dry-run mode. Compare with the latest existing snapshot
    # when available; otherwise ask rsync for a no-write preview of a new set.
    local out rc n
    # rsync cannot dry-run a regular-file source into a missing parent
    # directory (it exits 3). If both the previous and destination files are
    # absent, this is one new file; avoid invoking rsync and creating anything.
    if [[ -z "$prevsub" && "$src_is_dir" -eq 0 && ! -e "$dest" && ! -L "$dest" ]]; then
      DRY_RUN_TOTAL=$(( ${DRY_RUN_TOTAL:-0} + 1 ))
      log "dry-run verify $src -> $dest: changed_lines=1 (new file)"
      return 0
    fi
    out=$(mktemp)
    if [[ -n "$prevsub" ]]; then
      if sudo -n "$RSYNC_PRIV" verify "$src" "$prevsub" --dry-run >"$out" 2>&1; then
        rc=0
      else
        rc=$?
      fi
    else
      if sudo -n "$RSYNC_PRIV" backup "$src" "$dest" --dry-run >"$out" 2>&1; then
        rc=0
      else
        rc=$?
      fi
    fi
    if (( rc != 0 )); then
      log "dry-run rsync failed for $src (rc=$rc)"
      head -20 "$out" >&2
      rm -f "$out"
      return "$rc"
    fi
    n=$(count_backup_changes "$out")
    rm -f "$out"
    DRY_RUN_TOTAL=$(( ${DRY_RUN_TOTAL:-0} + n ))
    log "dry-run verify $src -> ${prevsub:-$dest}: changed_lines=$n"
    return 0
  fi

  # Real runs may create the destination. File sources need only their parent
  # directory; directory sources need the destination directory itself.
  if (( src_is_dir )); then
    mkdir -p "$dest"
  else
    mkdir -p "$(dirname "$dest")"
  fi
  log "rsync $src -> $dest${link_sub:+ (link-dest $link_sub)} (as root via $RSYNC_PRIV)"
  sudo -n "$RSYNC_PRIV" backup "$src" "$dest" ${link_sub:+"$link_sub"}
}

prune_snapshots() { # $1=snap_root $2=keep
  local root="$1" keep="$2" old d
  [[ -d "$root" ]] || return 0
  old=$( ( cd "$root" && ls -1 | grep -E '^[0-9]{4}-[0-9]{2}-[0-9]{2}$' | sort | head -n -"$keep" ) )
  if [[ -n "$old" ]]; then
    while IFS= read -r d; do
      log "pruning old snapshot $root/$d"
      rm -rf -- "$root/$d"
    done <<< "$old"
  fi
}

# Post-run verify: a forced dry-run re-rsync must report 0 itemized changes.
# FAIL rather than WARN: callers must not prune older snapshots until the new
# snapshot passes. The wrapper always supplies -n and --itemize-changes.
verify_snapshot() { # $1=dest_root $2...=sources
  local dest_root="$1"; shift
  local src rel out rc n total=0
  for src in "$@"; do
    rel="${src#"$DATA_ROOT"/}"
    out=$(mktemp)
    if sudo -n "$RSYNC_PRIV" verify "$src" "$dest_root/$rel" --dry-run >"$out" 2>&1; then
      rc=0
    else
      rc=$?
    fi
    if (( rc != 0 )); then
      log "post-run verify rsync failed for $rel (rc=$rc)"
      head -20 "$out" >&2
      rm -f "$out"
      return "$rc"
    fi
    n=$(count_backup_changes "$out")
    rm -f "$out"
    total=$((total + n))
    log "verify $rel: changed_lines=$n"
  done
  if (( total == 0 )); then
    log "post-run verify: PASS (0 changed entries)"
    return 0
  fi
  log "post-run verify: FAIL ($total changed entries; snapshot retained; do not prune)"
  return 1
}

# ── locking ────────────────────────────────────────────────────────────────
acquire_lock() { # $1=track
  exec 9>"$STATE_DIR/lock-$1"
  flock -n 9 || die "another $1 backup is already running (lock: $STATE_DIR/lock-$1)"
}