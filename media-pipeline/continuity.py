"""Deterministic Phase 1A planning for fast-video continuity windows.

This module deliberately performs no I/O.  It validates and derives data for a
future Matrix rendering flow; it does not submit jobs, read media, or claim that
an overlap/join has been rendered.  Model defaults and frame rules come from
``workflows.py`` so the planner and the existing /shots path stay aligned.
"""
from __future__ import annotations

import copy
import math
import re

import workflows as wf
import motion_qc as mqc

SCHEMA_VERSION = 1
# Increment when compose_prompt() changes in a way that can affect rendered
# artifacts. The runner includes this in execution fingerprints so a prompt
# contract update cannot silently reuse windows produced by an older prompt.
PROMPT_VERSION = 4
# Motion-disabled prompts are byte-for-byte unchanged from contract v3. Keep
# their execution fingerprint stable so deploying v4 does not cause GPU rerenders.
# If non-motion prompt text changes, increment LEGACY_PROMPT_VERSION as well.
LEGACY_PROMPT_VERSION = 3
MAX_WINDOWS = 100
MAX_EARLY_OBJECTS = 32
MAX_PROMPT_CHARS = 16000
MAX_TEXT_CHARS = 4096
MAX_ASSET_CHARS = 512
MAX_JOB_ERROR_CHARS = 2000
JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
WINDOW_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
STATUSES = frozenset({"pending", "queued", "running", "done", "error", "timeout", "killed"})
BOUNDARY_MODE = "duplicate_remove"


class ContinuityError(ValueError):
    """A manifest or planning input is invalid."""


def _integer(value, label: str, minimum: int, maximum: int | None = None) -> int:
    if isinstance(value, bool):
        raise ContinuityError(f"{label} must be an integer")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ContinuityError(f"{label} must be an integer")
        value = int(value)
    if not isinstance(value, int):
        raise ContinuityError(f"{label} must be an integer")
    if value < minimum or (maximum is not None and value > maximum):
        suffix = f"..{maximum}" if maximum is not None else "+"
        raise ContinuityError(f"{label} must be in {minimum}{suffix}")
    return value


