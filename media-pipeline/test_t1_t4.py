#!/usr/bin/env python3
"""Tests for the T1–T4 missing media tooling additions.

Run from the media-pipeline/ directory:
  python -m pytest test_t1_t4.py -v

These tests validate:
  - Endpoint registration (routes exist)
  - Input validation (clean 400s for bad payloads)
  - /health feature advertisement
  - /health music_max_duration_s
  - /music duration cap enforcement (T4)
  - FLOW_MAP registration
  - Flow function signatures and basic logic
"""
import math
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest

# Add the media-pipeline dir to the path
sys.path.insert(0, str(Path(__file__).parent))

# Set required env vars before importing server
os.environ.setdefault("MEDIA_DL_SECRET", "test-secret")


@pytest.fixture
def client():
    """FastAPI test client (no GPU, no docker — just the HTTP layer)."""
    with patch("server.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        with patch("server._ensure_vram_headroom"):
            with patch("server.GPU_LOCK") as mock_lock:
                mock_lock.locked.return_value = False
                mock_lock.__enter__ = lambda s: s
                mock_lock.__exit__ = lambda s, *a: None
                from server import app
                from fastapi.testclient import TestClient
                with TestClient(app) as c:
                    yield c


class TestHealth:
    """T4: /health advertises the new features and music cap."""

    def test_health_has_new_features(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        data = r.json()
        features = data["features"]
        assert "montage-image" in features
        assert "upscale-image" in features
        assert "separate-stems" in features

    def test_health_music_max_duration_s(self, client):
        r = client.get("/health")
        assert r.status_code == 200
        data = r.json()
        assert "music_max_duration_s" in data
        assert data["music_max_duration_s"] == 240  # default


class TestT1MontageImage:
    """T1: POST /montage_image — still-image montage."""

    def test_missing_images_400(self, client):
        r = client.post("/montage_image", json={})
        assert r.status_code == 400
        assert "images" in r.json()["detail"]

    def test_empty_images_400(self, client):
        r = client.post("/montage_image", json={"images": []})
        assert r.status_code == 400

    def test_too_few_images_400(self, client):
        r = client.post("/montage_image", json={"images": ["/tmp/one.png"]})
        assert r.status_code == 400
        assert "2..36" in r.json()["detail"]

    def test_too_many_images_400(self, client):
        images = [f"/tmp/img_{i}.png" for i in range(37)]
        r = client.post("/montage_image", json={"images": images})
        assert r.status_code == 400
        assert "2..36" in r.json()["detail"]

    def test_flow_registered(self):
        from server import FLOW_MAP, flow_montage_image
        assert "montage_image" in FLOW_MAP
        assert FLOW_MAP["montage_image"] is flow_montage_image

    def test_flow_validation(self):
        """The flow function raises ValueError for bad input."""
        from server import flow_montage_image
        with pytest.raises(ValueError, match="non-empty"):
            flow_montage_image({"images": []}, "test_jid")
        with pytest.raises(ValueError, match="2..36"):
            flow_montage_image({"images": ["/tmp/a.png"]}, "test_jid")

    def test_image_check_uses_flattened_probe_fields(self):
        """Regression (2026-11-29): the T1 image check originally read
        probe.get('streams') — a key _probe_summary never returns (it
        flattens the ffprobe JSON into width/height/video_codec/...), so
        every file failed with 'not an image', including valid PNGs."""
        from server import _probe_has_video_stream, _probe_has_audio_stream
        png = {"duration_s": 0.0, "width": 1280, "height": 720, "fps": None,
               "video_codec": "png", "audio_codecs": [], "size_bytes": 6507,
               "bitrate_bps": 0}
        assert _probe_has_video_stream(png) is True
        wav = {"duration_s": 12.0, "width": None, "height": None, "fps": None,
               "video_codec": None, "audio_codecs": ["pcm_s16le"],
               "size_bytes": 384000, "bitrate_bps": 0}
        assert _probe_has_video_stream(wav) is False
        assert _probe_has_audio_stream(wav) is True
        assert _probe_has_audio_stream(png) is False

    def test_flow_accepts_valid_png_probe(self):
        """A file whose _probe_summary shows width/height passes the
        'not an image' check (the exact regression from the bug report)."""
        from pathlib import Path
        from server import flow_montage_image
        png = {"duration_s": 0.0, "width": 1280, "height": 720, "fps": None,
               "video_codec": "png", "audio_codecs": [], "size_bytes": 6507,
               "bitrate_bps": 0}
        with patch("server._resolve_src", side_effect=lambda p: Path(p)), \
             patch("server._probe_summary", return_value=png), \
             patch("server.run_ffmpeg") as mock_ff:
            res = flow_montage_image(
                {"images": ["/x/panel0.png", "/x/panel1.png"]}, "test_jid")
        assert res["cells"] == 2
        assert res["grid"] == "2x1"
        # single-row grid: hstack writes [out] directly — vstack needs
        # >= 2 inputs, so 'vstack=inputs=1' must never appear (regression:
        # ffmpeg rejected it with 'Numerical result out of range').
        args = mock_ff.call_args[0][0]
        fc = args[args.index("-filter_complex") + 1]
        assert "vstack=inputs=1" not in fc
        assert fc.endswith("hstack=inputs=2[out]")

    def test_single_column_grid_filtergraph(self):
        """Regression (2026-11-29): cols=1 left row_filters empty, so the
        filtergraph had an empty ';'-joined segment and ffmpeg failed with
        'No such filter: ""'. Single-column rows must pass through null."""
        from pathlib import Path
        from server import flow_montage_image
        png = {"duration_s": 0.0, "width": 1280, "height": 720, "fps": None,
               "video_codec": "png", "audio_codecs": [], "size_bytes": 6507,
               "bitrate_bps": 0}
        with patch("server._resolve_src", side_effect=lambda p: Path(p)), \
             patch("server._probe_summary", return_value=png), \
             patch("server.run_ffmpeg") as mock_ff:
            res = flow_montage_image(
                {"images": ["/x/panel0.png", "/x/panel1.png"],
                 "cols": 1, "rows": 2}, "test_jid")
        assert res["grid"] == "1x2"
        args = mock_ff.call_args[0][0]
        fc = args[args.index("-filter_complex") + 1]
        assert ";;" not in fc  # no empty filter segment
        assert "hstack=inputs=1" not in fc
        assert fc.endswith("vstack=inputs=2[out]")

    def test_flow_rejects_non_image(self):
        from pathlib import Path
        from server import flow_montage_image
        wav = {"duration_s": 12.0, "width": None, "height": None, "fps": None,
               "video_codec": None, "audio_codecs": ["pcm_s16le"],
               "size_bytes": 384000, "bitrate_bps": 0}
        with patch("server._resolve_src", side_effect=lambda p: Path(p)), \
             patch("server._probe_summary", return_value=wav):
            with pytest.raises(ValueError, match="not an image"):
                flow_montage_image(
                    {"images": ["/x/a.wav", "/x/b.wav"]}, "test_jid")


class TestT2UpscaleImage:
    """T2: POST /upscale_image — still-image upscaler."""

    def test_missing_image_400(self, client):
        r = client.post("/upscale_image", json={})
        assert r.status_code == 400
        assert "image" in r.json()["detail"]

    def test_bad_pipeline_400(self, client):
        r = client.post("/upscale_image", json={"image": "/tmp/test.png", "pipeline": "xyz"})
        assert r.status_code == 400
        assert "pipeline" in r.json()["detail"]

    def test_bad_resolution_400(self, client):
        r = client.post("/upscale_image", json={"image": "/tmp/test.png", "resolution": "abc"})
        assert r.status_code == 400
        assert "resolution" in r.json()["detail"]

    def test_resolution_too_small_400(self, client):
        r = client.post("/upscale_image", json={"image": "/tmp/test.png", "resolution": 32})
        assert r.status_code == 400

    def test_valid_a2(self, client):
        """Valid a2 request should return a job_id (mocked)."""
        r = client.post("/upscale_image", json={"image": "/tmp/test.png", "pipeline": "a2"})
        assert r.status_code == 200
        assert "job_id" in r.json()

    def test_valid_b(self, client):
        """Valid b (SeedVR2) request should return a job_id (mocked)."""
        r = client.post("/upscale_image", json={"image": "/tmp/test.png", "pipeline": "b"})
        assert r.status_code == 200
        assert "job_id" in r.json()

    def test_flow_registered(self):
        from server import FLOW_MAP, flow_upscale_image
        assert "upscale_image" in FLOW_MAP
        assert FLOW_MAP["upscale_image"] is flow_upscale_image


class TestT3SeparateStems:
    """T3: POST /separate_stems — stem separation (demucs)."""

    def test_missing_audio_400(self, client):
        r = client.post("/separate_stems", json={})
        assert r.status_code == 400
        assert "audio" in r.json()["detail"]

    def test_bad_model_400(self, client):
        r = client.post("/separate_stems", json={"audio": "/tmp/song.wav", "model": "bad_model"})
        assert r.status_code == 400
        assert "model" in r.json()["detail"]

    def test_valid_default(self, client):
        """Valid default (htdemucs, four-stem) request."""
        r = client.post("/separate_stems", json={"audio": "/tmp/song.wav"})
        assert r.status_code == 200
        assert "job_id" in r.json()

    def test_valid_six_stems(self, client):
        """Valid six_stems request."""
        r = client.post("/separate_stems", json={
            "audio": "/tmp/song.wav", "model": "htdemucs_ft", "six_stems": True
        })
        assert r.status_code == 200
        assert "job_id" in r.json()

    def test_flow_registered(self):
        from server import FLOW_MAP, flow_separate_stems
        assert "separate_stems" in FLOW_MAP
        assert FLOW_MAP["separate_stems"] is flow_separate_stems


class TestT4MusicDuration:
    """T4: ACE-Step duration cap enforcement."""

    def test_duration_above_cap_400(self, client):
        r = client.post("/music", json={
            "prompt": "test song", "duration": 300
        })
        assert r.status_code == 400
        assert "cap" in r.json()["detail"].lower()

    def test_duration_at_cap_ok(self, client):
        """Duration exactly at the cap should be accepted."""
        r = client.post("/music", json={
            "prompt": "test song", "duration": 240
        })
        assert r.status_code == 200
        assert "job_id" in r.json()

    def test_duration_below_cap_ok(self, client):
        """Duration well below the cap should be accepted."""
        r = client.post("/music", json={
            "prompt": "test song", "duration": 30
        })
        assert r.status_code == 200
        assert "job_id" in r.json()

    def test_duration_non_integer_400(self, client):
        r = client.post("/music", json={
            "prompt": "test song", "duration": "abc"
        })
        assert r.status_code == 400

    def test_duration_zero_400(self, client):
        r = client.post("/music", json={
            "prompt": "test song", "duration": 0
        })
        assert r.status_code == 400

    def test_duration_negative_400(self, client):
        r = client.post("/music", json={
            "prompt": "test song", "duration": -10
        })
        assert r.status_code == 400


class TestWorkflowBuilders:
    """T2: ComfyUI workflow builders for still-image upscaling."""

    def test_ultrasharp_workflow(self):
        from workflows import upscale_image_ultrasharp
        wf = upscale_image_ultrasharp("test.png", 1920, 1080)
        assert "1" in wf
        assert wf["1"]["class_type"] == "LoadImage"
        assert wf["2"]["class_type"] == "UpscaleModelLoader"
        assert wf["3"]["class_type"] == "ImageUpscaleWithModel"
        assert wf["4"]["class_type"] == "ImageScale"
        assert wf["5"]["class_type"] == "SaveImage"
        assert wf["4"]["inputs"]["width"] == 1920
        assert wf["4"]["inputs"]["height"] == 1080

    def test_seedvr2_workflow(self):
        from workflows import upscale_image_seedvr2
        wf = upscale_image_seedvr2("test.png", 1080, 0.0, seed=42)
        assert "1" in wf
        assert wf["1"]["class_type"] == "LoadImage"
        assert "3" in wf
        assert wf["3"]["class_type"] == "SeedVR2LoadVAEModel"
        assert "4" in wf
        assert wf["4"]["class_type"] == "SeedVR2LoadDiTModel"
        assert "5" in wf
        assert wf["5"]["class_type"] == "SeedVR2VideoUpscaler"
        assert "6" in wf
        assert wf["6"]["class_type"] == "SaveImage"
        assert wf["5"]["inputs"]["resolution"] == 1080


class TestWorkerScript:
    """T3: The separate_stems_worker.py script exists and is parseable."""

    def test_worker_exists(self):
        worker_path = Path(__file__).parent / "workers" / "separate_stems_worker.py"
        assert worker_path.exists(), f"worker not found: {worker_path}"

    def test_worker_parseable(self):
        """The worker script should be syntactically valid Python."""
        import py_compile
        worker_path = Path(__file__).parent / "workers" / "separate_stems_worker.py"
        py_compile.compile(str(worker_path), doraise=True)

    def test_worker_in_worker_py_map(self):
        from server import WORKER_PY
        assert "separate_stems_worker.py" in WORKER_PY
        assert "venv-transcribe" in WORKER_PY["separate_stems_worker.py"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
