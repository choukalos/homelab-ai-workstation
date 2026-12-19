"""Hidden-test graders for the 3 coding tasks (suite v1).

Contract:
  grade_coding(task_id, candidate_text) -> {"det_score": float 0..1,
                                            "passed": int, "total": int,
                                            "failures": [...], "error": str|None}

The candidate's final message is scanned for a Python code block (longest
fenced block wins; bare text is the fallback). The code is written to a temp
dir and exercised by a per-task hidden test suite in a SUBPROCESS with a hard
timeout, so candidate code can neither hang the collector nor touch suite
state. det_score = passed/total (0.0 on timeout/crash/import failure).

Hidden tests live in this file — they are "hidden" from the candidate model
(never included in the task prompt), not secret from the repo.
"""
from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

FENCE_RE = re.compile(r"```(?:python|py)?\s*\n(.*?)```", re.DOTALL)

TEST_TIMEOUT_S = 30


def extract_python(text: str) -> str:
    """Pull candidate code out of a chat message: longest fenced block, else
    the whole text (models often reply with bare code)."""
    blocks = [m.group(1) for m in FENCE_RE.finditer(text or "")]
    if blocks:
        return max(blocks, key=len)
    return (text or "").strip()


# ---------------------------------------------------------------------------
# Hidden test suites: per-task test sources spliced into a subprocess runner
# that imports the candidate module and prints PASS/FAIL + a RESULT line.
# ---------------------------------------------------------------------------

_RUNNER_TEMPLATE = r'''
import sys, importlib.util, traceback

spec = importlib.util.spec_from_file_location("candidate", sys.argv[1])
candidate = importlib.util.module_from_spec(spec)
try:
    spec.loader.exec_module(candidate)
except Exception:
    traceback.print_exc()
    print("RESULT passed=0 total=1 error=import")
    sys.exit(0)

_passed = 0
_total = 0

def check(name, fn):
    global _passed, _total
    _total += 1
    try:
        fn()
        _passed += 1
        print(f"PASS {name}")
    except Exception as e:
        print(f"FAIL {name}: {e}")

TESTS
print(f"RESULT passed={_passed} total={_total}")
'''

# --- task 1: nginx log parser ------------------------------------------------

_LOG_PARSER_TESTS = r'''
LINE_OK = '192.168.1.50 - - [19/Dec/2026:14:03:22 +0000] "GET /api/status HTTP/1.1" 200 512 "https://homelab.lan/" "curl/8.5.0"'
LINE_BYTES_DASH = '10.0.0.7 - alice [19/Dec/2026:14:04:01 +0000] "POST /api/upload HTTP/1.1" 201 - "https://homelab.lan/up" "Mozilla/5.0"'
LINE_REQ_SPACES = '10.0.0.8 - - [19/Dec/2026:14:05:00 +0000] "GET /deeply/nested path with spaces?q=1 HTTP/1.1" 404 0 "-" "wget/1.21"'

def t_basic():
    r = candidate.parse_line(LINE_OK)
    assert r is not None, "valid line returned None"
    assert r["ip"] == "192.168.1.50", r
    assert r["status"] == 200 and isinstance(r["status"], int), r
    assert r["bytes"] == 512, r
    assert "GET /api/status" in r["request"], r

def t_bytes_dash():
    r = candidate.parse_line(LINE_BYTES_DASH)
    assert r is not None and r["bytes"] is None, r
    assert r["user"] == "alice", r

def t_request_spaces():
    r = candidate.parse_line(LINE_REQ_SPACES)
    assert r is not None, r
    assert "path with spaces" in r["request"], r
    assert r["status"] == 404, r

def t_malformed_brackets():
    assert candidate.parse_line('192.168.1.1 - - 19/Dec/2026:14:03:22 +0000] "GET / HTTP/1.1" 200 5 "-" "-"') is None

def t_empty_and_garbage():
    assert candidate.parse_line("") is None
    assert candidate.parse_line("hello world") is None
    assert candidate.parse_line("   ") is None

def t_bad_status():
    assert candidate.parse_line('1.2.3.4 - - [19/Dec/2026:14:03:22 +0000] "GET / HTTP/1.1" abc 5 "-" "-"') is None

check("basic line", t_basic)
check("bytes dash + user", t_bytes_dash)
check("request with spaces", t_request_spaces)
check("missing bracket -> None", t_malformed_brackets)
check("empty/garbage -> None", t_empty_and_garbage)
check("non-numeric status -> None", t_bad_status)
'''

# --- task 2: slugify bugfix ---------------------------------------------------

