#!/usr/bin/env python3
"""Unit tests for submit-time validation of POST /extract_frame (Films B2).

Pure: no server started, no GPU, no ffmpeg, no HTTP, no docker. Imports the
pure function `validate_extract_frame_payload` from server.py directly.

Run from the media-pipeline/ directory (same pattern as test_t1_t4.py):
  python -m pytest test_extract_frame_validation.py -v
or with a bare interpreter (no pytest needed):
  python3 test_extract_frame_validation.py
"""
import ast
import sys
from pathlib import Path

HERE = Path(__file__).parent
SERVER = HERE / "server.py"


def _load_validate():
    """Import validate_extract_frame_payload from server.py.

    Prefers a normal module import (works where fastapi is installed, e.g.
    the pipeline venv/container). Falls back to AST extraction of the pure
    function and exec-ing it in a clean namespace (works on a bare host
    with no fastapi — the function has no module-level dependencies, so
    this starts nothing and touches no I/O)."""
    sys.path.insert(0, str(HERE))
    try:
        import server
        return server.validate_extract_frame_payload
    except ImportError:
        tree = ast.parse(SERVER.read_text())
        fn = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef)
                  and n.name == "validate_extract_frame_payload")
        ns = {}
        exec(compile(ast.Module(body=[fn], type_ignores=[]),
                     str(SERVER), "exec"), ns)
        return ns["validate_extract_frame_payload"]


validate_extract_frame_payload = _load_validate()

FRAME_HINT = ('frame must be an int frame index - use positions: '
              '["last"] for named frames')
N_MSG = "n must be an int (evenly-spaced frame count)"
TIME_MSG = "time must be a number (seconds)"
POSITIONS_MSG = 'positions must be a list of "first"/"middle"/"last"'
ONE_OF_MSG = ("provide exactly one of: frame (int), time (s), "
              "positions (list), n (int even-spacing)")


def _err(payload):
    return validate_extract_frame_payload(payload)


# --- rule 2: frame ---------------------------------------------------------

def test_frame_last_string_rejected_with_hint():
    """Regression case: frame=\"last\" used to pass submit and die
    mid-flight with ValueError: invalid literal for int() ..."""
    assert _err({"source": "x.mp4", "frame": "last"}) == FRAME_HINT


def test_frame_abc_rejected_with_hint():
    assert _err({"source": "x.mp4", "frame": "abc"}) == FRAME_HINT


def test_frame_int_valid():
    assert _err({"source": "x.mp4", "frame": 5}) is None


def test_frame_int_parsing_string_valid():
    """String that parses as int is accepted (preserves old behavior:
    the worker does int(frame))."""
    assert _err({"source": "x.mp4", "frame": "5"}) is None


def test_frame_bool_rejected():
    assert _err({"source": "x.mp4", "frame": True}) == FRAME_HINT


# --- rule 3: n -------------------------------------------------------------

def test_n_abc_rejected():
    assert _err({"source": "x.mp4", "n": "abc"}) == N_MSG


def test_n_int_valid():
    assert _err({"source": "x.mp4", "n": 3}) is None


def test_n_bool_rejected():
    assert _err({"source": "x.mp4", "n": True}) == N_MSG


# --- rule 4: time ----------------------------------------------------------

def test_time_float_valid():
    assert _err({"source": "x.mp4", "time": 2.5}) is None


def test_time_int_valid():
    assert _err({"source": "x.mp4", "time": 2}) is None


def test_time_string_rejected():
    assert _err({"source": "x.mp4", "time": "2.5"}) == TIME_MSG


def test_time_bool_rejected():
    assert _err({"source": "x.mp4", "time": True}) == TIME_MSG


# --- rule 5: positions -----------------------------------------------------

def test_positions_list_valid():
    assert _err({"source": "x.mp4", "positions": ["first", "last"]}) is None


def test_positions_unknown_entry_rejected():
    assert _err({"source": "x.mp4", "positions": ["first", "top"]}) == POSITIONS_MSG


def test_positions_string_rejected():
    assert _err({"source": "x.mp4", "positions": "last"}) == POSITIONS_MSG


def test_positions_non_string_entry_rejected():
    assert _err({"source": "x.mp4", "positions": [1]}) == POSITIONS_MSG


# --- rule 1: exactly one of the four ---------------------------------------

def test_zero_fields_rejected():
    assert _err({"source": "x.mp4"}) == ONE_OF_MSG


def test_two_fields_rejected():
    assert _err({"source": "x.mp4", "frame": 5, "time": 2.5}) == ONE_OF_MSG


def test_null_field_counts_as_absent():
    """A key with a null value does not count as present."""
    assert _err({"source": "x.mp4", "frame": 5, "time": None}) is None


# --- fully valid single-field payloads --------------------------------------

def test_valid_positions_middle():
    assert _err({"source": "x.mp4", "positions": ["middle"]}) is None


def test_valid_time():
    assert _err({"source": "x.mp4", "time": 0.0}) is None


if __name__ == "__main__":
    tests = sorted((n, f) for n, f in list(globals().items())
                   if n.startswith("test_") and callable(f))
    failed = 0
    for name, f in tests:
        try:
            f()
            print(f"PASS {name}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {name}: {e!r}")
    total = len(tests)
    print(f"\n{total - failed}/{total} passed")
    sys.exit(1 if failed else 0)
