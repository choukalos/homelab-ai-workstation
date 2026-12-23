#!/usr/bin/env python3
"""Server-level audiobook flow tests (GPU, Docker, and ffprobe are mocked)."""
import json
import os
import shutil
import sys
import zipfile
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent))
import server


def make_epub(path: Path, second=True, third=False):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", """<container><rootfiles>
          <rootfile full-path="OPS/content.opf"/></rootfiles></container>""")
        items = [
            '<item id="a" href="a.xhtml" media-type="application/xhtml+xml"/>',
            '<item id="b" href="b.xhtml" media-type="application/xhtml+xml"/>',
        ]
        spine = ['<itemref idref="a"/>']
        if second:
            spine.append('<itemref idref="b"/>')
        if third:
            items.append('<item id="c" href="c.xhtml" media-type="application/xhtml+xml"/>')
            spine.append('<itemref idref="c"/>')
        z.writestr("OPS/content.opf", """<package><metadata>
          <title>Flow Book</title><creator>Tester</creator><language>en</language>
          </metadata><manifest>
          %s
          </manifest><spine>%s</spine></package>""" % (
                     "\n".join(items), "\n".join(spine)))
        z.writestr("OPS/a.xhtml", "<html><body><h1>One</h1><p>First synthetic chapter.</p></body></html>")
        z.writestr("OPS/b.xhtml", "<html><body><h1>Two</h1><p>Second synthetic chapter.</p></body></html>")
        if third:
            z.writestr("OPS/c.xhtml", "<html><body><h1>Three</h1><p>Third synthetic chapter.</p></body></html>")


@pytest.fixture
def dirs(tmp_path):
    run = tmp_path / "run"
    jobs = run / "media_jobs"
    basedir = tmp_path / "basedir"
    jobs.mkdir(parents=True)
    basedir.mkdir()
    with patch.multiple(server, RUN_DIR=run, JOB_DIR=jobs, BASEDIR=basedir):
        yield run, jobs, basedir


def job_record(jid):
    server.JOBS[jid] = {"id": jid, "flow": "audiobook", "status": "running",
                        "payload": {}, "output": {}, "error": None}


def host_path(value, run):
    value = str(value)
    if value.startswith("/comfy/mnt/"):
        return run / value[len("/comfy/mnt/"):]
    return Path(value)


def install_fakes(run, worker_calls):
    def worker(_name, args, timeout=0):
        worker_calls.append(args)
        out = host_path(args[args.index("--out") + 1], run)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"RIFF" + b"\0" * 128)
        return "WROTE"

    def ffmpeg(args, timeout=0):
        args = [str(a) for a in args]
        out = host_path(args[-1], run)
        out.parent.mkdir(parents=True, exist_ok=True)
        if "concat" in args:
            out.write_bytes(b"synthetic-m4b")
        else:
            source = host_path(args[args.index("-i") + 1], run)
            shutil.copyfile(source, out)
        return None

    def valid_audio(path):
        path = Path(path)
        return 1.0 if path.is_file() and path.stat().st_size > 44 else None

    def probe(path):
        manifest = json.loads((Path(path).parent / "manifest.json").read_text())
        return {"duration_s": float(len(manifest["chapters"])),
                "audio_codecs": ["aac"], "chapter_markers": len(manifest["chapters"]),
                "cover_embedded": False, "size_bytes": 123}

    return patch.multiple(server, run_worker=worker, run_ffmpeg=ffmpeg,
                          _valid_audiobook_audio=valid_audio, _probe_audiobook=probe,
                          _ensure_vram_headroom=lambda *args: None)


def payload(source, **kw):
    return {"source": str(source), "voice": "default", "style_prompt": "",
            "max_chars": 100, "retries": 0, "ocr": True, **kw}


def narrated_text(args, run):
    text_path = host_path(args[args.index("--text-file") + 1], run)
    return text_path.read_text(encoding="utf-8")


def test_flow_builds_chaptered_m4b_and_resumes(dirs):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source)
    old_id, new_id = "oldbook12345", "newbook12345"
    (jobs / old_id).mkdir()
    (jobs / new_id).mkdir()
    job_record(old_id)
    job_record(new_id)
    server.JOBS[old_id]["status"] = "done"
    calls = []
    with install_fakes(run, calls):
        first = server.flow_audiobook(payload(
            source, provider="xtts-v2", style_prompt="Warm but do not speak this"), old_id)
        assert first["chapters"] == 2
        assert first["provider"] == "xtts-v2"
        assert first["style_application"]["applied"] is False
        assert first["chapter_markers"] == 2
        assert Path(first["audiobook"]).is_file()
        assert len(calls) == 2
        assert calls[0][calls[0].index("--language") + 1] == "en"
        assert "--text" not in calls[0]
        text_path = host_path(calls[0][calls[0].index("--text-file") + 1], run)
        narrated_text = text_path.read_text(encoding="utf-8")
        assert "First synthetic chapter." in narrated_text
        assert not narrated_text.startswith("Warm but do not speak this")
        assert "--style-prompt" not in calls[0]
        assert all("Warm but do not speak this" not in arg for arg in calls[0])
        assert all("First synthetic chapter." not in arg for arg in calls[0])
        manifest = json.loads(Path(first["manifest"]).read_text())
        assert manifest["provider"] == "xtts-v2"
        assert manifest["style_application"]["status"] == "unsupported"
        assert manifest["style_application"]["applied"] is False
        assert manifest["output"]["status"] == "done"
        # A new terminal job can resume the old manifest and valid chapter audio.
        server.JOBS[new_id]["payload"] = {"resume_job_id": old_id}
        second = server.flow_audiobook({"resume_job_id": old_id, "retries": 0}, new_id)
        assert second["resumed_chapters"] == 2
        assert len(calls) == 2  # no duplicate narration
        assert Path(second["audiobook"]).is_file()
        concat = (jobs / new_id / "chapters.concat.txt").read_text()
        assert "/comfy/mnt/media_jobs/" in concat


def test_flow_resumes_only_missing_chapters_after_mid_book_failure(dirs):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, third=True)
    old_id, new_id = "oldbook12345", "newbook12345"
    (jobs / old_id).mkdir()
    (jobs / new_id).mkdir()
    job_record(old_id)
    job_record(new_id)
    calls = []
    attempts = []
    failed = False

    with install_fakes(run, calls):
        real_worker = server.run_worker

        def fail_second_chapter_once(_name, args, timeout=0):
            nonlocal failed
            text_path = host_path(args[args.index("--text-file") + 1], run)
            text = text_path.read_text(encoding="utf-8")
            attempts.append(text)
            if "Second synthetic chapter." in text and not failed:
                failed = True
                raise RuntimeError("simulated chapter 2 failure")
            return real_worker(_name, args, timeout=timeout)

        with patch.object(server, "run_worker", side_effect=fail_second_chapter_once):
            with pytest.raises(RuntimeError, match="chapter 2/3 failed"):
                server.flow_audiobook(payload(source, retries=0), old_id)

            old_manifest = json.loads((jobs / old_id / "manifest.json").read_text())
            assert old_manifest["chapters"][0]["status"] == "done"
            assert old_manifest["chapters"][1]["status"] == "error"
            assert not (jobs / old_id / "audiobook.m4b").exists()
            server.JOBS[old_id]["status"] = "error"

            second = server.flow_audiobook(
                {"resume_job_id": old_id, "retries": 0}, new_id)

    assert failed
    assert second["resumed_chapters"] == 1
    assert second["chapter_markers"] == 3
    assert len(calls) == 3
    assert len(attempts) == 4
    assert sum("First synthetic chapter." in text for text in attempts) == 1
    assert sum("Second synthetic chapter." in text for text in attempts) == 2
    assert sum("Third synthetic chapter." in text for text in attempts) == 1
    assert Path(second["audiobook"]).is_file()


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_flow_resume_regenerates_only_missing_or_corrupt_chapter_audio(dirs, damage):
    run, jobs, _ = dirs
    source = jobs / f"input-{damage}.epub"
    make_epub(source, third=True)
    old_id = f"old-{damage}-12345"
    new_id = f"new-{damage}-12345"
    (jobs / old_id).mkdir()
    (jobs / new_id).mkdir()
    job_record(old_id)
    job_record(new_id)
    calls = []

    with install_fakes(run, calls):
        first = server.flow_audiobook(payload(source, retries=0), old_id)
        assert first["chapters"] == 3
        assert len(calls) == 3
        server.JOBS[old_id]["status"] = "done"
        damaged_audio = jobs / old_id / "audio" / "chapter_0002.wav"
        if damage == "missing":
            damaged_audio.unlink()
        else:
            damaged_audio.write_bytes(b"corrupt")

        second = server.flow_audiobook(
            {"resume_job_id": old_id, "retries": 0}, new_id)

    assert second["resumed_chapters"] == 2
    assert second["chapter_markers"] == 3
    assert len(calls) == 4
    texts = [narrated_text(args, run) for args in calls]
    assert sum("First synthetic chapter." in text for text in texts) == 1
    assert sum("Second synthetic chapter." in text for text in texts) == 2
    assert sum("Third synthetic chapter." in text for text in texts) == 1
    assert "Second synthetic chapter." in narrated_text(calls[-1], run)
    manifest = json.loads(Path(second["manifest"]).read_text())
    assert [chapter["status"] for chapter in manifest["chapters"]] == ["done"] * 3
    assert Path(second["audiobook"]).is_file()


def test_flow_retries_only_failed_chapter_until_success(dirs):
    run, jobs, _ = dirs
    source = jobs / "retry-success.epub"
    make_epub(source, third=True)
    jid = "retry-success-12345"
    (jobs / jid).mkdir()
    job_record(jid)
    calls = []
    attempts = []
    failed = False

    with install_fakes(run, calls):
        real_worker = server.run_worker

        def fail_second_chapter_once(_name, args, timeout=0):
            nonlocal failed
            text = narrated_text(args, run)
            attempts.append(text)
            if "Second synthetic chapter." in text and not failed:
                failed = True
                raise RuntimeError("simulated transient TTS failure")
            return real_worker(_name, args, timeout=timeout)

        with (
            patch.object(server, "run_worker", side_effect=fail_second_chapter_once),
            patch.object(server.time, "sleep", return_value=None),
        ):
            result = server.flow_audiobook(payload(source, retries=1), jid)

    assert failed
    assert result["resumed_chapters"] == 0
    assert result["chapter_markers"] == 3
    assert len(attempts) == 4
    assert len(calls) == 3
    assert sum("First synthetic chapter." in text for text in attempts) == 1
    assert sum("Second synthetic chapter." in text for text in attempts) == 2
    assert sum("Third synthetic chapter." in text for text in attempts) == 1
    manifest = json.loads(Path(result["manifest"]).read_text())
    assert manifest["chapters"][1]["status"] == "done"
    assert manifest["chapters"][1]["attempts"] == 2
    assert manifest["chapters"][1]["error"] is None


def test_flow_retry_exhaustion_stops_before_later_chapters(dirs):
    run, jobs, _ = dirs
    source = jobs / "retry-exhausted.epub"
    make_epub(source)
    jid = "retry-exhausted-12345"
    (jobs / jid).mkdir()
    job_record(jid)
    calls = []
    attempts = []

    with install_fakes(run, calls):
        def fail_first_chapter(_name, args, timeout=0):
            attempts.append(narrated_text(args, run))
            raise RuntimeError("simulated persistent TTS failure")

        with (
            patch.object(server, "run_worker", side_effect=fail_first_chapter),
            patch.object(server.time, "sleep", return_value=None),
        ):
            with pytest.raises(RuntimeError, match="chapter 1/2 failed after 3 attempt"):
                server.flow_audiobook(payload(source, retries=2), jid)

    assert len(attempts) == 3
    assert all("First synthetic chapter." in text for text in attempts)
    assert not calls
    manifest = json.loads((jobs / jid / "manifest.json").read_text())
    assert manifest["chapters"][0]["status"] == "error"
    assert manifest["chapters"][0]["attempts"] == 3
    assert manifest["chapters"][1]["status"] == "pending"
    assert manifest["chapters"][1]["attempts"] == 0
    assert not (jobs / jid / "audiobook.m4b").exists()
    assert not list((jobs / jid).glob(".audiobook-*.partial.m4b"))


def test_flow_rejects_native_style_without_a_provider_adapter(dirs):
    run, jobs, _ = dirs
    jid = "nativebook12"
    (jobs / jid).mkdir()
    job_record(jid)
    native = server.ab.ProviderStyleCapabilities(
        provider="test-native", supports_style_prompt=True,
        style_parameter="style_prompt")
    with patch.dict(server.ab.PROVIDER_STYLE_CAPABILITIES, {"test-native": native}):
        with pytest.raises(ValueError, match="provider-specific executor adapter"):
            server.flow_audiobook(payload(
                jobs / "not-read.epub", provider="test-native",
                style_prompt="Warm"), jid)


def test_audiobook_resume_omitted_provider_inherits_manifest():
    validated = server._validate_audiobook_payload({"resume_job_id": "oldbook12345"})
    assert validated["provider"] is None


def test_flow_failure_leaves_no_complete_m4b(dirs):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, second=False)
    jid = "failedbook12"
    (jobs / jid).mkdir()
    job_record(jid)
    with install_fakes(run, []), patch.object(server, "run_worker", side_effect=RuntimeError("TTS down")):
        with pytest.raises(RuntimeError, match="failed after"):
            server.flow_audiobook(payload(source), jid)
    assert not (jobs / jid / "audiobook.m4b").exists()
    assert not (jobs / jid / "audiobook.partial.m4b").exists()
    manifest = json.loads((jobs / jid / "manifest.json").read_text())
    assert manifest["chapters"][0]["status"] == "error"
    assert manifest["output"]["status"] == "pending"


def test_flow_local_output_failure_cleanup(dirs, tmp_path):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, second=False)
    jid = "localfailbook"
    (jobs / jid).mkdir()
    job_record(jid)
    local = tmp_path / "local-pickup"
    with install_fakes(run, []), patch.dict(os.environ, {"AUDIOBOOK_OUTPUT_DIR": str(local)}), \
         patch.object(server.ab, "atomic_copy", side_effect=OSError("pickup disk full")):
        with pytest.raises(OSError, match="pickup disk full"):
            server.flow_audiobook(payload(source), jid)
    assert not (jobs / jid / "audiobook.m4b").exists()
    assert not list((jobs / jid).glob(".audiobook-*.partial.m4b"))
    assert not list(local.glob("*")) if local.exists() else True


def test_audiobook_output_root_rejects_nas_and_source_collection(dirs):
    _, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source)
    with pytest.raises(ValueError, match="NAS"):
        server._audiobook_output_root("/mnt/lego", source)
    with pytest.raises(ValueError, match="source collections"):
        server._audiobook_output_root(str(source.parent), source)
    with patch.object(server.ab, "DEFAULT_SOURCE_ROOT", source.parent / "collection"):
        with pytest.raises(ValueError, match="source collections"):
            server._audiobook_output_root(str(source.parent / "collection"), source)


def test_flow_failure_preserves_previous_job_m4b(dirs):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, second=False)
    jid = "previousgoodbook"
    (jobs / jid).mkdir()
    previous = jobs / jid / "audiobook.m4b"
    previous.write_bytes(b"previous-good")
    job_record(jid)
    with install_fakes(run, []), patch.object(server, "run_worker", side_effect=RuntimeError("TTS down")):
        with pytest.raises(RuntimeError, match="failed after"):
            server.flow_audiobook(payload(source), jid)
    assert previous.read_bytes() == b"previous-good"


def test_resume_manifest_cannot_escape_job(tmp_path):
    old = tmp_path / "old"
    work = tmp_path / "work"
    old.mkdir()
    (old / "manifest.json").write_text(json.dumps({
        "source": str(old / ".." / "outside.epub"), "chapters": []}))
    with pytest.raises(ValueError, match="unsafe path"):
        server._hydrate_audiobook_resume(old, work, {})
    assert not (work / "outside.epub").exists()


def test_audiobook_writable_dir_rejects_symlink(tmp_path):
    root = tmp_path / "jobs"
    outside = tmp_path / "outside"
    root.mkdir()
    outside.mkdir()
    (root / "job").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError, match="symlinks"):
        server._audiobook_writable_dir(root / "job", root=root, exact=True)


def test_flow_local_output_preserves_existing_on_failure(dirs, tmp_path):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, second=False)
    jid = "localpreservebook"
    (jobs / jid).mkdir()
    job_record(jid)
    local = tmp_path / "local-pickup"
    local.mkdir()
    previous = local / "flow-book.m4b"
    previous.write_bytes(b"previous-good")
    with install_fakes(run, []), patch.dict(os.environ, {"AUDIOBOOK_OUTPUT_DIR": str(local)}), \
         patch.object(server.ab, "atomic_copy", side_effect=OSError("pickup disk full")):
        with pytest.raises(OSError, match="pickup disk full"):
            server.flow_audiobook(payload(source), jid)
    assert previous.read_bytes() == b"previous-good"


def test_flow_rolls_back_when_pickup_copy_fails_after_replace(dirs, tmp_path):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, second=False)
    jid = "postcopyfailbook"
    (jobs / jid).mkdir()
    job_record(jid)
    local = tmp_path / "local-post-copy-failure"
    local.mkdir()
    previous_final = jobs / jid / "audiobook.m4b"
    previous_final.write_bytes(b"previous-job-good")
    previous_local = local / "flow-book.m4b"
    previous_local.write_bytes(b"previous-pickup-good")
    real_copy = server.ab.atomic_copy

    def copy_then_fail(src, dst):
        real_copy(src, dst)
        raise OSError("simulated post-copy failure")

    with install_fakes(run, []), patch.dict(os.environ, {"AUDIOBOOK_OUTPUT_DIR": str(local)}), \
         patch.object(server.ab, "atomic_copy", side_effect=copy_then_fail):
        with pytest.raises(OSError, match="post-copy"):
            server.flow_audiobook(payload(source), jid)
    assert previous_final.read_bytes() == b"previous-job-good"
    assert previous_local.read_bytes() == b"previous-pickup-good"


def test_flow_pickup_failure_restores_previous_job_m4b(dirs, tmp_path):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, second=False)
    jid = "rollbackbook"
    (jobs / jid).mkdir()
    job_record(jid)
    previous_final = jobs / jid / "audiobook.m4b"
    previous_final.write_bytes(b"previous-job-good")
    local = tmp_path / "local-pickup"
    local.mkdir()
    previous_local = local / "flow-book.m4b"
    previous_local.write_bytes(b"previous-pickup-good")
    with install_fakes(run, []), patch.dict(os.environ, {"AUDIOBOOK_OUTPUT_DIR": str(local)}), \
         patch.object(server.ab, "atomic_copy", side_effect=OSError("pickup disk full")):
        with pytest.raises(OSError, match="pickup disk full"):
            server.flow_audiobook(payload(source), jid)
    assert previous_final.read_bytes() == b"previous-job-good"
    assert previous_local.read_bytes() == b"previous-pickup-good"


def test_flow_local_output_success(dirs, tmp_path):
    run, jobs, _ = dirs
    source = jobs / "input-source.epub"
    make_epub(source, second=False)
    jid = "localsuccessbook"
    (jobs / jid).mkdir()
    job_record(jid)
    local = tmp_path / "local-pickup"
    with install_fakes(run, []), patch.dict(os.environ, {"AUDIOBOOK_OUTPUT_DIR": str(local)}):
        result = server.flow_audiobook(payload(source), jid)
    assert Path(result["local_output"]).is_file()
    assert Path(result["audiobook"]).is_file()


def test_audiobook_numeric_fields_reject_fractional_and_nonfinite_values():
    assert server._audiobook_int(20.0, "max_chars", 20, 20, 100000) == 20
    for value in (20.5, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="integer"):
            server._audiobook_int(value, "max_chars", 20, 20, 100000)


def test_audiobook_and_tts_body_limits_cover_chunked_requests():
    with TestClient(server.app) as client:
        with patch.object(server, "AUDIOBOOK_JSON_BODY_BYTES", 32):
            assert client.post("/audiobook", json={"source": "x" * 100}).status_code == 413
            assert client.post("/tts", json={"text": "x" * 100}).status_code == 413

            def chunks():
                yield b'{"source":"'
                yield b"x" * 100
                yield b'"}'

            response = client.post(
                "/audiobook", content=chunks(),
                headers={"content-type": "application/json"})
            assert response.status_code == 413


def test_flow_tts_uses_text_file_instead_of_large_argv(dirs):
    run, jobs, _ = dirs
    jid = "legacytts01"
    job_record(jid)
    calls = []
    with install_fakes(run, calls), patch.object(
            server, "_resolve_voice", return_value=("voice", "default")):
        result = server.flow_tts({"text": "é" * 100000, "voice": "default"}, jid)
    args = calls[0]
    assert "--text-file" in args
    assert "--text" not in args
    assert max(len(str(arg).encode("utf-8")) for arg in args) < 1000
    assert Path(result["audio"]).is_file()


def test_audiobook_routes_and_submit_validation(dirs):
    _, jobs, _ = dirs
    source = jobs / "route-source.epub"
    make_epub(source)
    with TestClient(server.app) as client:
        assert client.post("/audiobook", json={}).status_code == 400
        assert client.post("/audiobook", json={"source": str(source), "max_chars": 1}).status_code == 400
        assert client.post("/audiobook", json={
            "source": str(source), "provider": "cloud-tts"}).status_code == 400
        with patch.object(server, "job_slot", return_value=nullcontext()), \
             patch.object(server, "new_job", return_value="route-job-1"), \
             patch.object(server, "enqueue_job") as enqueue:
            response = client.post("/audiobook", json={"source": str(source), "voice": "default"})
        assert response.status_code == 200
        assert response.json() == {"job_id": "route-job-1"}
        enqueue.assert_called_once()
        assert server.FLOW_MAP["audiobook"] is server.flow_audiobook
        assert "audiobook" in client.get("/health").json()["features"]


def test_audiobook_multipart_upload(dirs):
    run, jobs, _ = dirs
    book = run / "upload.epub"
    make_epub(book)

    def make_job_dir(jid):
        (jobs / jid / "input").mkdir(parents=True, exist_ok=True)

    with patch.object(server, "_mkdir_job", side_effect=make_job_dir), \
         patch.object(server, "job_slot", return_value=nullcontext()), \
         patch.object(server, "enqueue_job") as enqueue, TestClient(server.app) as client:
        response = client.post(
            "/audiobook",
            files={"file": ("book.epub", book.read_bytes(), "application/epub+zip")},
            data={"voice": "default", "style_prompt": "calm"},
        )
    assert response.status_code == 200, response.text
    jid = response.json()["job_id"]
    assert (jobs / jid / "input" / "book.epub").is_file()
    assert server.JOBS[jid]["payload"]["style_prompt"] == "calm"
    enqueue.assert_called_once()
