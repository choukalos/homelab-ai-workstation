#!/usr/bin/env bash
# Shared environment + HTTP helpers for Basalt's OpenAI-compatible endpoints.
# Source this file after setting BASE_DIR (or pass the env file explicitly).
#
# Basalt accepts Authorization: Bearer KEY (and x-api-key). Try the legacy
# unauthenticated request first so the same helper keeps working for vLLM;
# retry OpenAI-compatible /v1/ probes with the key when BASALT_API_KEY is available.

load_basalt_env() {
    local env_file="${1:-/home/chuck/homelab/.env}"
    if [[ -f "$env_file" ]]; then
        set -a
        # shellcheck disable=SC1090
        source "$env_file"
        set +a
    fi
}

basalt_http_get() {
    local url="$1" timeout="${2:-5}"
    if curl -sf --max-time "$timeout" "$url" 2>/dev/null; then
        return 0
    fi
    if [[ -n "${BASALT_API_KEY:-}" && "$url" == *"/v1/"* ]]; then
        curl -sf --max-time "$timeout" \
            -H "Authorization: Bearer $BASALT_API_KEY" "$url" 2>/dev/null
    else
        return 1
    fi
}