def _number(value, label: str, minimum: float, maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ContinuityError(f"{label} must be a number")
    value = float(value)
    if not math.isfinite(value) or value < minimum or (maximum is not None and value > maximum):
        suffix = f"..{maximum}" if maximum is not None else "+"
        raise ContinuityError(f"{label} must be in {minimum}{suffix}")
    return value


def _text(value, label: str, *, allow_empty: bool = False,
          max_chars: int = MAX_TEXT_CHARS) -> str:
    if not isinstance(value, str):
        raise ContinuityError(f"{label} must be text")
    value = value.strip()
    if not allow_empty and not value:
        raise ContinuityError(f"{label} must not be empty")
    if "\x00" in value:
        raise ContinuityError(f"{label} must not contain NUL")
    if len(value) > max_chars:
        raise ContinuityError(f"{label} exceeds {max_chars} characters")
    return value


def _optional_text(value, label: str, *, max_chars: int = MAX_TEXT_CHARS):
    if value is None:
        return None
    return _text(value, label, max_chars=max_chars)


def _asset(value, label: str):
    if value is None:
        return None
    return _text(value, label, max_chars=MAX_ASSET_CHARS)


def _normalize_polish(raw, fps: float) -> dict:
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ContinuityError("polish must be an object")
    result = copy.deepcopy(raw)
    enabled = result.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ContinuityError("polish.enabled must be boolean")
    result["enabled"] = enabled
    result["fps_in"] = _number(result.get("fps_in", fps), "polish.fps_in", 0.001, 240)
    result["multiplier"] = _integer(result.get("multiplier", 2), "polish.multiplier", 2, 16)
    result["scale"] = _number(result.get("scale", 2.0), "polish.scale", 1.0, 4.0)
    quality = result.get("quality", "ULTRA")
    if quality not in ("LOW", "MEDIUM", "HIGH", "ULTRA"):
        raise ContinuityError("polish.quality must be LOW|MEDIUM|HIGH|ULTRA")
    result["quality"] = quality
    fg_mode = result.get("fg_mode", "MEDIUM")
    if fg_mode not in ("LOW", "MEDIUM", "HIGH"):
        raise ContinuityError("polish.fg_mode must be LOW|MEDIUM|HIGH")
    result["fg_mode"] = fg_mode
    return result


def _normalize_window(raw, position: int, total: int) -> dict:
    if not isinstance(raw, dict):
        raise ContinuityError(f"windows[{position - 1}] must be an object")
    result = copy.deepcopy(raw)
    result["index"] = _integer(result.get("index"), f"windows[{position - 1}].index", 1, total)
    if result["index"] != position:
        raise ContinuityError("window indices must be contiguous and 1-based")
    window_id = _text(result.get("id"), f"window {position} id", max_chars=64)
    if not WINDOW_ID_RE.fullmatch(window_id):
        raise ContinuityError(f"window {position} id is invalid")
    result["id"] = window_id
    result["action"] = _text(result.get("action"), f"window {position} action")
    result["steady_hold"] = _text(result.get("steady_hold"), f"window {position} steady_hold")
    result["previous_end"] = _text(
        result.get("previous_end", ""), f"window {position} previous_end", allow_empty=True)
    early = result.get("early_objects", [])
    if early is None:
        early = []
    if not isinstance(early, list) or len(early) > MAX_EARLY_OBJECTS:
        raise ContinuityError(f"window {position} early_objects must be a bounded list")
    result["early_objects"] = [
        _text(item, f"window {position} early object", max_chars=MAX_ASSET_CHARS)
        for item in early
    ]
    for key in ("start_keyframe", "end_keyframe"):
        result[key] = _asset(result.get(key), f"window {position} {key}")
    if result.get("seed") is not None:
        result["seed"] = _integer(result["seed"], f"window {position} seed", 0, 2**63 - 1)
    else:
        result.pop("seed", None)
    status = result.get("status", "pending")
    if not isinstance(status, str) or status not in STATUSES:
        raise ContinuityError(f"window {position} has invalid status {status!r}")
    result["status"] = status
    job_id = result.get("job_id")
    if job_id is not None:
        job_id = _text(job_id, f"window {position} job_id", max_chars=64)
        if not JOB_ID_RE.fullmatch(job_id):
            raise ContinuityError(f"window {position} job_id is invalid")
    result["job_id"] = job_id
    result["video"] = _optional_text(result.get("video"), f"window {position} video")
    for key in ("error", "invalidation_reason"):
        result[key] = _optional_text(
            result.get(key), f"window {position} {key}", max_chars=MAX_JOB_ERROR_CHARS)
    return result


def validate_manifest(manifest: dict) -> dict:
    """Return a normalized deep copy of a schema-1 continuity manifest.

    The input is not mutated.  The function intentionally performs no asset
    resolution: references are contract data until a future rendering flow
    validates them in its approved job/source roots.
    """
    if not isinstance(manifest, dict):
        raise ContinuityError("manifest must be an object")
    result = copy.deepcopy(manifest)
    if isinstance(result.get("schema_version"), bool) or result.get("schema_version") != SCHEMA_VERSION:
        raise ContinuityError(f"schema_version must be {SCHEMA_VERSION}")
    for key in ("scene_id", "subject", "model", "width", "height", "frames", "fps",
                "seed", "overlap_frames", "windows"):
        if key not in result:
            raise ContinuityError(f"manifest is missing {key}")
    result["scene_id"] = _text(result["scene_id"], "scene_id", max_chars=128)
    result["subject"] = _text(result["subject"], "subject")
    model = _text(result["model"], "model", max_chars=64).lower()
    if model not in wf.SHOT_MODELS:
        raise ContinuityError(f"unknown continuity model {model!r}")
    result["model"] = model
    result["width"] = _integer(result["width"], "width", 1, 10000)
    result["height"] = _integer(result["height"], "height", 1, 10000)
    result["frames"] = _integer(result["frames"], "frames", 1, 10000)
    result["fps"] = _number(result["fps"], "fps", 0.001, 240)
    result["seed"] = _integer(result["seed"], "seed", 0, 2**63 - 1)
    result["overlap_frames"] = _integer(
        result["overlap_frames"], "overlap_frames", 0, result["frames"] - 1)
    result["reference_keyframe"] = _asset(result.get("reference_keyframe"), "reference_keyframe")
    boundary_mode = result.get("boundary_mode", BOUNDARY_MODE)
    if boundary_mode != BOUNDARY_MODE:
        raise ContinuityError("boundary_mode currently supports duplicate_remove only")
    result["boundary_mode"] = boundary_mode
    result["polish"] = _normalize_polish(result.get("polish"), result["fps"])
    raw_motion = result.get("motion")
    result["motion"] = mqc.normalize_options(
        raw_motion if raw_motion is not None else {"enabled": False},
        default_enabled=True, require_direction=True)

    if model in ("wan14b", "wan14b_fast"):
        if (result["width"], result["height"]) not in wf.WAN_RESOLUTIONS:
            raise ContinuityError(f"{model} supports {sorted(wf.WAN_RESOLUTIONS)} only")
        if result["frames"] < 5 or (result["frames"] - 1) % 4:
            raise ContinuityError(f"{model} frames must be 4k+1 (minimum 5)")
    else:
        if result["frames"] < 9 or (result["frames"] - 1) % 8:
            raise ContinuityError("ltxv2b frames must be 8k+1 (minimum 9)")
        if result["width"] % 32 or result["height"] % 32:
            raise ContinuityError("ltxv2b dimensions must be multiples of 32")

    windows = result["windows"]
    if not isinstance(windows, list) or not windows or len(windows) > MAX_WINDOWS:
        raise ContinuityError(f"windows must contain 1..{MAX_WINDOWS} objects")
    result["windows"] = [
        _normalize_window(raw, position, len(windows))
        for position, raw in enumerate(windows, 1)
    ]
    if result["windows"][0]["start_keyframe"] is None:
        result["windows"][0]["start_keyframe"] = result["reference_keyframe"]
    if result["windows"][0]["start_keyframe"] is None:
        raise ContinuityError("the first window needs a start_keyframe or reference_keyframe")
    if model == "ltxv2b" and any(w["end_keyframe"] for w in result["windows"]):
        raise ContinuityError("end_keyframe is not supported by ltxv2b")
    return result


def reset_execution(manifest: dict) -> dict:
    """Return a fresh execution plan without trusting supplied terminal state.

    New HTTP submissions must not be able to reuse arbitrary ``done`` window or
    assembly artifacts.  Durable resume is a separate operation keyed by a
    continuity job ID; callers loading that saved manifest use ``plan_qc``/the
    runner directly instead of resetting it here.
    """
    result = validate_manifest(manifest)
    for window in result["windows"]:
        window.update({
            "status": "pending", "job_id": None, "video": None,
            "error": None, "invalidation_reason": None,
        })
    result.pop("assembly", None)
    result.pop("qc_results", None)
    result.pop("qc", None)
    result.pop("execution", None)
    return result


def create_manifest(*, scene_id: str, subject: str, windows: list, model: str | None = None,
                    reference_keyframe: str | None = None, width=None, height=None,
                    frames=None, fps=None, seed: int = 42, overlap_frames: int = 1,
                    polish: dict | None = None, motion: dict | None = None) -> dict:
    """Build a normalized manifest, filling only existing model-native defaults."""
    if model is None:
        model = wf.SHOT_MODEL_DEFAULT
    if not isinstance(model, str):
        raise ContinuityError("model must be text")
    model = model.strip().lower()
    if model not in wf.SHOT_MODEL_DEFAULTS:
        raise ContinuityError(f"unknown continuity model {model!r}")
    defaults = wf.SHOT_MODEL_DEFAULTS[model]
    if not isinstance(windows, list):
        raise ContinuityError("windows must be a list")
    normalized_windows = []
    for position, raw in enumerate(windows, 1):
        if not isinstance(raw, dict):
            raise ContinuityError(f"windows[{position - 1}] must be an object")
        window = copy.deepcopy(raw)
        window.setdefault("id", f"window_{position:03d}")
        window.setdefault("index", position)
        window.setdefault("previous_end", "")
        window.setdefault("early_objects", [])
        window.setdefault("start_keyframe", reference_keyframe if position == 1 else None)
        window.setdefault("end_keyframe", None)
        window.setdefault("status", "pending")
        window.setdefault("job_id", None)
        window.setdefault("video", None)
        normalized_windows.append(window)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "scene_id": scene_id,
        "subject": subject,
        "model": model,
        "width": defaults["width"] if width is None else width,
        "height": defaults["height"] if height is None else height,
        "frames": defaults["frames"] if frames is None else frames,
        "fps": defaults["fps"] if fps is None else fps,
        "seed": seed,
        "reference_keyframe": reference_keyframe,
        "overlap_frames": overlap_frames,
        "boundary_mode": BOUNDARY_MODE,
        "polish": polish,
        "motion": motion,
        "windows": normalized_windows,
    }
    return validate_manifest(manifest)


