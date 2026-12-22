"""Short, laptop-local voice/style previews and deterministic WAV QC.

The preview workflow deliberately has no full-book render path.  A renderer is
injected by the laptop worker; the command renderer executes an operator-provided
local command without a shell.  XTTS-v2 never receives requested style text: its
provider plan has no style field, and style application remains false unless a
native-style renderer explicitly confirms a supported capability.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import wave
from pathlib import Path
from typing import Protocol

import audiobooks as ab


PREVIEW_SCHEMA_VERSION = 1
MAX_PREVIEW_CHARS = 280
DEFAULT_PREVIEW_TEXT = "This is a short narration preview for voice and style review."
DEFAULT_PREVIEW_ROOT = Path("/home/chuck/workspace/audiobook-previews")
MAX_PREVIEW_WAV_BYTES = 16 * 1024 * 1024
MAX_PREVIEW_MANIFEST_BYTES = 1024 * 1024
MAX_PREVIEW_FRAMES = 24000 * 300
PROTECTED_PREVIEW_ROOTS = (
    Path("/mnt/lego"), Path("/mnt/lego-media-store"), Path("/media-store"),
    Path("/publish"), Path("/home/chuck/data/media"), ab.DEFAULT_SOURCE_ROOT,
)


def assert_local_preview_root(root: Path | str) -> Path:
    """Reject NAS, public-media, and read-only book output roots."""
    resolved = Path(root).expanduser().resolve()
    protected_roots = list(PROTECTED_PREVIEW_ROOTS)
    extra_source_root = os.environ.get("AUDIOBOOK_SOURCE_ROOT", "").strip()
    if extra_source_root:
        protected_roots.append(Path(extra_source_root))
    for protected in protected_roots:
        protected = protected.expanduser().resolve()
        if resolved == protected or protected in resolved.parents:
            raise PreviewError("preview outputs must use a local root, not a NAS/source collection")
    return resolved


class PreviewError(ValueError):
    """A clean preview request, renderer, or manifest error."""


class PreviewUnavailable(RuntimeError):
    """The scaffold has no configured local preview renderer."""


class PreviewQCError(PreviewError):
    """The generated preview did not pass automated WAV QC."""


# These are proposed predefined entries, not a claim that laptop voices/models
# have been installed or reviewed.  The IDs match the existing XTTS worker's
# protected voice choices; no reference-audio upload or cloning is supported.
VOICE_CATALOG = (
    {
        "id": "default",
        "label": "Default XTTS reference",
        "provider": "xtts-v2",
        "provider_voice": "default",
        "language": "en",
        "reference_audio": None,
        "review_status": "pending",
    },
    {
        "id": "trailer",
        "label": "Trailer XTTS reference",
        "provider": "xtts-v2",
        "provider_voice": "trailer",
        "language": "en",
        "reference_audio": None,
        "review_status": "pending",
    },
)

STYLE_CATALOG = (
    {
        "id": "neutral",
        "label": "Neutral",
        "style_prompt": "",
        "review_status": "pending",
    },
    {
        "id": "warm_measured",
        "label": "Warm, measured",
        "style_prompt": "Warm, measured narration",
        "review_status": "pending",
    },
    {
        "id": "gentle",
        "label": "Gentle",
        "style_prompt": "Gentle, intimate narration",
        "review_status": "pending",
    },
)


class PreviewRenderer(Protocol):
    """Local renderer contract used by the scaffold and tests."""

    name: str

    def render(self, request: dict) -> dict | None:
        """Write request['output']; optionally return confirmed style metadata."""


def catalog(provider: str = ab.DEFAULT_PROVIDER) -> dict:
    """Return JSON-safe proposed voice/style entries and their style semantics."""
    provider = ab.normalize_provider(provider)
    capabilities = ab.provider_style_capabilities(provider)
    voices = []
    for entry in VOICE_CATALOG:
        if entry["provider"] == provider:
            voices.append({
                **entry,
                "style_capability": {
                    "supports_style_prompt": capabilities.supports_style_prompt,
                    "style_parameter": capabilities.style_parameter,
                },
            })
    styles = []
    for entry in STYLE_CATALOG:
        styles.append({
            **entry,
            "provider": provider,
            "style_application": ab.style_application(
                provider, entry["style_prompt"]),
        })
    return {
        "provider": provider,
        "catalog_status": "proposed",
        "executor": {"location": "laptop", "scaffold": True},
        "voices": voices,
        "styles": styles,
    }


def _voice(voice_id: str, provider: str) -> dict:
    for entry in VOICE_CATALOG:
        if entry["id"] == voice_id and entry["provider"] == provider:
            return dict(entry)
    raise PreviewError(f"unknown or unavailable preview voice: {voice_id!r}")


def _style(style_id: str, provider: str) -> dict:
    for entry in STYLE_CATALOG:
        if entry["id"] == style_id:
            return {**entry, "provider": provider}
    raise PreviewError(f"unknown preview style: {style_id!r}")


def _request_settings(payload: dict) -> tuple[dict, dict, str, str, str, dict]:
    if not isinstance(payload, dict):
        raise PreviewError("preview payload must be a JSON object")
    if payload.get("reference_audio"):
        raise PreviewError("reference-audio preview is outside the predefined-voice pilot")
    provider = ab.normalize_provider(payload.get("provider") or ab.DEFAULT_PROVIDER)
    voice_id = payload.get("voice_id", payload.get("voice", "default"))
    if not isinstance(voice_id, str) or not voice_id.strip():
        raise PreviewError("voice must be a predefined catalog ID")
    voice = _voice(voice_id.strip(), provider)

    style_id = payload.get("style_id", payload.get("style"))
    direct_style = payload.get("style_prompt")
    if style_id is not None and not isinstance(style_id, str):
        raise PreviewError("style must be a predefined catalog ID")
    style_id = style_id.strip() if isinstance(style_id, str) else ""
    if style_id:
        style = _style(style_id, provider)
        if direct_style is not None and direct_style != style["style_prompt"]:
            raise PreviewError("style_prompt must match the selected catalog style")
    elif direct_style is not None:
        # Compatibility for callers that already have style text.  It is
        # explicitly unreviewed and remains subject to provider capabilities.
        style = {
            "id": "custom",
            "label": "Custom style text",
            "style_prompt": direct_style,
            "provider": provider,
            "review_status": "unreviewed",
        }
        ab.style_application(provider, direct_style)  # validate before rendering
    else:
        style = _style("neutral", provider)
    style_prompt = style["style_prompt"]

    text = payload.get("text", DEFAULT_PREVIEW_TEXT)
    if (not isinstance(text, str) or not text.strip() or len(text) > MAX_PREVIEW_CHARS
            or "\x00" in text):
        raise PreviewError(
            f"preview text must be non-empty text of at most {MAX_PREVIEW_CHARS} characters")
    text = text.strip()
    language = payload.get("language") or voice["language"]
    if not isinstance(language, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", language):
        raise PreviewError("language must be a short language/code identifier")
    plan = ab.narration_plan(text, style_prompt, provider)
    return provider, voice, style, text, language, plan


def preview_manifest_path(work_dir: Path | str) -> Path:
    return Path(work_dir) / "manifest.json"


def save_preview_manifest(work_dir: Path | str, manifest: dict) -> dict:
    manifest = dict(manifest)
    manifest["updated_at"] = ab.utc_now()
    ab.atomic_write_text(
        preview_manifest_path(work_dir),
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return manifest


def load_preview_manifest(work_dir: Path | str) -> dict:
    path = preview_manifest_path(work_dir)
    try:
        raw = ab.read_file_bounded(path, MAX_PREVIEW_MANIFEST_BYTES)
        manifest = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ab.AudiobookError) as e:
        raise PreviewError(f"preview manifest is missing or unreadable: {path}") from e
    if not isinstance(manifest, dict) or manifest.get("kind") != "voice_style_preview":
        raise PreviewError(f"invalid preview manifest: {path}")
    return manifest


def qc_preview_audio(path: Path | str) -> dict:
    """Inspect a bounded mono 24 kHz PCM WAV without claiming listening quality."""
    path = Path(path)
    size = path.stat().st_size if path.is_file() else 0
    result = {
        "status": "fail",
        "format": "wav",
        "checks": {},
        "size_bytes": size,
        "sha256": None,
    }
    if not path.is_file():
        result["error"] = "preview WAV is missing"
        return result
    if size > MAX_PREVIEW_WAV_BYTES:
        result["error"] = "preview WAV exceeds the size limit"
        return result
    try:
        result["sha256"] = ab.sha256_file(path)
        with wave.open(str(path), "rb") as audio:
            channels = audio.getnchannels()
            sample_width = audio.getsampwidth()
            sample_rate = audio.getframerate()
            frame_count = audio.getnframes()
            if channels <= 0 or sample_width <= 0 or sample_rate <= 0:
                raise wave.Error("invalid WAV stream parameters")
            if frame_count > MAX_PREVIEW_FRAMES:
                raise wave.Error("preview WAV exceeds the frame limit")
            expected_bytes = frame_count * channels * sample_width
            if expected_bytes > size:
                raise wave.Error("preview WAV is truncated")
            frames = audio.readframes(frame_count)
            if len(frames) != expected_bytes:
                raise wave.Error("preview WAV data is truncated")
        duration = frame_count / sample_rate
        result.update({
            "channels": channels,
            "sample_width_bytes": sample_width,
            "sample_rate": sample_rate,
            "frames": frame_count,
            "duration_s": round(duration, 3),
            "checks": {
                "positive_duration": duration > 0,
                "mono": channels == 1,
                "sample_rate_24000": sample_rate == ab.DEFAULT_SAMPLE_RATE,
                "pcm_16_bit": sample_width == 2,
                "non_silent": any(frames),
            },
        })
        result["status"] = "pass" if all(result["checks"].values()) else "fail"
    except (OSError, EOFError, ValueError, wave.Error) as e:
        result["error"] = str(e)
    return result


class CommandPreviewRenderer:
    """Execute a local command template without a shell or network client.

    ``AUDIOBOOK_LAPTOP_PREVIEW_COMMAND`` is an operator-controlled argument
    template.  ``{text}``, ``{voice}``, ``{language}``, ``{out}``, and native
    style placeholders are substituted as individual arguments.  For XTTS-v2
    the style placeholders are empty because the provider plan has no style.
    """

    name = "local-command"

    def __init__(self, template: str, timeout: float = 120):
        if not isinstance(template, str) or not template.strip():
            raise PreviewError("preview renderer command must be non-empty")
        if "{out}" not in template:
            raise PreviewError("preview renderer command must contain {out}")
        if not 0 < timeout <= 300:
            raise PreviewError("preview renderer timeout must be in 0..300 seconds")
        self.template = template.strip()
        self.timeout = float(timeout)
        try:
            self.base_args = shlex.split(self.template)
        except ValueError as e:
            raise PreviewError(f"invalid preview renderer command: {e}") from e
        if not self.base_args:
            raise PreviewError("preview renderer command must not be empty")

    @classmethod
    def from_environment(cls, environ: dict[str, str] | None = None):
        environ = os.environ if environ is None else environ
        template = environ.get("AUDIOBOOK_LAPTOP_PREVIEW_COMMAND", "").strip()
        if not template:
            return None
        try:
            timeout = float(environ.get("AUDIOBOOK_PREVIEW_TIMEOUT_S", "120"))
        except ValueError as e:
            raise PreviewError("AUDIOBOOK_PREVIEW_TIMEOUT_S must be numeric") from e
        return cls(template, timeout)

    def render(self, request: dict) -> dict:
        plan = request["plan"]
        output = Path(request["output"])
        values = {
            "text": plan["text"],
            "voice": request["voice"],
            "language": request["language"],
            "out": str(output),
            "provider": plan["provider"],
            "style_prompt": plan.get("style_prompt") or "",
            "style_parameter": plan.get("style_parameter") or "",
        }
        try:
            args = [arg.format(**values) for arg in self.base_args]
        except (KeyError, ValueError) as e:
            raise PreviewError(f"invalid preview renderer placeholder: {e}") from e
        try:
            completed = ab._run_tool(args, timeout=self.timeout)
        except (OSError, ab.AudiobookError) as e:
            raise PreviewError(f"local preview renderer failed: {e}") from e
        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", errors="replace")[-500:]
            raise PreviewError(
                f"local preview renderer exited {completed.returncode}: {detail}")
        if not output.is_file() or output.stat().st_size == 0:
            raise PreviewError("local preview renderer did not create a non-empty output")
        # A command cannot prove that a native style effect was applied.  An
        # adapter may return explicit confirmation; XTTS-v2 can never do so.
        return {}


def create_preview(payload: dict, work_dir: Path | str,
                   renderer: PreviewRenderer | None) -> dict:
    """Render one short preview, serialize its manifest, and gate output on QC."""
    if renderer is None:
        raise PreviewUnavailable(
            "no laptop preview renderer is configured; deploy a local provider adapter")
    provider, voice, style, text, language, plan = _request_settings(payload)
    work_dir = assert_local_preview_root(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    partial = ab.secure_temp_path(work_dir, ".preview-", ".partial.wav")
    final = work_dir / "preview.wav"
    renderer_name = getattr(renderer, "name", "injected")
    manifest = {
        "schema_version": PREVIEW_SCHEMA_VERSION,
        "kind": "voice_style_preview",
        "id": work_dir.name,
        "manifest_path": str(preview_manifest_path(work_dir)),
        "provider": provider,
        "executor": {
            "location": "laptop",
            "scaffold": True,
            "renderer": renderer_name,
        },
        "voice": voice,
        "style": {
            "id": style["id"],
            "label": style["label"],
            "requested": style["style_prompt"],
            "review_status": style["review_status"],
        },
        "style_prompt": style["style_prompt"],
        "style_application": plan["style_application"],
        "language": language,
        "text": text,
        "text_sha256": ab.sha256_bytes(text.encode("utf-8")),
        "provider_input": {
            "text": plan["text"],
            "style_prompt": plan.get("style_prompt"),
            "style_parameter": plan.get("style_parameter"),
            "narration_input": plan["narration_input"],
        },
        "execution": {
            "tts_attempted": False,
            "tts_executed": False,
            "style_applied": False,
            "renderer": renderer_name,
        },
        "output": {"path": None, "status": "pending", "format": "wav"},
        "qc": {"status": "pending", "checks": {}},
        "review": {
            "listening_status": "pending",
            "note": "Automated WAV checks do not establish narration quality.",
        },
        "created_at": ab.utc_now(),
        "updated_at": ab.utc_now(),
    }
    request = {
        "plan": plan,
        "voice": voice["provider_voice"],
        "language": language,
        "output": partial,
    }
    manifest["execution"]["tts_attempted"] = True
    manifest = save_preview_manifest(work_dir, manifest)
    try:
        renderer_result = renderer.render(request) or {}
        if not isinstance(renderer_result, dict):
            raise PreviewError("preview renderer returned invalid metadata")
        if not partial.is_file() or partial.stat().st_size == 0:
            raise PreviewError("preview renderer did not create a non-empty output")
        manifest["execution"]["tts_executed"] = True
        qc = qc_preview_audio(partial)
        manifest["qc"] = qc
        if qc["status"] != "pass":
            raise PreviewQCError(f"preview WAV QC failed: {qc.get('error') or qc['checks']}")

        # Only an explicitly supported native renderer can confirm style use.
        # XTTS-v2 has supported=false, so even a mistaken renderer result cannot
        # turn its requested style text into an applied-style claim.
        style_applied = bool(
            renderer_result.get("style_applied")
            and plan["style_application"]["supported"])
        if style_applied:
            manifest["style_application"]["applied"] = True
            manifest["style_application"]["status"] = "applied_native_parameter"
            manifest["execution"]["style_applied"] = True
        partial.replace(final)
        manifest["output"] = {
            "path": str(final),
            "status": "done",
            "format": "wav",
            "duration_s": qc["duration_s"],
            "size_bytes": qc["size_bytes"],
            "sha256": qc["sha256"],
        }
        return save_preview_manifest(work_dir, manifest)
    except Exception as e:
        manifest["execution"]["error"] = str(e)
        manifest["output"]["status"] = "error"
        manifest = save_preview_manifest(work_dir, manifest)
        partial.unlink(missing_ok=True)
        # A failed replacement must not delete a previous good preview.
        if isinstance(e, PreviewError):
            raise
        raise PreviewError(f"preview generation failed: {e}") from e
