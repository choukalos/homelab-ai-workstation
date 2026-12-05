#!/usr/bin/env bash
# qwen4_q8_bench.sh — launch + benchmark the Qwen4-35B-A3B Q8_0 experiment.
#
# Usage:
#   ./scripts/qwen4_q8_bench.sh start          # stop daily, up the experiment, wait healthy
#   ./scripts/qwen4_q8_bench.sh bench [ctx] [n]   # bench vs :8127, n concurrent 200K sessions (default 3)
#   ./scripts/qwen4_q8_bench.sh stop           # down experiment, restore daily
#   ./scripts/qwen4_q8_bench.sh status         # container + GPU + endpoint snapshot
#
# The experiment serves on port 8127 (llama.cpp), NOT 8000 — the LiteLLM
# matrix-coder alias keeps pointing at the vLLM production model.
set -euo pipefail

COMPOSE=/home/chuck/homelab/compose/experiments/qwen4-35b-q8.yml
PORT=8127
ENDPOINT="http://localhost:${PORT}"
LOG_DIR=/home/chuck/homelab/logs
mkdir -p "$LOG_DIR"

say()  { echo -e "\n\033[1;36m==> $*\033[0m"; }
ok()   { echo -e "\033[1;32m    ✓ $*\033[0m"; }
warn() { echo -e "\033[1;33m    ⚠ $*\033[0m"; }

cmd="${1:-status}"; shift || true

case "$cmd" in
  start)
    say "Stopping daily vLLM (qwen38) — the experiment wants the full 72 GB card"
    if docker ps --format '{{.Names}}' | grep -q '^qwen38$'; then
      docker stop qwen38 >/dev/null && ok "qwen38 stopped"
    else
      warn "qwen38 not running — nothing to stop"
    fi

    say "Stopping media pipeline + ComfyUI (frees GPU/RAM headroom)"
    docker compose -f /home/chuck/homelab/compose/comfyui.yml --profile image down --timeout 30 >/dev/null 2>&1 || true
    ok "media stopped"

    say "Starting experiment (llama.cpp b13019, Q8_0, 3 slots x 200K)"
    docker compose -f "$COMPOSE" up -d 2>&1 | sed 's/^/    /'

    say "Waiting for /health (model load at -c 600000 can take several minutes)"
    for i in $(seq 1 60); do
      if curl -sf --max-time 3 "${ENDPOINT}/health" >/dev/null 2>&1; then
        ok "healthy after ~$((i*10))s"
        break
      fi
      if [ "$i" -eq 60 ]; then
        warn "not healthy after 600s — check: docker logs qwen4-q8"
        exit 1
      fi
      sleep 10
    done

    nvidia-smi --query-gpu=index,memory.used,memory.free --format=csv,noheader | sed 's/^/    /'
    say "Experiment up. Bench with: $0 bench"
    ;;

  bench)
    CTX="${1:-32768,65536,131072,200000}"
    NSESSIONS="${2:-3}"
    LABEL="qwen4-q8-$(date +%Y%m%d-%H%M%S)"
    say "Benchmark ${LABEL} @ ctx ${CTX}, ${NSESSIONS} concurrent 200K sessions"
    /home/chuck/homelab/scripts/daily_candidate_bench.sh \
      --label "$LABEL" \
      --endpoint "${ENDPOINT}/v1" \
      --ctx "$CTX" \
      --n256k "$NSESSIONS" \
      --n256k-ctx 200000 \
      2>&1 | tee "${LOG_DIR}/bench-${LABEL}.log"
    ok "bench log: ${LOG_DIR}/bench-${LABEL}.log"
    ;;

  stop)
    say "Stopping experiment"
    docker compose -f "$COMPOSE" down --timeout 30 2>&1 | sed 's/^/    /' || true
    ok "experiment down"
    say "Restoring daily vLLM (qwen38)"
    docker compose -f /home/chuck/homelab/compose/qwen-coder.yml up -d 2>&1 | sed 's/^/    /'
    say "Waiting for daily /v1/models"
    for i in $(seq 1 30); do
      curl -sf --max-time 3 http://localhost:8000/v1/models >/dev/null 2>&1 && { ok "daily healthy"; break; }
      [ "$i" -eq 30 ] && warn "daily not healthy after 300s — check: docker logs qwen38"
      sleep 10
    done
    ;;

  status)
    echo "== container =="
    docker ps -a --filter name=qwen4-q8 --format '{{.Names}}  {{.Status}}  {{.Ports}}' || true
    echo "== GPU =="
    nvidia-smi --query-gpu=index,memory.used,memory.free --format=csv,noheader
    echo "== endpoint =="
    curl -sf --max-time 3 "${ENDPOINT}/health" && echo " healthy" || echo " not responding"
    echo "== recent log =="
    docker logs --tail 15 qwen4-q8 2>&1 | sed 's/^/    /' || true
    ;;

  *)
    echo "Usage: $0 {start|bench [ctx-list] [n-sessions]|stop|status}"
    exit 1
    ;;
esac