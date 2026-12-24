"""Continuity API and parent-flow contract tests with all job execution mocked."""
from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

from fastapi.testclient import TestClient

import continuity as c


def test_dockerfile_copies_continuity_runtime_modules():
    dockerfile = Path(__file__).with_name("Dockerfile").read_text()
    copy_line = next(line for line in dockerfile.splitlines()
                     if line.startswith("COPY server.py "))
    tokens = copy_line.split()
    for module in ("continuity.py", "continuity_runner.py", "continuity_matrix.py", "motion_qc.py"):
        assert module in tokens


def make_manifest():
    return c.create_manifest(
        scene_id="api-synthetic", subject="synthetic", reference_keyframe="/job/start.png",
        model="wan14b_fast", width=832, height=480, frames=5, fps=16, overlap_frames=1,
        windows=[
            {"id": "w1", "action": "establish", "steady_hold": "hold"},
            {"id": "w2", "action": "continue", "steady_hold": "continue"},
        ],
    )


def patch_submission(monkeypatch, server):
    calls = []
    monkeypatch.setattr(server, "job_slot", lambda: nullcontext())
    monkeypatch.setattr(server, "new_job", lambda flow, payload: "newjob123456")
    monkeypatch.setattr(server, "enqueue_job",
                        lambda jid, flow, payload, extra: calls.append((jid, flow, payload, extra)))
    return calls


def test_api_submits_valid_manifest_as_one_parent_job(monkeypatch):
    import server

    calls = patch_submission(monkeypatch, server)
    response = TestClient(server.app).post(
        "/continuity", json={"manifest": make_manifest(), "run_qc": False, "retries": 0})
    assert response.status_code == 200
    assert response.json() == {"job_id": "newjob123456"}
    assert len(calls) == 1
    jid, flow, payload, extra = calls[0]
    assert jid == "newjob123456"
    assert flow == "continuity"
    assert payload["run_qc"] is False
    assert payload["retries"] == 0
    assert payload["manifest"]["scene_id"] == "api-synthetic"
    assert extra == {}


def test_api_new_submission_discards_supplied_terminal_artifacts(monkeypatch):
    import server

    calls = patch_submission(monkeypatch, server)
    value = make_manifest()
    value["windows"][0].update(status="done", job_id="oldw1", video="/job/old-w1.mp4")
    value["assembly"] = {"status": "done", "video": "/job/old-final.mp4"}
    value["qc_results"] = {"status": "done"}
    response = TestClient(server.app).post("/continuity", json={"manifest": value})
    assert response.status_code == 200
    submitted = calls[0][2]["manifest"]
    assert submitted["windows"][0]["status"] == "pending"
    assert submitted["windows"][0]["job_id"] is None
    assert submitted["windows"][0]["video"] is None
    assert "assembly" not in submitted
    assert "qc_results" not in submitted


def test_api_rejects_deferred_polish_without_creating_job(monkeypatch):
    import server

    calls = patch_submission(monkeypatch, server)
    value = make_manifest()
    value["polish"]["enabled"] = True
    response = TestClient(server.app).post("/continuity", json={"manifest": value})
    assert response.status_code == 400
    assert calls == []


def test_api_resume_loads_only_saved_continuity_manifest(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    old_id = "abcdef012345"
    old = job_dir / old_id
    old.mkdir(parents=True)
    saved = make_manifest()
    saved["windows"][0].update(status="done", job_id="oldw1", video="/job/w1.mp4")
    (old / "continuity_manifest.json").write_text(json.dumps(saved))
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "JOBS", {old_id: {"flow": "continuity", "status": "error"}})
    calls = patch_submission(monkeypatch, server)

    response = TestClient(server.app).post(
        "/continuity", json={"resume_job_id": old_id, "run_qc": False})
    assert response.status_code == 200
    assert calls[0][2]["manifest"]["windows"][0]["video"] == "/job/w1.mp4"
    assert calls[0][2]["resume_job_id"] == old_id


def test_api_resume_after_restart_requires_durable_continuity_record(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    old_id = "abcdef012345"
    old = job_dir / old_id
    old.mkdir(parents=True)
    (old / "continuity_manifest.json").write_text(json.dumps(make_manifest()))
    ledger = tmp_path / "jobs.jsonl"
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "JOBS_JSONL", ledger)
    monkeypatch.setattr(server, "JOBS", {})
    calls = patch_submission(monkeypatch, server)

    # A directory and a JSON file alone are not authorization to resume.
    response = TestClient(server.app).post(
        "/continuity", json={"resume_job_id": old_id})
    assert response.status_code == 400
    assert calls == []

    ledger.write_text(json.dumps({
        "job_id": old_id, "flow": "shots", "status": "done",
    }) + "\n")
    response = TestClient(server.app).post(
        "/continuity", json={"resume_job_id": old_id})
    assert response.status_code == 400
    assert calls == []

    ledger.write_text(json.dumps({
        "job_id": old_id, "flow": "continuity", "status": "done",
    }) + "\n")
    response = TestClient(server.app).post(
        "/continuity", json={"resume_job_id": old_id})
    assert response.status_code == 200
    assert calls[0][2]["resume_job_id"] == old_id


