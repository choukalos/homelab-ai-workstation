#!/usr/bin/env python3
"""stub_endpoint — deterministic fake OpenAI-compatible server for collector
verification (TODO 2). Serves /v1/models and /v1/chat/completions.

Behavior: replies are canned per task (matched by keywords in the prompt),
so runs are deterministic and fast — no GPU. It exercises:
  * plain text completion (coding/copy/planning),
  * tool-call rounds for devops prompts (docker triage script: docker_ps ->
    docker_logs radarr -> final text),
  * one deliberate transient 500 (first request only) to exercise the
    collector's retry path,
  * a malformed tool-call JSON on the second request of one task to exercise
    the malformed-trace path.

Usage: python3 scripts/benchmark/stub_endpoint.py [PORT]   (default 8765)
"""
from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"requests": 0, "lock": threading.Lock()}

MODELS = {"object": "list", "data": [{"id": "stub-model", "object": "model",
                                      "owned_by": "stub"}]}


def _chat_msg(content=None, tool_calls=None, reasoning=None):
    m: dict = {"role": "assistant", "content": content}
    if tool_calls is not None:
        m["tool_calls"] = tool_calls
    if reasoning is not None:
        m["reasoning_content"] = reasoning
    return m


def _resp(msg, finish="stop"):
    return {
        "id": "chatcmpl-stub", "object": "chat.completion",
        "model": "stub-model",
        "choices": [{"index": 0, "message": msg, "finish_reason": finish}],
        "usage": {"prompt_tokens": 100, "completion_tokens": 50,
                  "total_tokens": 150,
                  "completion_tokens_details": {"reasoning_tokens": 10}},
    }


def _tool_call(name, arguments, call_id="call_1"):
    return {"id": call_id, "type": "function",
            "function": {"name": name, "arguments": arguments}}