def create_native_motion_manifest(*, scene_id: str, subject: str,
                                  reference_keyframe: str, direction: str,
                                  action: str, steady_hold: str, model: str = "wan14b_fast",
                                  previous_end: str = "", track_region=None,
                                  constraints=None, end_keyframe=None, width=None,
                                  height=None, fps=None, seed: int = 42) -> dict:
    """Create a one-window, native-length motion-QA manifest.

    Wan defaults are 81 frames at 16 fps; LTXV uses its own native 97-frame
    default.  FLF2V remains available for Wan when an explicit end image is
    supplied.  This helper changes no renderer or model settings.
    """
    if not isinstance(model, str) or model.strip().lower() not in wf.SHOT_MODEL_DEFAULTS:
        raise ContinuityError(f"unknown continuity model {model!r}")
    model = model.strip().lower()
    defaults = wf.SHOT_MODEL_DEFAULTS[model]
    return create_manifest(
        scene_id=scene_id, subject=subject, reference_keyframe=reference_keyframe,
        model=model, width=defaults["width"] if width is None else width,
        height=defaults["height"] if height is None else height,
        frames=defaults["frames"], fps=defaults["fps"] if fps is None else fps,
        seed=seed, overlap_frames=0,
        motion={"enabled": True, "direction": direction, "track_region": track_region,
                "constraints": constraints or []},
        windows=[{
            "id": "motion_001", "action": action, "steady_hold": steady_hold,
            "previous_end": previous_end, "end_keyframe": end_keyframe,
        }],
    )


