"""Synthetic, CPU-only tests for native motion QA and deterministic motion QC."""
from __future__ import annotations

import pytest
from PIL import Image, ImageDraw

import continuity as c
import motion_qc as m


def _frames(xs, size=(192, 110)):
    images = []
    colors = [
        (220, 40, 40), (220, 160, 40), (220, 220, 40),
        (40, 180, 70), (40, 80, 220), (130, 50, 180),
    ]
    for x in xs:
        image = Image.new("RGB", size, (40, 80, 160))
        draw = ImageDraw.Draw(image)
        for index, color in enumerate(colors):
            draw.rectangle(
                (index * size[0] // 6, 0, (index + 1) * size[0] // 6 - 1, size[1] - 1),
                fill=color,
            )
        draw.polygon([(x, 35), (x + 28, 45), (x, 55)], fill=(240, 40, 120))
        images.append(image)
    return images


# A tight region is important for template tracking: a loose region can contain
# more background than object and is intentionally not a reliable tracker.
TIGHT_REGION = [22 / 192, 37 / 110, 20 / 192, 16 / 110]


def test_native_motion_manifest_uses_model_default_and_explicit_prompt_constraints():
    manifest = c.create_native_motion_manifest(
        scene_id="native-motion",
        subject="A fixed geometric subject on color bars",
        reference_keyframe="start.png",
        direction="right",
        action="Move the triangle right at constant velocity",
        steady_hold="Keep the camera fixed and do not add a push-in",
        previous_end="The triangle is right of the subject",
    )
    assert manifest["frames"] == 81
    assert manifest["fps"] == 16
    assert manifest["overlap_frames"] == 0
    assert len(manifest["windows"]) == 1
    assert manifest["motion"]["enabled"] is True
    prompt = c.plan_manifest(manifest)["windows"][0]["prompt"]
    assert "Motion direction: right" in prompt
    assert "constant velocity" in prompt
    assert "no orbiting" in prompt
    assert "no camera movement" in prompt
    assert "Do not move left" in prompt
    assert "Previous ending: The triangle is right of the subject" in prompt
    assert c.PROMPT_VERSION >= 4


def test_native_motion_manifest_supports_wan_flf2v_end_image():
    manifest = c.create_native_motion_manifest(
        scene_id="native-flf2v", subject="subject", reference_keyframe="start.png",
        direction="right", action="move right", steady_hold="hold camera",
        end_keyframe="end.png",
    )
    planned = c.plan_manifest(manifest)
    assert planned["windows"][0]["shot"]["frames"] == 81
    assert planned["windows"][0]["handoff"]["conditioning"] == "flf2v"
    assert planned["windows"][0]["shot"]["end_keyframe"] == "end.png"


def test_motion_options_reject_missing_direction_and_bad_regions():
    with pytest.raises(ValueError, match="direction is required"):
        m.normalize_options({}, require_direction=True)
    with pytest.raises(ValueError, match="direction"):
        m.normalize_options({"direction": "diagonal"}, require_direction=True)
    with pytest.raises(ValueError, match="inside the frame"):
        m.normalize_options({"direction": "right", "track_region": [0.8, 0.8, 0.5, 0.5]})
    with pytest.raises(ValueError, match="max_frames"):
        m.normalize_options({"direction": "right", "max_frames": 2})


def test_template_tracker_passes_steady_rightward_motion():
    report = m.analyze_frames(
        _frames(list(range(20, 100, 3))),
        {"direction": "right", "track_region": TIGHT_REGION},
    )
    assert report["method"] == "template_tracker"
    assert report["status"] == "passed"
    assert report["direction_score"] > 0.55
    assert report["reverse_fraction"] <= 0.20
    assert report["visual_review"] == "pending_visual_review"


def test_template_tracker_flags_direction_reversal():
    report = m.analyze_frames(
        _frames([20, 35, 50, 65, 50, 35, 20, 5]),
        {"direction": "right", "track_region": TIGHT_REGION},
    )
    assert report["method"] == "template_tracker"
    assert report["status"] == "failed"
    assert report["reverse_fraction"] >= 0.40


def test_frame_difference_fallback_flags_looping_motion():
    report = m.analyze_frames(
        _frames([20, 35, 50, 65, 50, 35, 20, 5]),
        {"direction": "right"},
    )
    assert report["method"] == "frame_difference"
    assert report["status"] == "failed"


def test_static_video_is_inconclusive_not_a_motion_pass():
    report = m.analyze_frames(
        _frames([30] * 8), {"direction": "right", "track_region": TIGHT_REGION},
    )
    assert report["status"] == "inconclusive"
    assert report["metrics"]["moving_displacements"] == 0


def test_full_frame_template_is_searchable_at_image_boundaries():
    frame = _frames([20, 25], size=(64, 48))[0].convert("L")
    center, similarity = m._best_template_match(
        frame, frame.copy(), (frame.width / 2, frame.height / 2), 8)
    assert similarity > 0.99
    assert center == (frame.width / 2, frame.height / 2)


def test_analysis_raster_is_bounded_for_extreme_aspect_ratio():
    report = m.analyze_frames(
        _frames([20, 25, 30], size=(10, 1000)),
        {"direction": "right"},
    )
    assert report["analysis_width"] <= m.ANALYSIS_WIDTH
    assert report["analysis_height"] <= m.ANALYSIS_MAX_HEIGHT


def test_frame_cap_evenly_samples_and_preserves_final_frame():
    report = m.analyze_frames(
        _frames(list(range(20, 100, 3))),
        {"direction": "right", "max_frames": 4},
    )
    assert report["frames_analyzed"] == 4
    assert report["source_frame_indices"][-1] == 26
