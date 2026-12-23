"""Pure Phase 1A continuity planner tests; no server, GPU, or media I/O."""
import copy

import pytest

import continuity as c
import workflows as wf


def make_manifest(count=3, model="wan14b_fast", with_end=True, **overrides):
    windows = []
    for index in range(count):
        windows.append({
            "action": f"action {index}",
            "steady_hold": f"hold {index}",
            "previous_end": "" if index == 0 else f"previous ending {index}",
            "early_objects": ["hero prop"],
            "end_keyframe": "target.png" if with_end and index == 1 and model != "ltxv2b" else None,
        })
    options = {
        "scene_id": "scene-test",
        "subject": "A consistent hero crossing a landscape",
        "windows": windows,
        "model": model,
        "reference_keyframe": "start.png",
    }
    options.update(overrides)
    return c.create_manifest(**options)


def test_plan_composes_prompts_and_handoffs_without_mutating_input():
    manifest = make_manifest()
    original = copy.deepcopy(manifest)
    plan = c.plan_manifest(manifest)

    assert manifest == original
    assert plan["window_count"] == 3
    assert plan["total_frames"] == 241
    assert plan["total_duration_s"] == 15.0625
    assert [w["output_frames"] for w in plan["windows"]] == [81, 80, 80]
    for index, window in enumerate(plan["windows"]):
        assert manifest["subject"] in window["prompt"]
        assert f"New action: action {index}" in window["prompt"]
        assert f"Steady hold: hold {index}" in window["prompt"]
        assert "Early visibility: hero prop" in window["prompt"]
        assert window["shot"]["model"] == "wan14b_fast"
        assert window["shot"]["frames"] == 81
        assert window["shot"]["seed"] == 42
    assert "Previous ending: previous ending 1" in plan["windows"][1]["prompt"]
    assert "authoritative frame-0 composition" in plan["windows"][0]["prompt"]
    assert "Boundary rule: match the previous window's final pose" in plan["windows"][1]["prompt"]
    assert "Boundary rule" not in plan["windows"][0]["prompt"]

    first, second, third = plan["windows"]
    assert first["handoff"]["conditioning"] == "i2v"
    assert first["handoff"]["extract_frame"] is None
    assert second["handoff"]["conditioning"] == "flf2v"
    assert second["handoff"]["previous_window_id"] == "window_001"
    assert second["handoff"]["previous_video"] is None
    assert second["handoff"]["extract_frame"] == {"source": None, "frame": 80}
    assert second["handoff"]["expected_last_frame_index"] == 80
    assert third["handoff"]["conditioning"] == "last-frame-i2v"
    assert second["timeline"]["start_frame"] == 81
    assert second["timeline"]["end_frame"] == 160
    assert third["timeline"]["start_frame"] == 161
    assert third["timeline"]["end_frame"] == 240


def test_explicit_later_start_is_not_a_last_frame_handoff():
    manifest = make_manifest(count=2, with_end=False)
    manifest["windows"][1]["start_keyframe"] = "explicit.png"
    planned = c.plan_manifest(manifest)
    handoff = planned["windows"][1]["handoff"]
    prompt = planned["windows"][1]["prompt"]
    assert "use the explicitly supplied start image as the continuity boundary" in prompt
    assert "match the previous window's final pose" not in prompt
    assert handoff["conditioning"] == "explicit-start-i2v"
    assert handoff["extract_frame"] is None
    assert handoff["expected_last_frame_index"] is None
    assert handoff["start_keyframe"] == "explicit.png"


def test_nine_window_math_matches_enhancement_example():
    plan = c.plan_manifest(make_manifest(count=9))
    assert plan["total_frames"] == 721
    assert plan["total_duration_s"] == 45.0625
    assert [w["output_frames"] for w in plan["windows"]] == [81] + [80] * 8
    for previous, following in zip(plan["windows"], plan["windows"][1:]):
        assert following["timeline"]["start_frame"] == previous["timeline"]["end_frame"] + 1


