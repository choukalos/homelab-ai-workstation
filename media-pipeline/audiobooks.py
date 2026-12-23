"""Book ingestion and audiobook manifest helpers for the media pipeline.

This module is deliberately stdlib-first.  EPUB and MOBI parsing do not need a
model or a converter; PDF text extraction uses pypdf when installed (and falls
back to pdftotext), while scanned pages can use the local tesseract executable.
No function in this module writes to a source book or bypasses DRM.

The pipeline service uses the manifest produced here to resume chapter audio
after a crash.  The module also contains the ffmpeg metadata/concat writers so
those formats can be tested without a GPU or a running media service.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import posixpath
import re
import selectors
import shutil
import stat
import struct
import subprocess
import tempfile
import time
import urllib.parse
import zipfile
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable
import xml.etree.ElementTree as ET
from dataclasses import dataclass


class AudiobookError(ValueError):
    """A clean, caller-presentable book ingestion or manifest error."""


SUPPORTED_SUFFIXES = frozenset({".epub", ".mobi", ".pdf", ".txt", ".md"})
DEFAULT_MAX_CHARS = 6000
DEFAULT_SAMPLE_RATE = 24000
DEFAULT_AUDIO_BITRATE = "192k"
DEFAULT_PROVIDER = "xtts-v2"
MAX_STYLE_CHARS = 2000
_SCHEMA_VERSION = 2
# Uploaded books are untrusted input. Bound ZIP expansion before reading members
# so a small compressed EPUB cannot exhaust the pipeline container's memory.
MAX_EPUB_MEMBERS = 10000
MAX_EPUB_MEMBER_BYTES = 64 * 1024 * 1024
MAX_EPUB_TOTAL_BYTES = 512 * 1024 * 1024
# Keep ingestion and narration bounded even when a book or tool produces a
# large amount of text.  These are deliberately generous for normal books.
MAX_BOOK_FILE_BYTES = 500 * 1024 * 1024
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
MAX_BOOK_TEXT_CHARS = 5_000_000
MAX_MOBI_TEXT_BYTES = MAX_BOOK_TEXT_CHARS * 4
MAX_BOOK_CHAPTERS = 10_000
MAX_PDF_PAGES = 5_000
MAX_TOOL_OUTPUT_BYTES = 16 * 1024 * 1024
DEFAULT_SOURCE_ROOT = Path("/home/chuck/workspace/audio-books")


@dataclass(frozen=True)
class ProviderStyleCapabilities:
    """Declared style API support; this is not proof of rendered audio quality."""

    provider: str
    supports_style_prompt: bool
    style_parameter: str | None = None
    reason: str = ""


PROVIDER_STYLE_CAPABILITIES = {
    "xtts-v2": ProviderStyleCapabilities(
        provider="xtts-v2",
        supports_style_prompt=False,
        reason=("XTTS-v2 has no native style-prompt parameter; "
                "requested style text is preserved as metadata but is not narrated."),
    ),
}


def normalize_provider(provider: str) -> str:
    if not isinstance(provider, str) or not provider.strip():
        raise AudiobookError("provider must be a non-empty string")
    provider = provider.strip().lower()
    if provider not in PROVIDER_STYLE_CAPABILITIES:
        available = ", ".join(sorted(PROVIDER_STYLE_CAPABILITIES))
        raise AudiobookError(f"unsupported audiobook provider {provider!r}; available: {available}")
    return provider


def provider_style_capabilities(provider: str = DEFAULT_PROVIDER) -> ProviderStyleCapabilities:
    return PROVIDER_STYLE_CAPABILITIES[normalize_provider(provider)]


def provider_catalog() -> list[dict]:
    """JSON-safe provider capabilities for API and laptop-worker discovery."""
    return [
        {
            "id": capabilities.provider,
            "supports_style_prompt": capabilities.supports_style_prompt,
            "style_parameter": capabilities.style_parameter,
            "reason": capabilities.reason,
        }
        for capabilities in PROVIDER_STYLE_CAPABILITIES.values()
    ]


def style_application(provider: str = DEFAULT_PROVIDER, style_prompt: str = "", *,
                      capability: ProviderStyleCapabilities | None = None) -> dict:
    """Describe the requested style and the *planned* narration input.

    ``applied`` remains false until an executor confirms native style application
    after synthesis.  The built-in XTTS-v2 capability can never satisfy that
    confirmation because it has no style-prompt parameter.
    """
    capability = capability or provider_style_capabilities(provider)
    provider = capability.provider
    if (not isinstance(style_prompt, str) or len(style_prompt) > MAX_STYLE_CHARS
            or "\x00" in style_prompt):
        raise AudiobookError(
            f"style_prompt must be text of at most {MAX_STYLE_CHARS} characters")
    requested = bool(style_prompt.strip())
    if not requested:
        status = "not_requested"
        narration_input = "text"
        reason = ""
    elif capability.supports_style_prompt:
        if not capability.style_parameter:
            raise AudiobookError(
                f"provider {provider!r} declares style support without a style parameter")
        status = "planned_native_parameter"
        narration_input = "style_parameter"
        reason = ("The executor must pass the declared native parameter and confirm "
                  "application after synthesis; no style effect is claimed yet.")
    else:
        status = "unsupported"
        narration_input = "text"
        reason = capability.reason
    return {
        "provider": provider,
        "requested": style_prompt,
        "supported": capability.supports_style_prompt,
        "status": status,
        "applied": False,
        "narration_input": narration_input,
        "style_parameter": capability.style_parameter,
        "reason": reason,
    }


def narration_plan(text: str, style_prompt: str = "", provider: str = DEFAULT_PROVIDER, *,
                   capability: ProviderStyleCapabilities | None = None) -> dict:
    """Build exact provider input without implying that TTS has run.

    Source text stays separate.  A native-style provider receives the requested
    style through its declared parameter; XTTS-v2 receives no style field.
    """
    if not isinstance(text, str):
        raise AudiobookError("narration text must be a string")
    application = style_application(provider, style_prompt, capability=capability)
    native_style = application["narration_input"] == "style_parameter"
    return {
        "provider": application["provider"],
        # Source text is always separate.  A native provider receives style via
        # its declared parameter; unsupported providers receive no style field.
        "text": text,
        "style_prompt": style_prompt if native_style else None,
        "style_parameter": application["style_parameter"] if native_style else None,
        "narration_input": application["narration_input"],
        "style_application": application,
        "tts_executed": False,
    }


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _open_regular(path: Path | str):
    """Open a regular file without following symlinks or blocking on FIFOs."""
    path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except OSError as e:
        raise AudiobookError(f"cannot open regular file safely: {path}: {e}") from e
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise AudiobookError(f"expected a regular file, not a special file: {path}")
        return os.fdopen(fd, "rb")
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with _open_regular(path) as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file_bounded(path: Path | str, limit: int = MAX_BOOK_FILE_BYTES) -> bytes:
    """Read at most limit+1 bytes from a regular file without following links."""
    with _open_regular(path) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise AudiobookError(f"file exceeds the {limit}-byte read limit: {path}")
    return data


def slugify(value: str, fallback: str = "book") -> str:
    value = re.sub(r"[^a-z0-9]+", "-", str(value or "").lower()).strip("-")
    return (value or fallback)[:80]


def secure_temp_path(directory: Path | str, prefix: str, suffix: str = "") -> Path:
    """Reserve a randomized temporary path without following a pre-existing symlink."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=prefix, suffix=suffix, dir=directory)
    os.close(fd)
    path = Path(name)
    # The ComfyUI worker runs as a different uid in the shared job directories.
    path.chmod(0o666)
    return path


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp",
                                    dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(tmp_name).unlink(missing_ok=True)
        raise