_SLUGIFY_TESTS = r'''
def t_plain():
    assert candidate.slugify("Hello World") == "hello-world"

def t_repeat_spaces():
    assert candidate.slugify("  Multiple   Spaces  ") == "multiple-spaces"

def t_unicode():
    assert candidate.slugify("Crème Brûlée") == "creme-brulee"

def t_empty():
    assert candidate.slugify("") == ""

def t_punct_only():
    assert candidate.slugify("!!!???") == ""

def t_mixed():
    assert candidate.slugify("Hello, World! 2026") == "hello-world-2026"

def t_returns_str():
    assert isinstance(candidate.slugify("Any Thing"), str)

check("plain", t_plain)
check("repeated spaces collapse", t_repeat_spaces)
check("unicode accents folded", t_unicode)
check("empty input", t_empty)
check("punctuation-only -> empty", t_punct_only)
check("mixed punctuation", t_mixed)
check("always returns str", t_returns_str)
'''

# --- task 3: parse_duration refactor ------------------------------------------

_REFACTOR_TESTS = r'''
import ast, inspect

STARTER_AST = __import__("json").loads(__import__("os").environ["STARTER_AST_JSON"])

def t_exists():
    assert hasattr(candidate, "parse_duration"), "parse_duration missing"
    assert callable(candidate.parse_duration)

def t_behaviour():
    cases = [("1h30m", 5400), ("45s", 45), ("2h", 7200), ("1h2m3s", 3723),
             ("30s", 30), ("1h0m1s", 3601), ("59s", 59)]
    for text, want in cases:
        got = candidate.parse_duration(text)
        assert got == want, f"parse_duration({text!r}) = {got}, want {want}"

def t_bad_input():
    for bad in ["abc", "1x", "1h2q", "h"]:
        try:
            candidate.parse_duration(bad)
        except (ValueError, TypeError):
            pass
        else:
            raise AssertionError(f"parse_duration({bad!r}) did not raise")

def t_refactored():
    src = inspect.getsource(candidate) if hasattr(candidate, "__file__") else ""
    import os
    starter_dump = STARTER_AST
    cur_dump = ast.dump(ast.parse(src)) if src else ""
    assert cur_dump and cur_dump != starter_dump, "code is identical to the starter — not refactored"

check("parse_duration exists", t_exists)
check("behaviour preserved", t_behaviour)
check("bad input raises", t_bad_input)
check("actually refactored (AST differs)", t_refactored)
'''

_TEST_SUITES = {
    "code_log_parser": _LOG_PARSER_TESTS,
    "code_bugfix": _SLUGIFY_TESTS,
    "code_refactor": _REFACTOR_TESTS,
}


def _runner_source(task_id: str) -> str:
    return _RUNNER_TEMPLATE.replace("TESTS", _TEST_SUITES[task_id])


def grade_coding(task_id: str, candidate_text: str) -> dict:
    """Run hidden tests against candidate code extracted from candidate_text."""
    if task_id not in _TEST_SUITES:
        return {"det_score": 0.0, "passed": 0, "total": 0,
                "failures": [], "error": f"unknown coding task {task_id!r}"}
    code = extract_python(candidate_text)
    if not code.strip():
        return {"det_score": 0.0, "passed": 0, "total": 0,
                "failures": [], "error": "no code found in candidate output"}

    with tempfile.TemporaryDirectory(prefix="wb-code-") as td:
        td = Path(td)
        cand = td / "candidate.py"
        cand.write_text(code)
        runner = td / "runner.py"
        runner.write_text(_runner_source(task_id))

        env = dict(os.environ)
        if task_id == "code_refactor":
            # starter AST for the "actually refactored" structural check
            from .suite_v1 import TASKS_BY_ID
            starter_src = TASKS_BY_ID[task_id].starter_code or ""
            env["STARTER_AST_JSON"] = json.dumps(ast.dump(ast.parse(starter_src)))

        try:
            proc = subprocess.run(
                [sys.executable, str(runner), str(cand)],
                capture_output=True, text=True, timeout=TEST_TIMEOUT_S,
                cwd=td, env=env,
            )
        except subprocess.TimeoutExpired:
            return {"det_score": 0.0, "passed": 0, "total": 0,
                    "failures": ["timeout"], "error": f"tests timed out after {TEST_TIMEOUT_S}s"}

        out = proc.stdout
        m = re.search(r"RESULT passed=(\d+) total=(\d+)", out)
        if not m:
            err = (proc.stderr or out).strip().splitlines()
            return {"det_score": 0.0, "passed": 0, "total": 0,
                    "failures": ["crash"], "error": (err[-1] if err else "no RESULT line")[:300]}
        passed, total = int(m.group(1)), int(m.group(2))
        failures = [ln for ln in out.splitlines() if ln.startswith("FAIL")]
        return {
            "det_score": round(passed / total, 4) if total else 0.0,
            "passed": passed, "total": total, "failures": failures,
            "error": None,
        }
