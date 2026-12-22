#!/usr/bin/env python3
"""Shared OpenAI-compatible SSE streaming helper for the model bench scripts
(daily_candidate_bench.sh, benchmark.sh).

Why this exists (2026-11-28): the inline heredocs in daily_candidate_bench.sh
counted `len(raw_buffer.split())` as "tokens" and never checked the HTTP status
or the SSE body. When the server under test rejected every request (no free
slots / context overflow), each rejected request arrived instantly with a
10-word error JSON and the script reported "2.8M tok/s, TTFT 0.0s, QSA GOOD
sign" — pure garbage. This helper parses the SSE properly:

  * checks the HTTP status (a non-200 is a FAILED run, with the body captured)
  * parses `data:` lines; an `error` object in the stream is a FAILED run
  * counts tokens from `usage.completion_tokens` when the server sends it
    (vLLM and recent llama.cpp do, with stream_options.include_usage),
    falling back to a word-count estimate otherwise (flagged in the result)
  * TTFT = time to the first non-empty content/reasoning delta
  * reads with iter_lines() — a chunk-size read on a socket file waits for the
    full chunk to accumulate (BufferedReader semantics), which overstates TTFT
    on slow-streaming servers
  * reasoning_content is counted (Swift 1.5 / QNF are reasoning models —
    the 2026-11-14 long-context harness failed partly by ignoring it)
  * never raises: every failure is returned in the dict so the bench keeps
    going and reports it.

Usage:
    sys.path.insert(0, SCRIPT_DIR)
    from bench_sse import stream_chat, filler_prompt
    r = stream_chat(endpoint, model, messages, max_tokens=256)
    r = {"ok", "status", "error", "ttft_ms", "total_ms", "decode_tps",
         "completion_tokens", "prompt_tokens", "n_words", "token_count_exact"}
"""
from __future__ import annotations

import json
import time

import requests

try:
    from scripts.benchmark.http_auth import auth_headers
except ImportError:  # direct execution with scripts/ on sys.path
    from benchmark.http_auth import auth_headers


def filler_prompt(tokens: int, question: str) -> str:
    """~`tokens` tokens of repetitive filler + a short question (4 chars/token,
    ~16 tokens per filler sentence). Same heuristic the bench scripts always used."""
    base = "The quick brown fox jumps over the lazy dog near the riverbank at dawn. "
    per = 16  # ~tokens per sentence
    reps = max(1, int(tokens / per))
    return (base * reps)[: int(tokens * 4)] + "\n\n" + question


def stream_chat(endpoint: str, model: str, messages: list, max_tokens: int,
                timeout: float = 900, temperature: float = 0.0) -> dict:
    """POST {endpoint}/chat/completions with stream=True and parse the SSE properly.

    Returns a dict (never raises):
      ok                 True only when the stream completed with HTTP 200 and no error
      status             HTTP status code (None on connection error)
      error              error text (HTTP body / SSE error object / exception) when not ok
      ttft_ms            time to the first non-empty content/reasoning delta
      total_ms           wall time of the whole request
      decode_tps         out_tokens / decode time (None if not measurable)
      completion_tokens  exact count from usage (None if the server didn't send it)
      prompt_tokens      exact prompt count from usage (None if not sent)
      n_words            word count of content+reasoning (fallback counter)
      token_count_exact  True when completion_tokens came from usage
    """
    chat = f"{endpoint}/chat/completions"

    def _once(with_usage: bool) -> dict:
        payload = {
            "model": model,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True,
        }
        if with_usage:
            payload["stream_options"] = {"include_usage": True}
        out = {
            "ok": False, "status": None, "error": None, "ttft_ms": None,
            "total_ms": None, "completion_tokens": None, "prompt_tokens": None,
            "n_words": 0, "decode_tps": None, "token_count_exact": False,
        }
        t0 = time.perf_counter()
        first = None
        try:
            with requests.post(chat, json=payload, headers=auth_headers(),
                               timeout=timeout, stream=True) as r:
                out["status"] = r.status_code
                if r.status_code != 200:
                    out["error"] = r.content[:2000].decode("utf-8", "replace")
                    out["total_ms"] = (time.perf_counter() - t0) * 1000
                    return out
                # Line-by-line SSE parsing. (A chunk-size read on a socket file
                # waits for the full chunk to accumulate — BufferedReader
                # semantics — which overstates TTFT on slow-streaming servers.)
                for raw in r.iter_lines():
                    if not raw:
                        continue
                    raw = raw.decode("utf-8", "replace").strip()
                    if not raw.startswith("data:"):
                        continue
                    data = raw[5:].strip()
                    if data == "[DONE]":
                        continue
                    try:
                        obj = json.loads(data)
                    except ValueError:
                        continue
                    if isinstance(obj.get("error"), (dict, str)):
                        out["error"] = json.dumps(obj["error"])[:500]
                        continue
                    usage = obj.get("usage")
                    if isinstance(usage, dict):
                        if usage.get("completion_tokens") is not None:
                            out["completion_tokens"] = usage["completion_tokens"]
                            out["token_count_exact"] = True
                        if usage.get("prompt_tokens") is not None:
                            out["prompt_tokens"] = usage["prompt_tokens"]
                    for choice in obj.get("choices") or []:
                        delta = choice.get("delta") or {}
                        content = delta.get("content") or ""
                        reasoning = delta.get("reasoning_content") or ""
                        if (content or reasoning) and first is None:
                            first = time.perf_counter()
                        out["n_words"] += len((content + " " + reasoning).split())
        except Exception as e:  # noqa: BLE001 — report, don't crash the bench
            out["error"] = f"{type(e).__name__}: {e}"
        out["total_ms"] = (time.perf_counter() - t0) * 1000
        if first is not None:
            out["ttft_ms"] = (first - t0) * 1000
            decode_s = out["total_ms"] / 1000 - (first - t0)
            if decode_s > 0.01:
                if out["completion_tokens"]:
                    out["decode_tps"] = out["completion_tokens"] / decode_s
                elif out["n_words"] > 0:
                    out["decode_tps"] = out["n_words"] * 1.33 / decode_s  # ~words→tokens
        out["ok"] = out["status"] == 200 and out["error"] is None
        return out

    out = _once(True)
    if out["status"] == 400:  # server rejects stream_options (older builds) — retry plain
        out = _once(False)
    return out
