#!/usr/bin/env bash
# Focused regression tests for backup-lib.sh. Uses a fake privileged wrapper;
# no root, CIFS mount, or live backup data is required.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

export HOME="$TMP/home"
mkdir -p "$HOME"
# shellcheck source=backup-lib.sh
source "$SCRIPT_DIR/backup-lib.sh"

DATA_ROOT="$TMP/data"
RSYNC_PRIV="$TMP/fake-wrapper"
LOG_FILE="$TMP/backup.log"
STATE_DIR="$TMP/state"
MOCK_CALLS="$TMP/calls.log"
export MOCK_CALLS
mkdir -p "$DATA_ROOT/dir" "$TMP/prev/dir" "$STATE_DIR"
printf 'source\n' >"$DATA_ROOT/dir/file"
printf 'previous\n' >"$TMP/prev/dir/file"
printf 'archive\n' >"$DATA_ROOT/archive.tar"
printf 'previous archive\n' >"$TMP/prev/archive.tar"

cat >"$RSYNC_PRIV" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
mode="${1:-}"; shift || true
printf '%s %s\n' "$mode" "$*" >>"$MOCK_CALLS"
if [[ "$mode" == "version" ]]; then
  printf '%s\n' "${MOCK_WRAPPER_VERSION:-lego-backup-rsync-2}"
  exit "${MOCK_VERSION_RC:-0}"
fi
lines="${MOCK_BACKUP_LINES:-0}"
[[ "$mode" == "verify" ]] && lines="${MOCK_VERIFY_LINES:-0}"
for ((i=0; i<lines; i++)); do
  printf '>f.itemized-change %s\n' "$i"
done
dir_lines="${MOCK_DIR_TIME_LINES:-0}"
for ((i=0; i<dir_lines; i++)); do
  printf '.d..t...... dir%s/\n' "$i"
done
exit "${MOCK_RC:-0}"
EOF
chmod +x "$RSYNC_PRIV"

# The library invokes sudo -n; route that call to the fake wrapper.
sudo() {
  [[ "${1:-}" == "-n" ]] || return 99
  shift
  "$@"
}

fail() { echo "FAIL: $*" >&2; exit 1; }
assert_eq() { [[ "$1" == "$2" ]] || fail "expected '$2', got '$1'"; }

# Snapshot helpers return dates, while sync_source needs a full path. Exercise
# that conversion with real dated directories and verify the exact rsync target.
mkdir -p "$TMP/snaps/2026-12-22/dir"
printf 'previous\n' >"$TMP/snaps/2026-12-22/dir/file"
prev_date=$(prev_snapshot "$TMP/snaps" 2026-12-24)
prev_root=$(snapshot_path "$TMP/snaps" "$prev_date")
assert_eq "$prev_date" "2026-12-22"
assert_eq "$prev_root" "$TMP/snaps/2026-12-22"
assert_eq "$(snapshot_path "$TMP/snaps" "")" ""
: >"$MOCK_CALLS"
export MOCK_VERIFY_LINES=1 MOCK_RC=0
DRY_RUN_TOTAL=0
sync_source "$DATA_ROOT/dir" "$TMP/dest" "$prev_root" 1
grep -qF "verify $DATA_ROOT/dir $prev_root/dir --dry-run" "$MOCK_CALLS" \
  || fail "snapshot date was not converted to a full verification path"

# The live preflight accepts only the corrected wrapper and fails closed on an
# old/unknown version. Run the failing case in a subshell because die exits.
export MOCK_WRAPPER_VERSION=lego-backup-rsync-2
check_wrapper_version
export MOCK_WRAPPER_VERSION=lego-backup-rsync-1
if (check_wrapper_version) >/dev/null 2>&1; then
  fail "outdated wrapper version was accepted"
fi
export MOCK_WRAPPER_VERSION=lego-backup-rsync-2

# Dry-run against an existing directory snapshot: no destination is created,
# and itemized output is accumulated as changed_lines.
export MOCK_VERIFY_LINES=2 MOCK_RC=0
DRY_RUN_TOTAL=0
: >"$MOCK_CALLS"
sync_source "$DATA_ROOT/dir" "$TMP/dest" "$TMP/prev" 1
[[ ! -e "$TMP/dest/dir" ]] || fail "dry-run created a directory destination"
assert_eq "$DRY_RUN_TOTAL" "2"
grep -q 'changed_lines=2' "$LOG_FILE" || fail "missing per-source dry-run count"
grep -q '^verify ' "$MOCK_CALLS" || fail "dry-run did not use verify"

