"""Authentication headers for local OpenAI-compatible model endpoints.

The daily Basalt server reads BASALT_API_KEY from the homelab .env file. Keep
this helper stdlib-only so benchmark collection and scoring work without a
separate environment setup step. The key is never logged or included in output.
"""
from __future__ import annotations

import os
from pathlib import Path


_ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def _basalt_key() -> str:
    key = os.environ.get("BASALT_API_KEY", "")
    if key:
        return key
    try:
        lines = _ENV_FILE.read_text().splitlines()
    except OSError:
        return ""
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if not line.startswith("BASALT_API_KEY="):
            continue
        value = line.split("=", 1)[1].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        if value:
            os.environ["BASALT_API_KEY"] = value
            return value
    return ""


def auth_headers() -> dict[str, str]:
    """Return auth headers when a Basalt key is available; otherwise empty."""
    key = _basalt_key()
    return {"Authorization": f"Bearer {key}"} if key else {}
