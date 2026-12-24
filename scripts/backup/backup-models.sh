#!/usr/bin/env bash
# backup-models.sh — Track 2: durable model-weight set, occasional (on-demand).
#
# Manifest-driven: rsyncs exactly the paths in model_manifest.txt
# (currently several hundred GB). Same --link-dest rotation as Track 1; keep
# 2 snapshots (current + previous model set for rollback).
#
# Usage: backup-models.sh [--dry-run]
#   --dry-run: no destination creation or writes; reports itemized changes.

set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=backup-lib.sh
source "$SCRIPT_DIR/backup-lib.sh"

TRACK="models"
SNAP_ROOT="$BACKUP_ROOT/$TRACK"
MANIFEST_FILE="$SCRIPT_DIR/model_manifest.txt"

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

load_manifest() {
  [[ -f "$MANIFEST_FILE" ]] || die "manifest missing: $MANIFEST_FILE"
  local line
  SOURCES=()
  while IFS= read -r line || [[ -n "$line" ]]; do
    # strip whitespace; skip blanks + comments
    line="${line#"${line%%[![:space:]]*}"}"
    line="${line%"${line##*[![:space:]]}"}"
    [[ -z "$line" || "$line" == \#* ]] && continue
    SOURCES+=("$line")
  done < "$MANIFEST_FILE"
  (( ${#SOURCES[@]} > 0 )) || die "manifest is empty: $MANIFEST_FILE"
  for s in "${SOURCES[@]}"; do
    [[ "$s" == "$DATA_ROOT"/* ]] || die "manifest path not under $DATA_ROOT: $s"
    [[ -e "$s" || -L "$s" ]] || die "manifest source missing: $s"
  done
}

# Check source integrity before transferring. Readability is deliberately not
# checked as the backup user: check_setup has already verified the privileged
# root rsync wrapper, which can read root-owned/0600 files that this user cannot.
check_sources() {
  local broken
  # Broken symlinks are fatal with -L ("symlink has no referent") — they were
  # found in the models dir as stale .gitkeep links to /opt/storage (removed
  # 2026-09-27); catch any that reappear.
  broken=$(find "${SOURCES[@]}" -type l ! -exec test -e {} \; -print 2>/dev/null) || true
  [[ -z "$broken" ]] || die "broken symlinks in manifest sources (rsync -L would fail) — remove or fix them:
$broken"
}

main() {
  local today prev dest
  acquire_lock "$TRACK"
  check_setup
  load_manifest
  check_sources
  ensure_mounted
  require_free_space "$BACKUP_ROOT" "$MODELS_MIN_FREE_GB" "$TRACK"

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
  log "=== $TRACK backup start (${#SOURCES[@]} manifest paths, snapshot $dest, link-dest ${prev:-none}$drylabel) ==="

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
  prune_snapshots "$SNAP_ROOT" "$MODELS_KEEP"
  log "=== $TRACK backup done ==="
}

main "$@"