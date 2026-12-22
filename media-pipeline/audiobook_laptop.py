#!/usr/bin/env python3
"""Loopback-only laptop audiobook worker scaffold and executor detection.

This module provides the local worker/bridge foundation shared with the Matrix
audiobook manifest helpers: provider discovery, honest style planning, short
preview rendering through an optional local command, health checks, and a small
HTTP contract.  The scaffold has no built-in TTS model.  A deployed provider
adapter, authenticated Thor bridge, and async book jobs remain deployment work.

The HTTP listener refuses non-loopback addresses by default and in code.  Do
not expose it publicly or point it at Matrix port 8189.  ``--detect`` only
performs a health request to an explicitly configured laptop executor; it never
sends book text or narration to that endpoint.
"""
from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import socket
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

import audiobooks as ab
import audiobook_preview as preview


DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8197
DEFAULT_ENDPOINT = f"http://{DEFAULT_HOST}:{DEFAULT_PORT}"
SERVICE_NAME = "audiobook-laptop-worker"
MAX_PLAN_BODY_BYTES = 1024 * 1024


class LaptopExecutorError(ValueError):
    """A clean executor configuration, discovery, or scaffold error."""


MATRIX_HOST = "192.168.4.55"


def validate_executor_url(value: str) -> str:
    """Validate an HTTP laptop endpoint without permitting a Matrix target."""
    if not isinstance(value, str) or not value.strip():
        raise LaptopExecutorError("AUDIOBOOK_EXECUTOR_URL must be a non-empty URL")
    endpoint = value.strip().rstrip("/")
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError as e:
        raise LaptopExecutorError(f"invalid executor URL: {e}") from e
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise LaptopExecutorError("executor URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise LaptopExecutorError("executor URL must not contain credentials, query, or fragment")
    host = parsed.hostname.lower()
    if host.split(".")[0] == "matrix" or port == 8189:
        raise LaptopExecutorError("Matrix port 8189 is not a laptop audiobook executor")
    try:
        literal = ipaddress.ip_address(host)
        addresses = {literal}
    except ValueError:
        # A hostname is not sufficient evidence that the endpoint is the
        # laptop. Resolve it and apply the same address policy to every result.
        try:
            infos = socket.getaddrinfo(
                host, port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM)
        except (OSError, socket.gaierror) as e:
            raise LaptopExecutorError(f"executor hostname could not be resolved: {e}") from e
        addresses = set()
        for info in infos:
            try:
                addresses.add(ipaddress.ip_address(info[4][0].split("%", 1)[0]))
            except (ValueError, IndexError):
                continue
        if not addresses:
            raise LaptopExecutorError("executor hostname resolved to no usable IP address")
    if any(str(address) == MATRIX_HOST for address in addresses):
        raise LaptopExecutorError("Matrix address is not a laptop audiobook executor")
    if any(not (address.is_loopback or address.is_private) for address in addresses):
        raise LaptopExecutorError("executor IP must be loopback or private LAN")
    return endpoint


def fetch_executor_health(endpoint: str, timeout: float = 3.0) -> dict:
    """Fetch and validate a laptop worker health response (no book content)."""
    endpoint = validate_executor_url(endpoint)
    try:
        timeout_seconds = float(timeout)
    except (TypeError, ValueError) as e:
        raise LaptopExecutorError("executor timeout must be finite and positive") from e
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0 or timeout_seconds > 30:
        raise LaptopExecutorError("executor timeout must be finite and in 0..30 seconds")
    request = urllib.request.Request(
        endpoint + "/health", headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            if response.status != 200:
                raise LaptopExecutorError(f"executor health returned HTTP {response.status}")
            raw = response.read(65537)
            if len(raw) > 65536:
                raise LaptopExecutorError("executor health response is too large")
    except (OSError, urllib.error.URLError) as e:
        raise LaptopExecutorError(f"executor health request failed: {e}") from e
    try:
        health = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise LaptopExecutorError("executor health response was not valid JSON") from e
    if not isinstance(health, dict):
        raise LaptopExecutorError("executor health response must be a JSON object")
    if health.get("service") != SERVICE_NAME:
        raise LaptopExecutorError("endpoint is not an audiobook laptop worker")
    if health.get("tts_location") != "laptop":
        raise LaptopExecutorError("executor does not declare laptop-local TTS")
    return health


def detect_laptop_executor(
        environ: dict[str, str] | None = None,
        health_fetcher: Callable[[str, float], dict] | None = None) -> dict:
    """Detect a configured executor, or report the unstarted local scaffold.

    No URL means no running executor is claimed.  A configured but unhealthy
    endpoint is reported as unavailable; callers must not silently fall back to
    a different TTS service.
    """
    environ = os.environ if environ is None else environ
    base = {
        "tts_location": "laptop",
        "scaffold_available": True,
        "providers": ab.provider_catalog(),
    }
    configured = environ.get("AUDIOBOOK_EXECUTOR_URL", "").strip()
    if not configured:
        return {
            **base,
            "status": "not_configured",
            "available": False,
            "scaffold": True,
            "endpoint": DEFAULT_ENDPOINT,
            "deployment_required": (
                "Start the loopback worker and deploy its provider adapter and "
                "authenticated Thor bridge before rendering."),
        }
    try:
        endpoint = validate_executor_url(configured)
        timeout = float(environ.get("AUDIOBOOK_EXECUTOR_TIMEOUT_S", "3"))
        if not math.isfinite(timeout) or timeout <= 0 or timeout > 30:
            raise LaptopExecutorError("executor timeout must be in 0..30 seconds")
        fetcher = health_fetcher or fetch_executor_health
        health = fetcher(endpoint, timeout)
    except (LaptopExecutorError, OSError, ValueError) as e:
        return {
            **base,
            "status": "unavailable",
            "available": False,
            "scaffold": False,
            "endpoint": configured,
            "error": str(e),
        }
    return {
        **base,
        "status": "detected",
        "available": True,
        "scaffold": False,
        "endpoint": endpoint,
        "executor": health,
    }


_DEFAULT_RENDERER = object()


class LaptopWorkerScaffold:
    """Local-only provider planning and optional short-preview rendering."""

    def __init__(self, preview_root: Path | str | None = None, renderer=_DEFAULT_RENDERER):
        self.preview_root = Path(
            preview_root or os.environ.get("AUDIOBOOK_PREVIEW_DIR")
            or preview.DEFAULT_PREVIEW_ROOT).expanduser()
        self.renderer = (preview.CommandPreviewRenderer.from_environment()
                         if renderer is _DEFAULT_RENDERER else renderer)

    def health(self) -> dict:
        return {
            "service": SERVICE_NAME,
            "status": "ok",
            "tts_location": "laptop",
            "scaffold": True,
            "tts_executed": False,
            "providers": ab.provider_catalog(),
            "preview": {
                "available": self.renderer is not None,
                "scaffold": True,
                "deployment_required": (
                    None if self.renderer is not None else
                    "Configure AUDIOBOOK_LAPTOP_PREVIEW_COMMAND with a laptop-local renderer."),
            },
        }

    def catalog(self, provider: str = ab.DEFAULT_PROVIDER) -> dict:
        return preview.catalog(provider)

    def preview(self, payload: dict) -> dict:
        if self.renderer is None:
            raise preview.PreviewUnavailable(
                "no laptop preview renderer is configured; deploy a local provider adapter")
        root = preview.assert_local_preview_root(self.preview_root)
        request_dir = root / uuid.uuid4().hex
        return preview.create_preview(payload, request_dir, self.renderer)

    def narration_plan(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise LaptopExecutorError("narration plan payload must be a JSON object")
        text = payload.get("text")
        if not isinstance(text, str) or not text.strip():
            raise LaptopExecutorError("text must be non-empty narration text")
        if len(text) > 100000 or "\x00" in text:
            raise LaptopExecutorError("text must be at most 100000 characters and contain no NUL")
        style = payload.get("style_prompt", payload.get("style", ""))
        provider = payload.get("provider") or ab.DEFAULT_PROVIDER
        plan = ab.narration_plan(text, style, provider)
        return {
            **plan,
            "tts_location": "laptop",
            "scaffold": True,
        }


class _AudiobookLaptopHandler(BaseHTTPRequestHandler):
    server_version = "AudiobookLaptopScaffold/1"

    @property
    def worker(self) -> LaptopWorkerScaffold:
        return self.server.worker  # type: ignore[attr-defined]

    def _send_json(self, status: int, payload: dict) -> None:
        body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == "/health":
            self._send_json(200, self.worker.health())
        elif path == "/audiobook/providers":
            self._send_json(200, {"providers": ab.provider_catalog()})
        elif path == "/audiobook/catalog":
            provider = parse_qs(parsed.query).get("provider", [ab.DEFAULT_PROVIDER])[0]
            try:
                result = self.worker.catalog(provider)
            except ValueError as e:
                self._send_json(400, {"error": str(e)})
                return
            self._send_json(200, result)
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler API
        path = urlsplit(self.path).path
        if path not in ("/audiobook/narration-plan", "/audiobook/preview"):
            self._send_json(404, {"error": "not found"})
            return
        if self.headers.get("Transfer-Encoding", "").strip().lower() not in ("", "identity"):
            self._send_json(400, {"error": "chunked request bodies are not supported"})
            return
        raw_length = self.headers.get("Content-Length", "")
        if not raw_length.isdigit():
            self._send_json(400, {"error": "invalid Content-Length"})
            return
        length = int(raw_length)
        if length > MAX_PLAN_BODY_BYTES:
            self._send_json(413, {"error": "request body is too large"})
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            if path == "/audiobook/narration-plan":
                result = self.worker.narration_plan(payload)
            else:
                result = self.worker.preview(payload)
        except preview.PreviewUnavailable as e:
            self._send_json(503, {"error": str(e), "deployment_required": True})
            return
        except preview.PreviewQCError as e:
            self._send_json(422, {"error": str(e)})
            return
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as e:
            self._send_json(400, {"error": str(e)})
            return
        self._send_json(200, result)

    def log_message(self, _format: str, *args) -> None:
        # Keep request logs free of narration text and book metadata.
        return


def create_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                  worker: LaptopWorkerScaffold | None = None) -> ThreadingHTTPServer:
    """Create a loopback-only server; non-loopback binds are refused."""
    if host == "localhost":
        pass
    else:
        try:
            address = ipaddress.ip_address(host)
        except ValueError as e:
            raise LaptopExecutorError("worker host must be a loopback IP or localhost") from e
        if not address.is_loopback:
            raise LaptopExecutorError("worker host must be loopback; use an authenticated proxy")
    server = ThreadingHTTPServer((host, port), _AudiobookLaptopHandler)
    server.daemon_threads = True
    server.worker = worker or LaptopWorkerScaffold()  # type: ignore[attr-defined]
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", help="run the loopback worker scaffold")
    parser.add_argument("--detect", action="store_true", help="print executor detection JSON")
    parser.add_argument("--host", default=os.environ.get("AUDIOBOOK_LAPTOP_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("AUDIOBOOK_LAPTOP_PORT", str(DEFAULT_PORT))))
    args = parser.parse_args(argv)
    if not args.serve:
        result = detect_laptop_executor()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result["status"] in ("detected", "not_configured") else 1
    try:
        server = create_server(args.host, args.port)
    except (LaptopExecutorError, OSError, preview.PreviewError) as e:
        parser.error(str(e))
    print(f"Audiobook laptop scaffold listening on http://{args.host}:{args.port}", flush=True)
    print("Provider adapter and authenticated Thor bridge are not deployed.", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
