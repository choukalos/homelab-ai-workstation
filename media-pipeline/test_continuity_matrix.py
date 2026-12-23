"""Mocked Matrix adapter and frame-range tests; no Docker/GPU/media I/O."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import continuity_matrix as cm


class FakeMetering:
    def __init__(self):
        self.records = []

    def record_job(self, job):
        self.records.append(dict(job))


class FakeServer:
    def __init__(self, root: Path):
        self.RUN_DIR = root
        self.JOB_DIR = root / "media_jobs"
        self.JOB_DIR.mkdir(parents=True)
        self.JOBS = {}
        self.FLOW_MAP = {}
        self.metering = FakeMetering()
        self.copy_calls = []
        self.enqueue_calls = []
        self.counter = 0

    def new_job(self, flow, payload):
        self.counter += 1
        jid = f"child{self.counter:03d}"
        (self.JOB_DIR / jid / "input").mkdir(parents=True)
        self.JOBS[jid] = {
            "id": jid, "flow": flow, "status": "queued", "payload": payload,
            "output": {}, "error": None,
        }
        return jid

    def set_status(self, jid, status, **kw):
        self.JOBS[jid].update(status=status, **kw)

    def copy_to_comfy_input(self, jid, filename):
        self.copy_calls.append((jid, filename))

    def enqueue_job(self, *args):
        self.enqueue_calls.append(args)
        raise AssertionError("inline child must not be enqueued")

    def _probe_summary(self, path):
        return {"duration_s": 1.0, "width": 832, "height": 480, "fps": 16.0, "frames": 16}


def adapter(root: Path, monkeypatch):
    fake = FakeServer(root)
    parent = fake.JOB_DIR / "parent"
    (parent / "input").mkdir(parents=True)
    executor = cm.MatrixContinuityExecutor("parent", parent / "continuity_manifest.json")
    monkeypatch.setattr(cm.MatrixContinuityExecutor, "_server", staticmethod(lambda: fake))
    return fake, executor


def shot(**overrides):
    value = {
        "model": "wan14b_fast", "prompt": "synthetic prompt", "width": 832,
        "height": 480, "frames": 5, "fps": 16.0, "seed": 42,
        "keyframe": None, "end_keyframe": None, "action": "steady_hold",
    }
    value.update(overrides)
    return value


def test_render_stages_keyframe_and_runs_inline_without_enqueue(tmp_path, monkeypatch):
    fake, executor = adapter(tmp_path, monkeypatch)
    source = fake.JOB_DIR / "parent" / "input" / "start.png"
    source.write_bytes(b"synthetic-image")
    captured = {}

    def shots_flow(payload, jid, keyframe_name):
        captured.update(payload=payload, jid=jid, keyframe_name=keyframe_name)
        video = fake.JOB_DIR / jid / "shot.mp4"
        video.write_bytes(b"synthetic-video")
        return {"video": str(video)}

    fake.FLOW_MAP["shots"] = shots_flow
    result = executor.render_window(shot(keyframe=str(source), action="early_object_hold"),
                                    step_id="w1-render")

    assert fake.enqueue_calls == []
    assert captured["keyframe_name"].startswith("continuity_")
    assert captured["payload"]["end_keyframe_name"] == captured["keyframe_name"]
    assert captured["payload"]["continuity_parent"] == "parent"
    assert result["job_id"] in fake.JOBS
    assert fake.JOBS[result["job_id"]]["status"] == "done"
    assert fake.JOBS[result["job_id"]]["output"]["video"].endswith("shot.mp4")
    assert len(fake.metering.records) == 1
    assert fake.copy_calls[0][0] == "parent"


def test_adapter_passes_frame_ranges_and_exact_extraction(tmp_path, monkeypatch):
    fake, executor = adapter(tmp_path, monkeypatch)
    source = fake.JOB_DIR / "parent" / "input" / "source.mp4"
    source.write_bytes(b"synthetic-video")
    captured = {}

    def extract(payload, jid):
        captured["extract"] = payload
        return {"frames": [str(fake.JOB_DIR / jid / "frame.png")]}

    def assemble(payload, jid):
        captured["assemble"] = payload
        return {"video": str(fake.JOB_DIR / jid / "final.mp4")}

    fake.FLOW_MAP["extract_frame"] = extract
    fake.FLOW_MAP["assemble"] = assemble
    extracted = executor.extract_frame(str(source), 4, step_id="handoff")
    assert extracted["output"]["frames"][0].endswith("frame.png")
    assert captured["extract"]["frame"] == 4

    executor.assemble([
        {"path": str(source)},
        {"path": str(source), "start_frame": 1, "end_frame": 5},
    ], {"width": 832, "height": 480, "fps": 16.0}, step_id="assemble")
    assert captured["assemble"]["shots"][1]["start_frame"] == 1
    assert captured["assemble"]["shots"][1]["end_frame"] == 5
    assert fake.enqueue_calls == []


def test_manifest_persistence_and_path_confinement(tmp_path, monkeypatch):
    fake, executor = adapter(tmp_path, monkeypatch)
    executor.save_manifest({"schema_version": 1, "windows": []})
    saved = json.loads(executor.manifest_path.read_text())
    assert saved["schema_version"] == 1

    outside = tmp_path / "outside.png"
    outside.write_bytes(b"not-in-media-jobs")
    assert executor.artifact_exists(str(outside)) is False
    with pytest.raises(ValueError, match="escapes media_jobs"):
        executor._resolve_artifact(str(outside))
    with pytest.raises(ValueError, match="escapes media_jobs"):
        executor.assemble([{"path": str(outside)}],
                          {"width": 832, "height": 480, "fps": 16}, step_id="assemble")
    assert fake.JOBS == {}


def test_frame_range_validation_and_ffmpeg_filter(tmp_path, monkeypatch):
    import server

    assert server._frame_range({"start_frame": 1, "end_frame": 5}) == (1, 5)
    for value in (
        {"start_frame": 1}, {"end_frame": 5}, {"start_frame": -1, "end_frame": 5},
        {"start_frame": 5, "end_frame": 5}, {"start_frame": True, "end_frame": 5},
        {"start_frame": 1.5, "end_frame": 5},
    ):
        with pytest.raises(ValueError):
            server._frame_range(value)

    job_dir = tmp_path / "media_jobs"
    job_dir.mkdir()
    jid = "frame-test"
    (job_dir / jid).mkdir()
    source = job_dir / "source.mp4"
    source.write_bytes(b"synthetic-video")
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "RUN_DIR", tmp_path)
    monkeypatch.setattr(server, "to_container", lambda p: str(p))
    monkeypatch.setattr(server, "to_container_any", lambda p: str(p))
    monkeypatch.setattr(server, "_is_video", lambda p: True)
    monkeypatch.setattr(server, "JOBS", {jid: {}})
    commands = []

    def ffmpeg(args, timeout=1800):
        commands.append(list(args))
        Path(args[-1]).write_bytes(b"synthetic-output")

    monkeypatch.setattr(server, "run_ffmpeg", ffmpeg)
    result = server.flow_assemble({
        "shots": [{"path": str(source), "start_frame": 1, "end_frame": 5}],
        "width": 832, "height": 480, "fps": 16,
    }, jid)

    normalize = commands[0]
    vf = normalize[normalize.index("-vf") + 1]
    assert "trim=start_frame=1:end_frame=5,setpts=PTS-STARTPTS" in vf
    assert normalize[normalize.index("-frames:v") + 1] == "4"
    assert result["video"].endswith("final.mp4")


def test_legacy_out_duration_equal_still_applies_source_trim(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    job_dir.mkdir()
    jid = "legacy-trim-test"
    (job_dir / jid).mkdir()
    source = job_dir / "source.mp4"
    source.write_bytes(b"synthetic-video")
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "RUN_DIR", tmp_path)
    monkeypatch.setattr(server, "to_container", lambda p: str(p))
    monkeypatch.setattr(server, "to_container_any", lambda p: str(p))
    monkeypatch.setattr(server, "_is_video", lambda p: True)
    monkeypatch.setattr(server, "JOBS", {jid: {}})
    commands = []

    def ffmpeg(args, timeout=1800):
        commands.append(list(args))
        Path(args[-1]).write_bytes(b"synthetic-output")

    monkeypatch.setattr(server, "run_ffmpeg", ffmpeg)
    result = server.flow_assemble({
        "shots": [{"path": str(source), "in": 0, "out": 1, "duration": 1}],
        "width": 832, "height": 480, "fps": 16,
    }, jid)

    normalize = commands[0]
    assert normalize[normalize.index("-t") + 1] == "1.000"
    assert result["duration_adjustments"] == [{
        "shot": 0, "natural_s": 1.0, "requested_s": 1.0, "applied": "none",
    }]


def test_frame_range_cannot_be_combined_with_time_trim(tmp_path, monkeypatch):
    import server

    job_dir = tmp_path / "media_jobs"
    job_dir.mkdir()
    jid = "frame-test"
    (job_dir / jid).mkdir()
    source = job_dir / "source.mp4"
    source.write_bytes(b"synthetic-video")
    monkeypatch.setattr(server, "JOB_DIR", job_dir)
    monkeypatch.setattr(server, "RUN_DIR", tmp_path)
    monkeypatch.setattr(server, "_is_video", lambda p: True)
    monkeypatch.setattr(server, "JOBS", {jid: {}})
    with pytest.raises(ValueError, match="cannot be combined"):
        server.flow_assemble({
            "shots": [{"path": str(source), "start_frame": 1, "end_frame": 5, "in": 0.1}],
            "width": 832, "height": 480, "fps": 16,
        }, jid)
