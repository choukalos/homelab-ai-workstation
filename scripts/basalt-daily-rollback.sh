#!/usr/bin/env bash
# basalt-daily-rollback.sh — one-shot rollback of the Basalt daily swap.
#
# Reverses the Phase 0 swap window (2026-12-21): 'model-manager mode switch
# --yes main' put the NemoChonk 95B MXFP4 (Basalt v0.10.0, basalt-daily USER
# unit) on :8000 in place of the qwen38 vLLM 27B daily. This script stops the
# Basalt daily, restores qwen38, and verifies :8000.
#
# Guardrails:
#   * --dry-run prints the actions and executes nothing.
#   * If :8000 already serves qwen38-27b AND no basalt process is running:
#     prints "already in rolled-back state (no-op)" + verification, exit 0.
#   * NEVER stops qwen38 (only `docker start`, idempotent).
#
# Usage:
#   scripts/basalt-daily-rollback.sh            # execute
#   scripts/basalt-daily-rollback.sh --dry-run  # print actions only
set -uo pipefail

BASE_DIR="/home/chuck/homelab"
UNIT="basalt-daily"
EXPECTED_DAILY_MODEL="qwen38-27b"
WAIT_MAX=300
DRY_RUN=false

if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=true
fi

# Basalt process pattern — same as model-manager (matches the start-basalt.sh
# wrapper's `./bin/basalt serve` and any direct `basalt serve` invocation).
BASALT_PROC_PATTERN='serve\.server --engine-bin|bin/basalt serve'

basalt_is_running() { pgrep -f "$BASALT_PROC_PATTERN" >/dev/null 2>&1; }

served_model() {
    curl -sf --max-time 5 http://localhost:8000/v1/models 2>/dev/null \
        | python3 -c "import sys,json; d=json.load(sys.stdin); m=(d.get('data') or [{}])[0]; print(m.get('id') or '')" 2>/dev/null
}

unit_installed() { systemctl --user cat "$UNIT" &>/dev/null; }
unit_active()    { systemctl --user is-active --quiet "$UNIT" 2>/dev/null; }
unit_enabled()   { systemctl --user is-enabled "$UNIT" &>/dev/null; }
qwen38_running() { docker ps --format '{{.Names}}' 2>/dev/null | grep -qx qwen38; }
qwen38_exists()  { docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx qwen38; }

say()  { echo "  $*"; }
step() { echo -e "\n==> $*"; }

step "Rollback: basalt daily → qwen38 vLLM daily ($([ "$DRY_RUN" == true ] && echo DRY-RUN || echo EXECUTE))"

current_served=$(served_model)
say ":8000 currently serves: ${current_served:-<nothing>}"
say "basalt process running: $(basalt_is_running && echo yes || echo no)"
say "unit '$UNIT': installed=$(unit_installed && echo yes || echo no) active=$(unit_active && echo yes || echo no) enabled=$(unit_enabled && echo yes || echo no)"
say "qwen38 container:       $(qwen38_running && echo running || { qwen38_exists && echo stopped || echo missing; })"

# --- no-op guard -----------------------------------------------------------
if [[ "$current_served" == "$EXPECTED_DAILY_MODEL" ]] && ! basalt_is_running; then
    step "No-op"
    say "already in rolled-back state (no-op)"
    say "verification: :8000 /v1/models reports $EXPECTED_DAILY_MODEL; no basalt process running"
    exit 0
fi

# --- (a) stop the basalt daily ---------------------------------------------
step "(a) Stop the basalt daily"
if unit_installed; then
    if unit_active; then
        if [[ "$DRY_RUN" == true ]]; then
            say "[dry-run] systemctl --user stop $UNIT"
        else
            say "systemctl --user stop $UNIT"
            systemctl --user stop "$UNIT" 2>&1 | sed 's/^/    /' || true
        fi
    else
        say "unit '$UNIT' not active — nothing to stop via systemd"
    fi
    if unit_enabled; then
        if [[ "$DRY_RUN" == true ]]; then
            say "[dry-run] systemctl --user disable $UNIT"
        else
            say "systemctl --user disable $UNIT (revert the swap-window enable)"
            systemctl --user disable "$UNIT" 2>&1 | sed 's/^/    /' || true
        fi
    else
        say "unit '$UNIT' not enabled — nothing to disable"
    fi
