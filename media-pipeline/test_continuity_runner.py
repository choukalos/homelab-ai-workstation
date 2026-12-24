"""Synthetic tests for continuity orchestration; no server, GPU, or media I/O."""
from __future__ import annotations

import copy

import pytest

import continuity as c
import continuity_runner as cr


class FakeExecutor:
    def __init__(self, *, probe=None):
        self.artifacts = {"/job/input/start.png"}
        self.saved = []
        self.calls = []
        self.renders = []
        self.assemblies = []
        self.fail_once = set()
        self.fail_always = set()
        self.probe = probe or {
            "frames": 9, "duration_s": 0.5625, "width": 832, "height": 480, "fps": 16.0,
        }

    def save_manifest(self, manifest):
        self.saved.append(copy.deepcopy(manifest))

    def artifact_exists(self, path):
        return path in self.artifacts

    def _maybe_fail(self, step):
        if step in self.fail_always:
            raise RuntimeError(f"synthetic failure: {step}")
        if step in self.fail_once:
            self.fail_once.remove(step)
            raise RuntimeError(f"synthetic transient failure: {step}")

    def render_window(self, shot, *, step_id):
        self.calls.append(("render", step_id))
        self._maybe_fail(step_id)
        self.renders.append(copy.deepcopy(shot))
        video = f"/artifacts/{step_id}.mp4"
        self.artifacts.add(video)
        return {"job_id": step_id, "output": {"video": video}}

    def extract_frame(self, source, frame, *, step_id):
        self.calls.append(("extract", step_id, source, frame))
        self._maybe_fail(step_id)
        image = f"/artifacts/{step_id}.png"
        self.artifacts.add(image)
        return {"job_id": step_id, "output": {"frames": [image], "count": 1}}

    def assemble(self, shots, settings, *, step_id):
        self.calls.append(("assemble", step_id))
        self._maybe_fail(step_id)
        self.assemblies.append((copy.deepcopy(shots), copy.deepcopy(settings)))
        video = "/artifacts/assemble.mp4"
        self.artifacts.add(video)
        return {"job_id": step_id, "output": {"video": video}}

    def qc_montage(self, source, *, step_id, n=3):
        self.calls.append(("qc", step_id, source, n))
        self._maybe_fail(step_id)
        image = f"/artifacts/{step_id}.png"
        self.artifacts.add(image)
        return {"job_id": step_id, "output": {"image": image}}

    def montage_images(self, images, *, step_id, cols):
        self.calls.append(("montage", step_id, list(images), cols))
        self._maybe_fail(step_id)
        image = f"/artifacts/{step_id}.png"
        self.artifacts.add(image)
        return {"job_id": step_id, "output": {"image": image}}

    def probe_video(self, path):
        self.calls.append(("probe", path))
        return copy.deepcopy(self.probe)

    def motion_qc(self, source, options, *, step_id):
        self.calls.append(("motion_qc", step_id, source, copy.deepcopy(options)))
        report = "/artifacts/final-motion.json"
        self.artifacts.add(report)
        return {"job_id": step_id, "output": {
            "report": report, "motion_status": "passed", "method": "template_tracker",
            "frames_analyzed": 5, "visual_review": "pending_visual_review",
        }}


def manifest(*, windows=None):
    return c.create_manifest(
        scene_id="synthetic-continuity",
        subject="A synthetic subject",
        reference_keyframe="/job/input/start.png",
        model="wan14b_fast", width=832, height=480, frames=5, fps=16,
        overlap_frames=1,
        windows=windows or [
            {"id": "w1", "action": "establish", "steady_hold": "hold the subject"},
            {"id": "w2", "action": "continue", "steady_hold": "continue the motion",
             "previous_end": "the subject turns"},
        ],
    )


def test_two_windows_use_exact_handoff_and_frame_ranges():
    executor = FakeExecutor()
    result = cr.ContinuityRunner(executor, run_qc=False).execute(manifest())

    assert len(executor.renders) == 2
    assert executor.renders[0]["keyframe"] == "/job/input/start.png"
    handoff = next(call for call in executor.calls if call[0] == "extract")
    assert handoff[2:] == ("/artifacts/w1-render.mp4", 4)
    assert executor.renders[1]["keyframe"] == "/artifacts/w2-handoff.png"
    shots, settings = executor.assemblies[0]
    assert shots == [
        {"path": "/artifacts/w1-render.mp4"},
        {"path": "/artifacts/w2-render.mp4", "start_frame": 1, "end_frame": 5},
    ]
    assert settings == {"width": 832, "height": 480, "fps": 16.0}
    assert result["video"] == "/artifacts/assemble.mp4"
    assert result["resumed_windows"] == 0
    assert result["visual_review"] == "not_run"


