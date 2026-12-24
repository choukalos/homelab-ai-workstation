"""Deterministic, CPU-only motion analysis for rendered video frames.

The module deliberately has no video or filesystem I/O.  The Matrix server
samples a video into images and calls :func:`analyze_frames`; tests and other
callers can supply PIL images directly.

Two analysis modes are provided:

* ``template_tracker`` when a normalized initial ``track_region`` is supplied.
  It follows a small template in a bounded search around the previous position.
* ``frame_difference`` otherwise.  It measures the centroid of changed pixels
  between consecutive frames.  This is a scene-motion proxy, not object-ID
  tracking, and is most reliable when the background/camera are fixed.

The result is a diagnostic motion report.  A ``passed`` status means only that
the measured trajectory agrees with the requested direction; it is not visual
approval, identity verification, or a substitute for owner review.
"""
from __future__ import annotations

import math
from typing import Iterable

DIRECTIONS = {
    "right": (1.0, 0.0),
    "left": (-1.0, 0.0),
    "up": (0.0, -1.0),
    "down": (0.0, 1.0),
}
OPPOSITE_DIRECTION = {
    "right": "left", "left": "right", "up": "down", "down": "up",
}
DEFAULT_MAX_FRAMES = 120
DEFAULT_THRESHOLD = 18.0
ANALYSIS_WIDTH = 192
ANALYSIS_MAX_HEIGHT = 720