def atomic_copy(source: Path | str, destination: Path | str) -> Path:
    """Copy via a randomized temporary file and atomically replace destination."""
    source = Path(source)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".tmp",
                                    dir=destination.parent)
    try:
        with _open_regular(source) as src, os.fdopen(fd, "wb") as dst:
            shutil.copyfileobj(src, dst, length=1024 * 1024)
            dst.flush()
            os.fsync(dst.fileno())
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, destination)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return destination


def backup_file(source: Path | str, destination: Path | str) -> Path:
    """Make a rollback hard link when possible, with an atomic-copy fallback."""
    source = Path(source)
    destination = Path(destination)
    if source.is_symlink() or not stat.S_ISREG(source.lstat().st_mode):
        raise AudiobookError(f"refusing to back up a non-regular file: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    try:
        os.link(source, destination)
    except OSError:
        atomic_copy(source, destination)
    return destination


def save_manifest(work_dir: Path, manifest: dict) -> dict:
    manifest = dict(manifest)
    manifest["updated_at"] = utc_now()
    atomic_write_text(Path(work_dir) / "manifest.json",
                      json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


def load_manifest(work_dir: Path) -> dict:
    path = Path(work_dir) / "manifest.json"
    try:
        raw = read_file_bounded(path, MAX_MANIFEST_BYTES)
        manifest = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, AudiobookError) as e:
        raise AudiobookError(f"audiobook manifest is missing or unreadable: {path}") from e
    if not isinstance(manifest, dict) or not isinstance(manifest.get("chapters"), list):
        raise AudiobookError(f"invalid audiobook manifest: {path}")
    return manifest


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _local_name(child.tag) == name]


def _descendants(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element.iter() if _local_name(child.tag) == name]


def _first_text(element: ET.Element, name: str, default: str = "") -> str:
    for child in _descendants(element, name):
        if child.text and child.text.strip():
            return child.text.strip()
    return default


def _normalise_text(text: str) -> str:
    # HTML whitespace is not meaningful to XTTS; retain paragraph breaks.
    lines = []
    for line in text.replace("\r", "\n").split("\n"):
        line = re.sub(r"[\t\f\v ]+", " ", line).strip()
        if line:
            lines.append(line)
        elif lines and lines[-1] != "":
            lines.append("")
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