@pytest.mark.parametrize("model", list(wf.SHOT_MODELS))
def test_create_manifest_uses_existing_model_defaults(model):
    manifest = make_manifest(count=1, model=model, with_end=False)
    defaults = wf.SHOT_MODEL_DEFAULTS[model]
    assert manifest["width"] == defaults["width"]
    assert manifest["height"] == defaults["height"]
    assert manifest["frames"] == defaults["frames"]
    assert manifest["fps"] == defaults["fps"]


def test_validation_rejects_bad_model_dimensions_frames_and_overlap():
    mutations = [
        lambda m: m.update(model="not-a-model"),
        lambda m: m.update(width=640, height=480),
        lambda m: m.update(frames=80),
        lambda m: m.update(overlap_frames=m["frames"]),
        lambda m: m.update(schema_version=2),
    ]
    for mutate in mutations:
        manifest = make_manifest()
        mutate(manifest)
        with pytest.raises(c.ContinuityError):
            c.validate_manifest(manifest)


def test_validation_rejects_bad_window_order_status_and_ltxv_end_keyframe():
    manifest = make_manifest()
    manifest["windows"][1]["index"] = 3
    with pytest.raises(c.ContinuityError, match="contiguous"):
        c.validate_manifest(manifest)

    manifest = make_manifest()
    manifest["windows"][0]["status"] = []
    with pytest.raises(c.ContinuityError, match="invalid status"):
        c.validate_manifest(manifest)

    manifest = make_manifest(model="ltxv2b", with_end=False)
    manifest["windows"][0]["end_keyframe"] = "target.png"
    with pytest.raises(c.ContinuityError, match="not supported"):
        c.validate_manifest(manifest)


def test_first_window_requires_a_start_asset():
    with pytest.raises(c.ContinuityError, match="first window"):
        make_manifest(reference_keyframe=None)


def test_reconcile_tracks_jobs_and_only_done_handoffs():
    manifest = make_manifest()
    for window, job_id in zip(manifest["windows"], ("job-a", "job-b", "job-c")):
        window["job_id"] = job_id
    result = c.reconcile_manifest(manifest, {
        "job-a": {"status": "done", "output": {"video": "/jobs/a.mp4"}},
        "job-b": {"status": "running"},
        "job-c": {"status": "done", "output": {}},
    })

    assert [w["status"] for w in result["windows"]] == ["done", "running", "error"]
    assert result["windows"][0]["video"] == "/jobs/a.mp4"
    assert result["windows"][1]["handoff"]["previous_video"] == "/jobs/a.mp4"
    assert result["windows"][1]["handoff"]["extract_frame"] == {"source": "/jobs/a.mp4", "frame": 80}
    assert result["windows"][2]["handoff"]["previous_video"] is None
    assert "no video output" in result["windows"][2]["error"]


def test_reconcile_marks_missing_and_failed_job_records_explicitly():
    manifest = make_manifest(count=2)
    manifest["windows"][0]["job_id"] = "missing-job"
    manifest["windows"][1]["job_id"] = "failed-job"
    result = c.reconcile_manifest(manifest, {
        "failed-job": {"status": "error", "error": "render failed"},
    })
    assert result["windows"][0]["status"] == "error"
    assert "job record not found" in result["windows"][0]["error"]
    assert result["windows"][1]["status"] == "error"
    assert result["windows"][1]["error"] == "render failed"


def test_reconcile_invalidates_stale_downstream_done_windows():
    manifest = make_manifest()
    for window, job_id in zip(manifest["windows"], ("job-a", "job-b", "job-c")):
        window["job_id"] = job_id
    result = c.reconcile_manifest(manifest, {
        "job-a": {"status": "error", "error": "first window failed"},
        "job-b": {"status": "done", "output": {"video": "/jobs/job-b.mp4"}},
        "job-c": {"status": "done", "output": {"video": "/jobs/job-c.mp4"}},
    })
    assert result["windows"][0]["status"] == "error"
    for window in result["windows"][1:]:
        assert window["status"] == "pending"
        assert window["job_id"] is None
        assert window["video"] is None
        assert "is not done" in window["invalidation_reason"]