def compose_prompt(manifest: dict, window: dict) -> str:
    """Compose the repeated identity, previous-end, action, hold, and object brief."""
    subject = _text(manifest.get("subject"), "subject")
    action = _text(window.get("action"), "window action")
    steady_hold = _text(window.get("steady_hold"), "window steady_hold")
    previous_end = _text(window.get("previous_end", ""), "window previous_end", allow_empty=True)
    lines = [
        subject,
        "Use the supplied start image as the authoritative frame-0 composition; "
        "preserve its exact subject pose, position, scale, orientation, and background.",
        "Maintain consistent subject identity, screen direction, and motion across windows.",
    ]
    motion = manifest.get("motion") or {}
    if motion.get("enabled"):
        direction = motion["direction"]
        lines.extend([
            f"Motion direction: {direction}. Maintain constant velocity in that direction throughout the clip.",
            "Motion constraints: no orbiting, no object rotation, no direction reversal, and no camera movement.",
            f"Do not move {mqc.OPPOSITE_DIRECTION[direction]}; keep the moving object in the established screen region.",
        ])
        lines.extend(f"Motion constraint: {item}" for item in motion.get("constraints", []))
    if window.get("index", 1) > 1:
        if window.get("start_keyframe"):
            lines.append(
                "Boundary rule: use the explicitly supplied start image as the continuity boundary; "
                "do not replace it with the previous window's final pose."
            )
        else:
            lines.append(
                "Boundary rule: match the previous window's final pose and motion at the first frame; "
                "do not cut, jump, reset, re-establish the scene, or move objects to a new position."
            )
    if previous_end:
        lines.append(f"Previous ending: {previous_end}")
    lines.extend([f"New action: {action}", f"Steady hold: {steady_hold}"])
    early = window.get("early_objects", [])
    if not isinstance(early, list):
        raise ContinuityError("window early_objects must be a list")
    if early:
        lines.append("Early visibility: " + ", ".join(
            _text(item, "early object", max_chars=MAX_ASSET_CHARS) for item in early))
    prompt = "\n".join(lines)
    if len(prompt) > MAX_PROMPT_CHARS:
        raise ContinuityError(f"composed prompt exceeds {MAX_PROMPT_CHARS} characters")
    return prompt


