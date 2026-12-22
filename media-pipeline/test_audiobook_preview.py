#!/usr/bin/env python3
"""Deterministic short-preview, catalog, manifest, QC, and HTTP tests.

No model, GPU, network service, or third-party package is required.  The fake
renderer writes real mono 24 kHz PCM WAV fixtures locally.
"""
import json
import shlex
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import wave
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import audiobook_laptop as laptop
import audiobook_preview as preview


def write_wav(path: Path, *, silent=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(24000)
        audio.writeframes((b"\0\0" if silent else b"\x01\0") * 2400)


class FakeRenderer:
    name = "fake-local-renderer"

    def __init__(self, mode="tone", result=None):
        self.mode = mode
        self.result = result or {}
        self.requests = []

    def render(self, request):
        self.requests.append(request)
        output = Path(request["output"])
        if self.mode == "invalid":
            output.write_bytes(b"not a WAV")
        else:
            write_wav(output, silent=self.mode == "silent")
        return self.result


class PreviewWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_catalog_has_voices_styles_and_honest_xtts_capabilities(self):
        result = preview.catalog()
        self.assertEqual(result["executor"], {"location": "laptop", "scaffold": True})
        self.assertEqual({v["id"] for v in result["voices"]}, {"default", "trailer"})
        self.assertEqual(
            {s["id"] for s in result["styles"]}, {"neutral", "warm_measured", "gentle"})
        warm = next(s for s in result["styles"] if s["id"] == "warm_measured")
        self.assertEqual(warm["style_application"]["status"], "unsupported")
        self.assertFalse(warm["style_application"]["applied"])
        neutral = next(s for s in result["styles"] if s["id"] == "neutral")
        self.assertEqual(neutral["style_application"]["status"], "not_requested")

    def test_short_preview_creates_wav_manifest_and_passes_qc(self):
        renderer = FakeRenderer(result={"style_applied": True})
        work = self.root / "preview"
        manifest = preview.create_preview({
            "voice": "default",
            "style": "warm_measured",
            "text": "A short local narration preview.",
        }, work, renderer)
        self.assertEqual(manifest["kind"], "voice_style_preview")
        self.assertEqual(manifest["provider"], "xtts-v2")
        self.assertEqual(manifest["style"]["id"], "warm_measured")
        self.assertEqual(manifest["style_application"]["status"], "unsupported")
        self.assertFalse(manifest["style_application"]["applied"])
        self.assertFalse(manifest["execution"]["style_applied"])
        self.assertTrue(manifest["execution"]["tts_executed"])
        self.assertIsNone(manifest["provider_input"]["style_prompt"])
        self.assertEqual(manifest["provider_input"]["text"], "A short local narration preview.")
        self.assertEqual(manifest["output"]["status"], "done")
        self.assertEqual(manifest["qc"]["status"], "pass")
        self.assertTrue(all(manifest["qc"]["checks"].values()))
        self.assertEqual(manifest["review"]["listening_status"], "pending")
        output = Path(manifest["output"]["path"])
        self.assertTrue(output.is_file())
        self.assertEqual(output, work / "preview.wav")
        self.assertEqual(Path(manifest["manifest_path"]), preview.preview_manifest_path(work))
        self.assertTrue(Path(manifest["manifest_path"]).is_file())
        self.assertEqual(preview.load_preview_manifest(work)["output"], manifest["output"])
        self.assertEqual(json.loads(preview.preview_manifest_path(work).read_text())["kind"],
                         "voice_style_preview")
        request = renderer.requests[0]
        self.assertIsNone(request["plan"]["style_prompt"])
        self.assertNotIn("Warm, measured narration", request["plan"]["text"])

    def test_failed_preview_preserves_previous_good_output(self):
        work = self.root / "preserve-preview"
        preview.create_preview({"text": "First good preview"}, work, FakeRenderer())
        final = work / "preview.wav"
        previous = final.read_bytes()
        with self.assertRaises(preview.PreviewQCError):
            preview.create_preview({"text": "Broken replacement"}, work,
                                   FakeRenderer(mode="invalid"))
        self.assertEqual(final.read_bytes(), previous)
        self.assertFalse(list(work.glob(".preview-*.partial.wav")))

    def test_qc_rejects_oversized_wav_before_hashing_or_reading(self):
        path = self.root / "oversized.wav"
        path.write_bytes(b"x" * 100)
        with patch.object(preview, "MAX_PREVIEW_WAV_BYTES", 32):
            result = preview.qc_preview_audio(path)
        self.assertEqual(result["status"], "fail")
        self.assertIsNone(result["sha256"])
        self.assertIn("size limit", result["error"])

    def test_command_renderer_output_is_bounded(self):
        script = "print('x' * 100)"
        renderer = preview.CommandPreviewRenderer(
            f"{shlex.quote(sys.executable)} -c {shlex.quote(script)} --out {{out}}",
            timeout=10)
        request = {
            "plan": {"text": "x", "provider": "xtts-v2",
                     "style_prompt": None, "style_parameter": None},
            "voice": "default", "language": "en", "output": self.root / "out.wav",
        }
        with patch.object(preview.ab, "MAX_TOOL_OUTPUT_BYTES", 32):
            with self.assertRaises(preview.PreviewError):
                renderer.render(request)

    def test_qc_rejects_silent_and_invalid_wav_without_complete_output(self):
        for mode in ("silent", "invalid"):
            with self.subTest(mode=mode):
                work = self.root / mode
                renderer = FakeRenderer(mode=mode)
                with self.assertRaises(preview.PreviewQCError):
                    preview.create_preview({"text": "QC fixture"}, work, renderer)
                manifest = preview.load_preview_manifest(work)
                self.assertEqual(manifest["output"]["status"], "error")
                self.assertEqual(manifest["qc"]["status"], "fail")
                self.assertFalse((work / "preview.wav").exists())
                self.assertFalse((work / "preview.partial.wav").exists())
                if mode == "silent":
                    self.assertFalse(manifest["qc"]["checks"]["non_silent"])

    def test_command_renderer_uses_local_args_and_never_sends_xtts_style(self):
        script = self.root / "renderer.py"
        log = self.root / "argv.json"
        script.write_text(
            "import json, sys, wave\n"
            "from pathlib import Path\n"
            f"Path({str(log)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "args = sys.argv[1:]\n"
            "out = args[args.index('--out') + 1]\n"
            "with wave.open(out, 'wb') as audio:\n"
            "    audio.setnchannels(1)\n"
            "    audio.setsampwidth(2)\n"
            "    audio.setframerate(24000)\n"
            "    audio.writeframes(b'\\x01\\0' * 2400)\n",
            encoding="utf-8")
        template = " ".join([
            shlex.quote(sys.executable), shlex.quote(str(script)),
            "--text", "{text}", "--voice", "{voice}",
            "--language", "{language}", "--out", "{out}",
        ])
        renderer = preview.CommandPreviewRenderer(template, timeout=10)
        manifest = preview.create_preview({
            "voice": "trailer", "style": "gentle", "text": "Command renderer fixture",
        }, self.root / "command-preview", renderer)
        self.assertEqual(manifest["qc"]["status"], "pass")
        args = json.loads(log.read_text())
        self.assertEqual(args[args.index("--text") + 1], "Command renderer fixture")
        self.assertNotIn("Gentle, intimate narration", args)
        self.assertNotIn("--style-prompt", args)

    def test_preview_rejects_full_book_sized_text_and_reference_audio(self):
        renderer = FakeRenderer()
        with self.assertRaises(preview.PreviewError):
            preview.create_preview({"text": "x" * (preview.MAX_PREVIEW_CHARS + 1)},
                                   self.root / "too-long", renderer)
        with self.assertRaises(preview.PreviewError):
            preview.create_preview({"reference_audio": "voice.wav"},
                                   self.root / "reference", renderer)
        self.assertEqual(renderer.requests, [])

    def test_nas_preview_output_root_is_rejected(self):
        renderer = FakeRenderer()
        worker = laptop.LaptopWorkerScaffold(
            preview_root="/mnt/lego-media-store/previews", renderer=renderer)
        with self.assertRaises(preview.PreviewError):
            worker.preview({"text": "Must not write to NAS"})
        self.assertEqual(renderer.requests, [])


class PreviewHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.renderer = FakeRenderer()
        worker = laptop.LaptopWorkerScaffold(
            preview_root=self.root / "http-previews", renderer=self.renderer)
        self.server = laptop.create_server(port=0, worker=worker)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.endpoint = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.temp.cleanup()

    def request(self, path, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.endpoint + path, data=data, method="GET" if data is None else "POST",
            headers={"Content-Type": "application/json"} if data else {})
        with urllib.request.urlopen(request, timeout=3) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_catalog_and_preview_http_contract_is_laptop_local(self):
        status, catalog = self.request("/audiobook/catalog")
        self.assertEqual(status, 200)
        self.assertEqual(catalog["executor"]["location"], "laptop")
        self.assertTrue(catalog["styles"])
        status, manifest = self.request("/audiobook/preview", {
            "voice": "default", "style": "warm_measured",
            "text": "HTTP local preview fixture",
        })
        self.assertEqual(status, 200)
        self.assertEqual(manifest["executor"]["location"], "laptop")
        self.assertEqual(manifest["output"]["status"], "done")
        self.assertEqual(manifest["qc"]["status"], "pass")
        self.assertFalse(manifest["style_application"]["applied"])
        self.assertTrue(Path(manifest["output"]["path"]).is_file())
        self.assertIsNone(self.renderer.requests[0]["plan"]["style_prompt"])

    def test_unconfigured_renderer_is_explicitly_unavailable(self):
        worker = laptop.LaptopWorkerScaffold(
            preview_root=self.root / "unavailable", renderer=None)
        self.assertFalse(worker.health()["preview"]["available"])
        with self.assertRaises(preview.PreviewUnavailable):
            worker.preview({"text": "No renderer"})

    def test_http_unconfigured_renderer_returns_503(self):
        worker = self.server.worker
        renderer = worker.renderer
        worker.renderer = None
        try:
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.request("/audiobook/preview", {"text": "No renderer"})
            self.assertEqual(caught.exception.code, 503)
            detail = json.loads(caught.exception.read().decode("utf-8"))
            self.assertTrue(detail["deployment_required"])
        finally:
            worker.renderer = renderer


if __name__ == "__main__":
    unittest.main(verbosity=2)
