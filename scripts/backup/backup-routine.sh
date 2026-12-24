#!/usr/bin/env bash
# backup-routine.sh — Track 1: routine data, weekly (cron, Sunday 03:00).
#
# Scope (per docs/matrix_backup.md):
#   data/media                                   — projects, generated/audio deliverables
#   data/comfyui/basedir/{input,output,user,config,custom_nodes}
# Excluded by construction: ComfyUI run/temp (runtime/14-day retention),
# data/logs, homelab repo (on GitHub), model caches (Track 2), and the
# temporary /home/chuck/workspace tree (daily cleanup cron). Per Chuck's
# 2026-12-24 decision, run/media_jobs and run/media_projects are excluded from
# this backup work; the canonical NAS workspace store has a separate backup path.
#
# Snapshot: $BACKUP_ROOT/routine/YYYY-MM-DD/ (hardlink rotation, keep 4).
# Usage: backup-routine.sh [--dry-run]
#   --dry-run: no destination creation or writes; reports itemized changes.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=backup-lib.sh
source "$SCRIPT_DIR/backup-lib.sh"

TRACK="routine"
SNAP_ROOT="$BACKUP_ROOT/$TRACK"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

SOURCES=(
  "$DATA_ROOT/media"
  "$DATA_ROOT/comfyui/basedir/input"
  "$DATA_ROOT/comfyui/basedir/output"
  "$DATA_ROOT/comfyui/basedir/user"
  "$DATA_ROOT/comfyui/basedir/config"
  "$DATA_ROOT/comfyui/basedir/custom_nodes"
)

main() {
  local today prev dest s
  acquire_lock "$TRACK"
  check_setup
  for s in "${SOURCES[@]}"; do
    [[ -d "$s" ]] || die "source missing: $s"
  done
  ensure_mounted
  require_free_space "$BACKUP_ROOT" "$ROUTINE_MIN_FREE_GB" "$TRACK"

  today=$(date +%F)
  if [[ $DRY_RUN -eq 1 ]]; then
    prev="$(latest_snapshot "$SNAP_ROOT")"
  else
    prev="$(prev_snapshot "$SNAP_ROOT" "$today")"
  fi
  # The helpers return dates; sync_source and --link-dest need full paths.
  prev="$(snapshot_path "$SNAP_ROOT" "$prev")"
  dest="$SNAP_ROOT/$today"
  local drylabel=""
  [[ $DRY_RUN -eq 1 ]] && drylabel=" (DRY-RUN)"
  log "=== $TRACK backup start (${#SOURCES[@]} sources, snapshot $dest, link-dest ${prev:-none}$drylabel) ==="

  for s in "${SOURCES[@]}"; do
    sync_source "$s" "$dest" "$prev" "$DRY_RUN"
  done

  if [[ $DRY_RUN -eq 1 ]]; then
    log "=== $TRACK DRY-RUN done (total changed_lines=${DRY_RUN_TOTAL:-0}; no destination writes) ==="
    return 0
  fi

  if ! verify_snapshot "$dest" "${SOURCES[@]}"; then
    die "post-run verification failed; snapshot $dest retained and no snapshots pruned"
  fi
  prune_snapshots "$SNAP_ROOT" "$ROUTINE_KEEP"
  log "=== $TRACK backup done ==="
}

main "$@"