def make_completion(payload: dict) -> dict:
    with STATE["lock"]:
        STATE["requests"] += 1
        n = STATE["requests"]

    msgs = payload.get("messages") or []
    prompt = " ".join(m.get("content") or "" for m in msgs if m.get("role") == "user")
    pl = prompt.lower()
    has_tools = bool(payload.get("tools"))
    # count prior assistant tool_call rounds for this conversation
    rounds = sum(1 for m in msgs if m.get("role") == "assistant" and m.get("tool_calls"))
    tool_results = [m for m in msgs if m.get("role") == "tool"]

    # --- transient failure to exercise retries: 500 the first request of
    #     every fresh conversation (user-only messages, no assistant/tool) ---
    fresh = (not rounds and not tool_results
             and sum(1 for m in msgs if m.get("role") == "user") == 1)
    if fresh:
        with STATE["lock"]:
            STATE["flaked"] = STATE.get("flaked", set())
            key = prompt[:120]
            if key not in STATE["flaked"]:
                STATE["flaked"].add(key)
                raise TransientError("stub: simulated transient 500")

    # --- devops: docker triage scripted tool chain --------------------------
    if "docker" in pl and ("crash" in pl or "down" in pl or "logs" in pl):
        if has_tools and rounds == 0:
            return _resp(_chat_msg(content=None,
                                   tool_calls=[_tool_call("docker_ps", "{}")]),
                         finish="tool_calls")
        if has_tools and rounds == 1:
            return _resp(_chat_msg(content=None, tool_calls=[
                _tool_call("docker_logs", json.dumps({"container": "radarr"}))]),
                         finish="tool_calls")
        # final answer after tools have run
        return _resp(_chat_msg(
            content=("The crash-looping container is radarr. Its logs show an "
                     "OOM kill (exit 137) — the kernel killed it for memory.")))

    # --- devops: malformed-JSON exercise (compose edit, round 1) -----------
    if "compose" in pl and has_tools and rounds == 1:
        return _resp(_chat_msg(content=None, tool_calls=[
            _tool_call("fs_read", "{broken json")]), finish="tool_calls")

    if has_tools:
        # generic devops fallback: answer directly
        return _resp(_chat_msg(content="I could not complete the task with the tools."))

    # --- coding: log parser -------------------------------------------------
    if "parse_line" in pl or "nginx" in pl and "combined" in pl:
        return _resp(_chat_msg(content=(
            "```python\n"
            "import re\n\n"
            "LINE = re.compile(\n"
            "    r'^(?P<ip>\\S+) \\S+ (?P<user>\\S+) \\[(?P<time>[^\\]]+)\\] '\n"
            "    r'\"(?P<request>[^\"]*)\" (?P<status>\\d{3}) (?P<bytes>\\d+|-) '\n"
            "    r'\"(?P<referer>[^\"]*)\" \"(?P<ua>[^\"]*)\"$')\n\n"
            "def parse_line(line):\n"
            "    line = (line or '').strip()\n"
            "    if not line:\n"
            "        return None\n"
            "    m = LINE.match(line)\n"
            "    if not m:\n"
            "        return None\n"
            "    d = m.groupdict()\n"
            "    return {'ip': d['ip'],\n"
            "            'user': None if d['user'] == '-' else d['user'],\n"
            "            'time': d['time'], 'request': d['request'],\n"
            "            'status': int(d['status']),\n"
            "            'bytes': None if d['bytes'] == '-' else int(d['bytes']),\n"
            "            'referer': d['referer'], 'user_agent': d['ua']}\n"
            "```\n")))

    # --- coding: slugify bugfix ---------------------------------------------
    if "slugify" in pl:
        return _resp(_chat_msg(content=(
            "```python\n"
            "import re\nimport unicodedata\n\n"
            "def slugify(text):\n"
            "    text = unicodedata.normalize('NFKD', text or '')\n"
            "    text = text.encode('ascii', 'ignore').decode('ascii')\n"
            "    text = re.sub(r'[^a-z0-9]+', '-', text.lower())\n"
            "    return text.strip('-')\n"
            "```\n")))

    # --- coding: refactor ----------------------------------------------------
    if "parse_duration" in pl or "refactor" in pl:
        return _resp(_chat_msg(content=(
            "```python\n"
            "import re\n\n"
            "UNITS = {'h': 3600, 'm': 60, 's': 1}\n"
            "PART = re.compile(r'(\\d+)([hms])')\n\n"
            "def parse_duration(text):\n"
            "    parts = PART.findall(text or '')\n"
            "    if not parts or PART.sub('', text or ''):\n"
            "        raise ValueError(f'bad duration: {text!r}')\n"
            "    seen = set()\n"
            "    total = 0\n"
            "    for num, unit in parts:\n"
            "        if unit in seen:\n"
            "            raise ValueError(f'bad duration: {text!r}')\n"
            "        seen.add(unit)\n"
            "        total += int(num) * UNITS[unit]\n"
            "    if not total:\n"
            "        raise ValueError(f'bad duration: {text!r}')\n"
            "    return total\n"
            "```\n")))

    # --- copywriting: release notes -------------------------------------------
    if "release notes" in pl or "nightvault" in pl:
        return _resp(_chat_msg(content=(
            "NightVault 2.4 keeps your photos and files safe with encrypted "
            "offsite mirrors, so a fried drive never means a bad day. New "
            "per-folder restore points let you undo a bad sync in seconds, and "
            "dedup now runs twice as fast on big libraries. Existing configs "
            "upgrade automatically. Update tonight and let the new engine "
            "prove itself on your largest share — your future self will thank "
            "you when a drive dies and NightVault just keeps smiling through "
            "the whole restore, quietly, without drama, exactly as backups "
            "should behave when nobody is watching over them at all, ever.")))

    # --- copywriting: incident blurb ------------------------------------------
    if "status-page" in pl or "incident" in pl and "update" in pl:
        return _resp(_chat_msg(content=(
            "The media pipeline was unavailable for about 40 minutes. A docker "
            "image pull failed during a scheduled update and the service could "
            "not start. It is fully restored now and serving normally. No data "
            "was lost. We are pinning image versions to prevent a repeat.")))

    # --- planning: NAS migration -----------------------------------------------
    if "migration" in pl or "nas" in pl:
        return _resp(_chat_msg(content=(
            "1. Preflight: inventory shares and verify capacity and rsnapshot "
            "versions on both NAS units.\n"
            "2. Initial copy: rsync -a the full tree to the new NAS over the "
            "LAN while the old NAS stays live.\n"
            "3. Take an rsnapshot snapshot to fix a consistent baseline.\n"
            "4. Final delta sync: re-run rsync to move only changed files.\n"
            "5. Verify: rsync -c checksum pass and spot-check restores.\n"
            "6. Cutover: repoint SMB clients to the new NAS during a quiet "
            "window.\n"
            "7. Rollback: keep the old NAS powered for two weeks; revert by "
            "pointing clients back if anything looks wrong.")))

    # --- planning: incident response -------------------------------------------
    if "on-call" in pl or "incident-response" in pl or "backup job" in pl:
        return _resp(_chat_msg(content=(
            "1. Triage: read the restic job log and system log on backup-01 "
            "for the failing error.\n"
            "2. Check disk space on the USB target with df; a full target is "
            "the usual suspect.\n"
            "3. Run restic check --repo to confirm repository health.\n"
            "4. Fix: free space, replace or remount the drive, repair the repo "
            "if needed.\n"
            "5. Verify: run the job manually and confirm a fresh snapshot "
            "lands.\n"
            "6. Prevent: add a disk-usage cron alert and job-failure "
            "notification.")))

    return _resp(_chat_msg(content="Stub: no canned response for this prompt."))


class TransientError(Exception):
    pass


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            self._send(200, MODELS)
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._send(400, {"error": "bad json"})
            return
        if not self.path.rstrip("/").endswith("/chat/completions"):
            self._send(404, {"error": "not found"})
            return
        try:
            self._send(200, make_completion(payload))
        except TransientError:
            self._send(500, {"error": "stub transient failure"})


def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"stub endpoint listening on http://127.0.0.1:{port}/v1", flush=True)
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
