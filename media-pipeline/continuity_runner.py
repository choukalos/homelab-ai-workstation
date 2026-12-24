"""Synchronous, resumable orchestration for continuity manifests.

The planner in :mod:`continuity` is deliberately pure.  This module adds the
missing execution state machine, but still performs no media I/O itself: an
``ContinuityExecutor`` adapter supplies artifact existence, flow execution,
probe results, and manifest persistence.  A Matrix adapter can therefore run
one parent job without enqueueing child jobs and waiting on its own FIFO slot.

The runner is synchronous.  An executor result is considered complete only
when its artifact exists; the final artifact is additionally probed by the
adapter.  Saved
``done`` windows are reused only when their video still exists; any broken
chain invalidates downstream state before rendering continues.
"""
from __future__ import annotations

import copy
import hashlib
import json
from typing import Protocol

import continuity as c


class ContinuityExecutionError(RuntimeError):
    """An execution step failed or returned an invalid artifact contract."""

    def __init__(self, message: str, *, window_id: str | None = None, step: str | None = None):
        self.window_id = window_id
        self.step = step
        super().__init__(message)


class ContinuityExecutor(Protocol):
    """Adapter boundary for the existing Matrix workflows.

    Every flow method returns ``{"job_id": str, "output": dict}`` and finishes
    synchronously.  ``save_manifest`` must persist the supplied JSON object
    atomically.  Paths are opaque to this module; the adapter is responsible
    for confining them to approved media roots.
    """

    def save_manifest(self, manifest: dict) -> None: ...
    def artifact_exists(self, path: str) -> bool: ...
    def render_window(self, shot: dict, *, step_id: str) -> dict: ...
    def extract_frame(self, source: str, frame: int, *, step_id: str) -> dict: ...
    def assemble(self, shots: list[dict], settings: dict, *, step_id: str) -> dict: ...
    def qc_montage(self, source: str, *, step_id: str, n: int = 3) -> dict: ...
    def montage_images(self, images: list[str], *, step_id: str, cols: int) -> dict: ...
    def probe_video(self, path: str) -> dict: ...
    def motion_qc(self, source: str, options: dict, *, step_id: str) -> dict: ...


def _output(result: dict, step: str) -> dict:
    if not isinstance(result, dict) or not isinstance(result.get("output"), dict):
        raise ContinuityExecutionError(f"{step}: executor must return an output object", step=step)
    return result["output"]


def _job_id(result: dict, step: str) -> str:
    job_id = result.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise ContinuityExecutionError(f"{step}: executor returned no job_id", step=step)
    return job_id


def _video(output: dict, step: str) -> str:
    video = output.get("video")
    if not isinstance(video, str) or not video.strip():
        raise ContinuityExecutionError(f"{step}: flow returned no video", step=step)
    return video


def _image(output: dict, step: str) -> str:
    image = output.get("image")
    if not isinstance(image, str) or not image.strip():
        raise ContinuityExecutionError(f"{step}: flow returned no image", step=step)
    return image


def _frame(output: dict, step: str) -> str:
    frames = output.get("frames")
    if not isinstance(frames, list) or len(frames) != 1 or not isinstance(frames[0], str):
        raise ContinuityExecutionError(f"{step}: expected exactly one extracted frame", step=step)
    return frames[0]