# A file source is also compared without creating its destination.
export MOCK_VERIFY_LINES=1
sync_source "$DATA_ROOT/archive.tar" "$TMP/dest" "$TMP/prev" 1
[[ ! -e "$TMP/dest/archive.tar" ]] || fail "dry-run created a file destination"
assert_eq "$DRY_RUN_TOTAL" "3"

# With no previous snapshot, use backup --dry-run and still create nothing.
export MOCK_BACKUP_LINES=4
sync_source "$DATA_ROOT/dir" "$TMP/new-dest" "" 1
[[ ! -e "$TMP/new-dest" ]] || fail "new dry-run created its destination"
assert_eq "$DRY_RUN_TOTAL" "7"
grep -q '^backup .*--dry-run' "$MOCK_CALLS" || fail "new dry-run did not use backup --dry-run"

# A new regular file with no destination parent is one changed entry. Avoid
# rsync's missing-parent exit 3 and prove that no wrapper/destination write is
# attempted for this case.
: >"$MOCK_CALLS"
before=$DRY_RUN_TOTAL
sync_source "$DATA_ROOT/archive.tar" "$TMP/missing-parent" "" 1
assert_eq "$DRY_RUN_TOTAL" "$((before + 1))"
[[ ! -e "$TMP/missing-parent" ]] || fail "file dry-run created a missing parent"
if [[ -s "$MOCK_CALLS" ]]; then
  fail "absent file dry-run invoked wrapper: $(<"$MOCK_CALLS")"
fi

# Real directory runs retain link-dest; real file runs do not pass it.
: >"$MOCK_CALLS"
sync_source "$DATA_ROOT/dir" "$TMP/real-dest" "$TMP/prev" 0
grep -q "$TMP/prev/dir" "$MOCK_CALLS" || fail "directory real run lost link-dest"
: >"$MOCK_CALLS"
sync_source "$DATA_ROOT/archive.tar" "$TMP/real-dest" "$TMP/prev" 0
if grep -q -- '--link-dest' "$MOCK_CALLS"; then
  fail "file real run received a directory link-dest"
fi
[[ -d "$TMP/real-dest" ]] || fail "real file run did not create its parent"

# Verification passes at zero and fails on itemized differences. CIFS
# directory timestamp rounding is metadata-only and must not fail a run.
export MOCK_VERIFY_LINES=0
export MOCK_DIR_TIME_LINES=3
if ! verify_snapshot "$TMP/real-dest" "$DATA_ROOT/dir"; then
  fail "directory timestamp-only differences failed verification"
fi
export MOCK_VERIFY_LINES=2
export MOCK_DIR_TIME_LINES=2
if verify_snapshot "$TMP/real-dest" "$DATA_ROOT/dir"; then
  fail "nonzero-change verification unexpectedly passed"
fi
export MOCK_DIR_TIME_LINES=0

# Real rsync smoke checks for the command semantics used by the wrapper. The
# directory case handles a missing destination; the file case works when its
# parent exists (the absent-parent case is covered by the shortcut above).
REAL="$TMP/real-rsync"
mkdir -p "$REAL/src" "$REAL/file-parent"
printf 'archive\n' >"$REAL/src/archive.tar"
rsync -r -t -L --modify-window=1 --timeout=60 -n --delete --itemize-changes \
  "$REAL/src/" "$REAL/missing-dir/dest/" >"$REAL/dir.out"
[[ ! -e "$REAL/missing-dir" ]] || fail "real directory dry-run created its destination"
rsync -r -t -L --modify-window=1 --timeout=60 -n --delete --itemize-changes \
  "$REAL/src/archive.tar" "$REAL/file-parent/archive.tar" >"$REAL/file.out"
grep -q '^>f' "$REAL/file.out" || fail "real file dry-run did not itemize the new file"

# The wrapper must force verify dry-run and itemized output. These checks are
# intentionally simple because the wrapper requires root for live execution.
grep -q -- '-n --delete --itemize-changes' "$SCRIPT_DIR/lego-backup-rsync" \
  || fail "wrapper verify is not forced dry-run with itemized output"

printf 'backup_lib_tests=PASS\n'