def test_api_resume_rejects_manifest_symlink(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    old_id = "abcdef012345"
    old = job_dir / old_id
    old.mkdir(parents=True)
    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps(make_manifest()))
    (old / "continuity_manifest.json").symlink_to(outside)
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "JOBS", {
        old_id: {"flow": "continuity", "status": "done"},
    })
    calls = patch_submission(monkeypatch, server)

    response = TestClient(server.app).post(
        "/continuity", json={"resume_job_id": old_id})
    assert response.status_code == 400
    assert calls == []


def test_api_resume_rejects_job_directory_symlink(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    old_id = "abcdef012345"
    target = job_dir / "target-job"
    target.mkdir(parents=True)
    (target / "continuity_manifest.json").write_text(json.dumps(make_manifest()))
    (job_dir / old_id).symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "JOBS", {
        old_id: {"flow": "continuity", "status": "done"},
    })
    calls = patch_submission(monkeypatch, server)

    response = TestClient(server.app).post(
        "/continuity", json={"resume_job_id": old_id})
    assert response.status_code == 400
    assert calls == []


def test_api_rejects_resume_while_previous_job_is_running(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    old_id = "abcdef012345"
    (job_dir / old_id).mkdir(parents=True)
    (job_dir / old_id / "continuity_manifest.json").write_text(json.dumps(make_manifest()))
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "JOBS", {old_id: {"flow": "continuity", "status": "running"}})
    calls = patch_submission(monkeypatch, server)
    response = TestClient(server.app).post("/continuity", json={"resume_job_id": old_id})
    assert response.status_code == 400
    assert calls == []


def test_api_rejects_oversized_request_before_creating_job(monkeypatch):
    import server

    calls = patch_submission(monkeypatch, server)
    response = TestClient(server.app).post(
        "/continuity", content=b"{}",
        headers={"content-length": str(server.CONTINUITY_MAX_BODY_BYTES + 1)})
    assert response.status_code == 413
    assert calls == []


def test_api_chunked_continuity_body_is_capped_before_job_creation(monkeypatch):
    import server

    calls = patch_submission(monkeypatch, server)
    chunks = iter([b"x" * (1024 * 1024) for _ in range(9)])
    response = TestClient(server.app).post(
        "/continuity", content=chunks, headers={"content-type": "application/json"})
    assert response.status_code == 413
    assert response.request.headers.get("transfer-encoding") == "chunked"
    assert calls == []


def test_parent_flow_persists_manifest_and_uses_runner_options(tmp_path, monkeypatch):
    import server

    (tmp_path / "parent").mkdir()
    monkeypatch.setattr(server, "JOB_DIR", tmp_path)
    captured = {}

    class FakeExecutor:
        def __init__(self, parent_jid, manifest_path, *, user=None, client=None):
            captured["executor"] = (parent_jid, manifest_path, user, client)

        def save_manifest(self, manifest):
            captured["saved"] = manifest

    class FakeRunner:
        def __init__(self, executor, *, retries, run_qc):
            captured["options"] = (retries, run_qc)

        def execute(self, manifest, *, resume=False):
            captured["executed"] = manifest
            captured["resume"] = resume
            return {
                "video": "/job/final.mp4", "assembly": {"status": "done"},
                "qc": {"status": "disabled"}, "resumed_windows": 2,
                "assembly_reused": True, "visual_review": "not_run",
            }

    monkeypatch.setattr(server.continuity_matrix, "MatrixContinuityExecutor", FakeExecutor)
    monkeypatch.setattr(server.continuity_runner, "ContinuityRunner", FakeRunner)
    value = make_manifest()
    value["windows"][0].update(status="done", job_id="oldw1", video="/job/old-w1.mp4")
    value["assembly"] = {"status": "done", "video": "/job/old-final.mp4"}
    result = server.flow_continuity({
        "manifest": value, "retries": 0, "run_qc": False,
        "user": "synthetic-user", "client": "synthetic-client",
    }, "parent")

    assert result["video"] == "/job/final.mp4"
    assert captured["options"] == (0, False)
    assert captured["resume"] is False
    assert captured["executor"][0] == "parent"
    assert captured["executor"][2:] == ("synthetic-user", "synthetic-client")
    assert captured["saved"]["scene_id"] == "api-synthetic"
    assert captured["saved"]["windows"][0]["status"] == "pending"
    assert "assembly" not in captured["saved"]
    assert captured["executed"]["scene_id"] == "api-synthetic"
    assert server.FLOW_MAP["continuity"] is server.flow_continuity
