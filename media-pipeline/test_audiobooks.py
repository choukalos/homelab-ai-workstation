#!/usr/bin/env python3
"""Deterministic tests for book ingestion and audiobook manifests.

Run without GPU, Docker, network, or third-party packages:
    python3 -m unittest test_audiobooks.py -v
(The pypdf PDF path is tested with a fake reader; production uses pypdf.)
"""
import json
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import audiobooks as ab


CONTAINER = """<?xml version="1.0"?>
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OPS/content.opf"/></rootfiles>
</container>"""


def make_epub(path: Path, *, encrypted=False, cover=True, second=True):
    opf = """<package xmlns="http://www.idpf.org/2007/opf"
      xmlns:dc="http://purl.org/dc/elements/1.1/">
      <metadata><dc:title>Synthetic Book</dc:title>
      <dc:creator>Test Author</dc:creator><dc:language>en</dc:language></metadata>
      <manifest>
        <item id="one" href="text/one.xhtml" media-type="application/xhtml+xml"/>
        <item id="two" href="../text/two.xhtml" media-type="application/xhtml+xml"/>
        <item id="cover" href="images/cover.jpg" media-type="image/jpeg"
          properties="cover-image"/>
      </manifest>
      <spine><itemref idref="one"/>%s</spine>
    </package>""" % ('<itemref idref="two"/>' if second else '')
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("META-INF/container.xml", CONTAINER)
        z.writestr("OPS/content.opf", opf)
        z.writestr("OPS/text/one.xhtml",
                   "<html><body><h1>First chapter</h1><p>One two three.</p>"
                   "<script>not narration</script></body></html>")
        z.writestr("text/two.xhtml",
                   "<html><body><h2>Second chapter</h2><p>Four five six.</p></body></html>")
        if cover:
            z.writestr("OPS/images/cover.jpg", b"\xff\xd8\xffsynthetic-cover")
        if encrypted:
            z.writestr("META-INF/encryption.xml", "<encryption/>")


def make_mobi(path: Path, *, encrypted=False):
    """Build a tiny uncompressed MOBI with a real PalmDB/MOBI header."""
    text = b"<html><body><h1>MOBI chapter</h1><p>Authorized synthetic text.</p></body></html>"
    title = b"Synthetic MOBI"
    record0 = bytearray(320)
    record0[0:2] = struct.pack(">H", 1)  # uncompressed PalmDOC text
    record0[4:8] = struct.pack(">I", len(text))
    record0[8:10] = struct.pack(">H", 1)
    record0[10:12] = struct.pack(">H", 4096)
    record0[12:14] = struct.pack(">H", 1 if encrypted else 0)
    record0[16:20] = b"MOBI"
    record0[20:24] = struct.pack(">I", 232)
    record0[28:32] = struct.pack(">I", 65001)
    record0[84:88] = struct.pack(">I", 300)
    record0[88:92] = struct.pack(">I", len(title))
    record0[0xa8:0xac] = struct.pack(">I", 0xFFFFFFFF)
    record0[0xac:0xb0] = struct.pack(">I", 1 if encrypted else 0)
    record0[300:300 + len(title)] = title
    header = bytearray(78)
    header[76:78] = struct.pack(">H", 2)
    first = 78 + 16
    header += struct.pack(">I", first) + b"\0" * 4
    header += struct.pack(">I", first + len(record0)) + b"\0" * 4
    path.write_bytes(header + record0 + text)


class AudiobookIngestionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def ingest(self, source, work_dir, **kwargs):
        # Parsing fixtures use a separate pipeline work root; confinement is
        # tested explicitly below without this exception.
        return ab.ingest_book(source, work_dir, allow_work_root=self.root, **kwargs)

    def tearDown(self):
        self.temp.cleanup()

    def test_epub_spine_metadata_cover_and_xtts_style_boundary(self):
        source = self.root / "book.epub"
        make_epub(source)
        manifest = self.ingest(source, self.root / "work", voice="narrator_f",
                                  style_prompt="Warm, measured narration", max_chars=100)
        self.assertEqual(manifest["title"], "Synthetic Book")
        self.assertEqual(manifest["author"], "Test Author")
        self.assertEqual([c["title"] for c in manifest["chapters"]],
                         ["First chapter", "Second chapter"])
        self.assertNotIn("not narration", (self.root / "work" /
                                             manifest["chapters"][0]["text_file"]).read_text())
        self.assertEqual(manifest["provider"], "xtts-v2")
        self.assertEqual(manifest["style_application"]["status"], "unsupported")
        self.assertFalse(manifest["style_application"]["applied"])
        self.assertEqual(manifest["style_application"]["narration_input"], "text")
        chapter = manifest["chapters"][0]
        prompt = ab.narration_prompt(self.root / "work", manifest, chapter)
        self.assertNotIn("Warm, measured narration", prompt)
        self.assertIn("One two three.", prompt)
        self.assertNotIn("Warm, measured narration",
                         (self.root / "work" / chapter["prompt_file"]).read_text())
        self.assertTrue(Path(manifest["cover"]).is_file())
        self.assertEqual(manifest["source_sha256"], ab.sha256_file(source))

    def test_native_style_capability_is_a_plan_not_an_applied_claim(self):
        native = ab.ProviderStyleCapabilities(
            provider="test-native", supports_style_prompt=True,
            style_parameter="style_prompt")
        plan = ab.narration_plan(
            "Book text.", "Warm and measured", capability=native)
        self.assertEqual(plan["text"], "Book text.")
        self.assertEqual(plan["style_prompt"], "Warm and measured")
        self.assertEqual(plan["style_parameter"], "style_prompt")
        self.assertEqual(plan["narration_input"], "style_parameter")
        self.assertEqual(plan["style_application"]["status"], "planned_native_parameter")
        self.assertFalse(plan["style_application"]["applied"])
        self.assertFalse(plan["tts_executed"])

        xtts = ab.narration_plan("Book text.", "Warm and measured")
        self.assertEqual(xtts["text"], "Book text.")
        self.assertIsNone(xtts["style_prompt"])
        self.assertIsNone(xtts["style_parameter"])
        self.assertEqual(xtts["style_application"]["status"], "unsupported")
        self.assertFalse(xtts["style_application"]["applied"])

    def test_legacy_prompt_file_cannot_inject_xtts_style_text(self):
        source = self.root / "book.txt"
        source.write_text("Source narration only.", encoding="utf-8")
        work = self.root / "legacy-work"
        manifest = self.ingest(source, work, style_prompt="Do not speak this")
        chapter = manifest["chapters"][0]
        # Simulate a schema-1 prompt file created by the previous implementation.
        (work / chapter["prompt_file"]).write_text(
            "Do not speak this\n\nSource narration only.\n", encoding="utf-8")
        manifest.pop("provider")
        self.assertEqual(
            ab.narration_prompt(work, manifest, chapter), "Source narration only.")

    def test_provider_is_part_of_manifest_resume_identity(self):
        native = ab.ProviderStyleCapabilities(
            provider="test-native", supports_style_prompt=True,
            style_parameter="style_prompt")
        source = self.root / "book.txt"
        source.write_text("A short synthetic book.", encoding="utf-8")
        work = self.root / "provider-work"
        with patch.dict(ab.PROVIDER_STYLE_CAPABILITIES, {"test-native": native}):
            manifest = self.ingest(source, work, provider="test-native",
                                      style_prompt="Warm")
            self.assertEqual(manifest["provider"], "test-native")
            self.assertTrue(ab.manifest_settings_match(
                manifest, voice="default", style_prompt="Warm",
                max_chars=ab.DEFAULT_MAX_CHARS, ocr=True, provider="test-native"))
            self.assertFalse(ab.manifest_settings_match(
                manifest, voice="default", style_prompt="Warm",
                max_chars=ab.DEFAULT_MAX_CHARS, ocr=True))
            with self.assertRaisesRegex(ab.AudiobookError, "different source"):
                self.ingest(source, work, provider="xtts-v2", style_prompt="Warm")
        with self.assertRaisesRegex(ab.AudiobookError, "unsupported audiobook provider"):
            self.ingest(source, self.root / "unknown-provider", provider="cloud-tts")

    def test_epub_rejects_encryption_and_unsafe_members(self):
        source = self.root / "encrypted.epub"
        make_epub(source, encrypted=True)
        with self.assertRaisesRegex(ab.AudiobookError, "DRM"):
            self.ingest(source, self.root / "encrypted-work")
        with zipfile.ZipFile(self.root / "unsafe.epub", "w") as z:
            z.writestr("META-INF/container.xml", CONTAINER)
            z.writestr("OPS/content.opf", """<package><metadata/>
              <manifest><item id='x' href='../../etc/passwd' media-type='application/xhtml+xml'/></manifest>
              <spine><itemref idref='x'/></spine></package>""")
        with self.assertRaisesRegex(ab.AudiobookError, "unsafe"):
            self.ingest(self.root / "unsafe.epub", self.root / "unsafe-work")

    def test_folder_epub_and_sibling_cover(self):
        folder = self.root / "folder-book"
        folder.mkdir()
        make_epub(folder / "book.epub", cover=False)
        (folder / "book.jpg").write_bytes(b"\xff\xd8\xfffolder-cover")
        manifest = self.ingest(folder, self.root / "folder-work")
        self.assertEqual(manifest["source_kind"], "epub-folder")
        self.assertEqual(len(manifest["chapters"]), 2)
        self.assertTrue(Path(manifest["cover"]).is_file())

    def test_manifest_resume_requires_same_source_and_settings(self):
        source = self.root / "book.epub"
        make_epub(source)
        work = self.root / "work"
        first = self.ingest(source, work, voice="default", style_prompt="calm")
        second = self.ingest(source, work, voice="default", style_prompt="calm")
        self.assertEqual(first, second)
        with self.assertRaisesRegex(ab.AudiobookError, "different source"):
            self.ingest(source, work, voice="other", style_prompt="calm")
        source.write_bytes(source.read_bytes() + b"changed")
        with self.assertRaisesRegex(ab.AudiobookError, "different source"):
            self.ingest(source, work, voice="default", style_prompt="calm")

    def test_text_segmentation_and_empty_input(self):
        source = self.root / "book.txt"
        source.write_text("A short synthetic book. " * 20, encoding="utf-8")
        manifest = self.ingest(source, self.root / "text-work", max_chars=100)
        self.assertGreater(len(manifest["chapters"]), 1)
        self.assertTrue(all(c["text_chars"] <= 100 for c in manifest["chapters"]))
        empty = self.root / "empty.txt"
        empty.write_text(" \n", encoding="utf-8")
        with self.assertRaisesRegex(ab.AudiobookError, "no narratable"):
            self.ingest(empty, self.root / "empty-work")

    def test_direct_mobi_and_drm_rejection(self):
        source = self.root / "book.mobi"
        make_mobi(source)
        manifest = self.ingest(source, self.root / "mobi-work")
        self.assertEqual(manifest["title"], "Synthetic MOBI")
        self.assertIn("Authorized synthetic text.",
                      (self.root / "mobi-work" / manifest["chapters"][0]["text_file"]).read_text())
        make_mobi(self.root / "encrypted.mobi", encrypted=True)
        with self.assertRaisesRegex(ab.AudiobookError, "DRM"):
            self.ingest(self.root / "encrypted.mobi", self.root / "encrypted-mobi-work")

    def test_pdf_text_and_scanned_page_ocr(self):
        source = self.root / "book.pdf"
        source.write_bytes(b"%PDF synthetic")
        fake_reader = object()
        with patch.object(ab, "_pdf_reader", return_value=fake_reader), \
             patch.object(ab, "_pdf_pages_text", return_value=(["First page text", ""], fake_reader)), \
             patch.object(ab, "_ocr_pdf", return_value=["First page text", "Scanned page text"]) as ocr:
            manifest = self.ingest(source, self.root / "pdf-work")
        self.assertEqual([c["title"] for c in manifest["chapters"]],
                         ["Page 1", "Page 2"])
        ocr.assert_called_once()

    def test_pdf_ocr_falls_back_when_pypdf_image_decode_fails(self):
        class BadImage:
            @property
            def data(self):
                raise ImportError("simulated missing image decoder")

        class Page:
            images = [BadImage()]

            def get(self, key):
                if key == "/Resources":
                    return {"/XObject": {"Im1": object()}}
                return {}

        class Reader:
            pages = [Page()]

        source = self.root / "scanned.pdf"
        source.write_bytes(b"%PDF synthetic scanned page")
        work = self.root / "ocr-work"
        work.mkdir()
        calls = []

        def run_tool(args, timeout=300):
            calls.append(args)
            if args[0] == "pdftoppm":
                Path(args[-1]).with_suffix(".png").write_bytes(b"rendered page")
                return ab.subprocess.CompletedProcess(args, 0, b"", b"")
            if args[0] == "tesseract":
                return ab.subprocess.CompletedProcess(
                    args, 0, b"Scanned fallback text", b"")
            raise AssertionError(args)

        with patch.object(ab, "_tool", side_effect=lambda name: name), \
             patch.object(ab, "_run_tool", side_effect=run_tool):
            pages = ab._ocr_pdf(source, Reader(), work, [""])
        self.assertEqual(pages, ["Scanned fallback text"])
        self.assertTrue(any(call[0] == "pdftoppm" for call in calls))
        self.assertTrue(any(call[0] == "tesseract" for call in calls))

    def test_pdf_short_title_and_blank_pages_do_not_trigger_ocr(self):
        class BlankPage:
            images = []

            def get(self, _key):
                return {}

        class Reader:
            pages = [BlankPage(), BlankPage()]

        pages = ["PART I", "  \n"]
        self.assertEqual(
            ab._ocr_pdf(self.root / "book.pdf", Reader(), self.root, pages), pages)
        self.assertFalse(ab._pdf_page_needs_ocr("PART I"))
        self.assertTrue(ab._pdf_page_needs_ocr("  \n"))

    def test_job_work_dir_may_contain_staged_source(self):
        job = self.root / "job"
        source = job / "input" / "book.txt"
        source.parent.mkdir(parents=True)
        source.write_text("Staged narration.", encoding="utf-8")
        manifest = self.ingest(source, job)
        self.assertEqual(manifest["chapters"][0]["text_chars"], len("Staged narration."))

    def test_epub_expansion_limits_are_enforced(self):
        source = self.root / "limited.epub"
        make_epub(source)
        with patch.object(ab, "MAX_EPUB_MEMBER_BYTES", 32):
            with self.assertRaisesRegex(ab.AudiobookError, "too large"):
                self.ingest(source, self.root / "limited-work")

    def test_work_dir_cannot_be_source_collection(self):
        source = self.root / "book.txt"
        source.write_text("Source narration only.", encoding="utf-8")
        with self.assertRaisesRegex(ab.AudiobookError, "source collection"):
            ab.ingest_book(source, self.root)

    def test_source_collection_descendant_is_rejected_before_mkdir(self):
        collection = self.root / "collection"
        source = collection / "book.txt"
        collection.mkdir()
        source.write_text("Source narration only.", encoding="utf-8")
        work = collection / "nested-work"
        with self.assertRaisesRegex(ab.AudiobookError, "source collection"):
            ab.ingest_book(source, work)
        self.assertFalse(work.exists())

    def test_folder_symlink_cannot_escape_source(self):
        folder = self.root / "folder-book"
        folder.mkdir()
        outside = self.root / "outside.epub"
        outside.write_bytes(b"not a book")
        (folder / "linked.epub").symlink_to(outside)
        with self.assertRaisesRegex(ab.AudiobookError, "unsafe symlink"):
            self.ingest(folder, self.root / "folder-work")

    def test_ffmetadata_and_concat_are_chapter_aligned(self):
        source = self.root / "book.epub"
        make_epub(source)
        work = self.root / "work"
        manifest = self.ingest(source, work)
        for chapter in manifest["chapters"]:
            audio = ab.chapter_audio_path(work, chapter)
            audio.parent.mkdir(parents=True, exist_ok=True)
            audio.write_bytes(b"RIFF" + b"\0" * 100)
        metadata = ab.write_ffmetadata(work, manifest, [1.25, 2.5]).read_text()
        self.assertIn("title=Synthetic Book", metadata)
        self.assertIn("START=0\nEND=1250", metadata)
        self.assertIn("START=1250\nEND=3750", metadata)
        self.assertEqual(metadata.count("[CHAPTER]"), 2)
        concat = ab.write_concat_file(work, manifest,
                                      path_transform=lambda p: "/container/" + p.name).read_text()
        self.assertIn("file '/container/chapter_0001.wav'", concat)
        with self.assertRaises(ab.AudiobookError):
            ab.write_ffmetadata(work, manifest, [1.0])

    def test_ffmetadata_control_characters_cannot_inject_chapters(self):
        manifest = {
            "title": "Bad\r[CHAPTER]\rSTART=0\rEND=999",
            "author": "A\nB",
            "chapters": [{"id": "chapter_0001", "title": "Chapter\r[CHAPTER]"}],
        }
        metadata = ab.write_ffmetadata(self.root, manifest, [1.0]).read_text()
        self.assertNotIn("\r", metadata)
        self.assertEqual(metadata.splitlines().count("[CHAPTER]"), 1)
        self.assertNotIn("END=999", metadata)

    def test_manifest_paths_cannot_escape_work_dir(self):
        with self.assertRaises(ab.AudiobookError):
            ab.chapter_audio_path(self.root, {"id": "../../outside"})
        with self.assertRaises(ab.AudiobookError):
            ab.narration_text_path(self.root, {"text_file": "../../outside.txt"})
        with self.assertRaises(ab.AudiobookError):
            ab.narration_text_path(self.root, {"text_file": "/etc/passwd"})

    def test_book_budgets_are_enforced_during_splitting(self):
        with patch.object(ab, "MAX_BOOK_TEXT_CHARS", 10):
            with self.assertRaisesRegex(ab.AudiobookError, "character"):
                ab._split_long_text("x" * 11, 100, budget={"chars": 0, "chapters": 0})
        with patch.object(ab, "MAX_BOOK_CHAPTERS", 1):
            with self.assertRaisesRegex(ab.AudiobookError, "chapter"):
                ab._split_long_text("word " * 10, 5, budget={"chars": 0, "chapters": 0})

    def test_tool_output_is_bounded(self):
        with patch.object(ab, "MAX_TOOL_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ab.AudiobookError, "capture limit"):
                ab._run_tool([sys.executable, "-c", "print('x' * 100)"], timeout=10)

    def test_configured_source_collection_rejects_work_dir(self):
        collection = self.root / "collection"
        source = collection / "nested" / "book.txt"
        source.parent.mkdir(parents=True)
        source.write_text("Source narration only.", encoding="utf-8")
        with patch.object(ab, "DEFAULT_SOURCE_ROOT", collection):
            with self.assertRaisesRegex(ab.AudiobookError, "source collection"):
                ab.ingest_book(source, collection)

    def test_special_files_are_rejected_before_reading_or_hashing(self):
        fifo = self.root / "book.epub"
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ab.AudiobookError, "regular file"):
            ab.read_file_bounded(fifo, 10)
        with self.assertRaisesRegex(ab.AudiobookError, "regular file"):
            ab.sha256_file(fifo)

    def test_tool_timeout_must_be_finite_and_positive(self):
        for value in (float("nan"), float("inf"), -1, True):
            with self.subTest(value=value), self.assertRaises(ab.AudiobookError):
                ab._run_tool(["/bin/true"], timeout=value)

    def test_reused_work_directory_rejects_symlinked_text_directory(self):
        source = self.root / "book.txt"
        source.write_text("A book chapter with enough text for ingestion.", encoding="utf-8")
        work = self.root / "job"
        outside = self.root / "outside"
        work.mkdir()
        outside.mkdir()
        (work / "text").symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ab.AudiobookError, "unsafe symlink"):
            ab.ingest_book(source, work, allow_work_root=self.root)
        self.assertEqual(list(outside.iterdir()), [])

    def test_palmdoc_expansion_budget_is_enforced(self):
        # One literal 'a' followed by a distance-1, length-10 back-reference.
        compressed = bytes([1, 97, 0x80, 0x0F])
        with self.assertRaisesRegex(ab.AudiobookError, "decompressed"):
            ab._palmdoc_decompress(compressed, max_bytes=10)

    def test_pdf_fallback_page_budget_is_enforced(self):
        pages = [f"page-{i}" for i in range(4)]
        result = ab.subprocess.CompletedProcess(
            ["pdftotext"], 0, ("\f".join(pages) + "\f").encode(), b"")
        with patch.object(ab, "_pdf_reader", return_value=None), \
             patch.object(ab, "_tool", return_value="pdftotext"), \
             patch.object(ab, "_run_tool", return_value=result), \
             patch.object(ab, "MAX_PDF_PAGES", 2):
            with self.assertRaisesRegex(ab.AudiobookError, "page"):
                ab._pdf_pages_text(self.root / "book.pdf")

    def test_atomic_write_does_not_follow_preexisting_symlinks(self):
        target = self.root / "target.txt"
        target.write_text("safe", encoding="utf-8")
        destination = self.root / "manifest.json"
        destination.symlink_to(target)
        # The old fixed temporary name is also a symlink; randomized mkstemp
        # files must never open either target.
        (self.root / "manifest.json.tmp").symlink_to(target)
        ab.atomic_write_text(destination, "replacement")
        self.assertEqual(target.read_text(encoding="utf-8"), "safe")
        self.assertEqual(destination.read_text(encoding="utf-8"), "replacement")
        self.assertFalse(destination.is_symlink())


if __name__ == "__main__":
    unittest.main(verbosity=2)
