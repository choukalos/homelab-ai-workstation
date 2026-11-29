#!/usr/bin/env python3
"""Stem separation worker: audio -> vocal/instrumental stems (demucs).

Runs inside the comfyui container (venv-transcribe python — same venv as the
transcribe worker, which already has demucs installed).

Modes:
  - Four-stem (default): vocals + accompaniment (drums+bass+other combined)
  - Six-stem (--six-stems true): vocals, drums, bass, other

Output: <out-dir>/stems/<name>.wav for each stem.

Usage:
  python separate_stems_worker.py --path /comfy/mnt/.../input.wav \
      --out-dir /comfy/mnt/.../job_id --model htdemucs --six-stems false
"""
import argparse
import os
import subprocess
import sys
import time


def log(msg):
    print(f"[separate_stems] {msg}", flush=True)


def die(msg):
    raise RuntimeError(msg)


def main():
    ap = argparse.ArgumentParser(description="Demucs stem separation worker")
    ap.add_argument("--path", required=True, help="source audio file (container path)")
    ap.add_argument("--out-dir", required=True, help="job output dir (container path)")
    ap.add_argument("--model", default="htdemucs",
                    help="demucs model name (htdemucs | htdemucs_ft)")
    ap.add_argument("--six-stems", default="false",
                    help="if true, output 4 stems (vocals/drums/bass/other); "
                         "if false, output 2 stems (vocals/accompaniment)")
    a = ap.parse_args()

    out_dir = a.out_dir
    stems_dir = os.path.join(out_dir, "stems")
    os.makedirs(stems_dir, exist_ok=True)

    six_stems = a.six_stems.strip().lower() in ("1", "true", "yes")

    # Verify input exists
    if not os.path.isfile(a.path):
        die(f"input not found: {a.path}")

    # Run demucs
    # demucs outputs to: <out>/demucs/<model>/<source_name>/vocals.wav etc.
    demucs_out = os.path.join(out_dir, "demucs")
    log(f"running demucs {a.model} (six_stems={six_stems}) ...")
    t0 = time.time()

    if six_stems:
        # Full 4-stem separation (vocals, drums, bass, other)
        cmd = [sys.executable, "-m", "demucs", "-n", a.model,
               "-o", demucs_out, a.path]
    else:
        # Two-stem mode: vocals + accompaniment (drums+bass+other combined)
        cmd = [sys.executable, "-m", "demucs", "-n", a.model,
               "--two-stems", "vocals",
               "-o", demucs_out, a.path]

    r = subprocess.run(cmd, capture_output=True, text=True, timeout=7200)
    elapsed = time.time() - t0

    if r.returncode != 0:
        die(f"demucs failed (rc={r.returncode}): {r.stderr[-2000:]}")

    # Find the demucs output directory
    # Structure: <demucs_out>/<model>/<source_basename>/vocals.wav
    source_basename = os.path.splitext(os.path.basename(a.path))[0]
    model_dir = os.path.join(demucs_out, a.model)
    if not os.path.isdir(model_dir):
        die(f"demucs output dir not found: {model_dir}")

    # Find the source subdirectory (demucs names it after the source file)
    subdirs = [d for d in os.listdir(model_dir)
               if os.path.isdir(os.path.join(model_dir, d))]
    if not subdirs:
        die(f"no source subdirectory found in {model_dir}")
    src_dir = os.path.join(model_dir, subdirs[0])

    if six_stems:
        # Copy the 4 stems to the output location
        for name in ("vocals", "drums", "bass", "other"):
            src = os.path.join(src_dir, f"{name}.wav")
            if not os.path.isfile(src):
                die(f"expected stem missing: {src}")
            dst = os.path.join(stems_dir, f"{name}.wav")
            subprocess.run(["cp", src, dst], check=True)
            log(f"copied {name}.wav")
    else:
        # Two-stem mode: vocals + no_vocals (accompaniment)
        vocals_src = os.path.join(src_dir, "vocals.wav")
        no_vocals_src = os.path.join(src_dir, "no_vocals.wav")
        if not os.path.isfile(vocals_src):
            die(f"vocals stem missing: {vocals_src}")
        if not os.path.isfile(no_vocals_src):
            die(f"no_vocals stem missing: {no_vocals_src}")
        subprocess.run(["cp", vocals_src, os.path.join(stems_dir, "vocals.wav")], check=True)
        subprocess.run(["cp", no_vocals_src, os.path.join(stems_dir, "accompaniment.wav")], check=True)
        log("copied vocals.wav + accompaniment.wav")

    log(f"done in {elapsed:.0f}s")
    print("OK")


if __name__ == "__main__":
    main()
