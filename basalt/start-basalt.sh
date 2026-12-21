#!/usr/bin/env bash
# Basalt launch wrapper — the ONLY start path for the native Basalt engine.
#
# Usage: start-basalt.sh <config.json> [extra basalt serve args...]
#
# Configs are git-managed under basalt/configs/ (see basalt/README.md).
# The engine binary, cuBLAS 13 libs, and packs are host-side under
# /home/chuck/data/models/basalt/ (too big for git — packs.json registry).
#
# Protocol (EXPERIMENTS_RESULTS.md Exp 15): experiments run on GPU 0
# (RTX PRO 5000 72 GB) only — stop the daily first. MoE experts tier
# VRAM -> host RAM (-> SSD); no peer-GPU usage.
set -euo pipefail
BASE=/home/chuck/data/models/basalt
CONFIG="${1:?usage: start-basalt.sh <config.json> [extra args...]}"
[[ -f "$CONFIG" ]] || { echo "error: config not found: $CONFIG" >&2; exit 1; }
export LD_LIBRARY_PATH="$BASE/cuda-libs/usr/local/cuda-13.1/targets/x86_64-linux/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
cd "$BASE/basalt-v0.10.0-linux-x64"
# API key flows from the environment (BASALT_API_KEY, e.g. via systemd EnvironmentFile),
# never from the command line or a config file (the binary takes --api-key as a flag only).
if [[ -n "${BASALT_API_KEY:-}" ]]; then
  exec ./bin/basalt serve --config "$CONFIG" --api-key "$BASALT_API_KEY" "${@:2}"
fi
exec ./bin/basalt serve --config "$CONFIG" "${@:2}"
