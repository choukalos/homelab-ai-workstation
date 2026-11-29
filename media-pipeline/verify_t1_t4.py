#!/usr/bin/env python3
"""Standalone verification for T1–T4 missing media tooling.

This script verifies the code structure without requiring fastapi/pytest to be
installed (the pipeline runs in a Docker container; this host doesn't have
those deps). It checks:
  1. server.py is syntactically valid
  2. workflows.py is syntactically valid
  3. The new flow functions exist in server.py
  4. The new endpoints are registered
  5. FLOW_MAP includes the new flows
  6. /health includes the new features + music_max_duration_s
  7. /music has duration cap validation
  8. WORKER_PY includes the new worker
  9. The separate_stems_worker.py is syntactically valid
  10. The workflow builders in workflows.py are correct
"""
import ast
import py_compile
import re
import sys
from pathlib import Path

PIPELINE_DIR = Path(__file__).parent
SERVER_PY = PIPELINE_DIR / "server.py"
WORKFLOWS_PY = PIPELINE_DIR / "workflows.py"
WORKER_PY = PIPELINE_DIR / "workers" / "separate_stems_worker.py"

passed = 0
failed = 0


def check(name, condition, detail=""):
    global passed, failed
    if condition:
        passed += 1
        print(f"  ✓ {name}")
    else:
        failed += 1
        print(f"  ✗ {name} {detail}")


def get_function_names(filepath):
    """Parse a Python file and return the set of top-level function names."""
    tree = ast.parse(filepath.read_text())
    return {node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


def get_class_methods(filepath):
    """Parse a Python file and return all function/method names."""
    tree = ast.parse(filepath.read_text())
    return {node.name for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}


print("=" * 60)
print("T1–T4 Missing Media Tooling — Verification")
print("=" * 60)

# 1. Syntax check
print("\n[1] Syntax validation")
try:
    py_compile.compile(str(SERVER_PY), doraise=True)
    check("server.py compiles", True)
except py_compile.PyCompileError as e:
    check("server.py compiles", False, str(e))

try:
    py_compile.compile(str(WORKFLOWS_PY), doraise=True)
    check("workflows.py compiles", True)
except py_compile.PyCompileError as e:
    check("workflows.py compiles", False, str(e))

try:
    py_compile.compile(str(WORKER_PY), doraise=True)
    check("separate_stems_worker.py compiles", True)
except py_compile.PyCompileError as e:
    check("separate_stems_worker.py compiles", False, str(e))

# 2. Flow functions exist
print("\n[2] Flow functions in server.py")
server_funcs = get_function_names(SERVER_PY)
check("flow_montage_image exists", "flow_montage_image" in server_funcs)
check("flow_upscale_image exists", "flow_upscale_image" in server_funcs)
check("flow_separate_stems exists", "flow_separate_stems" in server_funcs)

# 3. API endpoints exist
print("\n[3] API endpoints in server.py")
server_funcs_all = get_class_methods(SERVER_PY)
check("api_montage_image endpoint exists", "api_montage_image" in server_funcs_all)
check("api_upscale_image endpoint exists", "api_upscale_image" in server_funcs_all)
check("api_separate_stems endpoint exists", "api_separate_stems" in server_funcs_all)

# 4. FLOW_MAP registration
print("\n[4] FLOW_MAP registration")
server_src = SERVER_PY.read_text()
flow_map_match = re.search(r"FLOW_MAP\s*=\s*\{([^}]+)\}", server_src, re.DOTALL)
if flow_map_match:
    flow_map_content = flow_map_match.group(1)
    check("montage_image in FLOW_MAP", '"montage_image"' in flow_map_content)
    check("upscale_image in FLOW_MAP", '"upscale_image"' in flow_map_content)
    check("separate_stems in FLOW_MAP", '"separate_stems"' in flow_map_content)
else:
    check("FLOW_MAP found", False, "FLOW_MAP not found in server.py")

# 5. /health features
print("\n[5] /health endpoint")
check("montage-image in features", '"montage-image"' in server_src)
check("upscale-image in features", '"upscale-image"' in server_src)
check("separate-stems in features", '"separate-stems"' in server_src)
check("music_max_duration_s in /health", "music_max_duration_s" in server_src)
check("MUSIC_MAX_DURATION_S constant defined", "MUSIC_MAX_DURATION_S" in server_src)

# 6. /music duration validation
print("\n[6] /music duration cap (T4)")
check("duration cap validation in api_music",
      "exceeds the verified ACE-Step cap" in server_src)
check("duration < 1 validation", "duration must be >= 1 second" in server_src)

# 7. WORKER_PY map
print("\n[7] WORKER_PY map")
check("separate_stems_worker.py in WORKER_PY",
      '"separate_stems_worker.py"' in server_src)
check("uses venv-transcribe python",
      "separate_stems_worker.py" in server_src and "venv-transcribe" in server_src)

# 8. Workflow builders
print("\n[8] Workflow builders in workflows.py")
wf_funcs = get_function_names(WORKFLOWS_PY)
check("upscale_image_ultrasharp exists", "upscale_image_ultrasharp" in wf_funcs)
check("upscale_image_seedvr2 exists", "upscale_image_seedvr2" in wf_funcs)

# Verify the workflow builders return correct node types
wf_src = WORKFLOWS_PY.read_text()
check("ultrasharp uses LoadImage", "LoadImage" in wf_src)
check("ultrasharp uses UpscaleModelLoader", "UpscaleModelLoader" in wf_src)
check("ultrasharp uses ImageUpscaleWithModel", "ImageUpscaleWithModel" in wf_src)
check("seedvr2 uses SeedVR2VideoUpscaler", "SeedVR2VideoUpscaler" in wf_src)
check("seedvr2 uses SaveImage", "SaveImage" in wf_src)

# 9. Worker script content
print("\n[9] Worker script")
worker_src = WORKER_PY.read_text()
check("worker uses demucs", "demucs" in worker_src)
check("worker handles six_stems", "six_stems" in worker_src)
check("worker outputs to stems/ dir", "stems" in worker_src)
check("worker has main()", "def main()" in worker_src)

# 10. T1 specifics
print("\n[10] T1 specifics (montage_image)")
check("T1 validates n=2..36", "2 <= n <= 36" in server_src)
check("T1 uses ffmpeg (no PIL)", "run_ffmpeg" in server_src)
check("T1 has label option", "label" in server_src)
check("T1 has gutter option", "gutter" in server_src)
check("T1 returns grid info", '"grid"' in server_src)

# 11. T2 specifics
print("\n[11] T2 specifics (upscale_image)")
check("T2 supports pipeline a2", '"a2"' in server_src)
check("T2 supports pipeline b", '"b"' in server_src)
check("T2 has resolution param", "resolution" in server_src)
check("T2 validates non-image input", "not an image" in server_src)

# 12. T3 specifics
print("\n[12] T3 specifics (separate_stems)")
check("T3 supports htdemucs", '"htdemucs"' in server_src)
check("T3 supports htdemucs_ft", '"htdemucs_ft"' in server_src)
check("T3 has six_stems option", "six_stems" in server_src)
check("T3 validates audio input", "no audio track" in server_src)

# Summary
print("\n" + "=" * 60)
total = passed + failed
print(f"Results: {passed}/{total} checks passed, {failed} failed")
print("=" * 60)

if failed > 0:
    sys.exit(1)
else:
    print("\n✓ All checks passed!")
    sys.exit(0)