def test_successful_run_resumes_windows_assembly_and_qc_without_new_flow_calls():
    first = FakeExecutor()
    cr.ContinuityRunner(first).execute(manifest())
    saved = first.saved[-1]
    artifacts = set(first.artifacts)

    second = FakeExecutor()
    second.artifacts = artifacts
    result = cr.ContinuityRunner(second).execute(saved, resume=True)

    assert result["resumed_windows"] == 2
    assert result["assembly_reused"] is True
    assert not [call for call in second.calls if call[0] in {"render", "extract", "assemble", "qc", "montage", "probe"}]
    assert result["qc"]["review_status"] == "pending_visual_review"


def test_transient_render_failure_is_retried_before_next_window():
    executor = FakeExecutor()
    executor.fail_once.add("w1-render")
    result = cr.ContinuityRunner(executor, retries=1, run_qc=False).execute(manifest())

    assert [call for call in executor.calls if call[0] == "render"] == [
        ("render", "w1-render"), ("render", "w1-render"), ("render", "w2-render"),
    ]
    assert result["manifest"]["windows"][0]["status"] == "done"


def test_permanent_failure_stops_later_windows_and_preserves_error():
    executor = FakeExecutor()
    executor.fail_always.add("w2-render")
    with pytest.raises(cr.ContinuityExecutionError):
        cr.ContinuityRunner(executor, retries=1, run_qc=False).execute(manifest())

    assert [call for call in executor.calls if call[0] == "render"] == [
        ("render", "w1-render"), ("render", "w2-render"), ("render", "w2-render"),
    ]
    saved = executor.saved[-1]
    assert saved["windows"][0]["status"] == "done"
    assert saved["windows"][1]["status"] == "error"
    assert "synthetic failure" in saved["windows"][1]["error"]
    assert saved["assembly"]["status"] == "pending"


def test_missing_saved_artifact_invalidates_that_window_and_downstream():
    first = FakeExecutor()
    cr.ContinuityRunner(first, run_qc=False).execute(manifest())
    saved = first.saved[-1]
    saved["windows"][0]["video"] = "/artifacts/missing.mp4"
    executor = FakeExecutor()
    executor.artifacts = set(first.artifacts)

    result = cr.ContinuityRunner(executor, run_qc=False).execute(saved, resume=True)

    assert [call for call in executor.calls if call[0] == "render"] == [
        ("render", "w1-render"), ("render", "w2-render"),
    ]
    assert result["resumed_windows"] == 0
    assert result["manifest"]["windows"][0]["status"] == "done"
    assert result["manifest"]["windows"][1]["status"] == "done"


def test_legacy_motion_disabled_signature_matches_v3_contract():
    plan = c.validate_manifest(manifest())
    expected_global = {
        key: plan.get(key) for key in cr._GLOBAL_SIGNATURE_FIELDS
    }
    expected_global["prompt_version"] = c.LEGACY_PROMPT_VERSION
    assert cr._execution_signatures(plan)["global"] == cr._signature(expected_global)


def test_prompt_contract_change_invalidates_saved_terminal_windows(monkeypatch):
    first = FakeExecutor()
    value = manifest()
    value["motion"] = {"enabled": True, "direction": "right"}
    cr.ContinuityRunner(first, run_qc=False).execute(value)
    saved = first.saved[-1]
    monkeypatch.setattr(c, "PROMPT_VERSION", c.PROMPT_VERSION + 1)
    executor = FakeExecutor()
    executor.artifacts = set(first.artifacts)

    result = cr.ContinuityRunner(executor, run_qc=False).execute(saved, resume=True)

    assert result["resumed_windows"] == 0
    assert [call for call in executor.calls if call[0] == "render"] == [
        ("render", "w1-render"), ("render", "w2-render"),
    ]


def test_motion_disabled_resume_does_not_rerender_for_v4_prompt_contract(monkeypatch):
    # Simulate artifacts produced by the old global v3 contract, then upgrade
    # the module to v4 before resume. A global v4 fingerprint would rerender;
    # the unchanged motion-disabled profile must retain the v3 fingerprint.
    monkeypatch.setattr(c, "PROMPT_VERSION", c.LEGACY_PROMPT_VERSION)
    first = FakeExecutor()
    cr.ContinuityRunner(first, run_qc=False).execute(manifest())
    saved = first.saved[-1]
    monkeypatch.setattr(c, "PROMPT_VERSION", c.LEGACY_PROMPT_VERSION + 1)
    executor = FakeExecutor()
    executor.artifacts = set(first.artifacts)

    result = cr.ContinuityRunner(executor, run_qc=False).execute(saved, resume=True)
    assert result["resumed_windows"] == 2
    assert not [call for call in executor.calls if call[0] in {"render", "assemble"}]