def plan_manifest(manifest: dict) -> dict:
    """Validate and derive prompts, timeline math, shot settings, and handoffs.

    ``overlap_frames`` are removed from the start of every window after the
    first.  Thus N windows of F frames produce N*F - (N-1)*overlap frames.
    Timeline end frame is inclusive; timeline end seconds are exclusive.
    """
    result = validate_manifest(manifest)
    frames = result["frames"]
    fps = result["fps"]
    overlap = result["overlap_frames"]
    cursor = 0
    previous = None
    for position, window in enumerate(result["windows"], 1):
        window["prompt"] = compose_prompt(result, window)
        trim_start = overlap if position > 1 else 0
        output_frames = frames - trim_start
        start_frame = cursor
        end_frame = start_frame + output_frames - 1
        window["output_frames"] = output_frames
        window["duration_s"] = round(output_frames / fps, 6)
        window["timeline"] = {
            "start_frame": start_frame,
            "end_frame": end_frame,
            "start_s": round(start_frame / fps, 6),
            "end_s": round((end_frame + 1) / fps, 6),
        }
        start_asset = window.get("start_keyframe")
        end_asset = window.get("end_keyframe")
        previous_video = None
        if previous is not None and previous.get("status") == "done":
            previous_video = previous.get("video")
        needs_previous_frame = previous is not None and not start_asset
        if end_asset:
            conditioning = "flf2v"
        elif needs_previous_frame:
            conditioning = "last-frame-i2v"
        elif previous is not None:
            conditioning = "explicit-start-i2v"
        else:
            conditioning = "i2v"
        window["handoff"] = {
            "previous_window_id": previous["id"] if previous is not None else None,
            "previous_video": previous_video,
            "start_keyframe": start_asset,
            "end_keyframe": end_asset,
            "extract_frame": {
                "source": previous_video, "frame": frames - 1,
            } if needs_previous_frame else None,
            "expected_last_frame_index": frames - 1 if needs_previous_frame else None,
            "conditioning": conditioning,
        }
        window["shot"] = {
            "model": result["model"],
            "prompt": window["prompt"],
            "width": result["width"],
            "height": result["height"],
            "frames": frames,
            "fps": fps,
            "seed": window.get("seed", result["seed"]),
            "keyframe": start_asset,
            "end_keyframe": end_asset,
        }
        cursor += output_frames
        previous = window
    result["window_count"] = len(result["windows"])
    result["total_frames"] = cursor
    result["total_duration_s"] = round(cursor / fps, 6)
    return result


QC_REVIEW_CHECKS = (
    "identity", "screen_direction", "motion_continuity", "object_pop", "cut_or_fade",
)


