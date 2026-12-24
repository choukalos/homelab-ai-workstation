"""Isolated API/flow tests for generic deterministic motion QC."""
from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image


def _submission(monkeypatch, server):
    calls = []
    monkeypatch.setattr(server, "job_slot", lambda: nullcontext())
    monkeypatch.setattr(server, "new_job", lambda flow, payload: "motion123456")
    monkeypatch.setattr(server, "enqueue_job",
                        lambda jid, flow, payload, extra: calls.append((jid, flow, payload, extra)))
    return calls


def test_motion_qc_api_submits_normalized_cpu_job(monkeypatch):
    import server

    monkeypatch.setattr(server, "_resolve_motion_source", lambda value: Path(value))
    calls = _submission(monkeypatch, server)
    response = TestClient(server.app).post("/motion_qc", json={
        "source": "/job/source.mp4", "direction": "right", "max_frames": 8,
    })
    assert response.status_code == 200
    assert response.json() == {"job_id": "motion123456"}
    jid, flow, payload, extra = calls[0]
    assert (jid, flow, extra) == ("motion123456", "motion_qc", {})
    assert payload["enabled"] is True
    assert payload["direction"] == "right"
    assert payload["max_frames"] == 8


def test_motion_qc_api_rejects_invalid_options_without_job_creation(monkeypatch):
    import server

    calls = _submission(monkeypatch, server)
    response = TestClient(server.app).post("/motion_qc", json={
        "source": "/job/source.mp4", "direction": "diagonal",
    })
    assert response.status_code == 400
    assert calls == []
    response = TestClient(server.app).post("/motion_qc", json={"direction": "right"})
    assert response.status_code == 400
    assert calls == []


def test_motion_qc_api_rejects_outside_source_without_job_creation(monkeypatch):
    import server

    calls = _submission(monkeypatch, server)
    response = TestClient(server.app).post("/motion_qc", json={
        "source": "/etc/passwd", "direction": "right",
    })
    assert response.status_code == 400
    assert calls == []


def test_motion_qc_body_cap_is_enforced_before_job_creation(monkeypatch):
    import server

    calls = _submission(monkeypatch, server)
    response = TestClient(server.app).post(
        "/motion_qc", content=b"x" * (server.MOTION_QC_MAX_BODY_BYTES + 1),
        headers={"content-length": str(server.MOTION_QC_MAX_BODY_BYTES + 1)})
    assert response.status_code == 413
    assert calls == []


def test_motion_source_cannot_escape_approved_roots(tmp_path, monkeypatch):
    import server

    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"not a video")
    monkeypatch.setattr(server, "_resolve_src", lambda value: outside)
    with pytest.raises(ValueError, match="inside the media run or basedir"):
        server._resolve_motion_source(str(outside))


def test_frame_sampling_uses_bounded_even_ffmpeg_selection(tmp_path, monkeypatch):
    import server

    source = tmp_path / "source.mp4"
    source.write_bytes(b"mock")
    job = tmp_path / "job"
    job.mkdir()
    captured = {}
    monkeypatch.setattr(server, "_probe_summary", lambda path: {
        "width": 640, "height": 360, "fps": 16, "frames": 161,
        "duration_s": 10.0625, "video_codec": "h264",
    })
    monkeypatch.setattr(server, "to_container", lambda path: "/comfy/mnt/mock-output.png")
    monkeypatch.setattr(server, "to_container_any", lambda path: "/comfy/mnt/source.mp4")

    def fake_ffmpeg(args, timeout):
        captured["args"] = args
        captured["timeout"] = timeout
        for index in (1, 2):
            Image.new("RGB", (192, 110), (index * 30, 40, 80)).save(
                job / "motion_frames" / f"frame_{index:05d}.png")

    monkeypatch.setattr(server, "run_ffmpeg", fake_ffmpeg)
    paths, indices, probe = server._motion_frame_paths(source, job, 4)
    assert len(paths) == 2
    assert indices == [0, 41]
    assert probe["frames"] == 161
    video_filter = captured["args"][captured["args"].index("-vf") + 1]
    assert "select=not(mod(n\\,41))" in video_filter
    assert captured["args"][-3:-1] == ["-frames:v", "4"]
    assert captured["timeout"] == 1800
    # The nested output directory must be writable by ComfyUI's ffmpeg user,
    # not just by the orchestrator that creates it.
    assert (job / "motion_frames").stat().st_mode & 0o777 == 0o777


def test_frame_sampling_rejects_unknown_frame_rate_and_count(tmp_path, monkeypatch):
    import server

    source = tmp_path / "source.mp4"
    source.write_bytes(b"mock")
    job = tmp_path / "job"
    job.mkdir()
    monkeypatch.setattr(server, "_probe_summary", lambda path: {
        "width": 640, "height": 360, "fps": None, "frames": None,
        "duration_s": 10.0, "video_codec": "h264",
    })
    with pytest.raises(ValueError, match="frame count or frame rate"):
        server._motion_frame_paths(source, job, 4)


def test_flow_writes_report_but_never_marks_visual_review_passed(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    source = tmp_path / "source.mp4"
    source.write_bytes(b"mock")
    frames = []
    for index in (1, 2):
        path = job_dir / "motion_123456" / f"frame_{index:05d}.png"
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (192, 110), (30 * index, 40, 80)).save(path)
        frames.append(path)
    monkeypatch.setattr(server, "_resolve_motion_source", lambda value: source)
    monkeypatch.setattr(server, "_motion_frame_paths", lambda *args: (
        frames, [0, 80], {"width": 832, "height": 480, "fps": 16,
                          "frames": 161, "duration_s": 10.0625, "video_codec": "h264"},
    ))

    result = server.flow_motion_qc({"source": str(source), "direction": "right"}, "motion_123456")
    report_path = Path(result["report"])
    report = json.loads(report_path.read_text())
    assert result["motion_status"] == "inconclusive"
    assert result["visual_review"] == "pending_visual_review"
    assert report["source_frame_indices"] == [0, 80]
    assert report["video_probe"]["frames"] == 161
    assert report["visual_review"] == "pending_visual_review"