class _BookHTMLParser(HTMLParser):
    """Small, dependency-free XHTML/HTML text extractor.

    EPUB content is not guaranteed to be XML (named entities and HTML5 are
    common), so this intentionally uses HTMLParser rather than ET for spine
    documents.  Navigation and script/style contents are not narrated.
    """

    _BLOCKS = {"p", "div", "section", "article", "header", "footer", "aside",
               "blockquote", "li", "ul", "ol", "table", "tr", "hr", "br",
               "h1", "h2", "h3", "h4", "h5", "h6"}
    _SKIP = {"script", "style", "nav", "svg", "head"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.heading_parts: list[str] = []
        self._skip_depth = 0
        self._heading_depth = 0

    def handle_starttag(self, tag: str, attrs):
        tag = tag.lower()
        if tag in self._SKIP:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag in self._BLOCKS:
            self.parts.append("\n")
        if tag in ("h1", "h2") and not self.heading_parts:
            self._heading_depth += 1

    def handle_startendtag(self, tag: str, attrs):
        if tag.lower() == "br" and not self._skip_depth:
            self.parts.append("\n")

    def handle_endtag(self, tag: str):
        tag = tag.lower()
        if tag in self._SKIP:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag in self._BLOCKS:
            self.parts.append("\n")
        if tag in ("h1", "h2") and self._heading_depth:
            self._heading_depth -= 1

    def handle_data(self, data: str):
        if self._skip_depth:
            return
        self.parts.append(data)
        if self._heading_depth and len(self.heading_parts) < 300:
            self.heading_parts.append(data)

    @property
    def text(self) -> str:
        return _normalise_text("".join(self.parts))

    @property
    def heading(self) -> str:
        return _normalise_text(" ".join(self.heading_parts))


def _html_text(data: bytes) -> tuple[str, str]:
    # EPUBs are normally UTF-8.  latin-1 is a safe last resort for older
    # single-file books and, unlike a hard failure, still permits narration.
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            source = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:  # pragma: no cover - cp1252 maps every byte
        source = data.decode("utf-8", errors="replace")
    parser = _BookHTMLParser()
    try:
        parser.feed(source)
        parser.close()
    except Exception:
        # A malformed but readable HTML spine should not make the whole book
        # unusable.  The fallback still strips tags and script/style blocks.
        source = re.sub(r"(?is)<(script|style|nav|svg|head)\b.*?</\1>", " ", source)
        source = re.sub(r"(?s)<[^>]+>", " ", source)
        return _normalise_text(source), ""
    return parser.text, parser.heading


def _account_book_chunks(chunks: list[str], budget: dict | None) -> list[str]:
    if budget is not None:
        budget["chapters"] += len(chunks)
        if budget["chapters"] > MAX_BOOK_CHAPTERS:
            raise AudiobookError(
                f"book exceeds the {MAX_BOOK_CHAPTERS}-chapter narration limit")
    return chunks


def _split_long_text(text: str, max_chars: int, *, budget: dict | None = None) -> list[str]:
    """Split text while enforcing the book-wide narration budget."""
    text = _normalise_text(text)
    if not text:
        return []
    if budget is not None:
        budget["chars"] += len(text)
        if budget["chars"] > MAX_BOOK_TEXT_CHARS:
            raise AudiobookError(
                f"book exceeds the {MAX_BOOK_TEXT_CHARS}-character narration limit")
    if len(text) <= max_chars:
        return _account_book_chunks([text], budget)
    paragraphs = re.split(r"\n{2,}", text)
    units: list[str] = []
    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > max_chars:
            # Prefer a sentence boundary, then a whitespace boundary.
            cut = paragraph.rfind(". ", 0, max_chars + 1)
            if cut < max_chars // 2:
                cut = paragraph.rfind(" ", 0, max_chars + 1)
            if cut < max_chars // 2:
                cut = max_chars
            else:
                cut += 1
            units.append(paragraph[:cut].strip())
            paragraph = paragraph[cut:].strip()
        if paragraph:
            units.append(paragraph)
    chunks: list[str] = []
    current = ""
    for unit in units:
        if not unit:
            continue
        if not current:
            current = unit
        elif len(current) + 2 + len(unit) <= max_chars:
            current += "\n\n" + unit
        else:
            chunks.append(current)
            current = unit
    if current:
        chunks.append(current)
    return _account_book_chunks(chunks, budget)


def _zip_member_name(base: str, href: str) -> str:
    """Resolve an OPF href without permitting zip-slip or absolute paths."""
    path = urllib.parse.unquote(urllib.parse.urlsplit(href).path)
    if not path or path.startswith("/") or "\\" in path:
        raise AudiobookError(f"unsafe EPUB member path: {href!r}")
    base_dir = posixpath.dirname(base)
    combined = posixpath.normpath(posixpath.join(base_dir, path))
    # '..' is valid inside an OPF (for example ../Text/chapter.xhtml), but
    # it must not escape the EPUB root.
    if combined == ".." or combined.startswith("../") or combined.startswith("/"):
        raise AudiobookError(f"unsafe EPUB member path: {href!r}")
    return combined


def _read_zip(zf: zipfile.ZipFile, name: str, budget: dict | None = None) -> bytes:
    try:
        info = zf.getinfo(name)
        if info.file_size > MAX_EPUB_MEMBER_BYTES:
            raise AudiobookError(f"EPUB member is too large: {name}")
        # Read at most one byte beyond the limit instead of trusting the ZIP
        # header or decompressing an entire member into memory.
        with zf.open(name) as member:
            data = member.read(MAX_EPUB_MEMBER_BYTES + 1)
        if len(data) > MAX_EPUB_MEMBER_BYTES:
            raise AudiobookError(f"EPUB member is too large: {name}")
        if len(data) != info.file_size:
            raise AudiobookError(f"EPUB member size mismatch: {name}")
        if budget is not None:
            budget["bytes"] += len(data)
            if budget["bytes"] > MAX_EPUB_TOTAL_BYTES:
                raise AudiobookError("EPUB expanded content is too large")
        return data
    except KeyError as e:
        raise AudiobookError(f"EPUB member not found: {name}") from e
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as e:
        raise AudiobookError(f"invalid EPUB member {name}: {e}") from e


def _check_epub_zip_limits(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_EPUB_MEMBERS:
        raise AudiobookError("EPUB contains too many members")
    if sum(info.file_size for info in infos) > MAX_EPUB_TOTAL_BYTES:
        raise AudiobookError("EPUB expanded content is too large")


def _epub_metadata(opf: ET.Element) -> dict:
    metadata = next((x for x in opf.iter() if _local_name(x.tag) == "metadata"), None)
    if metadata is None:
        return {}
    return {
        "title": _first_text(metadata, "title"),
        "author": _first_text(metadata, "creator"),
        "language": _first_text(metadata, "language", "en") or "en",
    }


def _extract_epub(epub_path: Path, work_dir: Path, max_chars: int) -> dict:
    try:
        zf = zipfile.ZipFile(epub_path)
    except (OSError, zipfile.BadZipFile) as e:
        raise AudiobookError(f"invalid EPUB: {epub_path}") from e
    with zf:
        _check_epub_zip_limits(zf)
        zip_budget = {"bytes": 0}
        names = set(zf.namelist())
        if "META-INF/encryption.xml" in names:
            raise AudiobookError(
                "DRM/encryption-protected EPUB rejected; use an authorized DRM-free copy")
        try:
            container = ET.fromstring(_read_zip(zf, "META-INF/container.xml", zip_budget))
            rootfiles = _descendants(container, "rootfile")
            opf_name = rootfiles[0].attrib.get("full-path") if rootfiles else None
        except (ET.ParseError, AudiobookError):
            opf_name = None
        if not opf_name:
            opf_candidates = sorted(n for n in names if n.lower().endswith(".opf"))
            if not opf_candidates:
                raise AudiobookError("EPUB has no package document (OPF)")
            opf_name = opf_candidates[0]
        try:
            opf = ET.fromstring(_read_zip(zf, opf_name, zip_budget))
        except ET.ParseError as e:
            raise AudiobookError(f"invalid EPUB package document: {opf_name}") from e
        metadata = _epub_metadata(opf)
        manifest_element = next((x for x in opf.iter()
                                 if _local_name(x.tag) == "manifest"), None)
        spine_element = next((x for x in opf.iter()
                              if _local_name(x.tag) == "spine"), None)
        if manifest_element is None or spine_element is None:
            raise AudiobookError("EPUB package has no manifest/spine")
        items = {x.attrib.get("id"): x for x in _children(manifest_element, "item")
                 if x.attrib.get("id")}
        spine = []
        for ref in _children(spine_element, "itemref"):
            item = items.get(ref.attrib.get("idref"))
            if item is not None and item.attrib.get("href"):
                spine.append(item)
        if not spine:
            spine = [x for x in items.values()
                     if x.attrib.get("media-type", "").lower() in
                     ("application/xhtml+xml", "text/html")]
        chapters = []
        budget = {"chars": 0, "chapters": 0}
        for item in spine:
            member = _zip_member_name(opf_name, item.attrib["href"])
            text, heading = _html_text(_read_zip(zf, member, zip_budget))
            if not text:
                continue
            title = heading or metadata.get("title") or Path(member).stem
            for part, chunk in enumerate(_split_long_text(text, max_chars, budget=budget), 1):
                chapters.append({
                    "title": title if part == 1 else f"{title} (part {part})",
                    "text": chunk,
                })
        if not chapters:
            raise AudiobookError("EPUB contains no narratable text in its spine")

        # Cover selection follows EPUB 3 cover-image first, then EPUB 2's
        # <meta name="cover" content="..."> convention.
        cover_member = None
        for item in items.values():
            if "cover-image" in item.attrib.get("properties", "").split():
                cover_member = _zip_member_name(opf_name, item.attrib.get("href", ""))
                break
        if cover_member is None:
            for meta in _descendants(opf, "meta"):
                if meta.attrib.get("name", "").lower() == "cover":
                    item = items.get(meta.attrib.get("content"))
                    if item is not None:
                        cover_member = _zip_member_name(opf_name, item.attrib.get("href", ""))
                        break
        cover = None
        if cover_member and cover_member in names:
            suffix = Path(cover_member).suffix.lower()
            if suffix not in (".jpg", ".jpeg", ".png", ".webp"):
                suffix = ".img"
            cover = work_dir / f"cover{suffix}"
            atomic_write_bytes(cover, _read_zip(zf, cover_member, zip_budget))
        return {**metadata, "chapters": chapters, "cover": cover}


def _palm_record_offsets(data: bytes) -> tuple[int, list[int]]:
    if len(data) < 86:
        raise AudiobookError("invalid MOBI: truncated PalmDB header")
    count = struct.unpack(">H", data[76:78])[0]
    if count < 1 or 78 + count * 8 > len(data):
        raise AudiobookError("invalid MOBI: truncated record table")
    offsets = [struct.unpack(">I", data[78 + i * 8:82 + i * 8])[0]
               for i in range(count)]
    if any(offset >= len(data) for offset in offsets):
        raise AudiobookError("invalid MOBI: record offset outside file")
    return count, offsets


def _mobi_record(data: bytes, offsets: list[int], index: int) -> bytes:
    start = offsets[index]
    end = offsets[index + 1] if index + 1 < len(offsets) else len(data)
    return data[start:end]


def _palmdoc_decompress(data: bytes, max_bytes: int = MAX_MOBI_TEXT_BYTES) -> bytes:
    """Decode PalmDOC LZ77 with a hard expanded-byte budget."""
    if not isinstance(max_bytes, int) or max_bytes < 0:
        raise AudiobookError("invalid MOBI decompression budget")
    out = bytearray()

    def ensure(extra: int):
        if len(out) + extra > max_bytes:
            raise AudiobookError(
                f"MOBI decompressed text exceeds the {max_bytes}-byte limit")

    i = 0
    while i < len(data):
        c = data[i]
        i += 1
        if c == 0:
            ensure(1)
            out.append(0)
        elif c <= 8:
            # Trailing record padding can end in a short literal run.
            count = min(c, len(data) - i)
            ensure(count)
            out.extend(data[i:i + count])
            i += count
            if count < c:
                break
        elif c < 0x80:
            ensure(1)
            out.append(c)
        elif c >= 0xC0:
            ensure(2)
            out.extend(b" " + bytes([c ^ 0x80]))
        else:
            if i >= len(data):
                break  # trailing padding, not narratable text
            pair = (c << 8) | data[i]
            i += 1
            distance = (pair >> 3) & 0x07FF
            length = (pair & 7) + 3
            if distance <= 0 or distance > len(out):
                raise AudiobookError("invalid MOBI: invalid PalmDOC back-reference")
            ensure(length)
            if distance > length:
                out.extend(out[-distance:length - distance])
            else:
                for _ in range(length):
                    out.append(out[-distance])
    return bytes(out)


def _mobi_drm_check(record0: bytes) -> None:
    if len(record0) < 16 or record0[16:20] != b"MOBI":
        raise AudiobookError("invalid MOBI: missing MOBI header")
    # PalmDOC encryption type is a big-endian uint16 at offset 12.  A
    # non-zero value means encrypted; never attempt to remove it.
    encryption = struct.unpack(">H", record0[12:14])[0]
    if encryption:
        raise AudiobookError(
            "DRM/encryption-protected MOBI rejected; use an authorized DRM-free copy")
    # These fields are relative to the start of record zero (not to the
    # MOBI magic at offset 16).  A nonzero DRM record count is encrypted.
    if len(record0) >= 0xb0:
        _drm_offset, drm_count = struct.unpack(">II", record0[0xa8:0xb0])
        if drm_count not in (0, 0xFFFFFFFF):
            raise AudiobookError(
                "DRM/encryption-protected MOBI rejected; use an authorized DRM-free copy")


def _mobi_exth(record0: bytes, mobi_header_length: int) -> dict[int, bytes]:
    start = 16 + mobi_header_length
    if record0[start:start + 4] != b"EXTH":
        return {}
    if start + 12 > len(record0):
        return {}
    length, count = struct.unpack(">II", record0[start + 4:start + 12])
    end = min(len(record0), start + length)
    pos = start + 12
    result: dict[int, bytes] = {}
    for _ in range(count):
        if pos + 8 > end:
            break
        kind, record_length = struct.unpack(">II", record0[pos:pos + 8])
        if record_length < 8 or pos + record_length > end:
            break
        result[kind] = record0[pos + 8:pos + record_length]
        pos += record_length
    return result


def _extract_mobi(mobi_path: Path, work_dir: Path, max_chars: int) -> dict:
    data = read_file_bounded(mobi_path)
    _, offsets = _palm_record_offsets(data)
    record0 = _mobi_record(data, offsets, 0)
    _mobi_drm_check(record0)
    compression, text_length, text_records, _record_size = struct.unpack(">HxxIHH", record0[:12])
    if compression not in (1, 2):
        raise AudiobookError(f"unsupported MOBI compression: {compression}")
    if text_length > MAX_MOBI_TEXT_BYTES:
        raise AudiobookError(f"MOBI text exceeds the {MAX_MOBI_TEXT_BYTES}-byte limit")
    if text_records < 1 or text_records >= len(offsets):
        raise AudiobookError("invalid MOBI: no text records")
    decoded = bytearray()
    for index in range(1, text_records + 1):
        record = _mobi_record(data, offsets, index)
        if compression == 1:
            if len(decoded) + len(record) > MAX_MOBI_TEXT_BYTES:
                raise AudiobookError(
                    f"MOBI text exceeds the {MAX_MOBI_TEXT_BYTES}-byte limit")
            decoded.extend(record)
        else:
            decoded.extend(_palmdoc_decompress(
                record, max_bytes=MAX_MOBI_TEXT_BYTES - len(decoded)))
    if text_length and text_length > len(decoded):
        raise AudiobookError("invalid MOBI: declared text length exceeds decoded records")
    text_bytes = bytes(decoded[:text_length] if text_length else decoded)
    encoding = "utf-8"
    mobi_header_length = struct.unpack(">I", record0[20:24])[0]
    if len(record0) >= 32:
        encoding = "cp1252" if struct.unpack(">I", record0[28:32])[0] == 1252 else "utf-8"
    text, heading = _html_text(text_bytes.decode(encoding, errors="replace").encode("utf-8"))
    if not text:
        raise AudiobookError("MOBI contains no narratable text")
    exth = _mobi_exth(record0, mobi_header_length)
    title = exth.get(121, exth.get(503, b"")).decode("utf-8", errors="replace").strip()
    author = exth.get(100, b"").decode("utf-8", errors="replace").strip()
    if not title:
        # Full name is relative to record zero in the MOBI header.
        full_name_offset, full_name_length = struct.unpack(">II", record0[84:92])
        if 0 < full_name_offset < len(record0):
            title = record0[full_name_offset:full_name_offset + full_name_length].decode(
                encoding, errors="replace").strip("\x00 ")
    title = title or mobi_path.stem
    chapters = []
    budget = {"chars": 0, "chapters": 0}
    for part, chunk in enumerate(_split_long_text(text, max_chars, budget=budget), 1):
        chapters.append({"title": heading or title if part == 1 else f"{title} (part {part})",
                         "text": chunk})
    cover = None
    cover_record = exth.get(201)
    if cover_record and len(cover_record) >= 4:
        index = struct.unpack(">I", cover_record[:4])[0]
        if 0 < index < len(offsets):
            image = _mobi_record(data, offsets, index)
            # Some writers prefix image records with a four-byte length.
            for candidate in (image, image[4:]):
                if candidate.startswith((b"\xff\xd8\xff", b"\x89PNG", b"GIF8")):
                    image = candidate
                    break
            suffix = ".jpg" if image.startswith(b"\xff\xd8\xff") else (
                ".png" if image.startswith(b"\x89PNG") else ".gif")
            cover = work_dir / f"cover{suffix}"
            atomic_write_bytes(cover, image)
    return {"title": title, "author": author, "language": "en",
            "chapters": chapters, "cover": cover}


def _tool(name: str, env_name: str | None = None) -> str | None:
    return (os.environ.get(env_name or f"AUDIOBOOK_{name.upper().replace('-', '_')}")
            or shutil.which(name))


def _run_tool(args: list[str], timeout: float = 300) -> subprocess.CompletedProcess:
    """Run a book tool with bounded captured output and a finite hard timeout."""
    if isinstance(timeout, bool):
        raise AudiobookError("book tool timeout must be a finite positive number")
    try:
        timeout_seconds = float(timeout)
    except (TypeError, ValueError) as e:
        raise AudiobookError("book tool timeout must be a finite positive number") from e
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise AudiobookError("book tool timeout must be a finite positive number")
    try:
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        raise AudiobookError(f"book tool failed: {args[0]}: {e}") from e
    buffers = {proc.stdout: bytearray(), proc.stderr: bytearray()}
    active = set(buffers)
    selector = selectors.DefaultSelector()
    for stream in active:
        selector.register(stream, selectors.EVENT_READ)
    deadline = time.monotonic() + timeout_seconds

    def stop_process():
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    try:
        while active:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(args, timeout_seconds)
            events = selector.select(remaining)
            if not events:
                raise subprocess.TimeoutExpired(args, timeout_seconds)
            for key, _ in events:
                stream = key.fileobj
                chunk = os.read(stream.fileno(), 65536)
                if chunk:
                    buffer = buffers[stream]
                    if len(buffer) + len(chunk) > MAX_TOOL_OUTPUT_BYTES:
                        raise AudiobookError("book tool output exceeds the capture limit")
                    buffer.extend(chunk)
                else:
                    selector.unregister(stream)
                    active.remove(stream)
        returncode = proc.wait(timeout=max(0, deadline - time.monotonic()))
        return subprocess.CompletedProcess(
            args, returncode, bytes(buffers[proc.stdout]), bytes(buffers[proc.stderr]))
    except subprocess.TimeoutExpired as e:
        stop_process()
        raise AudiobookError(f"book tool failed: {args[0]}: {e}") from e
    except AudiobookError:
        stop_process()
        raise
    except OSError as e:
        stop_process()
        raise AudiobookError(f"book tool failed: {args[0]}: {e}") from e
    finally:
        selector.close()
        for stream in (proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                stream.close()


def _pdf_reader(path: Path):
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    try:
        return PdfReader(str(path))
    except Exception as e:
        raise AudiobookError(f"invalid or encrypted PDF: {path}: {e}") from e


def _pdf_pages_text(path: Path) -> tuple[list[str], object | None]:
    reader = _pdf_reader(path)
    if reader is not None:
        if reader.is_encrypted:
            raise AudiobookError(
                "DRM/encryption-protected PDF rejected; use an authorized DRM-free copy")
        if len(reader.pages) > MAX_PDF_PAGES:
            raise AudiobookError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit")
        pages = []
        total_chars = 0
        for page in reader.pages:
            try:
                page_text = page.extract_text() or ""
            except Exception:
                page_text = ""
            total_chars += len(page_text)
            if total_chars > MAX_BOOK_TEXT_CHARS:
                raise AudiobookError(
                    f"PDF exceeds the {MAX_BOOK_TEXT_CHARS}-character text limit")
            pages.append(page_text)
        return pages, reader
    pdftotext = _tool("pdftotext")
    if not pdftotext:
        raise AudiobookError(
            "PDF text extraction needs pypdf or pdftotext; install one on the audio worker")
    result = _run_tool([pdftotext, "-layout", str(path), "-"])
    if result.returncode != 0:
        raise AudiobookError("PDF text extraction failed; the file may be encrypted or invalid: "
                             + result.stderr.decode("utf-8", errors="replace")[-500:])
    text = result.stdout.decode("utf-8", errors="replace")
    if len(text) > MAX_BOOK_TEXT_CHARS:
        raise AudiobookError(f"PDF exceeds the {MAX_BOOK_TEXT_CHARS}-character text limit")
    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()  # pdftotext commonly terminates the final page with \f
    if len(pages) > MAX_PDF_PAGES:
        raise AudiobookError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit")
    return pages, None


def _ocr_image(image_path: Path, language: str = "eng") -> str:
    tesseract = _tool("tesseract")
    if not tesseract:
        raise AudiobookError("scanned PDF OCR needs the local tesseract executable")
    result = _run_tool([tesseract, str(image_path), "stdout", "-l", language])
    if result.returncode != 0:
        raise AudiobookError("OCR failed: "
                             + result.stderr.decode("utf-8", errors="replace")[-500:])
    text = result.stdout.decode("utf-8", errors="replace")
    if len(text) > MAX_BOOK_TEXT_CHARS:
        raise AudiobookError(f"OCR exceeds the {MAX_BOOK_TEXT_CHARS}-character limit")
    return text


def _pdf_page_needs_ocr(text: str) -> bool:
    """Only image-only/empty pages need OCR; short title pages do not."""
    return not any(ch.isalnum() for ch in (text or ""))


def _pdf_page_has_image_resources(page) -> bool:
    """Distinguish a blank page from an image-only page when pypdf cannot decode images."""
    try:
        if len(page.images):
            return True
    except Exception:
        pass
    try:
        resources = page.get("/Resources") or {}
        return bool(resources.get("/XObject"))
    except Exception:
        return False


def _ocr_pdf(path: Path, reader, work_dir: Path, pages: list[str]) -> list[str]:
    """OCR image-only pages, retaining text from mixed-PDF title and blank pages."""
    ocr_pages = [i for i, text in enumerate(pages) if _pdf_page_needs_ocr(text)]
    if reader is not None:
        # A whitespace-only page without images is intentionally blank, not scanned.
        ocr_pages = [i for i in ocr_pages
                     if _pdf_page_has_image_resources(reader.pages[i])]
    if not ocr_pages:
        return pages
    if not _tool("tesseract"):
        raise AudiobookError(
            "PDF contains scanned pages but tesseract is not installed; install it or supply a text PDF")
    scratch = Path(tempfile.mkdtemp(prefix=".ocr-", dir=work_dir))
    total_chars = sum(len(page) for page in pages)

    def add_ocr(page_index: int, text: str):
        nonlocal total_chars
        total_chars += len(text)
        if total_chars > MAX_BOOK_TEXT_CHARS:
            raise AudiobookError(
                f"PDF/OCR exceeds the {MAX_BOOK_TEXT_CHARS}-character text limit")
        pages[page_index] = (pages[page_index] + "\n" + text).strip()

    try:
        for page_index in ocr_pages:
            images = []
            if reader is not None:
                try:
                    images = list(reader.pages[page_index].images)
                except Exception:
                    images = []
            if len(images) > 20:
                raise AudiobookError("PDF page contains too many images for OCR")
            if images:
                # Decode every image before OCR so a single unsupported image
                # can fall back to rendering the whole page without duplicating
                # text from earlier images. Resource-limit errors remain fatal.
                image_paths = []
                try:
                    for image_index, image in enumerate(images):
                        image_path = scratch / f"page-{page_index + 1}-{image_index}.img"
                        image_data = image.data
                        if len(image_data) > MAX_EPUB_MEMBER_BYTES:
                            raise AudiobookError("PDF OCR image exceeds the size limit")
                        image_path.write_bytes(image_data)
                        image_paths.append(image_path)
                except AudiobookError:
                    raise
                except Exception:
                    image_paths = []
                if image_paths:
                    for image_path in image_paths:
                        add_ocr(page_index, _ocr_image(image_path))
                    continue
            # Fallback for PDFs whose images pypdf cannot decode directly.
            pdftoppm = _tool("pdftoppm")
            if not pdftoppm:
                raise AudiobookError(
                    "scanned PDF OCR needs pypdf image extraction or pdftoppm")
            prefix = scratch / f"page-{page_index + 1}"
            result = _run_tool([pdftoppm, "-f", str(page_index + 1),
                                "-l", str(page_index + 1), "-singlefile", "-png",
                                str(path), str(prefix)])
            image_path = prefix.with_suffix(".png")
            if result.returncode != 0 or not image_path.is_file():
                raise AudiobookError("pdftoppm could not render a scanned PDF page")
            add_ocr(page_index, _ocr_image(image_path))
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    return pages


def _extract_pdf(pdf_path: Path, work_dir: Path, max_chars: int,
                 ocr: bool = True) -> dict:
    pages, reader = _pdf_pages_text(pdf_path)
    if ocr and any(_pdf_page_needs_ocr(page) for page in pages):
        pages = _ocr_pdf(pdf_path, reader, work_dir, pages)
    chapters = []
    budget = {"chars": 0, "chapters": 0}
    for page_number, page in enumerate(pages, 1):
        text = _normalise_text(page)
        if not text:
            continue
        for part, chunk in enumerate(_split_long_text(text, max_chars, budget=budget), 1):
            title = f"Page {page_number}" if part == 1 else f"Page {page_number} (part {part})"
            chapters.append({"title": title, "text": chunk})
    if not chapters:
        raise AudiobookError("PDF contains no narratable text (tried text extraction"
                             + (" and OCR" if ocr else "") + ")")
    return {"title": pdf_path.stem, "author": "", "language": "en",
            "chapters": chapters, "cover": None}


def _folder_epub(folder: Path) -> Path:
    candidates = sorted(p for p in folder.rglob("*.epub") if p.is_file()
                        and not any(part.startswith(".") for part in p.relative_to(folder).parts))
    if not candidates:
        raise AudiobookError(f"book folder contains no EPUB: {folder}")
    if len(candidates) > 1:
        raise AudiobookError(f"book folder contains multiple EPUBs; choose one: {folder}")
    return candidates[0]


def _folder_fingerprint(folder: Path) -> str:
    h = hashlib.sha256()
    files = []
    total_bytes = 0
    for path in folder.rglob("*"):
        if not path.is_file():
            continue
        files.append(path)
        if len(files) > MAX_EPUB_MEMBERS:
            raise AudiobookError("book folder contains too many files")
        total_bytes += path.stat().st_size
        if total_bytes > MAX_EPUB_TOTAL_BYTES:
            raise AudiobookError("book folder expanded content is too large")
    for path in sorted(files):
        rel = path.relative_to(folder)
        if any(part in {".git", "work", "output", "outputs"} for part in rel.parts):
            continue
        h.update(str(rel).encode("utf-8"))
        h.update(b"\0")
        h.update(bytes.fromhex(sha256_file(path)))
    return h.hexdigest()


def _folder_cover(epub_path: Path, work_dir: Path) -> Path | None:
    folder = epub_path.parent
    images = sorted(p for p in folder.iterdir() if p.is_file()
                    and p.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"))
    if not images:
        return None
    matching = [p for p in images if p.stem == epub_path.stem]
    source = (matching or images)[0]
    if source.stat().st_size > MAX_EPUB_MEMBER_BYTES:
        raise AudiobookError("book cover exceeds the image size limit")
    dest = work_dir / ("cover" + source.suffix.lower())
    atomic_write_bytes(dest, read_file_bounded(source, MAX_EPUB_MEMBER_BYTES))
    return dest


def assert_folder_confined(folder: Path, *, max_entries: int | None = MAX_EPUB_MEMBERS) -> None:
    """Reject all symlinks, including cycles, in a source/resume folder."""
    if folder.is_symlink():
        raise AudiobookError(f"unsafe symlink in book folder: {folder}")
    root = folder.resolve()
    index = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            index += 1
            if max_entries is not None and index > max_entries:
                raise AudiobookError("book folder contains too many entries")
            if path.is_symlink():
                raise AudiobookError(f"unsafe symlink in book folder: {path}")


# Backwards-compatible private name for callers of the original helper.
_assert_folder_confined = assert_folder_confined


def _source_details(source: Path) -> tuple[Path, str, str]:
    if source.is_dir():
        assert_folder_confined(source)
        epub = _folder_epub(source)
        return epub, "epub-folder", _folder_fingerprint(source)
    if not source.is_file():
        raise AudiobookError(f"book source must be a regular file or directory: {source}")
    if source.stat().st_size > MAX_BOOK_FILE_BYTES:
        raise AudiobookError(
            f"book file exceeds the {MAX_BOOK_FILE_BYTES}-byte input limit")
    suffix = source.suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise AudiobookError(
            f"unsupported book format {suffix or '(none)'}; use EPUB, MOBI, PDF, TXT, or MD")
    return source, suffix[1:], sha256_file(source)


def ingest_book(source: Path | str, work_dir: Path | str, *, voice: str = "default",
                provider: str = DEFAULT_PROVIDER, style_prompt: str = "",
                max_chars: int = DEFAULT_MAX_CHARS, ocr: bool = True,
                cover: Path | str | None = None,
                allow_work_root: Path | str | None = None) -> dict:
    """Extract a book into ordered chapter text files and a resumable manifest.

    Existing manifests are reused only when source fingerprint and all narration
    settings match.  This makes a crash/restart safe without silently mixing two
    versions of a book or changing its voice/style mid-render.
    """
    source = Path(source).expanduser().resolve()
    work_dir = Path(work_dir).resolve()
    if not source.exists():
        raise AudiobookError(f"book source not found: {source}")
    if source.is_dir() and (work_dir == source or source in work_dir.parents):
        raise AudiobookError("audiobook work_dir must not be inside the read-only source folder")
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or not (20 <= max_chars <= 100000):
        raise AudiobookError("max_chars must be an integer in 20..100000")
    capability = provider_style_capabilities(provider)
    provider = capability.provider
    style_application_record = style_application(
        provider, style_prompt, capability=capability)

    # Check the collection boundary before creating any work directory.  A
    # pipeline job root may contain legacy staged source files directly; that
    # narrow exception never applies to an explicitly read-only collection.
    collection_root = source.parent.resolve()
    protected_roots = [DEFAULT_SOURCE_ROOT]
    extra_source_root = os.environ.get("AUDIOBOOK_SOURCE_ROOT", "").strip()
    if extra_source_root:
        protected_roots.append(Path(extra_source_root).expanduser())
    for protected_root in protected_roots:
        protected_root = protected_root.resolve()
        if work_dir == protected_root or protected_root in work_dir.parents:
            raise AudiobookError("audiobook work_dir must not be in the source collection")
    allow_root = Path(allow_work_root).expanduser().resolve() if allow_work_root else None
    pipeline_exception = bool(
        allow_root and collection_root == allow_root
        and (work_dir == allow_root or allow_root in work_dir.parents))
    if not pipeline_exception and (work_dir == collection_root
                                   or collection_root in work_dir.parents):
        raise AudiobookError("audiobook work_dir must not be in the source collection")

    source_file, source_kind, fingerprint = _source_details(source)
    work_dir.mkdir(parents=True, exist_ok=True)
    # A reused job directory may contain untrusted destination subdirectories.
    # Reject every symlink before creating text/audio/cover files in them.
    assert_folder_confined(work_dir, max_entries=100000)
    settings = {
        "max_chars": max_chars,
        "sample_rate": DEFAULT_SAMPLE_RATE,
        "audio_bitrate": DEFAULT_AUDIO_BITRATE,
        "ocr": bool(ocr),
    }
    existing_path = work_dir / "manifest.json"
    if existing_path.is_file():
        old = load_manifest(work_dir)
        old_provider = normalize_provider(old.get("provider") or DEFAULT_PROVIDER)
        if (old.get("source_sha256") == fingerprint
                and old.get("voice") == voice
                and old_provider == provider
                and old.get("style_prompt", "") == style_prompt
                and old.get("settings") == settings):
            # Migrate the pre-provider manifest in place.  Its old prompt files
            # may contain style text, but narration_request() never reads those
            # legacy files and always builds input from the source text instead.
            if (old.get("provider") != provider
                    or old.get("schema_version") != _SCHEMA_VERSION
                    or "style_application" not in old):
                migrated = dict(old)
                migrated.update({
                    "schema_version": _SCHEMA_VERSION,
                    "provider": provider,
                    "style_application": style_application_record,
                })
                return save_manifest(work_dir, migrated)
            return old
        raise AudiobookError(
            "existing manifest belongs to a different source or narration settings; "
            "use a new work directory for a new render")

    if source_kind == "epub" or source_kind == "epub-folder":
        extracted = _extract_epub(source_file, work_dir, max_chars)
    elif source_kind == "mobi":
        extracted = _extract_mobi(source_file, work_dir, max_chars)
    elif source_kind == "pdf":
        extracted = _extract_pdf(source_file, work_dir, max_chars, ocr=ocr)
    else:
        raw = read_file_bounded(source_file)
        if b"\x00" in raw:
            raise AudiobookError("text book contains NUL bytes; expected UTF-8 text")
        text = raw.decode("utf-8-sig", errors="replace")
        chunks = _split_long_text(text, max_chars, budget={"chars": 0, "chapters": 0})
        if not chunks:
            raise AudiobookError("text book contains no narratable text")
        extracted = {"title": source_file.stem, "author": "", "language": "en",
                     "chapters": [{"title": f"Chapter {i + 1}", "text": chunk}
                                  for i, chunk in enumerate(chunks)], "cover": None}

    if cover is not None:
        cover_path = Path(cover).expanduser().resolve()
        if not cover_path.is_file():
            raise AudiobookError(f"cover not found: {cover_path}")
        extracted["cover"] = work_dir / ("cover" + cover_path.suffix.lower())
        if extracted["cover"] == cover_path:
            raise AudiobookError("cover destination must not overwrite the source cover")
        atomic_write_bytes(extracted["cover"], cover_path.read_bytes())
    elif source_kind == "epub-folder" and extracted.get("cover") is None:
        extracted["cover"] = _folder_cover(source_file, work_dir)

    title = str(extracted.get("title") or source_file.stem)
    chapters = []
    for index, chapter in enumerate(extracted["chapters"], 1):
        chapter_id = f"chapter_{index:04d}"
        text = _normalise_text(chapter["text"])
        if not text:
            continue
        text_rel = Path("text") / f"{chapter_id}.txt"
        prompt_rel = Path("prompts") / f"{chapter_id}.txt"
        atomic_write_text(work_dir / text_rel, text + "\n")
        narration = narration_plan(
            text, style_prompt, provider, capability=capability)["text"]
        atomic_write_text(work_dir / prompt_rel, narration + "\n")
        chapters.append({
            "id": chapter_id,
            "title": str(chapter.get("title") or f"Chapter {index}"),
            "text_file": text_rel.as_posix(),
            "prompt_file": prompt_rel.as_posix(),
            "text_sha256": sha256_bytes((text + "\n").encode("utf-8")),
            "text_chars": len(text),
            "status": "pending",
            "audio": None,
            "duration_s": None,
            "attempts": 0,
        })
    if not chapters:
        raise AudiobookError("book contains no narratable chapters")
    cover_path = extracted.get("cover")
    manifest = {
        "schema_version": _SCHEMA_VERSION,
        "source": str(source),
        "source_file": str(source_file),
        "source_kind": source_kind,
        "source_sha256": fingerprint,
        "title": title,
        "author": str(extracted.get("author") or ""),
        "language": str(extracted.get("language") or "en"),
        "voice": voice,
        "provider": provider,
        "style_prompt": style_prompt,
        "style_application": style_application_record,
        "settings": settings,
        "cover": str(cover_path) if cover_path else None,
        "chapters": chapters,
        "output": {"path": None, "status": "pending"},
        "created_at": utc_now(),
        "updated_at": utc_now(),
    }
    return save_manifest(work_dir, manifest)


def narration_text_path(work_dir: Path, chapter: dict) -> Path:
    """Resolve a manifest text path without allowing absolute/parent escapes."""
    root = Path(work_dir).resolve()
    raw = chapter.get("text_file") if isinstance(chapter, dict) else None
    if not isinstance(raw, str) or not raw or "\\" in raw:
        raise AudiobookError("invalid chapter text_file in audiobook manifest")
    relative = PurePosixPath(raw)
    if relative.is_absolute() or ".." in relative.parts:
        raise AudiobookError("chapter text_file escapes the audiobook work directory")
    path = (root / Path(*relative.parts)).resolve()
    if path == root or root not in path.parents:
        raise AudiobookError("chapter text_file escapes the audiobook work directory")
    return path


def narration_request(work_dir: Path, manifest: dict, chapter: dict) -> dict:
    """Return source text plus any separately supported native style field.

    Old schema-1 prompt files may contain style text.  They are deliberately
    not read here: XTTS-v2 must always use ``text_file`` alone, and native style
    is represented by ``style_prompt``/``style_parameter`` instead.
    """
    provider = str(manifest.get("provider") or DEFAULT_PROVIDER)
    style = str(manifest.get("style_prompt") or "")
    text = narration_text_path(work_dir, chapter).read_text(encoding="utf-8").strip()
    return narration_plan(text, style, provider)


def narration_prompt(work_dir: Path, manifest: dict, chapter: dict) -> str:
    """Return only the source-text portion of the provider narration request."""
    return narration_request(work_dir, manifest, chapter)["text"]


def chapter_audio_path(work_dir: Path, chapter: dict) -> Path:
    chapter_id = chapter.get("id") if isinstance(chapter, dict) else None
    if not isinstance(chapter_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", chapter_id):
        raise AudiobookError("invalid chapter id in audiobook manifest")
    return Path(work_dir) / "audio" / f"{chapter_id}.wav"


def ffmpeg_concat_path(path: Path | str) -> str:
    # ffmpeg concat demuxer single-quote escaping.
    return str(path).replace("'", "'\\''")


def write_concat_file(work_dir: Path, manifest: dict,
                      path_transform: Callable[[Path], str] | None = None) -> Path:
    lines = []
    for chapter in manifest["chapters"]:
        audio = chapter_audio_path(work_dir, chapter)
        if not audio.is_file():
            raise AudiobookError(f"chapter audio missing: {audio}")
        displayed = path_transform(audio) if path_transform else str(audio)
        lines.append(f"file '{ffmpeg_concat_path(displayed)}'")
    path = Path(work_dir) / "chapters.concat.txt"
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


def _ffmeta_escape(value: object) -> str:
    # FFmetadata parsers treat CR/LF as record separators.  Metadata is
    # book-controlled input, so remove all control characters rather than
    # allowing a title/author to inject chapters or arbitrary tags.
    text = "".join(" " if ord(char) < 32 or ord(char) == 127 else char
                   for char in str(value or ""))
    return (text.replace("\\", "\\\\")
            .replace("=", "\\=").replace(";", "\\;").replace("#", "\\#"))


def write_ffmetadata(work_dir: Path, manifest: dict,
                     durations: Iterable[float] | None = None) -> Path:
    """Write global M4B metadata and one chapter marker per narrated unit."""
    durations = list(durations) if durations is not None else [
        float(chapter.get("duration_s") or 0) for chapter in manifest["chapters"]]
    if len(durations) != len(manifest["chapters"]):
        raise AudiobookError("chapter duration count does not match manifest")
    if any(not isinstance(d, (int, float)) or d <= 0 for d in durations):
        raise AudiobookError("every chapter needs a positive duration")
    lines = [";FFMETADATA1",
             f"title={_ffmeta_escape(manifest.get('title'))}",
             f"artist={_ffmeta_escape(manifest.get('author'))}",
             f"album={_ffmeta_escape(manifest.get('title'))}",
             "genre=Audiobook"]
    start_ms = 0
    for chapter, duration in zip(manifest["chapters"], durations):
        end_ms = start_ms + max(1, int(round(float(duration) * 1000)))
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={start_ms}",
                  f"END={end_ms}", f"title={_ffmeta_escape(chapter.get('title'))}"]
        start_ms = end_ms
    path = Path(work_dir) / "chapters.ffmeta"
    atomic_write_text(path, "\n".join(lines) + "\n")
    return path


def manifest_settings_match(manifest: dict, *, voice: str, style_prompt: str,
                            max_chars: int, ocr: bool,
                            provider: str = DEFAULT_PROVIDER) -> bool:
    return (manifest.get("voice") == voice
            and normalize_provider(manifest.get("provider") or DEFAULT_PROVIDER)
            == normalize_provider(provider)
            and manifest.get("style_prompt", "") == style_prompt
            and manifest.get("settings", {}).get("max_chars") == max_chars
            and bool(manifest.get("settings", {}).get("ocr")) == bool(ocr))