def test_qc_plan_derives_raw_frame_and_montage_instructions():
    manifest = make_manifest()
    original = copy.deepcopy(manifest)
    result = c.plan_qc(manifest)

    assert manifest == original
    qc = result["qc"]
    assert len(qc["windows"]) == 3
    assert len(qc["seams"]) == 2
    assert [w["generated_frames"] for w in qc["windows"]] == [81, 81, 81]
    assert [w["expected_output_frames"] for w in qc["windows"]] == [81, 80, 80]
    for window in qc["windows"]:
        assert window["extract_frame"] == {
            "source": None, "positions": ["first", "middle", "last"],
        }
        assert window["qc_montage"]["n"] == 3
        assert window["qc_montage"]["source"] is None
    seam = qc["seams"][0]
    assert seam["previous_last_frame"] == {"source": None, "frame": 80}
    assert seam["current_first_generated_frame"] == {"source": None, "frame": 0}
    assert seam["current_first_retained_frame"] == {"source": None, "frame": 1}
    assert seam["trim_frames"] == 1
    assert seam["previous_timeline_end_frame"] == 80
    assert seam["current_timeline_start_frame"] == 81
    assert qc["final"]["expected_frames"] == 241
    assert qc["final"]["expected_duration_s"] == 15.0625


def test_qc_plan_uses_sources_only_for_done_windows():
    manifest = make_manifest(count=2)
    manifest["windows"][0]["job_id"] = "job-a"
    manifest["windows"][1]["job_id"] = "job-b"
    reconciled = c.reconcile_manifest(manifest, {
        "job-a": {"status": "done", "output": {"video": "/jobs/a.mp4"}},
        "job-b": {"status": "done", "output": {"video": "/jobs/b.mp4"}},
    })
    qc = c.plan_qc(reconciled)["qc"]
    assert qc["windows"][0]["extract_frame"]["source"] == "/jobs/a.mp4"
    assert qc["windows"][1]["qc_montage"]["source"] == "/jobs/b.mp4"
    assert qc["seams"][0]["previous_last_frame"] == {"source": "/jobs/a.mp4", "frame": 80}
    assert qc["seams"][0]["current_first_retained_frame"] == {"source": "/jobs/b.mp4", "frame": 1}


def test_qc_plan_handles_zero_overlap_without_changing_raw_indices():
    qc = c.plan_qc(make_manifest(count=2, overlap_frames=0))["qc"]
    seam = qc["seams"][0]
    assert seam["current_first_generated_frame"]["frame"] == 0
    assert seam["current_first_retained_frame"]["frame"] == 0
    assert seam["trim_frames"] == 0
    assert qc["final"]["expected_frames"] == 162


def test_invalidate_from_resets_window_and_downstream_only():
    manifest = make_manifest()
    for window, job_id in zip(manifest["windows"], ("job-a", "job-b", "job-c")):
        window["job_id"] = job_id
    reconciled = c.reconcile_manifest(manifest, {
        job_id: {"status": "done", "output": {"video": f"/jobs/{job_id}.mp4"}}
        for job_id in ("job-a", "job-b", "job-c")
    })
    original = copy.deepcopy(reconciled)

    invalidated = c.invalidate_from(reconciled, 2, "changed boundary")

    assert reconciled == original
    assert invalidated["windows"][0]["status"] == "done"
    assert invalidated["windows"][0]["job_id"] == "job-a"
    assert invalidated["windows"][0]["video"] == "/jobs/job-a.mp4"
    for window in invalidated["windows"][1:]:
        assert window["status"] == "pending"
        assert window["job_id"] is None
        assert window["video"] is None
        assert window["invalidation_reason"] == "changed boundary"
    assert invalidated["windows"][2]["handoff"]["previous_video"] is None

    with pytest.raises(c.ContinuityError):
        c.invalidate_from(reconciled, 0, "bad index")
    with pytest.raises(c.ContinuityError):
        c.invalidate_from(reconciled, 1, "")