def plan_qc(manifest: dict) -> dict:
    """Derive QC instructions using only the existing extraction/montage contracts.

    Window videos are raw, zero-based frame sequences. For a later window,
    ``current_first_generated_frame`` is local frame 0; duplicate removal leaves
    local frame ``overlap_frames`` as the first retained frame. A null ``source``
    means the corresponding window/final artifact is not done yet. No file is
    read and no visual QC result is claimed by this planner.
    """
    result = plan_manifest(manifest)
    frames = result["frames"]
    overlap = result["overlap_frames"]
    review_checks = list(QC_REVIEW_CHECKS)
    qc_windows = []
    for window in result["windows"]:
        video = window.get("video") if window.get("status") == "done" else None
        qc_windows.append({
            "window_id": window["id"],
            "generated_frames": frames,
            "expected_output_frames": window["output_frames"],
            "expected_fps": result["fps"],
            "extract_frame": {
                "source": video,
                "positions": ["first", "middle", "last"],
            },
            "qc_montage": {
                "source": video, "n": 3, "label": True, "width": 480, "height": 270,
            },
        })
    seams = []
    for previous, window in zip(result["windows"], result["windows"][1:]):
        previous_video = previous.get("video") if previous.get("status") == "done" else None
        current_video = window.get("video") if window.get("status") == "done" else None
        seams.append({
            "previous_window_id": previous["id"],
            "window_id": window["id"],
            "previous_last_frame": {"source": previous_video, "frame": frames - 1},
            "current_first_generated_frame": {"source": current_video, "frame": 0},
            "current_first_retained_frame": {"source": current_video, "frame": overlap},
            "trim_frames": overlap,
            "previous_timeline_end_frame": previous["timeline"]["end_frame"],
            "current_timeline_start_frame": window["timeline"]["start_frame"],
            "review_checks": list(review_checks),
        })
    result["qc"] = {
        "windows": qc_windows,
        "seams": seams,
        "final": {
            "expected_frames": result["total_frames"],
            "expected_duration_s": result["total_duration_s"],
            "extract_frame": {
                "source": None, "positions": ["first", "middle", "last"],
            },
            "qc_montage": {
                "source": None, "n": 3, "label": True, "width": 480, "height": 270,
            },
            "review_checks": review_checks,
        },
    }
    return result


def reconcile_manifest(manifest: dict, jobs: dict) -> dict:
    """Apply job records to window state and return a freshly derived plan.

    A done job must provide ``output.video``.  Failed/missing/unknown records
    become explicit window errors; queued/running records remain resumable.
    Handoffs use a previous video only when that previous window is done.
    """
    if not isinstance(jobs, dict):
        raise ContinuityError("jobs must be a mapping of job ID to record")
    result = validate_manifest(manifest)
    for window in result["windows"]:
        if window["status"] == "done" and not window.get("video"):
            window.update(status="error", error="done window has no video")
        job_id = window.get("job_id")
        if not job_id:
            continue
        record = jobs.get(job_id)
        if not isinstance(record, dict):
            window.update(status="error", error=f"job record not found: {job_id}")
            continue
        status = record.get("status")
        if status in ("queued", "running"):
            window.update(status=status, error=None)
        elif status == "done":
            output = record.get("output")
            video = output.get("video") if isinstance(output, dict) else None
            if not isinstance(video, str) or not video.strip():
                window.update(status="error", error="done job has no video output")
            else:
                try:
                    video = _text(video, "job video")
                except ContinuityError as e:
                    window.update(status="error", error=str(e))
                else:
                    window.update(status="done", video=video, error=None)
        elif status in ("error", "timeout", "killed"):
            window.update(status=status, error=str(record.get("error") or status)[:MAX_JOB_ERROR_CHARS])
        else:
            window.update(status="error", error=f"unknown job status: {status!r}")
    # A later window cannot remain done when its continuity predecessor is not
    # complete.  Keep non-done job states visible, but do not reuse stale done
    # artifacts from a broken chain.
    for index in range(1, len(result["windows"])):
        previous = result["windows"][index - 1]
        if previous["status"] == "done" and previous.get("video"):
            continue
        for downstream in result["windows"][index:]:
            if downstream["status"] == "done":
                downstream.update({
                    "status": "pending", "job_id": None, "video": None, "error": None,
                    "invalidation_reason": f"previous window {previous['id']} is not done",
                })
    return plan_manifest(result)


def invalidate_from(manifest: dict, index: int, reason: str) -> dict:
    """Invalidate a window and every downstream window that consumes its output."""
    result = validate_manifest(manifest)
    index = _integer(index, "index", 1, len(result["windows"]))
    reason = _text(reason, "reason", max_chars=MAX_JOB_ERROR_CHARS)
    result = copy.deepcopy(result)
    for window in result["windows"][index - 1:]:
        window.update({
            "status": "pending", "job_id": None, "video": None, "error": None,
            "invalidation_reason": reason,
        })
    return plan_manifest(result)