def _error_text(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    return text[:c.MAX_JOB_ERROR_CHARS]


_EXECUTION_VERSION = 2
_GLOBAL_SIGNATURE_FIELDS = (
    "scene_id", "subject", "model", "width", "height", "frames", "fps", "seed",
    "overlap_frames", "boundary_mode",
)
_WINDOW_SIGNATURE_FIELDS = (
    "id", "action", "steady_hold", "previous_end", "early_objects",
    "start_keyframe", "end_keyframe",
)


def _signature(value) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _execution_signatures(plan: dict) -> dict:
    global_values = {key: plan.get(key) for key in _GLOBAL_SIGNATURE_FIELDS}
    # Prompt text is derived, not stored as a signature field. Bind the prompt
    # contract explicitly so changing compose_prompt() invalidates old windows.
    motion = plan.get("motion") or {}
    global_values["prompt_version"] = (
        c.PROMPT_VERSION if motion.get("enabled") else c.LEGACY_PROMPT_VERSION)
    # Only motion settings that alter the rendered prompt belong in the render
    # signature.  Tracking/threshold changes rerun QC without a GPU re-render.
    if motion.get("enabled"):
        global_values["motion_prompt"] = _signature({
            key: motion.get(key) for key in ("enabled", "direction", "constraints")
        })
    window_values = []
    for window in plan["windows"]:
        values = {key: window.get(key) for key in _WINDOW_SIGNATURE_FIELDS}
        # A missing per-window seed inherits the global seed after validation.
        values["seed"] = window.get("seed", plan["seed"])
        window_values.append(_signature(values))
    return {
        "version": _EXECUTION_VERSION,
        "global": _signature(global_values),
        "windows": window_values,
    }


class ContinuityRunner:
    """Execute one manifest sequentially, saving state after every unit.

    ``retries`` is the number of retries after the first attempt (default one).
    A failed window is marked ``error`` and all downstream windows are cleared;
    later windows are never rendered after that failure.  ``run_qc=False`` is
    useful for deterministic tests and skips all extraction/montage/probe work.
    Visual QC is always reported as pending review, never as a visual pass.
    ``execute(..., resume=False)`` starts fresh and discards supplied terminal
    state; ``resume=True`` is reserved for a manifest loaded from a continuity
    job and is guarded by execution fingerprints.
    """

    def __init__(self, executor: ContinuityExecutor, *, retries: int = 1, run_qc: bool = True):
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 4:
            raise ValueError("retries must be an integer in 0..4")
        if not isinstance(run_qc, bool):
            raise ValueError("run_qc must be boolean")
        self.executor = executor
        self.retries = retries
        self.run_qc = run_qc

    def _save(self, manifest: dict) -> None:
        self.executor.save_manifest(copy.deepcopy(manifest))

    @staticmethod
    def _reset_assembly(manifest: dict) -> None:
        manifest["assembly"] = {
            "status": "pending", "job_id": None, "video": None, "error": None,
        }
        manifest.pop("qc_results", None)

    @staticmethod
    def _clear_downstream(manifest: dict, index: int, reason: str) -> None:
        """Clear windows after zero-based ``index`` without hiding its error."""
        for window in manifest["windows"][index + 1:]:
            window.update({
                "status": "pending", "job_id": None, "video": None, "error": None,
                "invalidation_reason": reason,
            })
        ContinuityRunner._reset_assembly(manifest)

    def _execution_contract(self, manifest: dict, resume: bool) -> dict:
        """Bind saved artifacts to the exact definitions that produced them."""
        plan = c.validate_manifest(manifest)
        current = _execution_signatures(plan)
        if not resume:
            plan = c.reset_execution(plan)
            plan["execution"] = current
            self._reset_assembly(plan)
            return plan

        saved = plan.get("execution")
        valid_saved = isinstance(saved, dict) and saved.get("version") == _EXECUTION_VERSION \
            and isinstance(saved.get("windows"), list) \
            and len(saved["windows"]) == len(plan["windows"])
        if not valid_saved:
            terminal = any(window["status"] == "done" for window in plan["windows"]) \
                or isinstance(plan.get("assembly"), dict) \
                and plan["assembly"].get("status") == "done"
            if terminal:
                plan = c.invalidate_from(
                    plan, 1, "missing execution signature; terminal artifacts were not reused")
            plan["execution"] = current
            self._reset_assembly(plan)
            return plan

        invalidated = False
        if saved.get("global") != current["global"]:
            plan = c.invalidate_from(plan, 1, "global continuity settings changed")
            invalidated = True
        else:
            for index, (old_signature, new_signature) in enumerate(
                    zip(saved["windows"], current["windows"])):
                if old_signature != new_signature:
                    window_id = plan["windows"][index]["id"]
                    plan = c.invalidate_from(
                        plan, index + 1, f"window {window_id} definition changed")
                    invalidated = True
                    break
        plan["execution"] = current
        if invalidated:
            self._reset_assembly(plan)
        return plan

    def _reconcile(self, manifest: dict) -> dict:
        """Reuse only complete artifacts and break stale downstream chains."""
        plan = c.plan_qc(manifest)
        changed = False
        for index, window in enumerate(plan["windows"]):
            if window["status"] != "done":
                continue
            video = window.get("video")
            if not video or not self.executor.artifact_exists(video):
                plan = c.invalidate_from(
                    plan, index + 1, f"saved window {window['id']} artifact is missing")
                plan = c.plan_qc(plan)
                self._reset_assembly(plan)
                changed = True
                break
        if not changed:
            # A non-done predecessor makes stale done descendants unsafe, even
            # when those descendants have an explicitly supplied start keyframe.
            for index, window in enumerate(plan["windows"]):
                if window["status"] == "done":
                    continue
                for downstream in plan["windows"][index + 1:]:
                    if downstream["status"] == "done":
                        downstream.update({
                            "status": "pending", "job_id": None, "video": None,
                            "error": None,
                            "invalidation_reason": f"previous window {window['id']} is not done",
                        })
                        changed = True
            if changed:
                self._reset_assembly(plan)
        all_done = all(w["status"] == "done" and w.get("video") for w in plan["windows"])
        assembly = plan.get("assembly")
        assembly_reusable = bool(
            all_done and isinstance(assembly, dict) and assembly.get("status") == "done"
            and assembly.get("video") and self.executor.artifact_exists(assembly["video"])
        )
        if not assembly_reusable:
            self._reset_assembly(plan)
            changed = True
        if changed:
            # Derived handoff/QC sources must describe the reconciled windows,
            # not the pre-reconciliation state.
            plan = c.plan_qc(plan)
            self._save(plan)
        return plan

    def _attempt(self, step: str, fn):
        last = None
        for _attempt in range(self.retries + 1):
            try:
                return fn()
            except Exception as exc:  # adapter failures are retried at this boundary
                last = exc
        raise last

    def _require_artifact(self, path: str, step: str) -> str:
        if not isinstance(path, str) or not path.strip() or not self.executor.artifact_exists(path):
            raise ContinuityExecutionError(f"{step}: artifact does not exist: {path!r}", step=step)
        return path

    def _start_keyframe(self, plan: dict, index: int) -> str:
        window = plan["windows"][index]
        explicit = window.get("start_keyframe")
        if index == 0 or explicit:
            source = explicit or plan.get("reference_keyframe")
            if not source:
                raise ContinuityExecutionError(
                    f"window {window['id']}: no start keyframe", window_id=window["id"],
                    step="start-keyframe")
            return source
        previous = plan["windows"][index - 1]
        if previous["status"] != "done" or not previous.get("video") \
                or not self.executor.artifact_exists(previous["video"]):
            raise ContinuityExecutionError(
                f"window {window['id']}: previous window is not complete",
                window_id=window["id"], step="handoff")
        step = f"{window['id']}-handoff"
        result = self._attempt(
            step,
            lambda: self.executor.extract_frame(
                previous["video"], plan["frames"] - 1, step_id=step),
        )
        frame = self._require_artifact(_frame(_output(result, step), step), step)
        return frame

    def _render_windows(self, plan: dict) -> tuple[dict, int]:
        resumed = 0
        for index in range(len(plan["windows"])):
            window = plan["windows"][index]
            if window["status"] == "done" and window.get("video") \
                    and self.executor.artifact_exists(window["video"]):
                resumed += 1
                continue
            window.update({
                "status": "running", "job_id": None, "video": None,
                "error": None, "invalidation_reason": None,
            })
            self._save(plan)
            try:
                start = self._start_keyframe(plan, index)
                shot = copy.deepcopy(window["shot"])
                shot["keyframe"] = start
                shot["action"] = window["action"]
                shot["window_id"] = window["id"]
                if window["action"] == "early_object_hold" and not shot.get("end_keyframe"):
                    if plan["model"] not in ("wan14b", "wan14b_fast"):
                        raise ContinuityExecutionError(
                            "early_object_hold requires Wan FLF2V in this phase; "
                            "use an explicit end_keyframe or choose another action",
                            window_id=window["id"], step="render")
                    # FLF2V with identical endpoints is the existing Wan hold
                    # primitive; it does not claim latent/video conditioning.
                    shot["end_keyframe"] = start
                step = f"{window['id']}-render"
                result = self._attempt(
                    step, lambda: self.executor.render_window(shot, step_id=step))
                video = self._require_artifact(_video(_output(result, step), step), step)
                window.update({
                    "status": "done", "job_id": _job_id(result, step), "video": video,
                    "error": None, "invalidation_reason": None,
                })
                # Refresh derived handoff/QC sources after each completed
                # window, then persist the new plan for crash-safe resume.
                plan = c.plan_qc(plan)
                self._save(plan)
            except Exception as exc:
                window = plan["windows"][index]
                window.update({
                    "status": "error", "video": None, "error": _error_text(exc),
                })
                self._clear_downstream(
                    plan, index, f"window {window['id']} failed: {_error_text(exc)}")
                self._save(plan)
                if isinstance(exc, ContinuityExecutionError):
                    raise
                raise ContinuityExecutionError(
                    _error_text(exc), window_id=window["id"], step=f"{window['id']}-render") from exc
        return plan, resumed

    def _assembly_shots(self, plan: dict) -> list[dict]:
        shots = []
        overlap = plan["overlap_frames"]
        frames = plan["frames"]
        for index, window in enumerate(plan["windows"]):
            spec = {"path": window["video"]}
            if index > 0 and overlap:
                # end_frame is exclusive: retain local frames overlap..frames-1.
                spec["start_frame"] = overlap
                spec["end_frame"] = frames
            shots.append(spec)
        return shots

    def _assemble(self, plan: dict) -> tuple[str, bool]:
        assembly = plan.get("assembly") or {}
        if assembly.get("status") == "done" and assembly.get("video") \
                and self.executor.artifact_exists(assembly["video"]):
            return assembly["video"], True
        step = "assemble"
        plan["assembly"] = {
            "status": "running", "job_id": None, "video": None, "error": None,
        }
        # A new assembly is a new dependency for every downstream QC artifact,
        # even if a caller reuses the same output pathname.
        plan.pop("qc_results", None)
        self._save(plan)
        try:
            result = self._attempt(
                step,
                lambda: self.executor.assemble(
                    self._assembly_shots(plan),
                    {"width": plan["width"], "height": plan["height"], "fps": plan["fps"]},
                    step_id=step),
            )
            video = self._require_artifact(_video(_output(result, step), step), step)
            plan["assembly"] = {
                "status": "done", "job_id": _job_id(result, step), "video": video, "error": None,
            }
            self._save(plan)
            return video, False
        except Exception as exc:
            plan["assembly"].update(status="error", video=None, error=_error_text(exc))
            plan.pop("qc_results", None)
            self._save(plan)
            if isinstance(exc, ContinuityExecutionError):
                raise
            raise ContinuityExecutionError(_error_text(exc), step=step) from exc

    def _extract_for_qc(self, source: str, frame: int, step: str) -> str:
        result = self._attempt(
            step, lambda: self.executor.extract_frame(source, frame, step_id=step))
        return self._require_artifact(_frame(_output(result, step), step), step)

    def _montage(self, images: list[str], step: str, cols: int) -> str:
        result = self._attempt(
            step, lambda: self.executor.montage_images(images, step_id=step, cols=cols))
        return self._require_artifact(_image(_output(result, step), step), step)

    def _clip_montage(self, source: str, step: str) -> str:
        result = self._attempt(
            step, lambda: self.executor.qc_montage(source, step_id=step, n=3))
        return self._require_artifact(_image(_output(result, step), step), step)

    def _run_qc(self, plan: dict, final_video: str) -> dict:
        """Create review artifacts; no visual judgment is inferred here."""
        results = {
            "status": "running", "source_video": final_video,
            "windows": [], "seams": [], "final": None, "probe": None,
            "technical": None, "motion": None,
            "motion_options": copy.deepcopy(plan.get("motion", {})),
            "review_status": "pending_visual_review",
        }
        plan["qc_results"] = results
        self._save(plan)
        try:
            for window in plan["windows"]:
                step = f"{window['id']}-qc"
                image = self._clip_montage(window["video"], step)
                results["windows"].append({
                    "window_id": window["id"], "source": window["video"], "image": image,
                    "expected_generated_frames": plan["frames"],
                    "expected_retained_frames": window["output_frames"],
                })
                self._save(plan)
            for previous, window in zip(plan["windows"], plan["windows"][1:]):
                overlap = plan["overlap_frames"]
                prefix = f"{previous['id']}-{window['id']}-seam"
                previous_last = self._extract_for_qc(
                    previous["video"], plan["frames"] - 1, prefix + "-previous-last")
                current_first = self._extract_for_qc(
                    window["video"], 0, prefix + "-current-first")
                images = [previous_last, current_first]
                retained = None
                if overlap:
                    retained = self._extract_for_qc(
                        window["video"], overlap, prefix + "-current-retained")
                    images.append(retained)
                seam_image = self._montage(images, prefix + "-montage", len(images))
                results["seams"].append({
                    "previous_window_id": previous["id"], "window_id": window["id"],
                    "previous_last_frame": previous_last,
                    "current_first_generated_frame": current_first,
                    "current_first_retained_frame": retained or current_first,
                    "trim_frames": overlap, "image": seam_image,
                    "review_checks": list(c.QC_REVIEW_CHECKS),
                })
                self._save(plan)
            results["final"] = {
                "source": final_video,
                "image": self._clip_montage(final_video, "final-qc"),
            }
            self._save(plan)
            probe = self.executor.probe_video(final_video)
            results["probe"] = probe
            results["technical"] = self._check_probe(plan, probe)
            if plan.get("motion", {}).get("enabled"):
                step = "final-motion-qc"
                motion_result = self._attempt(
                    step, lambda: self.executor.motion_qc(
                        final_video, plan["motion"], step_id=step))
                motion_output = _output(motion_result, step)
                report = motion_output.get("report")
                if not isinstance(report, str) or not report.strip():
                    raise ContinuityExecutionError(
                        f"{step}: motion QC returned no report", step=step)
                self._require_artifact(report, step)
                # Motion metrics are diagnostic; they never become a visual
                # pass and do not override the technical render result.
                results["motion"] = {
                    **motion_output, "report": report,
                    "visual_review": "pending_visual_review",
                }
            if results["technical"]["status"] == "passed":
                results["status"] = "done"
            else:
                results.update(
                    status="error", error="final technical probe does not match the continuity timeline")
            self._save(plan)
            return results
        except Exception as exc:
            results.update(status="error", error=_error_text(exc))
            self._save(plan)
            if isinstance(exc, ContinuityExecutionError):
                raise
            raise ContinuityExecutionError(_error_text(exc), step="qc") from exc

    @staticmethod
    def _check_probe(plan: dict, probe: dict) -> dict:
        if not isinstance(probe, dict):
            raise ContinuityExecutionError("probe: expected an object", step="probe")
        expected = {
            "frames": plan["total_frames"], "duration_s": plan["total_duration_s"],
            "width": plan["width"], "height": plan["height"], "fps": plan["fps"],
        }
        checks = {}
        for key in ("width", "height"):
            checks[key] = probe.get(key) == expected[key]
        fps = probe.get("fps")
        fps_valid = isinstance(fps, (int, float)) and not isinstance(fps, bool)
        checks["fps"] = fps_valid and abs(float(fps) - expected["fps"]) <= 0.01
        duration = probe.get("duration_s")
        duration_valid = isinstance(duration, (int, float)) and not isinstance(duration, bool)
        tolerance = max(0.1, 1.5 / expected["fps"])
        checks["duration_s"] = duration_valid \
            and abs(float(duration) - expected["duration_s"]) <= tolerance
        frames = probe.get("frames")
        frame_count_verified = isinstance(frames, int) and not isinstance(frames, bool)
        frames_present = frames is not None
        checks["frames"] = frame_count_verified and frames == expected["frames"]
        passed = all(checks[key] for key in ("width", "height", "fps", "duration_s")) \
            and (not frames_present or (frame_count_verified and checks["frames"]))
        return {
            "status": "passed" if passed else "failed",
            "expected": expected, "actual": probe, "checks": checks,
            "frame_count_verified": frame_count_verified,
            "visual_review": "pending_visual_review",
        }

    def _qc_artifacts_exist(self, qc: dict, plan: dict, final_video: str) -> bool:
        if not isinstance(qc, dict) or qc.get("status") != "done" \
                or qc.get("source_video") != final_video \
                or not isinstance(qc.get("technical"), dict) \
                or qc["technical"].get("status") != "passed" \
                or not isinstance(qc.get("probe"), dict):
            return False
        if qc.get("motion_options") != plan.get("motion", {}):
            return False
        if plan.get("motion", {}).get("enabled"):
            motion = qc.get("motion")
            if not isinstance(motion, dict) or not motion.get("report") \
                    or not self.executor.artifact_exists(motion["report"]):
                return False
        groups = (
            ("windows", len(plan["windows"])),
            ("seams", max(0, len(plan["windows"]) - 1)),
        )
        for key, expected_count in groups:
            items = qc.get(key)
            if not isinstance(items, list) or len(items) != expected_count:
                return False
            for item in items:
                if not isinstance(item, dict) or not item.get("image") \
                        or not self.executor.artifact_exists(item["image"]):
                    return False
        final = qc.get("final")
        return bool(isinstance(final, dict) and final.get("image")
                    and self.executor.artifact_exists(final["image"]))

    def execute(self, manifest: dict, *, resume: bool = False) -> dict:
        manifest = c.validate_manifest(manifest)
        if manifest.get("polish", {}).get("enabled", False):
            raise ContinuityExecutionError(
                "polish execution is deferred to the finishing comparison phase; "
                "set polish.enabled=false for this baseline")
        plan = self._execution_contract(manifest, resume)
        plan = self._reconcile(plan)
        plan, resumed = self._render_windows(plan)
        final_video, assembly_reused = self._assemble(plan)
        if not self.run_qc:
            plan["qc_results"] = {"status": "disabled", "review_status": "not_run"}
            self._save(plan)
            return {
                "video": final_video, "manifest": plan, "assembly": plan["assembly"],
                "qc": plan["qc_results"], "resumed_windows": resumed,
                "assembly_reused": assembly_reused, "visual_review": "not_run",
            }
        # Reuse a complete QC result only when it belongs to this exact final
        # artifact.  Partial results are regenerated rather than trusted.
        old_qc = plan.get("qc_results")
        qc_reusable = self._qc_artifacts_exist(old_qc, plan, final_video)
        qc = old_qc if qc_reusable else self._run_qc(plan, final_video)
        if not qc_reusable:
            self._save(plan)
        if (qc.get("technical") or {}).get("status") == "failed":
            raise ContinuityExecutionError(
                "final technical probe does not match the continuity timeline", step="probe")
        return {
            "video": final_video, "manifest": plan, "assembly": plan["assembly"],
            "qc": qc, "resumed_windows": resumed, "assembly_reused": assembly_reused,
            "visual_review": "pending_visual_review",
        }