def test_changed_earlier_window_invalidates_it_and_downstream_on_resume():
    first = FakeExecutor()
    cr.ContinuityRunner(first, run_qc=False).execute(manifest())
    saved = first.saved[-1]
    saved["windows"][0]["action"] = "changed action"
    executor = FakeExecutor()
    executor.artifacts = set(first.artifacts)

    result = cr.ContinuityRunner(executor, run_qc=False).execute(saved, resume=True)

    assert [call for call in executor.calls if call[0] == "render"] == [
        ("render", "w1-render"), ("render", "w2-render"),
    ]
    assert result["resumed_windows"] == 0


def test_changed_later_window_preserves_completed_predecessor():
    first = FakeExecutor()
    cr.ContinuityRunner(first, run_qc=False).execute(manifest())
    saved = first.saved[-1]
    saved["windows"][1]["steady_hold"] = "changed later hold"
    executor = FakeExecutor()
    executor.artifacts = set(first.artifacts)

    result = cr.ContinuityRunner(executor, run_qc=False).execute(saved, resume=True)

    assert [call for call in executor.calls if call[0] == "render"] == [
        ("render", "w2-render"),
    ]
    assert result["resumed_windows"] == 1


def test_qc_uses_previous_last_current_first_and_first_retained_frames():
    executor = FakeExecutor()
    result = cr.ContinuityRunner(executor).execute(manifest())

    extracts = [call for call in executor.calls if call[0] == "extract"]
    assert ("extract", "w2-handoff", "/artifacts/w1-render.mp4", 4) in extracts
    assert ("extract", "w1-w2-seam-previous-last", "/artifacts/w1-render.mp4", 4) in extracts
    assert ("extract", "w1-w2-seam-current-first", "/artifacts/w2-render.mp4", 0) in extracts
    assert ("extract", "w1-w2-seam-current-retained", "/artifacts/w2-render.mp4", 1) in extracts
    seam_montage = next(call for call in executor.calls if call[0] == "montage")
    assert seam_montage[2] == [
        "/artifacts/w1-w2-seam-previous-last.png",
        "/artifacts/w1-w2-seam-current-first.png",
        "/artifacts/w1-w2-seam-current-retained.png",
    ]
    assert seam_montage[3] == 3
    assert result["qc"]["technical"]["status"] == "passed"
    assert result["qc"]["technical"]["frame_count_verified"] is True
    assert result["visual_review"] == "pending_visual_review"


def test_motion_profile_attaches_diagnostic_qc_without_visual_pass():
    executor = FakeExecutor()
    value = manifest()
    value["motion"] = {"enabled": True, "direction": "right"}
    result = cr.ContinuityRunner(executor).execute(value)

    motion_calls = [call for call in executor.calls if call[0] == "motion_qc"]
    assert len(motion_calls) == 1
    assert motion_calls[0][2] == "/artifacts/assemble.mp4"
    assert result["qc"]["motion"]["motion_status"] == "passed"
    assert result["qc"]["motion"]["visual_review"] == "pending_visual_review"
    assert result["visual_review"] == "pending_visual_review"


def test_tracking_threshold_change_reruns_qc_without_rerendering():
    first = FakeExecutor()
    value = manifest()
    value["motion"] = {"enabled": True, "direction": "right", "threshold": 18}
    cr.ContinuityRunner(first).execute(value)
    saved = first.saved[-1]
    saved["motion"]["threshold"] = 20
    second = FakeExecutor()
    second.artifacts = set(first.artifacts)

    result = cr.ContinuityRunner(second).execute(saved, resume=True)

    assert result["resumed_windows"] == 2
    assert result["assembly_reused"] is True
    assert not [call for call in second.calls if call[0] in {"render", "assemble"}]
    assert len([call for call in second.calls if call[0] == "motion_qc"]) == 1


def test_polish_is_not_silently_ignored():
    value = manifest()
    value["polish"]["enabled"] = True
    with pytest.raises(cr.ContinuityExecutionError, match="polish execution is deferred"):
        cr.ContinuityRunner(FakeExecutor(), run_qc=False).execute(value)


def test_probe_frame_count_mismatch_is_not_a_technical_pass():
    executor = FakeExecutor(probe={
        "frames": 8, "duration_s": 0.5625, "width": 832, "height": 480, "fps": 16.0,
    })
    with pytest.raises(cr.ContinuityExecutionError, match="technical probe"):
        cr.ContinuityRunner(executor).execute(manifest())
    assert executor.saved[-1]["qc_results"]["technical"]["checks"]["frames"] is False