def _integer(value, label: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{label} must be an integer")
    if not minimum <= value <= maximum:
        raise ValueError(f"{label} must be in {minimum}..{maximum}")
    return value


def _number(value, label: str, minimum: float, maximum: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a number")
    value = float(value)
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be in {minimum}..{maximum}")
    return value


def _region(value) -> list[float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ValueError("track_region must be [x, y, width, height]")
    x, y, w, h = [_number(v, "track_region value", 0.0, 1.0) for v in value]
    if w <= 0 or h <= 0 or x + w > 1.0 or y + h > 1.0:
        raise ValueError("track_region must be positive and inside the frame")
    return [x, y, w, h]


def normalize_options(raw, *, default_enabled: bool = True,
                      require_direction: bool = False) -> dict:
    """Validate motion-QC options without performing any media I/O.

    Continuity manifests use ``default_enabled=False`` only through an explicit
    ``{"enabled": false}`` default; supplying a direction enables the profile.
    The generic HTTP flow uses the defaults and requires a direction.
    """
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ValueError("motion options must be an object")
    enabled = raw.get("enabled", default_enabled)
    if not isinstance(enabled, bool):
        raise ValueError("enabled must be boolean")
    direction = raw.get("direction")
    if direction is not None:
        if not isinstance(direction, str):
            raise ValueError("direction must be right, left, up, or down")
        direction = direction.strip().lower()
        if direction not in DIRECTIONS:
            raise ValueError("direction must be right, left, up, or down")
    if enabled and require_direction and direction is None:
        raise ValueError("direction is required for motion QC")
    max_frames = _integer(raw.get("max_frames", DEFAULT_MAX_FRAMES),
                          "max_frames", 4, 240)
    threshold = _number(raw.get("threshold", DEFAULT_THRESHOLD),
                        "threshold", 1.0, 255.0)
    constraints = raw.get("constraints", [])
    if constraints is None:
        constraints = []
    if not isinstance(constraints, list) or len(constraints) > 8:
        raise ValueError("constraints must be a bounded list")
    clean_constraints = []
    for item in constraints:
        if not isinstance(item, str) or not item.strip() or len(item) > 256:
            raise ValueError("each constraint must be nonempty text of at most 256 characters")
        clean_constraints.append(item.strip())
    return {
        "enabled": enabled,
        "direction": direction,
        "track_region": _region(raw.get("track_region")),
        "max_frames": max_frames,
        "threshold": threshold,
        "constraints": clean_constraints,
    }


def _gray_frames(images: Iterable, max_frames: int):
    """Convert images to a bounded, common grayscale analysis size."""
    from PIL import Image

    images = list(images)
    if len(images) < 2:
        raise ValueError("at least two frames are required")
    if len(images) > max_frames:
        # Evenly sample the source sequence, including its final frame.
        indices = [round(i * (len(images) - 1) / (max_frames - 1))
                   for i in range(max_frames)]
        images = [images[i] for i in indices]
    else:
        indices = list(range(len(images)))
    first = images[0]
    if not isinstance(first, Image.Image) or first.width < 1 or first.height < 1:
        raise ValueError("frames must be nonempty PIL images")
    scale = min(ANALYSIS_WIDTH / first.width, ANALYSIS_MAX_HEIGHT / first.height)
    size = (max(1, round(first.width * scale)), max(1, round(first.height * scale)))
    gray = []
    for image in images:
        if not isinstance(image, Image.Image):
            raise ValueError("frames must be PIL images")
        converted = image.convert("L")
        if converted.size != size:
            converted = converted.resize(size, Image.Resampling.BILINEAR)
        gray.append(converted)
    return gray, indices


def _ncc(template: bytes, candidate: bytes, template_mean: float | None = None,
         template_var: float | None = None) -> float:
    """Zero-mean normalized cross-correlation; flat regions score poorly."""
    if not template or len(template) != len(candidate):
        return -1.0
    count = len(template)
    if template_mean is None:
        template_mean = sum(template) / count
    if template_var is None:
        template_var = sum((value - template_mean) ** 2 for value in template)
    candidate_mean = sum(candidate) / count
    candidate_var = sum((value - candidate_mean) ** 2 for value in candidate)
    if template_var <= 1e-9 or candidate_var <= 1e-9:
        return -1.0
    covariance = sum(
        (a - template_mean) * (b - candidate_mean)
        for a, b in zip(template, candidate)
    )
    return covariance / math.sqrt(template_var * candidate_var)


def _template_box(region: list[float], width: int, height: int):
    x, y, w, h = region
    left = max(0, min(width - 1, round(x * width)))
    top = max(0, min(height - 1, round(y * height)))
    right = max(left + 1, min(width, round((x + w) * width)))
    bottom = max(top + 1, min(height, round((y + h) * height)))
    return left, top, right, bottom


def _best_template_match(frame, template, center, radius: int):
    """Return (center, NCC) for a bounded coarse-plus-fine template search."""
    tw, th = template.size
    width, height = frame.size
    cx, cy = round(center[0]), round(center[1])
    min_cx = max(tw // 2, cx - radius)
    max_cx = min(width - tw // 2, cx + radius)
    min_cy = max(th // 2, cy - radius)
    max_cy = min(height - th // 2, cy + radius)
    if min_cx > max_cx or min_cy > max_cy:
        return center, -1.0
    step = max(1, min(tw, th) // 8)
    template_bytes = template.tobytes()
    template_mean = sum(template_bytes) / len(template_bytes)
    template_var = sum((value - template_mean) ** 2 for value in template_bytes)

    def search(xs, ys):
        best = None
        for cy_candidate in ys:
            for cx_candidate in xs:
                left = max(0, min(width - tw, cx_candidate - tw // 2))
                top = max(0, min(height - th, cy_candidate - th // 2))
                candidate = frame.crop((left, top, left + tw, top + th)).tobytes()
                score = _ncc(template_bytes, candidate, template_mean, template_var)
                if best is None or score > best[0]:
                    best = (score, left + tw / 2, top + th / 2)
        return best

    xs = list(range(min_cx, max_cx + 1, step))
    ys = list(range(min_cy, max_cy + 1, step))
    if not xs or xs[-1] != max_cx:
        xs.append(max_cx)
    if not ys or ys[-1] != max_cy:
        ys.append(max_cy)
    best = search(xs, ys)
    if best is None:
        return center, -1.0
    _, best_x, best_y = best
    # Refine around the coarse winner without a second full-frame search.
    fine_xs = range(max(min_cx, round(best_x) - step),
                    min(max_cx, round(best_x) + step) + 1)
    fine_ys = range(max(min_cy, round(best_y) - step),
                    min(max_cy, round(best_y) + step) + 1)
    refined = search(fine_xs, fine_ys)
    if refined is not None and refined[0] >= best[0]:
        best = refined
    return (best[1], best[2]), best[0]


def _template_samples(frames, region: list[float]):
    from PIL import Image, ImageStat

    width, height = frames[0].size
    box = _template_box(region, width, height)
    template = frames[0].crop(box)
    # Keep matching bounded even for a large caller-supplied region.
    scale = min(1.0, 48.0 / template.width, 48.0 / template.height)
    if scale < 1.0:
        template = template.resize(
            (max(1, round(template.width * scale)), max(1, round(template.height * scale))),
            Image.Resampling.BILINEAR,
        )
    if min(template.size) < 4 or ImageStat.Stat(template).stddev[0] < 1.0:
        raise ValueError("track_region must contain a nonblank, trackable template")
    center = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
    radius = max(8, round(width * 0.18))
    samples = [{
        "frame": 0, "x": round(center[0], 3), "y": round(center[1], 3),
        "confidence": 1.0, "similarity": 1.0, "valid": True,
    }]
    for index, frame in enumerate(frames[1:], 1):
        center, similarity = _best_template_match(frame, template, center, radius)
        # A poor match is retained as an invalid sample rather than being
        # silently treated as a confident trajectory point.
        valid = similarity >= 0.25
        samples.append({
            "frame": index, "x": round(center[0], 3), "y": round(center[1], 3),
            "confidence": round(max(0.0, similarity), 4),
            "similarity": round(similarity, 4), "valid": valid,
        })
    return samples


def _difference_samples(frames, threshold: float):
    from PIL import ImageChops

    samples = [{
        "frame": 0, "x": None, "y": None, "confidence": 0.0,
        "changed_pixels": 0, "valid": False,
    }]
    minimum_pixels = max(4, round(frames[0].width * frames[0].height / 1000))
    for index in range(1, len(frames)):
        difference = ImageChops.difference(frames[index - 1], frames[index])
        mask = difference.point(lambda p: 255 if p >= threshold else 0)
        pixels = mask.load()
        count = 0
        sum_x = 0
        sum_y = 0
        for y in range(mask.height):
            for x in range(mask.width):
                if pixels[x, y]:
                    count += 1
                    sum_x += x
                    sum_y += y
        valid = count >= minimum_pixels
        samples.append({
            "frame": index,
            "x": round(sum_x / count, 3) if valid else None,
            "y": round(sum_y / count, 3) if valid else None,
            "confidence": round(min(1.0, count / max(1, minimum_pixels * 4)), 4),
            "changed_pixels": count, "valid": valid,
        })
    return samples


def _trajectory_metrics(samples, direction: str) -> dict:
    expected_x, expected_y = DIRECTIONS[direction]
    valid = [s for s in samples if s.get("valid") and s.get("x") is not None]
    displacements = []
    for previous, current in zip(valid, valid[1:]):
        frame_delta = current["frame"] - previous["frame"]
        if frame_delta <= 0:
            continue
        dx = (current["x"] - previous["x"]) / frame_delta
        dy = (current["y"] - previous["y"]) / frame_delta
        length = math.hypot(dx, dy)
        dot = dx * expected_x + dy * expected_y
        alignment = dot / length if length > 0 else 0.0
        displacements.append({
            "from_frame": previous["frame"], "to_frame": current["frame"],
            "dx": round(dx, 4), "dy": round(dy, 4),
            "distance": round(length, 4), "alignment": round(alignment, 4),
            "moving": length >= 0.25,
            "reversing": dot < -0.25,
        })
    moving = [d for d in displacements if d["moving"]]
    if len(valid) < 3 or len(displacements) < 2:
        status = "inconclusive"
    else:
        score = sum(d["alignment"] for d in moving) / len(moving) if moving else 0.0
        reverse_fraction = (sum(d["reversing"] for d in displacements) / len(displacements))
        valid_fraction = len(valid) / len(samples)
        moving_fraction = len(moving) / len(displacements)
        if (valid_fraction >= 0.65 and moving_fraction >= 0.45
                and score >= 0.55 and reverse_fraction <= 0.20):
            status = "passed"
        elif moving and (score <= 0.25 or reverse_fraction >= 0.40):
            status = "failed"
        else:
            status = "inconclusive"
    if not moving:
        score = 0.0
    distances = sorted(d["distance"] for d in moving)
    median = distances[len(distances) // 2] if distances else 0.0
    return {
        "status": status,
        "valid_samples": len(valid),
        "total_samples": len(samples),
        "valid_fraction": round(len(valid) / len(samples), 4),
        "moving_displacements": len(moving),
        "direction_score": round(score, 4),
        "reverse_fraction": round(
            sum(d["reversing"] for d in displacements) / len(displacements)
            if displacements else 0.0, 4),
        "median_displacement_px": round(median, 4),
        "displacements": displacements,
    }


def analyze_frames(images: Iterable, options: dict | None = None) -> dict:
    """Analyze a sequence of PIL images and return a JSON-safe report.

    ``options`` accepts the same fields as :func:`normalize_options`.  The
    caller is responsible for sampling long videos before calling this function;
    this function also applies an even cap as a defensive measure.
    """
    opts = normalize_options(options, default_enabled=True, require_direction=True)
    if not opts["enabled"]:
        return {"status": "disabled", "visual_review": "not_run", "method": "disabled"}
    frames, source_indices = _gray_frames(images, opts["max_frames"])
    if opts["track_region"] is not None:
        method = "template_tracker"
        samples = _template_samples(frames, opts["track_region"])
    else:
        method = "frame_difference"
        samples = _difference_samples(frames, opts["threshold"])
    metrics = _trajectory_metrics(samples, opts["direction"])
    for sample, source_index in zip(samples, source_indices):
        sample["source_frame"] = source_index
    report = {
        "status": metrics.pop("status"),
        "method": method,
        "direction": opts["direction"],
        "analysis_width": frames[0].width,
        "analysis_height": frames[0].height,
        "frames_analyzed": len(frames),
        "source_frame_indices": source_indices,
        "track_region": opts["track_region"],
        "threshold": opts["threshold"],
        "visual_review": "pending_visual_review",
        "limitations": (
            "Deterministic motion proxy only; identity, object pop, cut/fade, "
            "and overall visual quality still require human review."
        ),
        "samples": samples,
        "metrics": metrics,
    }
    # Keep the most useful scalar fields at the top level for job summaries.
    for key in ("valid_samples", "total_samples", "valid_fraction", "direction_score",
                "reverse_fraction", "median_displacement_px"):
        report[key] = metrics[key]
    return report