else
    say "unit '$UNIT' not installed — skipping systemd"
fi
if basalt_is_running; then
    if [[ "$DRY_RUN" == true ]]; then
        say "[dry-run] pkill -f '$BASALT_PROC_PATTERN' (fallback) + wait up to 30s"
    else
        say "fallback: pkill -f '$BASALT_PROC_PATTERN'"
        pkill -f "$BASALT_PROC_PATTERN" 2>/dev/null || true
        i=0
        while basalt_is_running && (( i < 30 )); do sleep 1; i=$((i+1)); done
        if basalt_is_running; then
            say "✗ basalt would not die — investigate: pgrep -af '$BASALT_PROC_PATTERN'"
            exit 1
        fi
        say "✓ basalt process gone"
    fi
else
    say "no basalt process running"
fi

# --- (b) start the qwen38 vLLM daily (idempotent) ---------------------------
step "(b) Start the qwen38 vLLM daily"
if qwen38_running; then
    say "qwen38 already running — nothing to do"
else
    if [[ "$DRY_RUN" == true ]]; then
        say "[dry-run] docker start qwen38 (container kept by the forward switch)"
    else
        if qwen38_exists; then
            say "docker start qwen38"
            docker start qwen38 2>&1 | sed 's/^/    /'
        else
            say "container missing — recreating via compose (fallback)"
            docker compose -f "$BASE_DIR/compose/qwen-coder.yml" up -d 2>&1 | sed 's/^/    /'
        fi
    fi
fi

# --- (c) wait for :8000 to report qwen38-27b (up to 300 s) ------------------
step "(c) Wait for :8000 to serve $EXPECTED_DAILY_MODEL (up to ${WAIT_MAX}s)"
if [[ "$DRY_RUN" == true ]]; then
    say "[dry-run] would wait up to ${WAIT_MAX}s for :8000 /v1/models to report $EXPECTED_DAILY_MODEL"
    exit 0
fi
waited=0
m=""
while (( waited < WAIT_MAX )); do
    m=$(served_model)
    [[ "$m" == "$EXPECTED_DAILY_MODEL" ]] && break
    sleep 5
    waited=$((waited + 5))
done
m=$(served_model)

# --- (d) summary -------------------------------------------------------------
if [[ "$m" == "$EXPECTED_DAILY_MODEL" ]]; then
    step "(d) Success"
    say "✓ :8000 serves $EXPECTED_DAILY_MODEL (after ${waited}s)"
    say "✓ no basalt process running"
    say "✓ qwen38 container: $(qwen38_running && echo running || echo CHECK)"
    # Keep state consistent with what 'model-manager basalt stop' does — the
    # swap window's forward switch set current_mode=main; restore the daily.
    if [[ "$(cat "$BASE_DIR/state/current_mode" 2>/dev/null)" != "daily" ]]; then
        say "state: current_mode → daily (was: $(cat "$BASE_DIR/state/current_mode" 2>/dev/null || echo unknown))"
        echo "daily" > "$BASE_DIR/state/current_mode"
    else
        say "state: current_mode already daily"
    fi
    say ""
    say "Rollback complete — the qwen38 vLLM 27B daily is serving :8000."
    exit 0
else
    say "✗ :8000 did not report $EXPECTED_DAILY_MODEL within ${WAIT_MAX}s (serves: ${m:-<nothing>})"
    say "  Check: docker logs qwen38 ; docker ps -a ; ss -tlnp | grep :8000"
    exit 1
fi
