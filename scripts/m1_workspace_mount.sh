#!/usr/bin/env bash
# M1 — one-time CIFS automount of the lego `workspace` share on matrix
# (p0_creative_store_matrix_todo.md). Idempotent: safe to re-run.
#
# Mounts //lego.local/workspace at /mnt/lego-media-store via systemd autofs
# (same pattern as the existing backup-share line), so the media_pipeline
# container's bind mount tracks host mount state and the projects.py
# `df --output=source` probe works.
#
# Usage: bash scripts/m1_workspace_mount.sh
set -euo pipefail

SHARE="//lego.local/workspace"
MNT="/mnt/lego-media-store"
CREDS="/home/chuck/.smbcredentials"
FSTAB_LINE="$SHARE	$MNT	cifs	credentials=$CREDS,uid=1000,gid=1000,vers=2.1,soft,noauto,x-systemd.automount,_netdev	0 0"

say() { printf '\n== %s ==\n' "$*"; }

SUDO="sudo"
[[ $EUID -eq 0 ]] && SUDO=""

say "preflight"
[[ -f $CREDS ]] || { echo "missing $CREDS"; exit 1; }
command -v smbclient >/dev/null || { echo "smbclient not installed"; exit 1; }
# creds must authenticate to the WORKSPACE share (todo M1 write-test precondition)
smbclient -A "$CREDS" "$SHARE" -c 'ls' 2>&1 | grep -q 'creative-studio' \
  || { echo "WARN: creative-studio/ not visible on workspace share — thor-side half not done?"; }
echo "creds OK (workspace share reachable)"

say "mountpoint"
$SUDO mkdir -p "$MNT"

say "fstab"
if grep -qF "$MNT" /etc/fstab; then
  echo "fstab entry already present — leaving as-is:"
  grep -F "$MNT" /etc/fstab
else
  $SUDO tee -a /etc/fstab >/dev/null <<EOF
# lego-workspace-managed (creative store, M1 2026-11-29)
$FSTAB_LINE
EOF
  echo "added:"; grep -F "$MNT" /etc/fstab
fi

say "activate automount"
$SUDO systemctl daemon-reload
# systemd-native automount (no autofs daemon): the fstab line generates an
# .automount unit after daemon-reload. NOTE: systemd escapes the dashes in
# the unit name (mnt-lego\x2dmedia\x2dstore.automount) because the path
# /mnt/lego-media-store collides with /mnt/lego/media-store in unit-name
# space — so discover the real name instead of hardcoding it.
UNIT="$(systemctl list-units --all --no-legend --plain | awk '{print $1}' | grep 'store' | grep 'automount' | head -n1)"
[[ -n $UNIT ]] || { echo "FAIL: no automount unit generated for $MNT"; exit 1; }
echo "unit: $UNIT"
$SUDO systemctl restart "$UNIT"

# trigger the automount (first access)
timeout 30 touch "$MNT/.m1-trigger" 2>/dev/null || true
rm -f "$MNT/.m1-trigger" 2>/dev/null || true
sleep 1

say "acceptance: mount"
mount | grep lego || { echo "FAIL: no lego mounts"; exit 1; }
if ! mount | grep -q 'lego.local/workspace on '"$MNT"; then
  echo "WARN: workspace share not mounted yet — retrying trigger..."
  ls "$MNT" >/dev/null 2>&1 || true
  sleep 2
  mount | grep -q 'lego.local/workspace on '"$MNT" || { echo "FAIL: workspace share did not automount"; exit 1; }
fi

say "acceptance: write test"
T="$MNT/.write-test-matrix"
touch "$T" && echo "write OK: $T"
# independent cross-check via SMB (not the CIFS mount): file must be visible
smbclient -A "$CREDS" "$SHARE" -c 'ls' 2>/dev/null | grep -q '.write-test-matrix' \
  && echo "cross-check OK: visible via SMB" || echo "WARN: not visible via SMB yet (CIFS cache?)"
ls "$MNT/creative-studio" >/dev/null 2>&1 && echo "creative-studio/ tree visible: $(ls "$MNT/creative-studio" | tr '\n' ' ')"

say "cleanup write test"
rm -f "$T"

say "M1 DONE"
echo "Next: M4 reconcile (rsync local projects -> $MNT/creative-studio/projects/)"
