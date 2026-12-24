"""Matrix adapter for :mod:`continuity_runner`.

This module intentionally imports ``server`` lazily.  The runner and its tests
can therefore be used without starting FastAPI or its worker threads, while the
production adapter reuses the existing job registry, flow functions, ComfyUI
input staging, ffmpeg helpers, and metering ledger.

Child steps are synchronous inline work, not queue entries.  They receive
separate job directories and terminal ledger records, but the parent continuity
job retains the only FIFO slot.  This avoids the classic parent-waits-for-child
deadlock when MAX_CONCURRENT_JOBS=1.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import audiobooks as ab


class MatrixContinuityExecutor:
    def __init__(self, parent_jid: str, manifest_path: Path, *, user=None, client=None):
        self.parent_jid = parent_jid
        self.manifest_path = Path(manifest_path)
        self.user = user
        self.client = client

    @staticmethod
    def _server():
        import server as s
        return s

    def _base_job_dir(self):
        s = self._server()
        return (s.JOB_DIR / self.parent_jid).resolve()

    def _resolve_artifact(self, path) -> Path:
        """Resolve an existing artifact without allowing escape from media_jobs."""
        s = self._server()
        raw = Path(str(path)).expanduser()
        if not raw.is_absolute():
            raw = s.RUN_DIR / raw
        resolved = raw.resolve()
        base = s.JOB_DIR.resolve()
        if resolved != base and base not in resolved.parents:
            raise ValueError(f"continuity artifact escapes media_jobs: {path}")
        if not resolved.is_file():
            raise FileNotFoundError(f"continuity artifact not found: {resolved}")
        return resolved

    def save_manifest(self, manifest: dict) -> None:
        s = self._server()
        base = self._base_job_dir()
        destination = self.manifest_path.resolve()
        if destination != base and base not in destination.parents:
            raise ValueError("continuity manifest escapes the parent job directory")
        destination.parent.mkdir(parents=True, exist_ok=True)
        ab.atomic_write_text(
            destination, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

    def artifact_exists(self, path: str) -> bool:
        try:
            resolved = self._resolve_artifact(path)
            return resolved.stat().st_size > 0
        except (OSError, ValueError, TypeError):
            return False

    def _payload(self, payload: dict, step_id: str) -> dict:
        result = dict(payload)
        result.update({
            "user": self.user, "client": self.client,
            "continuity_parent": self.parent_jid, "continuity_step": step_id,
        })
        return result

    def _run_child(self, flow: str, payload: dict, step_id: str, *, extra=None) -> dict:
        """Run an existing flow inline and give it a normal terminal job record."""
        s = self._server()
        payload = self._payload(payload, step_id)
        jid = s.new_job(flow, payload)
        s.set_status(jid, "running", started=time.time())
        try:
            result = s.FLOW_MAP[flow](payload, jid, **(extra or {}))
        except (subprocess.TimeoutExpired, TimeoutError) as exc:
            s.set_status(jid, "timeout", error=f"timeout: {exc}")
            s.metering.record_job(s.JOBS[jid])
            raise
        except Exception as exc:
            s.set_status(jid, "error", error=f"{type(exc).__name__}: {exc}")
            s.metering.record_job(s.JOBS[jid])
            raise
        s.set_status(jid, "done", output=result)
        s.metering.record_job(s.JOBS[jid])
        return {"job_id": jid, "output": result}

    def _stage_keyframe(self, source: str, step_id: str, role: str) -> str:
        s = self._server()
        src = self._resolve_artifact(source)
        # Do not use an upload's original filename here: extracted frames and
        # reference images can share names across windows/jobs.
        digest = hashlib.sha1(step_id.encode("utf-8")).hexdigest()[:10]
        safe_role = re.sub(r"[^A-Za-z0-9_-]", "_", role)[:24]
        suffix = src.suffix.lower()
        if suffix not in (".png", ".jpg", ".jpeg", ".webp"):
            suffix = ".png"
        name = f"continuity_{digest}_{safe_role}{suffix}"
        input_dir = s.JOB_DIR / self.parent_jid / "input"
        input_dir.mkdir(parents=True, exist_ok=True)
        destination = input_dir / name
        destination_resolved = destination.resolve()
        if destination.is_symlink() or s.JOB_DIR.resolve() not in destination_resolved.parents:
            raise ValueError("continuity keyframe destination escapes media_jobs")
        if src != destination_resolved:
            shutil.copy2(src, destination)
        s.copy_to_comfy_input(self.parent_jid, name)
        return name

    def render_window(self, shot: dict, *, step_id: str) -> dict:
        model = shot["model"]
        start_name = self._stage_keyframe(shot["keyframe"], step_id, "start")
        end_source = shot.get("end_keyframe")
        if end_source:
            if model == "ltxv2b":
                raise ValueError("end_keyframe is Wan-only")
            end_name = self._stage_keyframe(end_source, step_id, "end")
        elif shot.get("action") == "early_object_hold":
            if model not in ("wan14b", "wan14b_fast"):
                raise ValueError("early_object_hold requires Wan FLF2V")
            end_name = start_name
        else:
            end_name = None
        payload = {
            "prompt": shot["prompt"], "model": model,
            "width": shot["width"], "height": shot["height"],
            "frames": shot["frames"], "fps": shot["fps"], "seed": shot["seed"],
            "end_keyframe_name": end_name,
        }
        return self._run_child(
            "shots", payload, step_id, extra={"keyframe_name": start_name})

    def extract_frame(self, source: str, frame: int, *, step_id: str) -> dict:
        # Resolve before creating a child so bad paths fail without leaving a
        # queued/orphaned job record.
        resolved = self._resolve_artifact(source)
        return self._run_child(
            "extract_frame", {"source": str(resolved), "frame": int(frame)}, step_id)

    def assemble(self, shots: list[dict], settings: dict, *, step_id: str) -> dict:
        resolved_shots = []
        for spec in shots:
            if not isinstance(spec, dict) or not spec.get("path"):
                raise ValueError("continuity assembly shots must be objects with paths")
            resolved = dict(spec)
            resolved["path"] = str(self._resolve_artifact(spec["path"]))
            resolved_shots.append(resolved)
        payload = {
            "shots": resolved_shots, "width": settings["width"],
            "height": settings["height"], "fps": settings["fps"],
        }
        return self._run_child("assemble", payload, step_id)

    def qc_montage(self, source: str, *, step_id: str, n: int = 3) -> dict:
        resolved = self._resolve_artifact(source)
        return self._run_child(
            "qc_montage", {"source": str(resolved), "n": int(n), "label": True,
                           "width": 480, "height": 270}, step_id)

    def montage_images(self, images: list[str], *, step_id: str, cols: int) -> dict:
        resolved = [str(self._resolve_artifact(path)) for path in images]
        return self._run_child(
            "montage_image", {"images": resolved, "cols": int(cols), "rows": 1,
                              "label": True, "width": 480, "height": 270}, step_id)

    def probe_video(self, path: str) -> dict:
        s = self._server()
        return s._probe_summary(self._resolve_artifact(path))

    def motion_qc(self, source: str, options: dict, *, step_id: str) -> dict:
        resolved = self._resolve_artifact(source)
        payload = {**dict(options), "source": str(resolved)}
        return self._run_child("motion_qc", payload, step_id)
