"""Media pipeline API — GPU-host orchestrator for the remote media-mcp server.

Flows (each returns a job_id; poll GET /jobs/{id}):
  POST /storyboard   brief -> shot list (primary LLM, no GPU)
  POST /images       text -> image (Qwen-Image-2512 GGUF + Lightning LoRA)
  POST /images/edit  image+text -> image (Qwen-Image-Edit-2511)
  POST /shots        keyframe+text -> video clip (LTXV 2B I2V)
  POST /tts          text -> speech (XTTS-v2; voice = trailer | default | a
                      library name from GET /voices | a reference wav path,
                      or explicit reference_audio)
  POST /audiobook    book (JSON source or multipart upload) -> chaptered M4B
  POST /music        prompt+lyrics -> song (ACE-Step 1.5)
  POST /sfx          video -> synced SFX bed (MMAudio)
  POST /upscale      video -> 1080p (A2=Ultrasharp fast | B=SeedVR2 quality)
  POST /polish       video -> RTX finish (frame-rate mult + Video SuperRes;
                      NVIDIA VFX nodes — seconds, adds interpolated smoothness)
  POST /montage_image  N still images -> grid PNG (T1: comic panel QC / review)
  POST /upscale_image  single image -> upscaled (T2: SeedVR2/4xUltrasharp stills)
  POST /separate_stems  audio -> vocal/instrumental stems (T3: demucs)
  POST /assemble     shots+audio -> final mp4 (ffmpeg, CPU; object shots,
                      timestamped sfx list, vo_start, loudnorm — backward compatible)
  POST /trim         cut a clip to a time range (ffmpeg, CPU)
  POST /freeze       still image or video frame -> static N-second clip (ffmpeg, CPU)
  POST /caption      burn text into a clip (ffmpeg drawtext, CPU)
  GET  /jobs         list jobs, newest first (sync): durable jobs.jsonl ledger
                      (finished jobs, survives restarts) merged with the live
                      in-memory registry (in-flight + this process's outputs).
                      Filters: status, client, user, flow, since (ISO), limit
  DELETE /jobs/{id}  kill a QUEUED job (frees its FIFO slot; running -> 409;
                      terminal -> 200 no-op; alias: POST /jobs/{id}/kill)
  GET  /info         ffprobe metadata (sync, not a job)
  GET  /voices       list the TTS voice library (sync)
  POST /voices       register a TTS voice from a reference clip (job; XTTS
                      zero-shot cloning — QC + normalize + sample generation)
  DELETE /voices/{name} remove a TTS voice (sync; trailer/default protected)
  POST /upload_local bridge an arbitrary host file into media_jobs (sync, not a job)
  POST /download     ingest a URL into media_jobs (sync, not a job)
  POST /upload       client file upload, multipart (sync, not a job; no auth on
                      matrix — public auth is Caddy-layer only, see auth_todo.md)
  POST /dl_token     mint an HMAC-signed pull URL for a media_jobs file (sync)
  GET  /dl/<token>   signed file download (sync; the token IS the credential)

GPU serialization: a bounded FIFO job queue (MAX_CONCURRENT_JOBS, default 1) +
fixed worker pool. Waiting depth is bounded by MAX_QUEUE_DEPTH (default 5); once
running+waiting reaches MAX_CONCURRENT_JOBS + MAX_QUEUE_DEPTH, new jobs are
rejected with HTTP 503 + a retry_after back-off hint (FIFO, no priority). GPU
flows additionally serialize on a single thread lock.
"""
import asyncio
import base64
import faulthandler
import hashlib
import hmac
import json
import logging
import math
import re
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Request
from fastapi.responses import FileResponse, JSONResponse, Response
import uvicorn

import workflows as wf
import comfy_client as cc
import audiobooks as ab
import continuity as continuity
import continuity_runner as continuity_runner
import continuity_matrix as continuity_matrix
import motion_qc as motion_qc_lib

RUN_DIR = Path("/home/chuck/data/comfyui/run")
JOB_DIR = RUN_DIR / "media_jobs"
JOB_DIR_CONTAINER = "/comfy/mnt/media_jobs"  # same dir, container path
COMFY_INPUT = Path("/home/chuck/data/comfyui/basedir/input")
COMFY_OUTPUT = Path("/home/chuck/data/comfyui/basedir/output")
# Primary LLM settings are initialized after load_dotenv() below.
CONTAINER = "comfyui_backend"
WORKERS = "/comfy/mnt/media_workers"
WORKER_PY = {
    "tts_worker.py": "/comfy/mnt/venvs/venv-tts/bin/python",
    "acestep_worker.py": "/comfy/mnt/ACE-Step-1.5/.venv/bin/python",
    "transcribe_worker.py": "/comfy/mnt/venvs/venv-transcribe/bin/python",
    "separate_stems_worker.py": "/comfy/mnt/venvs/venv-transcribe/bin/python",
}
# Films B4: MuseTalk v1.5 lip-sync worker. The model stack (clone + venv +
# weights + static ffmpeg) lives on the host at the b4 worker area, mounted
# into the dedicated `musetalk` container at /b4 (GPU 1, device_ids ['1'] —
# the reserved card appears as cuda:0 inside the container). The orchestrator
# drives it via `docker exec` — no GPU, no new deps in the pipeline container.
MUTETALK_CONTAINER = os.environ.get("MUTETALK_CONTAINER", "musetalk")
MUTETALK_CWD = os.environ.get("MUTETALK_CWD", "/b4/MuseTalk")
MUTETALK_PY = os.environ.get("MUTETALK_PY", "/b4/venv/bin/python")
MUTETALK_FFMPEG_DIR = os.environ.get("MUTETALK_FFMPEG_DIR", "/b4/bin")
MUTETALK_UNET = os.environ.get("MUTETALK_UNET", "./models/musetalkV15/unet.pth")
MUTETALK_UNET_CFG = os.environ.get("MUTETALK_UNET_CFG", "./models/musetalkV15/musetalk.json")
MUTETALK_TIMEOUT_S = float(os.environ.get("MUTETALK_TIMEOUT_S", "3600"))
FFMPEG = "ffmpeg"
logger = logging.getLogger("media-pipeline")
if not logger.handlers:  # make app INFO logs visible in container logs (uvicorn
    # only configures its own loggers; without a handler, app INFO is dropped)
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(asctime)s %(name)s %(levelname)s %(message)s"))
    logger.addHandler(_h)
    logger.setLevel(logging.INFO)

app = FastAPI(title="media-pipeline")
# Ops: `docker exec media_pipeline kill -USR1 1` dumps every thread's stack to
# stderr (docker logs) — the hang/deadlock diagnostic (no ptrace in the
# container, so py-spy can't be used).
faulthandler.register(signal.SIGUSR1, all_threads=True)
GPU_LOCK = threading.Lock()  # flows run in worker threads; thread-safe lock
JOBS: dict[str, dict] = {}


# ------------------------------------------------------------------ config
# The single source of config is the .env file in the homelab dir (gitignored).
# Load it before reading any env-driven settings so the whole service honors it.
def load_dotenv(path: str | None = None) -> None:
    """Load KEY=VALUE pairs from a .env file into os.environ (no override of existing)."""
    p = Path(path or os.environ.get("MEDIA_ENV_FILE", "/home/chuck/homelab/.env"))
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


load_dotenv()  # must run before MAX_CONCURRENT_JOBS is read below

# The primary LLM is Basalt's matrix-main daily. Basalt expects the served
# model ID (nemochonk-95b-mxfp4); matrix-main is the Thor/LiteLLM alias.
VLLM = os.environ.get(
    "MEDIA_PRIMARY_URL", "http://127.0.0.1:8000/v1/chat/completions")
VLLM_MODEL = os.environ.get(
    "MEDIA_PRIMARY_MODEL", "nemochonk-95b-mxfp4")
VLLM_API_KEY = (os.environ.get("MEDIA_PRIMARY_API_KEY")
                or os.environ.get("BASALT_API_KEY", ""))

# projects reads MEDIA_PROJECTS_ROOT / MEDIA_NAS_ROOT at import time, so it
# must be imported AFTER load_dotenv() (same reason as metering below).
import projects  # noqa: E402

# Metering is imported AFTER load_dotenv() so the MEDIA_* env vars from .env
# are visible to it (it reads config at import time).
import metering  # noqa: E402


# ------------------------------------------------------------------ LUT staging
# Bundled starting-point LUTs ship in the image at /app/luts/ (33^3 Iridas .cube).
# comfyui_backend's ffmpeg (where /assemble runs lut3d) only sees /comfy/mnt
# (= RUN_DIR) and /basedir, so we stage a copy into RUN_DIR/luts/ at startup.
# Idempotent: only copies when missing or stale (by mtime), so a user can drop
# their own .cube into RUN_DIR/luts/ and it won't be clobbered on restart.
BUNDLED_LUTS = Path("/app/luts")
STAGED_LUTS = RUN_DIR / "luts"


def stage_luts() -> list[str]:
    """Copy bundled .cube LUTs into RUN_DIR/luts/ (visible to comfyui_backend
    as /comfy/mnt/luts/<name>.cube). Returns the staged filenames."""
    staged: list[str] = []
    if not BUNDLED_LUTS.is_dir():
        return staged
    try:
        STAGED_LUTS.mkdir(parents=True, exist_ok=True)
    except OSError:
        return staged
    for cube in sorted(BUNDLED_LUTS.glob("*.cube")):
        dest = STAGED_LUTS / cube.name
        try:
            if dest.exists() and dest.stat().st_mtime >= cube.stat().st_mtime:
                continue  # fresh enough; don't clobber a user's same-named file
            dest.write_bytes(cube.read_bytes())
            staged.append(cube.name)
        except OSError as e:
            logger.warning("LUT staging failed for %s: %s", cube.name, e)
    if staged:
        logger.info("staged %d bundled LUT(s) into %s: %s",
                    len(staged), STAGED_LUTS, ", ".join(staged))
    return staged


def resolve_lut(lut: str) -> Path:
    """Resolve a /assemble lut= value to a .cube file readable by comfyui_backend.
    Accepts a bundled name ('cinematic_teal_amber'), a bare filename with .cube,
    a RUN_DIR-relative path (e.g. 'luts/x.cube' or 'media_projects/<slug>/grade.cube'),
    or an absolute path. Raises ValueError if it can't be resolved to an existing
    .cube file."""
    lut = (lut or "").strip()
    if not lut:
        raise ValueError("lut is empty")
    p = Path(lut)
    if p.is_absolute():
        if p.is_file() and p.suffix == ".cube":
            return p
        raise ValueError(f"lut not found: {p}")
    name = lut if lut.endswith(".cube") else lut + ".cube"
    for base in (STAGED_LUTS, BUNDLED_LUTS, RUN_DIR):
        c = base / name
        if c.is_file() and c.suffix == ".cube":
            return c
    # RUN_DIR-relative path with a subdir (e.g. media_projects/<slug>/grade.cube)
    c = RUN_DIR / lut
    if c.is_file() and c.suffix == ".cube":
        return c
    raise ValueError(f"lut not found (looked for '{name}' in {STAGED_LUTS}, "
                     f"{BUNDLED_LUTS}, {RUN_DIR})")

# ------------------------------------------------------------------ job queue
# Bounded FIFO queue + fixed worker pool. At most MAX_CONCURRENT_JOBS media jobs
# run at once; the rest wait with status=queued (position visible in /health).
# Waiting depth is bounded by MAX_QUEUE_DEPTH: once running+waiting reaches
# MAX_CONCURRENT_JOBS + MAX_QUEUE_DEPTH, new jobs are rejected with HTTP 503 and
# a retry_after back-off hint (FIFO, no priority).
MAX_CONCURRENT_JOBS = int(os.environ.get("MAX_CONCURRENT_JOBS", "1"))
MAX_QUEUE_DEPTH = int(os.environ.get("MAX_QUEUE_DEPTH", "5"))

# T4: ACE-Step music generation duration cap (seconds). Verified via audit
# (thor's file T4 step 1). Env-overridable so the audit can update the cap
# without a code change. Requests above this are rejected with a clean 400
# (never silently truncated — M1 lesson: loud, never silent).
MUSIC_MAX_DURATION_S = int(os.environ.get("MUSIC_MAX_DURATION_S", "240"))

# M8 client file transfer / upload cap (read AFTER load_dotenv above)
MEDIA_DL_SECRET = os.environ.get("MEDIA_DL_SECRET", "")
UPLOAD_MAX_MB = int(os.environ.get("MEDIA_UPLOAD_MAX_MB", "500"))
UPLOADS_DIR = JOB_DIR / "uploads"
AUDIOBOOK_JSON_BODY_BYTES = int(os.environ.get("AUDIOBOOK_JSON_BODY_BYTES", str(1024 * 1024)))
AUDIOBOOK_MULTIPART_OVERHEAD_BYTES = int(os.environ.get(
    "AUDIOBOOK_MULTIPART_OVERHEAD_BYTES", str(2 * 1024 * 1024)))
CONTINUITY_MAX_BODY_BYTES = 8 * 1024 * 1024
MOTION_QC_MAX_BODY_BYTES = 1024 * 1024


@app.middleware("http")
async def _limit_audiobook_and_tts_body(request: Request, call_next):
    """Spool bounded request bodies before FastAPI parses or routes them."""
    path = request.url.path
    if path == "/continuity":
        cap = CONTINUITY_MAX_BODY_BYTES
    elif path == "/motion_qc":
        cap = MOTION_QC_MAX_BODY_BYTES
    elif path not in ("/tts", "/audiobook", "/audiobook/upload"):
        return await call_next(request)
    else:
        multipart = request.headers.get("content-type", "").lower().startswith(
            "multipart/form-data")
        cap = (UPLOAD_MAX_MB * 1024 * 1024 + AUDIOBOOK_MULTIPART_OVERHEAD_BYTES
               if multipart and path != "/tts" else AUDIOBOOK_JSON_BODY_BYTES)
    raw_length = request.headers.get("content-length")
    if raw_length is not None:
        try:
            length = int(raw_length)
        except ValueError:
            return JSONResponse(status_code=400, content={"error": "invalid Content-Length"})
        if length < 0:
            return JSONResponse(status_code=400, content={"error": "invalid Content-Length"})
        if length > cap:
            return JSONResponse(status_code=413, content={"error": "request body is too large"})

    # Spool instead of joining chunks in memory.  Replaying the bounded body
    # also makes chunked requests obey exactly the same cap as Content-Length.
    buffer = tempfile.SpooledTemporaryFile(max_size=1024 * 1024)
    received = 0
    try:
        async for chunk in request.stream():
            received += len(chunk)
            if received > cap:
                return JSONResponse(status_code=413, content={"error": "request body is too large"})
            buffer.write(chunk)
        buffer.seek(0)

        async def replay_receive():
            chunk = buffer.read(65536)
            return {"type": "http.request", "body": chunk, "more_body": bool(chunk)}

        request._receive = replay_receive
        request._stream_consumed = False
        return await call_next(request)
    finally:
        buffer.close()

# Audiobook ingestion is CPU/local-tool work; narration uses the existing XTTS
# worker and therefore the same bounded job queue as /tts.  Source roots are
# explicit: never turn the LAN-only upload API into arbitrary host-file access.
AUDIOBOOK_MAX_STYLE_CHARS = ab.MAX_STYLE_CHARS
AUDIOBOOK_RESUME_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Job-dir retention: media_jobs/ accumulates one dir per job (inputs, outputs,
# intermediates) plus uploads/, so it grows without bound. A background sweeper
# deletes job dirs (and stale top-level files in uploads/) whose mtime is older
# than MEDIA_JOB_RETENTION_DAYS (default 14). `metrics/` (jobs.jsonl billing/
# audit trail) is NEVER touched, and live jobs (queued/running) are never
# touched. Sweep state is exposed on /health.
MEDIA_JOB_RETENTION_DAYS = float(os.environ.get("MEDIA_JOB_RETENTION_DAYS", "14"))
RETENTION_SWEEP_INTERVAL_S = int(os.environ.get("MEDIA_RETENTION_SWEEP_INTERVAL_S", "3600"))
BASEDIR = Path("/home/chuck/data/comfyui/basedir")  # ComfyUI input/output root

# ------------------------------------------------------------------ TTS voice library
# XTTS-v2 is zero-shot cloning: every voice is a reference clip + a manifest
# entry. The library lives under basedir (NOT media_jobs) so the 14-day
# retention sweeper never touches it. The server runs as root in its container
# and writes here directly; the TTS worker (uid 1024 in comfyui_backend) only
# reads. trailer/default are protected (seeded; trailer_ref.wav is generated
# on first use by the worker).
VOICES_DIR = BASEDIR / "models" / "tts" / "voices"
VOICES_MANIFEST = VOICES_DIR / "manifest.json"
VOICES_PROTECTED = ("trailer", "default")
VOICES_NAME_RE = re.compile(r"^[a-z0-9_]{2,32}$")
VOICES_SAMPLE_TEXT = ("In a world of endless noise, one clear voice can change "
                      "everything. This is a sample of that voice.")
VOICES_REF_MIN_S = 3.0    # below this XTTS cloning degrades
VOICES_REF_MAX_S = 15.0   # longer clips drag the timbre / pick up noise
MAX_PENDING = MAX_CONCURRENT_JOBS + MAX_QUEUE_DEPTH  # total in-flight capacity
_qlock = threading.Lock()
_qcond = threading.Condition(_qlock)
_queue: list[tuple] = []   # FIFO of (jid, flow, payload, extra)
_running: list[str] = []   # jids currently executing (start order)
_pending = 0               # reserved slots = jobs running + waiting + being-created


class QueueFull(Exception):
    """Raised when the bounded queue is at capacity."""

    def __init__(self, depth: int):
        self.depth = depth
        super().__init__(f"queue full ({depth} in flight, limit {MAX_PENDING})")


def _retry_after(ahead: int) -> int:
    """Rough back-off hint: ~60s per job ahead, floored 90s, capped 600s."""
    return max(90, min(600, ahead * 60))


def queue_full_detail(e: QueueFull) -> dict:
    ra = _retry_after(e.depth)
    return {
        "error": "queue_full",
        "message": (f"Media job queue is full ({e.depth} in flight; "
                    f"limit {MAX_PENDING}). Try again in ~{ra // 60} min."),
        "retry_after_seconds": ra,
        "queue_depth": e.depth,
        "max_pending": MAX_PENDING,
        "max_queue_depth": MAX_QUEUE_DEPTH,
    }


def reserve_slot() -> None:
    """Atomically reserve an in-flight slot; raise QueueFull if at capacity."""
    global _pending
    with _qlock:
        if _pending >= MAX_PENDING:
            raise QueueFull(_pending)
        _pending += 1


def release_slot() -> None:
    """Release a reserved in-flight slot (called when a job finishes or fails)."""
    global _pending
    with _qlock:
        _pending = max(0, _pending - 1)


@contextmanager
def job_slot():
    """Reserve an in-flight slot for a new job.

    On success the slot stays reserved until the worker releases it when the job
    finishes (done/error). If the job body raises (e.g. upload/submit failed), the
    slot is released immediately. Raises HTTP 503 with a back-off hint if the
    bounded queue is full (no job is created in that case).
    """
    try:
        reserve_slot()
    except QueueFull as e:
        raise HTTPException(503, detail=queue_full_detail(e))
    try:
        yield
    except Exception:
        release_slot()
        raise


def queue_position(jid: str) -> int | None:
    """0-based position in the waiting queue, or None if not queued."""
    with _qlock:
        for i, (j, *_r) in enumerate(_queue):
            if j == jid:
                return i
        return None


def enqueue_job(jid: str, flow: str, payload: dict, extra: dict) -> None:
    """Put a job on the FIFO queue and wake a worker (non-blocking)."""
    with _qcond:
        _queue.append((jid, flow, payload, extra))
        _qcond.notify()


def _worker_loop() -> None:
    """Pull jobs off the queue and run them (blocking). At most one per thread."""
    while True:
        with _qcond:
            while not _queue:
                _qcond.wait()
            jid, flow, payload, extra = _queue.pop(0)
            if JOBS.get(jid, {}).get("killed"):
                # M2: DELETE /jobs/{id} removed this queued job (or the tiny
                # pre-enqueue window). The killer already released the slot —
                # skip it without double-releasing.
                continue
            _running.append(jid)
        try:
            set_status(jid, "running", started=time.time())
            result = FLOW_MAP[flow](payload, jid, **extra)
            set_status(jid, "done", output=result)
        except subprocess.TimeoutExpired as e:
            set_status(jid, "timeout", error=f"timeout: {e}")
        except TimeoutError as e:
            set_status(jid, "timeout", error=f"timeout: {e}")
        except Exception as e:  # noqa: BLE001 - keep the worker alive
            set_status(jid, "error", error=f"{type(e).__name__}: {e}")
        finally:
            metering.record_job(JOBS.get(jid) or {})  # best-effort, never raises
            with _qcond:
                if jid in _running:
                    _running.remove(jid)
            release_slot()  # this job no longer counts against the bounded queue


_WORKER_THREADS = [
    threading.Thread(target=_worker_loop, name=f"jobworker-{i}", daemon=True)
    for i in range(MAX_CONCURRENT_JOBS)
]
for _t in _WORKER_THREADS:
    _t.start()


# ------------------------------------------------------------------ retention
# Background sweeper for media_jobs/ (see MEDIA_JOB_RETENTION_DAYS above).
# Age is judged by dir/file mtime (a finished job's dir mtime ~= its last
# output write). The JOBS table only covers this process's lifetime, so the
# mtime rule is the primary guard; the live-status check is a second guard
# against sweeping a job that is queued/running right now.
RETENTION_STATE = {"last_run": None, "last_deleted": 0, "last_bytes_freed": 0}


def _dir_size(p: Path) -> int:
    total = 0
    try:
        for f in p.rglob("*"):
            if f.is_file():
                total += f.stat().st_size
    except OSError:
        pass
    return total


def _retention_sweep() -> None:
    """Delete job dirs + uploaded files older than the retention window."""
    global RETENTION_STATE
    cutoff = time.time() - MEDIA_JOB_RETENTION_DAYS * 86400
    live = {j for j, st in JOBS.items() if st.get("status") in ("queued", "running")}
    deleted, freed = 0, 0
    for entry in sorted(JOB_DIR.iterdir()):
        if entry.name in ("metrics", "uploads"):
            continue  # billing/audit trail + uploads are handled separately
        if not entry.is_dir() or entry.name in live:
            continue
        try:
            mtime = entry.stat().st_mtime
            if mtime >= cutoff:
                continue
        except OSError:
            continue
        size = _dir_size(entry)
        try:
            shutil.rmtree(entry)
        except OSError as e:
            logger.warning("retention: could not remove job dir %s: %s", entry.name, e)
            continue
        deleted += 1
        freed += size
        logger.info("retention: removed job dir %s (%.1f MB, mtime %s)",
                    entry.name, size / 1e6,
                    time.strftime("%Y-%m-%d", time.gmtime(mtime)))
    if UPLOADS_DIR.is_dir():
        for f in sorted(UPLOADS_DIR.iterdir()):
            if not f.is_file():
                continue
            try:
                if f.stat().st_mtime >= cutoff:
                    continue
            except OSError:
                continue
            size = f.stat().st_size
            try:
                f.unlink()
            except OSError as e:
                logger.warning("retention: could not remove upload %s: %s", f.name, e)
                continue
            deleted += 1
            freed += size
            logger.info("retention: removed stale upload %s (%.1f MB)", f.name, size / 1e6)
    RETENTION_STATE = {"last_run": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "last_deleted": deleted, "last_bytes_freed": freed}
    if deleted:
        logger.info("retention sweep: removed %d entries, freed %.1f MB "
                    "(retention=%sd)", deleted, freed / 1e6, MEDIA_JOB_RETENTION_DAYS)


def _retention_loop() -> None:
    """Hourly sweeper; a failure must never kill the service."""
    while True:
        try:
            _retention_sweep()
        except Exception as e:  # noqa: BLE001 - keep the sweeper alive
            logger.warning("retention sweep failed: %s", e)
        try:
            # Films B1: retry pending NAS project mirrors on the same cadence.
            projects.nas_pending_sync()
        except Exception as e:  # noqa: BLE001
            logger.warning("NAS pending sync failed: %s", e)
        time.sleep(RETENTION_SWEEP_INTERVAL_S)


# ------------------------------------------------------------------ utils
def _mkdir_job(jid: str):
    """Create the job dir inside the container (owned by comfy uid 1024), then open it up.

    The host user (chuck, uid 1000) cannot mkdir under /home/chuck/data/comfyui/run
    (owned by 1024:1024), so we ask the container to create it, then chmod 777 so
    both the host server and the container workers can read/write.
    """
    r = subprocess.run(
        ["docker", "exec", "-u", "comfy", CONTAINER, "bash", "-c",
         f"mkdir -p {JOB_DIR_CONTAINER}/{jid}/input && chmod 777 {JOB_DIR_CONTAINER}/{jid} {JOB_DIR_CONTAINER}/{jid}/input"],
        capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        raise RuntimeError(f"mkdir job dir failed: {r.stderr[-500:]}")


def new_job(flow: str, payload: dict) -> str:
    jid = uuid.uuid4().hex[:12]
    _mkdir_job(jid)
    JOBS[jid] = {"id": jid, "flow": flow, "status": "queued", "created": time.time(),
                 "started": None, "finished": None, "output": {}, "error": None,
                 "user": payload.get("user"), "client": payload.get("client"),
                 "payload": {k: v for k, v in payload.items() if k != "file_bytes"}}
    # Job IDs must be recoverable from `docker logs media_pipeline` even when
    # the caller dies (2026-11-02 incident: lost IDs were unrecoverable).
    logger.info("job submitted: %s flow=%s client=%s user=%s",
                jid, flow, payload.get("client") or "-", payload.get("user") or "-")
    return jid


def set_status(jid: str, status: str, **kw):
    JOBS[jid]["status"] = status
    JOBS[jid].update(kw)
    if status in ("done", "error", "timeout"):
        JOBS[jid]["finished"] = time.time()
        logger.info("job finished: %s status=%s error=%s",
                    jid, status,
                    str(kw.get("error"))[:200] if kw.get("error") else "-")


async def save_upload(jid: str, f: UploadFile) -> str:
    data = await f.read()
    dest = JOB_DIR / jid / "input" / f.filename
    dest.write_bytes(data)
    return f.filename


def copy_to_comfy_input(jid: str, filename: str) -> None:
    """Copy an uploaded file into ComfyUI's input dir (1024-owned) via docker cp."""
    src = JOB_DIR / jid / "input" / filename
    r = subprocess.run(["docker", "cp", str(src), f"{CONTAINER}:/basedir/input/{filename}"],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"copy to comfy input failed: {r.stderr[-500:]}")


def copy_comfy_outputs(jid: str, outputs: dict, prefix_filter: str = "") -> list[str]:
    paths = []
    for node_id, files in outputs.items():
        for kind, names in files.items():
            for name in names:
                if prefix_filter and prefix_filter not in name:
                    continue
                src = COMFY_OUTPUT / name
                if src.exists():
                    dest = JOB_DIR / jid / src.name
                    shutil.copy2(src, dest)
                    paths.append(str(dest))
    return paths


def _run_bounded_text(cmd: list[str], timeout: float):
    """Run a Docker/book command with bounded stdout/stderr and text decoding."""
    try:
        result = ab._run_tool([str(arg) for arg in cmd], timeout=timeout)
    except ab.AudiobookError as e:
        raise RuntimeError(str(e)) from e
    return subprocess.CompletedProcess(
        cmd, result.returncode, result.stdout.decode("utf-8", errors="replace"),
        result.stderr.decode("utf-8", errors="replace"))


def run_worker(worker: str, args: list[str], timeout: float = 3600,
               env_keys: tuple[str, ...] = ()) -> str:
    """Run a worker script inside the comfyui container (GPU work).
    Worker stdout is logged on success too — the stage/coverage lines
    (e.g. transcribe's pitch-contour coverage) are the only job trace.
    env_keys are inherited by name from this process; secret values never
    appear in the worker command line."""
    py = WORKER_PY.get(worker, "/comfy/mnt/venv/bin/python")
    cmd = ["docker", "exec", "-u", "comfy"]
    for key in env_keys:
        if os.environ.get(key):
            # With no =value, the Docker CLI inherits KEY from this process.
            cmd += ["-e", key]
    cmd += [CONTAINER, py, f"{WORKERS}/{worker}"] + args
    r = _run_bounded_text(cmd, timeout)
    if r.returncode != 0:
        raise RuntimeError(f"worker failed: {r.stderr[-2000:]}")
    for line in r.stdout.strip().splitlines():
        logger.info("worker %s: %s", worker, line)
    return r.stdout.strip()


# ------------------------------------------------------------------ VRAM headroom
# ComfyUI retains the last-loaded model resident — after a wan14b shot ~10 GiB
# stays on the card. Out-of-ComfyUI GPU workers (ACE-Step music ~6.5 GiB, TTS)
# then OOM against it (found in E2E 2026-10-31: music job failed with 10 MiB
# free on the GPU 0 co-location layout). ComfyUI only offloads when *its own*
# allocation fails, which never happens for a foreign process — so before such
# a flow, ensure free VRAM: (1) if the Ollama copywriter is resident on GPU 1,
# stop it (instant — plan §4.1.4, Phase 6); (2) else restart comfyui_backend
# (~40 s, only when its queue is idle).
# Music threshold raised 8.0 -> 12.0 (incident 2026-12-11): with ComfyUI's
# image model resident (14.89 GiB) the card had 8.5 GiB free — above the old
# 8.0 gate, so the guard passed, then ACE-Step OOM'd loading the 5Hz LM
# (DiT ~7 GiB + LM 1.66 GiB + working set ≈ 9-10 GiB actual need; the old
# "~6.5 GiB" comment undercounted it). 93 consecutive music job failures
# (tmh-country-roads-v2 retry loop) followed. 12.0 leaves real headroom for
# the DiT+LM pair on the 24 GB card.
VRAM_HEADROOM_GIB = {"music": 12.0, "tts": 2.0, "transcribe": 4.0, "lipsync": 10.0}
OLLAMA_CONTAINER = "ollama"
OLLAMA_COPYWRITER_MODEL = os.environ.get("OLLAMA_COPYWRITER_MODEL", "gemma4:31b")


def _gpu_free_gib() -> float | None:
    """Free VRAM (GiB) on the media card (physical GPU 1 — the dedicated 24 GB
    card), via comfyui_backend's nvidia-smi (the pipeline container has the
    docker socket but no nvidia-smi itself; comfyui_backend is pinned to the
    media card, so its first nvidia-smi line IS the media card — Films B4:
    the musetalk worker container is pinned to the same card, so this is the
    right measurement for lipsync too). None = unmeasurable — callers
    proceed as-is (never block a job on a probe)."""
    try:
        r = subprocess.run(["docker", "exec", CONTAINER, "nvidia-smi",
                            "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip().splitlines()[0]) / 1024.0
    except Exception:
        return None


def _wait_comfyui_idle(timeout_s: float = 900) -> None:
    """Wait until ComfyUI's queue is empty (never restart mid-job)."""
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            with urllib.request.urlopen(cc.COMFY + "/queue", timeout=10) as r:
                if not json.loads(r.read()).get("queue_running"):
                    return
        except Exception:
            return  # ComfyUI down = nothing running
        time.sleep(5)


def _wait_comfyui_ready(timeout_s: float = 300) -> None:
    """Wait until ComfyUI answers /queue again after a restart."""
    t0 = time.time()
    while time.time() - t0 < timeout_s:
        try:
            with urllib.request.urlopen(cc.COMFY + "/queue", timeout=10) as r:
                json.loads(r.read())
            return
        except Exception:
            time.sleep(5)
    raise RuntimeError(f"{CONTAINER} did not come back within {timeout_s:.0f}s")


def _ollama_copywriter_resident() -> bool:
    """Is the Ollama copywriter loaded on GPU 1 right now? (Phase 6, plan
    §4.1.4) True = `ollama ps` lists the configured copywriter model."""
    try:
        r = subprocess.run(["docker", "exec", OLLAMA_CONTAINER, "ollama", "ps"],
                           capture_output=True, text=True, timeout=15)
        return OLLAMA_COPYWRITER_MODEL in r.stdout
    except Exception:
        return False


def _ollama_stop_copywriter() -> None:
    """Unload the copywriter instantly (weights stay on disk; the next copy
    request reloads in ~10–30 s). Cheaper than restarting ComfyUI (~40 s).
    No-op if the model isn't loaded."""
    subprocess.run(["docker", "exec", OLLAMA_CONTAINER, "ollama", "stop",
                    OLLAMA_COPYWRITER_MODEL], capture_output=True, text=True,
                   timeout=60)


def _ensure_vram_headroom(flow: str, jid: str) -> None:
    """Free the media card's (physical GPU 1) resident-model VRAM before a
    non-ComfyUI GPU worker.

    No-op when headroom is already sufficient or unmeasurable. When low:
    (1) stop the Ollama copywriter if resident (instant, Phase 6 / plan
    §4.1.4); (2) re-check; (3) if still low, wait for an idle ComfyUI queue
    and restart comfyui_backend (frees its resident model) and wait for it
    to come back (~40 s). Applies to all media-card GPU flows incl. Films B4
    lipsync (the musetalk container shares the same card)."""
    min_gib = VRAM_HEADROOM_GIB.get(flow)
    if min_gib is None:
        return
    free = _gpu_free_gib()
    if free is None or free >= min_gib:
        return
    if _ollama_copywriter_resident():
        print(f"[{jid}] {flow}: VRAM headroom {free:.1f} GiB < {min_gib:.0f} GiB — "
              f"stopping Ollama copywriter ({OLLAMA_COPYWRITER_MODEL}) to free GPU 1",
              flush=True)
        _ollama_stop_copywriter()
        free = _gpu_free_gib()
        if free is not None and free >= min_gib:
            print(f"[{jid}] {flow}: copywriter stopped, free {free:.1f} GiB — proceeding",
                  flush=True)
            return
    _wait_comfyui_idle()
    free = _gpu_free_gib()
    if free is None or free >= min_gib:
        return
    print(f"[{jid}] {flow}: VRAM headroom {free:.1f} GiB < {min_gib:.0f} GiB — "
          f"restarting {CONTAINER} to free ComfyUI's resident model", flush=True)
    subprocess.run(["docker", "restart", CONTAINER], capture_output=True, text=True,
                   timeout=300)
    _wait_comfyui_ready()
    free2 = _gpu_free_gib()
    if free2 is not None:
        print(f"[{jid}] {flow}: {CONTAINER} back up (free {free2:.1f} GiB)", flush=True)
    else:
        print(f"[{jid}] {flow}: {CONTAINER} back up", flush=True)


def _musetalk_running() -> bool:
    """Is the Films B4 musetalk worker container up? (docker inspect probe.)"""
    try:
        r = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}",
                            MUTETALK_CONTAINER],
                           capture_output=True, text=True, timeout=15)
        return r.returncode == 0 and r.stdout.strip() == "true"
    except Exception:
        return False


# ------------------------------------------------------------------ flows
def flow_storyboard(payload: dict, jid: str):
    brief = payload["brief"]
    n = int(payload.get("n_shots", 5))
    aspect = payload.get("aspect", "16:9")
    sys = (
        'You are a film director. Given a commercial brief, produce a shot list as STRICT JSON: '
        '{"shots":[{"id":1,"visual":"detailed visual description of the shot (subject, action, '
        'camera move, lighting, style)","vo":"voice-over line for this shot (empty string if none)"}]}. '
        f'Exactly {n} shots. Aspect ratio {aspect}. Each visual must be a single continuous '
        'camera shot suitable for image-to-video generation (max ~4s of motion). VO lines must '
        'be short and punchy (movie-trailer style), total VO across shots under 15 words. '
        'No other text outside the JSON.'
    )
    body = json.dumps({
        "model": VLLM_MODEL,
        "messages": [{"role": "system", "content": sys},
                     {"role": "user", "content": f"Brief: {brief}"}],
        "temperature": 0.7, "max_tokens": 16000,
    }).encode()
    headers = {"Content-Type": "application/json"}
    if VLLM_API_KEY:
        headers["Authorization"] = f"Bearer {VLLM_API_KEY}"
    req = urllib.request.Request(VLLM, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as r:
        resp = json.loads(r.read())
    text = resp["choices"][0]["message"]["content"]
    text = text.strip()
    if text.startswith("```"):
        parts = text.split("```")
        text = parts[1] if len(parts) > 1 else text
        if text.startswith("json"):
            text = text[4:]
        text = text.strip()
    data = json.loads(text)
    out = JOB_DIR / jid / "storyboard.json"
    out.write_text(json.dumps(data, indent=2))
    # Real token usage from the primary LLM (metering prices storyboard at
    # the configured primary-model rate). prompt_tokens_details is null on
    # this build, so no cached-token split.
    return {"storyboard": str(out), "n_shots": len(data.get("shots", [])),
            "usage": resp.get("usage") or {}}


def _stage_references(jid: str, references) -> list[str]:
    """Stage up to 9 reference images into ComfyUI's input dir (qwen21 edit).

    Each entry is either a filename already in ComfyUI input/ (used as-is)
    or a media_jobs-relative / absolute host path (e.g. media_jobs/<jid>/x.png)
    copied in under a unique name. Returns the ComfyUI input/ filenames in
    order. Raises on a missing source (fail fast at enqueue time is too late;
    this runs in the flow, so the job errors cleanly)."""
    if not references:
        return []
    if isinstance(references, str):
        refs = [r.strip() for r in references.split(",") if r.strip()]
    else:
        refs = [str(r) for r in references if str(r).strip()]
    refs = refs[:wf.QWEN21_MAX_REFS]
    out = []
    for i, ref in enumerate(refs):
        if "/" in ref:
            src = _resolve_src(ref)  # media_jobs-relative or absolute host path
            dest_name = f"ref_{jid}_{i}{src.suffix}"
            r = subprocess.run(["docker", "cp", str(src), f"{CONTAINER}:/basedir/input/{dest_name}"],
                               capture_output=True, text=True, timeout=120)
            if r.returncode != 0:
                raise RuntimeError(f"stage reference {ref} failed: {r.stderr[-500:]}")
            out.append(dest_name)
        else:
            out.append(ref)  # already a ComfyUI input/ filename
    return out


def flow_images(payload: dict, jid: str):
    prefix = f"mp_{jid}"
    model = wf.resolve_image_model(payload)
    with GPU_LOCK:
        if model == "qwen21":
            w, h = int(payload.get("width", 1280)), int(payload.get("height", 720))
            if w * h > 1_600_000:
                print(f"[{jid}] WARNING: qwen21 at {w}x{h} ({w * h / 1e6:.1f} MP) is above the "
                      f"~1 MP sweet spot for the 12 GB VRAM budget; expect slow/offloaded runs", flush=True)
            res = cc.comfy_run(wf.qwen_image_21_t2i(
                payload["prompt"], w, h, int(payload.get("seed", 42)),
                steps=wf.qwen21_steps(payload), prefix=prefix))
        else:
            res = cc.comfy_run(wf.qwen_image_t2i(payload["prompt"], int(payload.get("width", 1280)),
                                                 int(payload.get("height", 720)), int(payload.get("seed", 42)),
                                                 payload.get("lora", "Qwen-Image-2512-Lightning-4steps-V1.0-bf16.safetensors"),
                                                 int(payload.get("steps") or 4), prefix=prefix))
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError("no image output found")
    return {"image": paths[0], "model": model}


def flow_images_edit(payload: dict, jid: str, image_name: str):
    prefix = f"mp_{jid}"
    model = wf.resolve_image_model(payload)
    refs = []
    with GPU_LOCK:
        if model == "qwen21":
            refs = _stage_references(jid, payload.get("references"))
            res = cc.comfy_run(wf.qwen_image_21_edit(
                payload["prompt"], image_name, references=refs,
                seed=int(payload.get("seed", 42)), steps=wf.qwen21_steps(payload), prefix=prefix))
        else:
            res = cc.comfy_run(wf.qwen_image_edit(payload["prompt"], image_name, int(payload.get("seed", 42)),
                                                  steps=int(payload.get("steps") or 8), prefix=prefix))
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError("no image output found")
    return {"image": paths[0], "model": model, "references": len(refs)}


def flow_shots(payload: dict, jid: str, keyframe_name: str):
    prefix = f"mp_{jid}"
    model = wf.resolve_shot_model(payload)
    d = wf.SHOT_MODEL_DEFAULTS[model]
    with GPU_LOCK:
        if model in ("wan14b", "wan14b_fast"):
            fast = wf.wan22_i2v_fast if model == "wan14b_fast" else wf.wan22_i2v
            fast_flf = wf.wan22_flf2v_fast if model == "wan14b_fast" else wf.wan22_flf2v
            if payload.get("end_keyframe_name"):
                # Films B2: first-last-frame (FLF2V) — official Comfy-Org
                # video_wan2_2_14B_flf2v base-mode graph (or the distilled
                # 4-step variant for wan14b_fast).
                res = cc.comfy_run(fast_flf(keyframe_name, payload["end_keyframe_name"],
                                            payload["prompt"],
                                            int(payload.get("width") or d["width"]),
                                            int(payload.get("height") or d["height"]),
                                            int(payload.get("frames") or d["frames"]),
                                            float(payload.get("fps") or d["fps"]),
                                            int(payload.get("seed", 42)),
                                            prefix=prefix), timeout=7200)
            else:
                res = cc.comfy_run(fast(keyframe_name, payload["prompt"],
                                                int(payload.get("width") or d["width"]),
                                                int(payload.get("height") or d["height"]),
                                                int(payload.get("frames") or d["frames"]),
                                                float(payload.get("fps") or d["fps"]),
                                                int(payload.get("seed", 42)),
                                                prefix=prefix), timeout=7200)
        else:
            res = cc.comfy_run(wf.ltxv_i2v(keyframe_name, payload["prompt"],
                                           int(payload.get("width") or d["width"]),
                                           int(payload.get("height") or d["height"]),
                                           int(payload.get("frames") or d["frames"]),
                                           float(payload.get("fps") or d["fps"]),
                                           int(payload.get("seed", 42)),
                                           prefix=prefix,
                                           strength=float(payload.get("strength", 0.7))), timeout=7200)
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError("no video output found")
    result = {"video": paths[0], "model": model,
              "frames": int(payload.get("frames") or d["frames"]),
              "fps": float(payload.get("fps") or d["fps"]),
              "end_keyframe": bool(payload.get("end_keyframe_name"))}
    # Films B1: shots registered to a project land in takes.json +
    # production/clips/ (bookkeeping only — a failure here must never fail a
    # finished render).
    proj = payload.get("project")
    if proj:
        try:
            take = _project_register_shot(proj, payload.get("shot_id") or f"shot_{jid}",
                                          payload, jid, paths[0])
            result["project"] = proj
            result["take"] = take
        except Exception as e:  # noqa: BLE001
            logger.warning("project take registration failed for %s/%s: %s",
                           proj, payload.get("shot_id"), e)
    return result


# ------------------------------------------------------------------ TTS voices
# Voice library management (manifest + reference clips under basedir) and
# resolution of the /tts 'voice' value. The worker CLI is unchanged: it takes
# --voice {trailer,default} or --reference-audio <path>; all library logic
# lives here so existing jobs/clients keep working.

def _load_voices_manifest() -> dict:
    if VOICES_MANIFEST.exists():
        try:
            d = json.loads(ab.read_file_bounded(VOICES_MANIFEST, 4 * 1024 * 1024).decode("utf-8"))
            if isinstance(d, dict) and isinstance(d.get("voices"), dict):
                return d
        except Exception as e:
            logger.warning("voices manifest unreadable (%s); treating as empty", e)
    return {"voices": {}}


def _save_voices_manifest(m: dict) -> None:
    ab.atomic_write_text(VOICES_MANIFEST, json.dumps(m, indent=2) + "\n")


def _seed_voices_manifest() -> None:
    """Create the voice manifest with the two legacy voices on first boot."""
    if VOICES_MANIFEST.exists():
        return
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    m = {"voices": {
        "trailer": {"file": "trailer_ref.wav", "sample": "trailer_sample.wav",
                    "description": "Deep male movie-trailer narrator (pitch-shifted "
                                   "clone of the stock sample). The default voice.",
                    "gender": "male", "style": "trailer", "added": now},
        "default": {"file": "en_sample.wav", "sample": "default_sample.wav",
                    "description": "Standard male XTTS stock voice (unmodified "
                                   "en_sample.wav).",
                    "gender": "male", "style": "default", "added": now},
    }}
    try:
        _save_voices_manifest(m)
        logger.info("voices manifest seeded at %s", VOICES_MANIFEST)
    except Exception as e:
        logger.warning("could not seed voices manifest: %s", e)


def _list_voices() -> list[dict]:
    out = []
    for name, v in _load_voices_manifest()["voices"].items():
        ref = VOICES_DIR / v.get("file", f"{name}_ref.wav")
        sample = VOICES_DIR / v.get("sample", f"{name}_sample.wav")
        out.append({
            "name": name,
            "description": v.get("description", ""),
            "gender": v.get("gender", "unknown"),
            "style": v.get("style", ""),
            "added": v.get("added"),
            "protected": name in VOICES_PROTECTED,
            "ref_exists": ref.is_file(),
            "sample": str(sample) if sample.is_file() else None,
        })
    out.sort(key=lambda x: x["name"])
    return out


def _resolve_voice(voice: str) -> tuple[str, str]:
    """Resolve a /tts 'voice' value to (kind, value).

    kind="voice"      -> pass through to the worker's --voice {trailer,default}
    kind="reference"  -> pass to --reference-audio (container path)

    Rules:
      1. "trailer"/"default"               -> legacy worker voices (the worker
         generates trailer_ref.wav on first use)
      2. a manifest name                   -> its reference clip
      3. a path (contains "/" or ends .wav) -> host path under RUN_DIR/BASEDIR
    Raises ValueError (with the available voice names) otherwise.
    """
    v = str(voice or "trailer").strip()
    if v in VOICES_PROTECTED:
        return "voice", v
    m = _load_voices_manifest()["voices"]
    available = ", ".join(sorted(set(m) | set(VOICES_PROTECTED)))
    if v in m:
        return "reference", to_container_any(VOICES_DIR / m[v].get("file", f"{v}_ref.wav"))
    if "/" in v or v.lower().endswith(".wav"):
        p = Path(v).expanduser()
        if not p.is_absolute():
            for base in (JOB_DIR, RUN_DIR):
                cand = (base / v).resolve()
                if cand.is_file():
                    p = cand
                    break
        p = p.resolve()
        if p.is_file() and (str(p).startswith(str(RUN_DIR) + "/")
                            or str(p).startswith(str(BASEDIR) + "/")):
            return "reference", to_container_any(p)
        raise ValueError(
            f"voice {v!r} is not a registered voice and not a usable reference "
            f"wav (must be a file under {RUN_DIR} or {BASEDIR}). "
            f"Available voices: {available}")
    raise ValueError(
        f"unknown voice {v!r}. Available: {available} "
        "(or pass a reference wav path, or 'reference_audio')")


def _probe_duration_s(path) -> float:
    """ffprobe duration in seconds (host path; ffprobe runs in the container)."""
    r = _run_bounded_text(["docker", "exec", "-u", "comfy", CONTAINER, "ffprobe",
                           "-v", "quiet", "-show_entries", "format=duration",
                           "-of", "csv=p=0", to_container_any(str(path))], 120)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {r.stderr[-500:]}")
    duration = float(r.stdout.strip())
    if not math.isfinite(duration) or duration <= 0:
        raise RuntimeError(f"ffprobe returned an invalid duration: {duration!r}")
    return duration


def flow_tts(payload: dict, jid: str):
    job_dir = _audiobook_writable_dir(JOB_DIR / jid, root=JOB_DIR, exact=True)
    out_host = job_dir / "vo.wav"
    out_partial = ab.secure_temp_path(job_dir, ".vo-", ".wav")
    out_container = to_container_any(str(out_partial))  # worker runs inside container
    ref = str(payload.get("reference_audio") or payload.get("voice") or "trailer").strip()
    kind, val = _resolve_voice(ref)
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > 100000 or "\x00" in text:
        raise ValueError("text must be non-empty, at most 100000 characters, and contain no NUL")
    text_path = job_dir / "tts-input.txt"
    ab.atomic_write_text(text_path, text)
    args = ["--text-file", to_container_any(str(text_path))]
    if kind == "voice":
        args += ["--voice", val]
    else:
        args += ["--reference-audio", val]
    args += ["--out", out_container]
    _ensure_vram_headroom("tts", jid)
    try:
        run_worker("tts_worker.py", args, timeout=1800)
        if not out_partial.is_file() or out_partial.stat().st_size == 0:
            raise RuntimeError("TTS did not create a non-empty output")
        out_partial.replace(out_host)
    except Exception:
        out_partial.unlink(missing_ok=True)
        raise
    return {"audio": str(out_host)}


def flow_transcribe(payload: dict, jid: str):
    """Song -> guitar tab + timestamped lyrics (spec: docs/transcribe_pipeline_spec.md).
    Tab data is deterministic from the audio; the LLM only labels/cleans/annotates
    (validated, with a deterministic fallback) — the job is never blocked on it."""
    instrument = str(payload.get("instrument", "guitar")).strip()
    if instrument != "guitar":
        raise ValueError("v1 supports instrument=guitar only")
    tuning = str(payload.get("tuning", "standard")).strip()
    if tuning != "standard":
        raise ValueError("v1 supports tuning=standard only")
    transpose = payload.get("transpose_semitones", 0)
    if isinstance(transpose, bool) or not isinstance(transpose, int) \
            or not (-12 <= transpose <= 12):
        raise ValueError("transpose_semitones must be an integer in -12..12")
    target_key = str(payload.get("target_key") or "").strip()
    if target_key and not re.match(r"^[A-G][#b]?m?$", target_key):
        raise ValueError("target_key must be a tonic like 'E', 'Bb', 'F#m'")
    chord_style = str(payload.get("chord_style", "as_detected")).strip().lower()
    if chord_style not in ("as_detected", "triads", "power"):
        raise ValueError("chord_style must be as_detected|triads|power")
    if not isinstance(payload.get("shape_hints", True), bool):
        raise ValueError("shape_hints must be a boolean")
    capo = payload.get("capo", False)
    if not isinstance(capo, bool):
        raise ValueError("capo must be a boolean")
    src = _resolve_src(payload["path"])  # media_jobs-relative or absolute host path
    out_host = JOB_DIR / jid
    out_container = f"{JOB_DIR_CONTAINER}/{jid}"
    args = ["--path", to_container(src), "--out-dir", out_container,
            "--source-display", str(payload["path"]),
            "--instrument", instrument, "--tuning", tuning,
            "--lyrics", str(payload.get("lyrics", True)).lower(),
            "--stems", str(payload.get("stems", True)).lower(),
            "--full-notes", str(payload.get("full_notes", False)).lower(),
            "--transpose", str(transpose),
            "--target-key", target_key,
            "--chord-style", chord_style,
            "--shape-hints", str(payload.get("shape_hints", True)).lower(),
            "--capo", str(capo).lower(),
            "--whisper-model", str(payload.get("whisper_model")
                                    or os.environ.get("MEDIA_TRANSCRIBE_WHISPER_MODEL", "large-v3")),
            "--whisper-device", os.environ.get("MEDIA_TRANSCRIBE_WHISPER_DEVICE", "cuda"),
            "--demucs-model", os.environ.get("MEDIA_TRANSCRIBE_DEMUCS_MODEL", "htdemucs"),
            "--max-fret", os.environ.get("MEDIA_TRANSCRIBE_MAX_FRET", "15"),
            "--min-section-s", os.environ.get("MEDIA_TRANSCRIBE_MIN_SECTION_S", "4"),
            # The worker runs inside comfyui_backend, so its default URL uses
            # the host LAN address. The API key is inherited by name by
            # run_worker; it is never placed in these arguments.
            "--vllm-url", os.environ.get("MEDIA_TRANSCRIBE_VLLM_URL",
                                         "http://192.168.4.55:8000/v1/chat/completions"),
            "--vllm-model", os.environ.get("MEDIA_TRANSCRIBE_VLLM_MODEL", VLLM_MODEL)]
    _ensure_vram_headroom("transcribe", jid)
    timeout = int(os.environ.get("MEDIA_TRANSCRIBE_TIMEOUT_S", "1800"))
    run_worker("transcribe_worker.py", args, timeout=timeout,
               env_keys=("MEDIA_PRIMARY_API_KEY", "MEDIA_TRANSCRIBE_VLLM_API_KEY",
                         "BASALT_API_KEY"))
    return {"analysis": str(out_host / "analysis.json"),
            "tab": str(out_host / "tab.md"),
            "lyrics": str(out_host / "lyrics.txt"),
            "midi": str(out_host / "song.mid"),
            "audio": str(out_host / "audio.wav")}


def flow_voices_add(payload: dict, jid: str):
    """Register a TTS voice: QC + normalize a reference clip, upsert the
    manifest, generate a sample with the new voice (GPU)."""
    name = str(payload.get("name", "")).strip()
    if not VOICES_NAME_RE.match(name):
        raise ValueError(f"invalid voice name {name!r} (use [a-z0-9_] 2-32 chars)")
    if name in VOICES_PROTECTED:
        raise ValueError(f"voice {name!r} is protected; choose another name")
    src = Path(str(payload.get("source", ""))).expanduser()
    if not src.is_absolute() or not src.is_file():
        raise ValueError("source must be an existing absolute path on this host "
                         f"(e.g. a media_jobs file: {JOB_DIR}/<jid>/<file>)")
    dur = _probe_duration_s(src)
    if not (VOICES_REF_MIN_S <= dur <= VOICES_REF_MAX_S):
        raise ValueError(f"reference clip is {dur:.1f}s; XTTS wants "
                         f"{VOICES_REF_MIN_S:.0f}-{VOICES_REF_MAX_S:.0f}s "
                         "(>=6s recommended for stable cloning)")
    # Normalize to 16k mono wav in the job dir, then install into the library.
    job_dir = _audiobook_writable_dir(JOB_DIR / jid, root=JOB_DIR, exact=True)
    ref_partial = ab.secure_temp_path(job_dir, ".ref-", ".wav")
    ref_job = job_dir / "ref_16k.wav"
    try:
        run_ffmpeg(["-y", "-i", to_container_any(str(src)), "-ac", "1", "-ar", "16000",
                    "-c:a", "pcm_s16le", to_container_any(str(ref_partial))])
        if not ref_partial.is_file() or ref_partial.stat().st_size == 0:
            raise RuntimeError("voice reference normalization did not create audio")
        ref_partial.replace(ref_job)
    finally:
        ref_partial.unlink(missing_ok=True)
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    ref_host = VOICES_DIR / f"{name}_ref.wav"
    ab.atomic_copy(ref_job, ref_host)
    # Sample with the new voice (GPU) so it can be auditioned immediately.
    sample_text = str(payload.get("sample_text") or VOICES_SAMPLE_TEXT)
    if len(sample_text) > 100000 or "\x00" in sample_text:
        raise ValueError("sample_text must be at most 100000 characters and contain no NUL")
    sample_text_path = job_dir / "sample-input.txt"
    ab.atomic_write_text(sample_text_path, sample_text)
    sample_partial = ab.secure_temp_path(job_dir, ".sample-", ".wav")
    sample_job = job_dir / "sample.wav"
    _ensure_vram_headroom("tts", jid)
    try:
        run_worker("tts_worker.py",
                   ["--text-file", to_container_any(str(sample_text_path)),
                    "--reference-audio", to_container_any(ref_host),
                    "--out", to_container_any(str(sample_partial))],
                   timeout=1800)
        if not sample_partial.is_file() or sample_partial.stat().st_size == 0:
            raise RuntimeError("TTS did not create a non-empty voice sample")
        sample_partial.replace(sample_job)
    finally:
        sample_partial.unlink(missing_ok=True)
    sample_host = VOICES_DIR / f"{name}_sample.wav"
    ab.atomic_copy(sample_job, sample_host)
    # Manifest upsert (atomic; keeps the existing description on re-register).
    m = _load_voices_manifest()
    prev = m["voices"].get(name, {})
    m["voices"][name] = {
        "file": f"{name}_ref.wav",
        "sample": f"{name}_sample.wav",
        "description": str(payload.get("description") or prev.get("description") or ""),
        "gender": str(payload.get("gender") or prev.get("gender") or "unknown"),
        "style": str(payload.get("style") or prev.get("style") or ""),
        "added": prev.get("added") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    _save_voices_manifest(m)
    logger.info("voice registered: %s (ref=%s, dur=%.1fs)", name, ref_host, dur)
    return {"voice": name, "ref": str(ref_host), "sample": str(sample_host),
            "ref_duration_s": round(dur, 2)}


def flow_music(payload: dict, jid: str):
    out_host = JOB_DIR / jid / "music.wav"
    out_container = f"{JOB_DIR_CONTAINER}/{jid}/music.wav"  # worker runs inside container
    with GPU_LOCK:
        _ensure_vram_headroom("music", jid)
        run_worker("acestep_worker.py", ["--prompt", payload["prompt"],
                    "--lyrics", payload.get("lyrics", ""),
                    "--duration", str(int(payload.get("duration", 30))),
                    "--seed", str(int(payload.get("seed", 42))), "--out", out_container], timeout=3600)
    return {"audio": str(out_host)}


def flow_sfx(payload: dict, jid: str, video_rel: str):
    prefix = f"mp_{jid}"
    with GPU_LOCK:
        res = cc.comfy_run(wf.mmaudio_sfx(video_rel, float(payload.get("duration", 8.0)),
                                          int(payload.get("steps", 25)), float(payload.get("cfg", 4.5)),
                                          int(payload.get("seed", 42)), payload.get("prompt", ""),
                                          payload.get("negative_prompt", ""),
                                          fps=int(payload.get("fps", 24)), prefix=prefix), timeout=3600)
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError("no audio output found")
    return {"audio": paths[0]}


def flow_upscale(payload: dict, jid: str, video_rel: str):
    pipeline = payload.get("pipeline", "b")
    fps = int(payload.get("fps", 24))
    seed = int(payload.get("seed", 42))
    prefix = f"mp_{jid}"
    if pipeline == "b":
        workflow = wf.upscale_seedvr2(video_rel, int(payload.get("resolution", 1080)),
                                      float(payload.get("noise_scale", 0.0)), fps=fps, seed=seed, prefix=prefix)
    elif pipeline == "a2":
        w, h = (1920, 1080) if int(payload.get("resolution", 1080)) >= 1080 else (1280, 720)
        workflow = wf.upscale_ultrasharp(video_rel, w, h, fps=fps, prefix=prefix)
    else:
        raise ValueError(f"unknown pipeline {pipeline}")
    with GPU_LOCK:
        res = cc.comfy_run(workflow, timeout=7200)
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError("no video output found")
    return {"video": paths[0]}


def flow_polish(payload: dict, jid: str, video_rel: str):
    """RTX finishing pass (NVIDIA VFX nodes): frame-rate multiplication +
    Video Super Resolution. Fast companion to /upscale (SeedVR2/Ultrasharp):
    SDK-based, seconds not minutes, and adds interpolated smoothness that the
    diffusion upscalers don't. Measured 2026-12-13: 81f 832x480@16 ->
    161f 1664x960@32 in 14 s."""
    prefix = f"mp_{jid}"
    fps_in = float(payload.get("fps_in") or payload.get("fps") or 16.0)
    workflow = wf.rtx_polish(
        video_rel, fps_in=fps_in,
        multiplier=int(payload.get("multiplier", 2)),
        scale=float(payload.get("scale", 2)),
        quality=str(payload.get("quality", "ULTRA")),
        fg_mode=str(payload.get("fg_mode", "MEDIUM")),
        prefix=prefix)
    with GPU_LOCK:
        res = cc.comfy_run(workflow, timeout=3600)
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError("no video output found")
    return {"video": paths[0], "fps_out": fps_in * int(payload.get("multiplier", 2)),
            "scale": float(payload.get("scale", 2))}


def to_container(p):
    """Convert a host path (under RUN_DIR) to the equivalent container path."""
    p = str(p)
    rp = str(RUN_DIR)
    if p.startswith(rp):
        return "/comfy/mnt" + p[len(rp):]
    return p


def to_container_any(p):
    """Host path -> container path for anything the comfyui container sees
    (RUN_DIR -> /comfy/mnt, basedir -> /basedir)."""
    p = str(p)
    if p.startswith(str(RUN_DIR) + "/"):
        return "/comfy/mnt" + p[len(str(RUN_DIR)):]
    if p.startswith(str(BASEDIR) + "/"):
        return "/basedir" + p[len(str(BASEDIR)):]
    return p


def _safe_media_jobs_path(p) -> Path | None:
    """Realpath p; must be inside JOB_DIR. Returns the resolved Path, else None."""
    rp = Path(str(p)).expanduser().resolve()
    base = JOB_DIR.resolve()
    if rp == base or str(rp).startswith(str(base) + "/"):
        return rp
    return None


def _probe_summary(path) -> dict:
    """ffprobe metadata for a host path (ffprobe runs in the comfyui container)."""
    cmd = ["docker", "exec", "-u", "comfy", CONTAINER, "ffprobe", "-v", "quiet",
           "-print_format", "json", "-show_format", "-show_streams",
           to_container_any(path)]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {r.stderr[-500:]}")
    d = json.loads(r.stdout or "{}")
    fmt = d.get("format") or {}
    streams = d.get("streams") or []
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astreams = [s for s in streams if s.get("codec_type") == "audio"]
    fps = None
    if vstream:
        for key in ("avg_frame_rate", "r_frame_rate"):
            num, _, den = (vstream.get(key) or "").partition("/")
            try:
                num, den = float(num), float(den)
                if den > 0:
                    fps = num / den
                    break
            except ValueError:
                continue
    frame_count = None
    if vstream:
        raw_frames = vstream.get("nb_frames") or vstream.get("nb_read_frames")
        try:
            frame_count = int(raw_frames) if raw_frames is not None else None
        except (TypeError, ValueError):
            frame_count = None
    return {
        "duration_s": round(float(fmt.get("duration") or 0), 3),
        "width": vstream.get("width") if vstream else None,
        "height": vstream.get("height") if vstream else None,
        "fps": round(fps, 3) if fps else None,
        "frames": frame_count,
        "video_codec": vstream.get("codec_name") if vstream else None,
        "audio_codecs": [s.get("codec_name") for s in astreams],
        "size_bytes": int(fmt.get("size") or 0),
        "bitrate_bps": int(fmt.get("bit_rate") or 0),
    }


def _is_video(path) -> bool:
    """True if the media file has real video duration (> 0); images report 0."""
    return _probe_summary(path)["duration_s"] > 0


def _probe_has_video_stream(probe: dict) -> bool:
    """True if a _probe_summary() result shows a decodable video stream
    (width+height set). _probe_summary flattens the ffprobe JSON — it has no
    raw 'streams' list, so checks must use the flattened fields."""
    return bool(probe.get("width") and probe.get("height"))


def _probe_has_audio_stream(probe: dict) -> bool:
    """True if a _probe_summary() result shows an audio stream."""
    return bool(probe.get("audio_codecs"))


def _resolve_src(p) -> Path:
    """Resolve a media_jobs-relative or absolute host path; must exist."""
    p = Path(str(p))
    if not p.is_absolute():
        p = RUN_DIR / p
    p = p.resolve()
    if not p.is_file():
        raise FileNotFoundError(f"source not found: {p}")
    return p


def _uploads_dir(subdirectory: str | None = None) -> Path:
    """media_jobs/uploads (or a media_jobs-confined subdirectory), created."""
    d = JOB_DIR / Path(str(subdirectory)) if subdirectory else UPLOADS_DIR
    rp = d.resolve()
    base = JOB_DIR.resolve()
    if not (rp == base or str(rp).startswith(str(base) + "/")):
        raise HTTPException(400, "subdirectory must be inside media_jobs")
    rp.mkdir(parents=True, exist_ok=True)
    return rp


def _ts() -> str:
    return time.strftime("%Y%m%dT%H%M%S", time.gmtime())


def _unique(dest: Path) -> Path:
    """Avoid clobbering a same-second upload with the same name."""
    if not dest.exists():
        return dest
    i = 1
    while True:
        cand = dest.with_name(f"{dest.stem}-{i}{dest.suffix}")
        if not cand.exists():
            return cand
        i += 1


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _mint_token(path: str, expiry_epoch: int) -> str:
    """token = b64url("<path>|<expiry>") + "." + b64url(HMAC-SHA256(secret, "<path>|<expiry>"))

    The HMAC input matches the spec exactly; the payload half is included so the
    stateless /dl endpoint can recover which file the token binds to."""
    payload = f"{path}|{int(expiry_epoch)}"
    sig = hmac.new(MEDIA_DL_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
    return _b64url(payload.encode()) + "." + _b64url(sig)


def _verify_token(token: str) -> Path | None:
    """Return the token's bound path (inside media_jobs) if valid + unexpired, else None."""
    if not MEDIA_DL_SECRET:
        return None
    try:
        payload_b64, sig_b64 = token.split(".", 1)
        payload = _b64url_decode(payload_b64).decode()
        sig = _b64url_decode(sig_b64)
        expect = hmac.new(MEDIA_DL_SECRET.encode(), payload.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(sig, expect):
            return None
        path_s, expiry_s = payload.rsplit("|", 1)
        if int(expiry_s) < time.time():
            return None
        return _safe_media_jobs_path(path_s)
    except Exception:
        return None


def _shot_spec(s) -> dict:
    """Normalize an assemble shot entry, including optional frame ranges.

    ``start_frame``/``end_frame`` are zero-based and end-exclusive.  They are
    used by continuity duplicate removal; existing in/out/duration callers keep
    their original behavior and cannot be combined with a frame range.
    """
    if isinstance(s, str):
        return {"path": s, "in": None, "out": None, "duration": None,
                "start_frame": None, "end_frame": None}
    if isinstance(s, dict) and s.get("path"):
        return {"path": s["path"], "in": s.get("in"), "out": s.get("out"),
                "duration": s.get("duration"), "start_frame": s.get("start_frame"),
                "end_frame": s.get("end_frame")}
    raise ValueError(f"bad shot entry: {s!r}")


def _frame_range(spec: dict):
    start, end = spec.get("start_frame"), spec.get("end_frame")
    if start is None and end is None:
        return None
    if start is None or end is None:
        raise ValueError("shot frame range requires both start_frame and end_frame")
    values = []
    for value, label in ((start, "start_frame"), (end, "end_frame")):
        if isinstance(value, bool):
            raise ValueError(f"shot {label} must be an integer")
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                raise ValueError(f"shot {label} must be an integer")
            value = int(value)
        if not isinstance(value, int):
            raise ValueError(f"shot {label} must be an integer")
        values.append(value)
    start, end = values
    if start < 0 or end <= start:
        raise ValueError("shot frame range must satisfy 0 <= start_frame < end_frame")
    return start, end


def run_ffmpeg(args, timeout=1800):
    """Run ffmpeg inside the ComfyUI container (ffmpeg is not installed on the host)."""
    cmd = ["docker", "exec", "-u", "comfy", CONTAINER, "ffmpeg"] + [str(a) for a in args]
    r = _run_bounded_text(cmd, timeout)
    if r.returncode != 0:
        # ffmpeg ends stderr with version/stream info, so the useful error is
        # often earlier — include the first Error line plus the tail.
        err_lines = [l for l in r.stderr.splitlines() if "Error" in l or "error" in l]
        head = err_lines[0][:800] if err_lines else ""
        raise RuntimeError(f"ffmpeg failed: {head} | tail: {r.stderr[-800:]}")
    return r


def _upscale_shot(shot_host, jid, i, resolution, noise_scale, fps, seed):
    """B-upscale (SeedVR2) a single shot; return the upscaled host path."""
    shot_host = Path(shot_host)
    rel = str(shot_host)
    rp = str(RUN_DIR)
    if rel.startswith(rp + "/"):
        video_rel = rel[len(rp) + 1:]
    elif rel.startswith(rp):
        video_rel = rel[len(rp):].lstrip("/")
    else:
        video_rel = rel  # already run-dir-relative
    prefix = f"mp_{jid}_up{i:02d}"
    with GPU_LOCK:
        res = cc.comfy_run(wf.upscale_seedvr2(video_rel, resolution, noise_scale,
                                              fps=fps, seed=seed, prefix=prefix), timeout=7200)
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError(f"upscale_each: no output for shot {i}")
    return paths[0]


def _apply_text_overlays(video_host, overlays, jid):
    """Apply ffmpeg drawtext overlays (titles/tagline) to video_host; return output path."""
    if not overlays:
        return str(video_host)
    filters = []
    for i, ov in enumerate(overlays):
        txt = str(ov.get("text", "")).strip()
        if not txt:
            continue
        tf_host = JOB_DIR / jid / f"ov_{i}.txt"
        tf_host.write_text(txt)
        tf_c = to_container(str(tf_host))
        font = ov.get("font", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
        size = int(ov.get("size", 72))
        color = ov.get("color", "white")
        pos = ov.get("position", "bottom")
        start = float(ov.get("start", 0.0))
        end = float(ov.get("end", 1e9))
        posmap = {
            "top": "x=(w-text_w)/2:y=60",
            "bottom": "x=(w-text_w)/2:y=h-th-80",
            "center": "x=(w-text_w)/2:y=(h-text_h)/2",
            "topleft": "x=40:y=40",
            "topright": "x=w-text_w-40:y=40",
            "bottomleft": "x=40:y=h-th-80",
            "bottomright": "x=w-text_w-40:y=h-th-80",
        }
        xy = posmap.get(pos, posmap["bottom"])
        enable = f"between(t,{start:.2f},{end:.2f})"
        filters.append(f"drawtext=fontfile={font}:textfile={tf_c}:fontsize={size}:"
                       f"fontcolor={color}:{xy}:enable='{enable}'")
    if not filters:
        return str(video_host)
    out_host = JOB_DIR / jid / "final_titled.mp4"
    out_c = to_container(out_host)
    run_ffmpeg(["-y", "-i", to_container(str(video_host)), "-vf", ",".join(filters),
                "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-c:a", "copy", str(out_c)],
               timeout=1800)
    return str(out_host)


# Films B2: animatic camera moves — keyframe-first "talking animatic" pattern
# (static keyframes + simulated zoompan camera moves before any video
# diffusion). Pre-scale to 3x before zoompan to avoid jittery pixel-stepping.
# {frames} is substituted per shot. (Source notes live on thor's docs repo —
# the original gemini-insights.md was removed from this repo 2026-11-29.)
ANIMATIC_MOVES = {
    "push_in":   "z='min(zoom+0.0015,1.12)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
    "pull_out":  "z='if(lte(zoom,1.0),1.12,max(1.001,zoom-0.0015))':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'",
    "pan_left":  "z='1.1':x='(iw-iw/zoom)*(on/{frames})':y='ih/2-(ih/zoom/2)'",
    "pan_right": "z='1.1':x='(iw-iw/zoom)*(1-on/{frames})':y='ih/2-(ih/zoom/2)'",
    "shake":     "z='1.08':x='iw/2-(iw/zoom/2)+sin(on*2.5)*18':y='ih/2-(ih/zoom/2)+cos(on*3.1)*18'",
    "static":    "z='1.0':x='0':y='0'",
}


def _grade_filter(payload: dict) -> str:
    """Films B2: build the /assemble grade filter (3D LUT + temporal film grain).
    Returns '' when no grade is requested (backward compatible — params absent
    = today's behavior). `lut` resolves via resolve_lut(); `grain` in [0,1]
    maps to a subtle temporal noise amplitude."""
    parts = []
    lut = payload.get("lut")
    if lut:
        lp = resolve_lut(str(lut))
        parts.append(f"lut3d={to_container_any(lp)}")
    grain = payload.get("grain")
    if grain is not None:
        g = float(grain)
        if not (0.0 <= g <= 1.0):
            raise ValueError("grain must be in [0.0, 1.0]")
        if g > 0:
            alls = max(1, round(g * 8))  # subtle: 1.0 -> alls=8
            parts.append(f"noise=alls={alls}:allf=t")
    return ",".join(parts)


def flow_trim(payload: dict, jid: str):
    """M1: cut a clip to a time range (frame-accurate reencode by default)."""
    src = _resolve_src(payload["source"])
    start = float(payload.get("start", 0.0))
    end, dur = payload.get("end"), payload.get("duration")
    if end is not None and dur is not None:
        raise ValueError("provide either end or duration, not both")
    if end is None and dur is None:
        raise ValueError("end or duration required")
    if end is not None:
        dur = float(end) - start
    if dur <= 0:
        raise ValueError("duration must be positive")
    reencode = str(payload.get("reencode", "true")).strip().lower() not in ("0", "false", "no")
    out = JOB_DIR / jid / f"mp_{jid}_00001.mp4"
    cmd = ["-y"]
    if reencode:
        # -ss after -i = output seek: frame-accurate (decodes from 0).
        cmd += ["-i", to_container_any(src), "-ss", f"{start:.3f}", "-t", f"{dur:.3f}",
                "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-ss", f"{start:.3f}", "-i", to_container_any(src), "-t", f"{dur:.3f}",
                "-c", "copy"]
    run_ffmpeg(cmd + [to_container(out)], timeout=1800)
    return {"video": str(out)}


def flow_freeze(payload: dict, jid: str):
    """M2: still image or video frame -> pixel-static N-second clip (no generative model)."""
    src = _resolve_src(payload["source"])
    frame = int(payload.get("frame", 0))
    dur = float(payload.get("duration", 2.0))
    w = int(payload.get("width", 1280))
    h = int(payload.get("height", 720))
    fps = int(payload.get("fps", 24))
    out = JOB_DIR / jid / f"mp_{jid}_00001.mp4"
    img = src
    if _is_video(src):
        img = JOB_DIR / jid / "freeze_src.png"
        run_ffmpeg(["-y", "-i", to_container_any(src), "-vf", f"select=eq(n\\,{frame})",
                    "-frames:v", "1", "-update", "1", to_container(img)], timeout=600)
    run_ffmpeg(["-y", "-loop", "1", "-t", f"{dur:.3f}", "-i", to_container_any(img),
                "-vf", (f"scale={w}:{h}:force_original_aspect_ratio=decrease,"
                         f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,fps={fps}"),
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-r", str(fps),
                to_container(out)], timeout=1800)
    return {"video": str(out)}


def flow_caption(payload: dict, jid: str):
    """M3: burn text into a clip (textfile-based drawtext, like _apply_text_overlays)."""
    src = _resolve_src(payload["source"])
    text = str(payload.get("text", "")).strip()
    if not text:
        raise ValueError("text required")
    start = float(payload.get("start", 0.0))
    end = payload.get("end")
    if end is None:
        end = _probe_summary(src)["duration_s"] or 0
        if not end:
            end = 1e9
    font = payload.get("font", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
    color = payload.get("color", "white")
    outline = int(payload.get("outline", 3))
    pos = payload.get("position", "bottom")
    fs = payload.get("font_size")
    if fs is None:
        hgt = _probe_summary(src).get("height") or 720
        fs = max(12, int(hgt * 0.05))  # ~5% of height
    else:
        fs = int(fs)
    tf = JOB_DIR / jid / "caption.txt"
    tf.write_text(text)
    posmap = {
        "top": "x=(w-text_w)/2:y=60",
        "bottom": "x=(w-text_w)/2:y=h-th-80",
        "center": "x=(w-text_w)/2:y=(h-text_h)/2",
        "topleft": "x=40:y=40",
        "topright": "x=w-text_w-40:y=40",
        "bottomleft": "x=40:y=h-th-80",
        "bottomright": "x=w-text_w-40:y=h-th-80",
    }
    xy = posmap.get(pos, posmap["bottom"])
    filters = []
    if payload.get("background_bar"):
        filters.append("drawbox=x=0:y=2*ih/3:w=iw:h=ih/3:color=black@0.55:t=fill")
    filters.append(f"drawtext=fontfile={font}:textfile={to_container(tf)}:fontsize={fs}:"
                   f"fontcolor={color}:borderw={outline}:bordercolor=black:{xy}:"
                   f"enable='between(t,{start:.2f},{float(end):.2f})'")
    out = JOB_DIR / jid / f"mp_{jid}_00001.mp4"
    run_ffmpeg(["-y", "-i", to_container_any(src), "-vf", ",".join(filters),
                "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                "-c:a", "copy", to_container(out)], timeout=1800)
    return {"video": str(out)}


# M1: |natural - duration| tolerance for assemble shot duration hold/trim.
DURATION_TOL_S = 0.1


def flow_animatic(payload: dict, jid: str):
    """Films B2: Tier-0 pacing gate (ffmpeg only, no GPU). Stitch storyboard
    keyframes into a preview cut with simulated camera moves (zoompan) + shot
    labels, so you can 'watch the whole scene in 20 s before burning 11 min/
    clip'. Per-shot: pre-scale to 3x (anti-jitter) -> zoompan move -> drawtext
    label; then concat + optional audio mux (-shortest)."""
    manifest = payload.get("shots") or payload.get("manifest")
    if not isinstance(manifest, list) or not manifest:
        raise ValueError("shots: non-empty list of {image, duration, move} required")
    width = int(payload.get("width", 1280))
    height = int(payload.get("height", 720))
    fps = int(payload.get("fps", 24))
    font = payload.get("font", FONT_BOLD)
    pre_w, pre_h = width * 3, height * 3  # 3x pre-scale (anti-jitter)
    job = JOB_DIR / jid
    segs = []
    total_s = 0.0
    for i, shot in enumerate(manifest):
        if not isinstance(shot, dict) or not shot.get("image"):
            raise ValueError(f"shots[{i}]: {{image, duration, move}} object required")
        img = _resolve_src(shot["image"])
        dur = float(shot.get("duration", 2.0))
        if dur <= 0:
            raise ValueError(f"shots[{i}].duration must be positive")
        move = str(shot.get("move", "static")).strip().lower()
        if move not in ANIMATIC_MOVES:
            raise ValueError(f"shots[{i}].move: unknown move '{move}' "
                             f"(valid: {', '.join(ANIMATIC_MOVES)})")
        frames = max(1, round(dur * fps))
        zoom = ANIMATIC_MOVES[move].format(frames=frames)
        label = f"Shot {i + 1} · {dur:.1f}s"
        lt = job / f"label_{i:02d}.txt"
        lt.write_text(label)
        seg = job / f"seg_{i:03d}.mp4"
        fs = max(16, height // 24)
        vf = (f"scale={pre_w}:{pre_h}:force_original_aspect_ratio=increase,"
              f"crop={pre_w}:{pre_h},"
              f"zoompan={zoom}:d={frames}:s={width}x{height}:fps={fps},"
              f"drawtext=fontfile={font}:textfile={to_container(lt)}:fontsize={fs}:"
              f"fontcolor=white:borderw=2:bordercolor=black:x=24:y=24")
        run_ffmpeg(["-y", "-i", to_container_any(img), "-vf", vf,
                    "-frames:v", str(frames), "-c:v", "libx264", "-crf", "18",
                    "-preset", "veryfast", "-pix_fmt", "yuv420p", "-r", str(fps),
                    to_container(seg)], timeout=900)
        segs.append(seg)
        total_s += dur
    # concat (identical-encode segments -> demuxer + stream copy)
    lst = job / "concat.txt"
    lst.write_text("".join(f"file '{to_container(s)}'\n" for s in segs))
    out = job / f"mp_{jid}_00001.mp4"
    cmd = ["-y", "-f", "concat", "-safe", "0", "-i", to_container(lst)]
    audio = payload.get("audio")
    if audio:
        ap = _resolve_src(audio)
        cmd += ["-i", to_container_any(ap), "-c:a", "aac", "-b:a", "192k", "-shortest"]
    cmd += ["-c:v", "copy", to_container(out)]
    run_ffmpeg(cmd, timeout=900)
    return {"video": str(out), "shots": len(segs),
            "duration_s": round(total_s, 3), "width": width, "height": height, "fps": fps}


def flow_extract_frame(payload: dict, jid: str):
    """Films B2: extract frame(s) from a video (ffmpeg only). Exactly one of:
    `frame` (int index), `time` (seconds), `positions` (list of
    'first'/'middle'/'last'), or `n` (int -> n frames evenly spaced across the
    duration). Returns PNG path(s). Used for frame-chaining (last clean frame
    -> next shot's start) and QC."""
    src = _resolve_src(payload["source"])
    job = JOB_DIR / jid
    frame = payload.get("frame")
    t = payload.get("time")
    positions = payload.get("positions")
    n = payload.get("n")
    if sum(x is not None for x in (frame, t, positions, n)) != 1:
        raise ValueError("provide exactly one of: frame (int), time (s), "
                         "positions (list), n (int even-spacing)")
    dur = _probe_summary(src)["duration_s"] or 0.0
    if not dur:
        raise ValueError("source has no video duration")
    outs = []
    if frame is not None:
        fi = int(frame)
        out = job / f"frame_{fi:05d}.png"
        run_ffmpeg(["-y", "-i", to_container_any(src), "-vf", f"select=eq(n\\,{fi})",
                    "-frames:v", "1", "-update", "1", to_container(out)], timeout=600)
        if not out.exists():
            raise ValueError(f"frame {fi} not found in source (out of range?)")
        outs.append(out)
    elif t is not None:
        ts = float(t)
        out = job / f"frame_t{ts:08.3f}.png"
        run_ffmpeg(["-y", "-ss", f"{ts:.3f}", "-i", to_container_any(src),
                    "-frames:v", "1", "-update", "1", to_container(out)], timeout=600)
        if not out.exists():
            raise ValueError(f"no frame at t={ts:.3f} (past the last decodable frame?)")
        outs.append(out)
    else:
        # positions: list of 'first'/'middle'/'last', or n for even spacing
        if positions is not None:
            pts = []
            for p in positions:
                p = str(p).strip().lower()
                if p == "first":
                    pts.append(0.0)
                elif p == "middle":
                    pts.append(dur / 2.0)
                elif p == "last":
                    # clamp 100 ms before the end (same fix as B3's _even_frame_times):
                    # -ss past the last decodable frame yields no frame
                    pts.append(max(0.0, dur - 0.1))
                else:
                    raise ValueError(f"positions: unknown '{p}' (first/middle/last)")
        else:
            # n: even spacing — n frames across the duration (inclusive ends);
            # last clamped 100 ms before the end (B3 fix — see _even_frame_times)
            n = max(2, int(n))
            pts = [dur * k / (n - 1) for k in range(n)]
            pts[-1] = max(0.0, dur - 0.1)
        for k, ts in enumerate(pts):
            out = job / f"frame_{k:02d}_{ts:08.3f}.png"
            run_ffmpeg(["-y", "-ss", f"{ts:.3f}", "-i", to_container_any(src),
                        "-frames:v", "1", "-update", "1", to_container(out)], timeout=600)
            if not out.exists():
                raise ValueError(f"no frame at t={ts:.3f} (seek past last decodable frame?)")
            outs.append(out)
    return {"frames": [str(o) for o in outs], "count": len(outs)}


# ------------------------------------------------------------------ Films B3/B5:
# shared even-spacing frame extraction (B3 /qc_montage hstack + B5 /montage grid
# both pull their frames from here).

def _even_frame_times(dur: float, n: int) -> list:
    """n timestamps evenly spaced across [0, dur], inclusive ends. The last is
    clamped back 100 ms (not 40) so it is safely BEFORE the last decodable frame
    at any common frame rate — `-ss` past the final frame yields no frame."""
    n = max(2, int(n))
    pts = [dur * k / (n - 1) for k in range(n)]
    pts[-1] = max(0.0, dur - 0.1)
    return pts


def _extract_even_frames(src, job, n: int, prefix: str = "qc"):
    """Extract n evenly-spaced frames from a video (ffmpeg only). Returns
    (list[Path], list[float] timestamps). Shared by /qc_montage (B3) and
    /montage (B5)."""
    dur = _probe_summary(src)["duration_s"] or 0.0
    if not dur:
        raise ValueError("source has no video duration")
    pts = _even_frame_times(dur, n)
    outs = []
    for k, ts in enumerate(pts):
        out = job / f"{prefix}_{k:02d}_{ts:08.3f}.png"
        run_ffmpeg(["-y", "-ss", f"{ts:.3f}", "-i", to_container_any(src),
                    "-frames:v", "1", "-update", "1", to_container(out)], timeout=600)
        outs.append(out)
    return outs, pts


def _resolve_motion_source(value) -> Path:
    """Resolve a video only within the established read-only media roots."""
    if not isinstance(value, (str, Path)) or len(str(value)) > 512:
        raise ValueError("motion QC source must be a bounded media path")
    src = _resolve_src(value)
    roots = (RUN_DIR.resolve(), BASEDIR.resolve())
    if not any(root == src or root in src.parents for root in roots):
        raise ValueError("motion QC source must be inside the media run or basedir")
    return src


def _motion_frame_paths(src: Path, job: Path, max_frames: int):
    """Sample a video evenly with ffmpeg and return PNGs plus source indices."""
    probe = _probe_summary(src)
    if not probe.get("width") or not probe.get("height") or not probe.get("duration_s"):
        raise ValueError("motion QC source must be a decodable video")
    total = probe.get("frames")
    if not isinstance(total, int) or total < 2:
        fps = probe.get("fps") or 0
        if not fps:
            raise ValueError("motion QC needs a video frame count or frame rate")
        total = max(2, round(probe["duration_s"] * fps))
    step = max(1, math.ceil(total / max_frames))
    # ffmpeg runs as the ComfyUI user, while this orchestrator creates nested
    # directories as root.  Use the shared confined-writable-directory helper
    # so the PNG muxer can create its frame files.
    frame_dir = _writable_media_dir(
        job / "motion_frames", root=job, exact=True, label="motion QC")
    for old in frame_dir.glob("frame_*.png"):
        old.unlink()
    pattern = frame_dir / "frame_%05d.png"
    run_ffmpeg([
        "-y", "-i", to_container_any(src), "-vf",
        f"select=not(mod(n\\,{step})),scale={motion_qc_lib.ANALYSIS_WIDTH}:"
        f"{motion_qc_lib.ANALYSIS_MAX_HEIGHT}:force_original_aspect_ratio=decrease",
        "-vsync", "0", "-frames:v", str(max_frames), to_container(pattern),
    ], timeout=1800)
    paths = sorted(frame_dir.glob("frame_*.png"))
    if len(paths) < 2:
        raise ValueError("motion QC could not decode at least two frames")
    indices = list(range(0, total, step))[:len(paths)]
    return paths, indices, probe


def flow_motion_qc(payload: dict, jid: str):
    """CPU-only deterministic motion analysis for any approved video source."""
    from PIL import Image

    options = motion_qc_lib.normalize_options(
        payload, default_enabled=True, require_direction=True)
    if not options["enabled"]:
        raise ValueError("motion QC must be enabled")
    src = _resolve_motion_source(payload["source"])
    job = JOB_DIR / jid
    job.mkdir(parents=True, exist_ok=True)
    paths, source_indices, probe = _motion_frame_paths(src, job, options["max_frames"])
    images = []
    for path in paths:
        with Image.open(path) as image:
            images.append(image.convert("RGB"))
    report = motion_qc_lib.analyze_frames(images, options)
    report["source_frame_indices"] = source_indices
    report["video_probe"] = {
        key: probe.get(key) for key in
        ("width", "height", "fps", "frames", "duration_s", "video_codec")
    }
    output = job / "motion_qc.json"
    ab.atomic_write_text(output, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return {
        "report": str(output), "motion_status": report["status"],
        "method": report["method"], "frames_analyzed": report["frames_analyzed"],
        "direction": report["direction"], "direction_score": report["direction_score"],
        "reverse_fraction": report["reverse_fraction"],
        "visual_review": "pending_visual_review",
    }


def flow_qc_montage(payload: dict, jid: str):
    """Films B3: clip QC montage (ffmpeg only). video -> n even-spaced frames
    (first/middle/last for n=3) -> a SINGLE hstack PNG with index labels, so one
    image -> one vision call (the existing montage subagent pattern). Shares the
    frame-extraction helper with B5 /montage."""
    src = _resolve_src(payload["source"])
    job = JOB_DIR / jid
    n = int(payload.get("n", 3))
    if not 2 <= n <= 12:
        raise ValueError("n: 2..12")
    label = bool(payload.get("label", True))
    cell_w = int(payload.get("width", 480))
    cell_h = int(payload.get("height", 270))
    frames, times = _extract_even_frames(src, job, n, prefix="qc")
    out = job / "qc_montage.png"
    # per-frame: scale to the cell size, optional index+timestamp label; then hstack
    parts = []
    for i, (f, ts) in enumerate(zip(frames, times)):
        lbl = f"{i}  {ts:.1f}s" if label else ""
        dt = (f",drawtext=text='{lbl}':x=8:y=8:fontsize=22:fontcolor=white"
              f":box=1:boxcolor=black@0.6:boxborderw=6" if lbl else "")
        parts.append(f"[{i}:v]scale={cell_w}:{cell_h}{dt}[v{i}]")
    fc = ";".join(parts) + ";" + "".join(f"[v{i}]" for i in range(n)) + f"hstack=inputs={n}[out]"
    inputs = []
    for f in frames:
        inputs += ["-i", to_container_any(f)]
    run_ffmpeg(["-y"] + inputs +
               ["-filter_complex", fc, "-map", "[out]", to_container(out)], timeout=600)
    return {"image": str(out), "frames": n,
            "timestamps": [round(t, 3) for t in times]}


def flow_montage(payload: dict, jid: str):
    """Films B5: generic video -> montage grid (ffmpeg only). Any video + n
    (default 9, a 3x3 grid) + label (bool, default true) -> a GRID PNG of n
    even-spaced frames (cols=ceil(sqrt(n)), rows=ceil(n/cols); the last row is
    padded with black cells so vstack is uniform). Fun tool + long-render review.
    Reuses the B3 even-spacing frame-extraction helper."""
    import math
    src = _resolve_src(payload["source"])
    job = JOB_DIR / jid
    n = int(payload.get("n", 9))
    if not 2 <= n <= 36:
        raise ValueError("n: 2..36")
    label = bool(payload.get("label", True))
    cell_w = int(payload.get("width", 480))
    cell_h = int(payload.get("height", 270))
    frames, times = _extract_even_frames(src, job, n, prefix="mg")
    cols = math.ceil(math.sqrt(n))
    rows = math.ceil(n / cols)
    total = cols * rows
    pad = total - n
    # pad the last row with black cells so every row is `cols` wide (vstack-safe)
    pad_frames = []
    for p in range(pad):
        pf = job / f"mg_pad_{p:02d}.png"
        run_ffmpeg(["-y", "-f", "lavfi", "-i", f"color=c=black:s={cell_w}x{cell_h}",
                    "-frames:v", "1", to_container(pf)], timeout=60)
        pad_frames.append(pf)
    all_frames = frames + pad_frames
    # per-frame: scale + optional label (pad cells get no label); hstack per row;
    # vstack the rows
    parts = []
    for i, f in enumerate(all_frames):
        is_pad = i >= n
        ts = times[i] if i < n else 0.0
        lbl = f"{i}  {ts:.1f}s" if (label and not is_pad) else ""
        dt = (f",drawtext=text='{lbl}':x=8:y=8:fontsize=22:fontcolor=white"
              f":box=1:boxcolor=black@0.6:boxborderw=6" if lbl else "")
        parts.append(f"[{i}:v]scale={cell_w}:{cell_h}{dt}[v{i}]")
    row_filters = []
    for r in range(rows):
        row_inputs = "".join(f"[v{r * cols + c}]" for c in range(cols))
        row_filters.append(f"{row_inputs}hstack=inputs={cols}[row{r}]")
    fc = ";".join(parts) + ";" + ";".join(row_filters) + ";" + \
        "".join(f"[row{r}]" for r in range(rows)) + f"vstack=inputs={rows}[out]"
    out = job / "montage.png"
    inputs = []
    for f in all_frames:
        inputs += ["-i", to_container_any(f)]
    run_ffmpeg(["-y"] + inputs +
               ["-filter_complex", fc, "-map", "[out]", to_container(out)], timeout=600)
    return {"image": str(out), "frames": n, "grid": f"{cols}x{rows}",
            "timestamps": [round(t, 3) for t in times]}


def flow_montage_image(payload: dict, jid: str):
    """T1: still-image montage (contact sheet / review grid from N panel images).

    Accepts a list of image paths (standard input semantics: GPU-host absolute,
    run-dir-relative, or staging upload). Produces a grid PNG of rows×cols with
    optional index labels (same style as media_qc_montage). n = 2..36.
    Uses ffmpeg tile filter (no PIL dependency in the pipeline container).
    """
    import math
    images = payload.get("images")
    if not isinstance(images, list) or not images:
        raise ValueError("images must be a non-empty list of paths")
    n = len(images)
    if not 2 <= n <= 36:
        raise ValueError(f"images: 2..36 (got {n})")
    cols = payload.get("cols")
    rows = payload.get("rows")
    if cols is not None:
        cols = int(cols)
        if cols < 1:
            raise ValueError("cols must be >= 1")
    if rows is not None:
        rows = int(rows)
        if rows < 1:
            raise ValueError("rows must be >= 1")
    if cols is None and rows is None:
        cols = math.ceil(math.sqrt(n))
        rows = math.ceil(n / cols)
    elif cols is None:
        cols = math.ceil(n / rows)
    elif rows is None:
        rows = math.ceil(n / cols)
    total = cols * rows
    if total < n:
        raise ValueError(f"cols x rows = {total} < n = {n}")
    cell_w = int(payload.get("width", 480))
    cell_h = int(payload.get("height", 270))
    label = bool(payload.get("label", True))
    gutter = int(payload.get("gutter", 4))
    job = JOB_DIR / jid
    # Resolve all input images (standard input semantics)
    resolved = []
    for p in images:
        src = _resolve_src(p)
        # Validate it's an image (ffprobe check: decodable video stream with
        # dimensions — a still image reports one video stream, duration 0).
        if not _probe_has_video_stream(_probe_summary(src)):
            raise ValueError(f"not an image: {p}")
        resolved.append(src)
    # Pad with black cells if needed
    pad = total - n
    pad_frames = []
    for p in range(pad):
        pf = job / f"mi_pad_{p:02d}.png"
        run_ffmpeg(["-y", "-f", "lavfi", "-i", f"color=c=black:s={cell_w}x{cell_h}",
                    "-frames:v", "1", to_container(pf)], timeout=60)
        pad_frames.append(pf)
    all_frames = resolved + pad_frames
    # Per-frame: scale to cell size + optional index label + gutter padding;
    # then hstack/vstack the rows.
    # Gutter: each cell is padded by `gutter` px on the right and bottom
    # (black), creating a uniform gap between cells.
    parts = []
    for i, f in enumerate(all_frames):
        is_pad = i >= n
        lbl = str(i) if (label and not is_pad) else ""
        dt = (f",drawtext=text='{lbl}':x=8:y=8:fontsize=22:fontcolor=white"
              f":box=1:boxcolor=black@0.6:boxborderw=6" if lbl else "")
        if gutter > 0:
            pad_f = (f",pad={cell_w + gutter}:{cell_h + gutter}:0:0:black"
                     if not is_pad else
                     f",pad={cell_w + gutter}:{cell_h + gutter}:0:0:black")
        else:
            pad_f = ""
        parts.append(f"[{i}:v]scale={cell_w}:{cell_h}{dt}{pad_f}[v{i}]")
    row_filters = []
    row_labels = []
    for r in range(rows):
        row_inputs = "".join(f"[v{r * cols + c}]" for c in range(cols))
        if cols == 1:
            # single column: the row IS the cell (hstack needs >= 2 inputs);
            # null passthrough keeps row_filters non-empty so the
            # filtergraph has no empty ';'-joined segment (ffmpeg: "No such
            # filter: ''").
            row_filters.append(f"[v{r * cols}]null[row{r}]")
            row_labels.append(f"row{r}")
        elif rows == 1:
            # single row: hstack writes the final output directly
            # (vstack needs >= 2 inputs)
            row_filters.append(f"{row_inputs}hstack=inputs={cols}[out]")
            row_labels.append("out")
        else:
            row_labels.append(f"row{r}")
            row_filters.append(f"{row_inputs}hstack=inputs={cols}[row{r}]")
    if rows == 1:
        fc = ";".join(parts) + ";" + ";".join(row_filters)
    else:
        fc = ";".join(parts) + ";" + ";".join(row_filters) + ";" + \
            "".join(f"[{lbl}]" for lbl in row_labels) + f"vstack=inputs={rows}[out]"
    out = job / "montage_image.png"
    inputs = []
    for f in all_frames:
        inputs += ["-i", to_container_any(f)]
    run_ffmpeg(["-y"] + inputs +
               ["-filter_complex", fc, "-map", "[out]", to_container(out)], timeout=600)
    return {"image": str(out), "cells": n, "grid": f"{cols}x{rows}"}


def flow_upscale_image(payload: dict, jid: str):
    """T2: still-image upscaler (SeedVR2 quality / 4xUltrasharp fast).

    Reuses the existing video-upscale ComfyUI models on a single still input.
    The image is staged into ComfyUI's input dir, processed via the appropriate
    pipeline, and the output is copied to the job dir.
    """
    src = _resolve_src(payload["image"])
    probe = _probe_summary(src)
    if not _probe_has_video_stream(probe):
        raise ValueError(f"not an image: {payload['image']}")
    pipeline = payload.get("pipeline", "a2")
    resolution = int(payload.get("resolution", 1080))
    seed = int(payload.get("seed", 42))
    noise_scale = float(payload.get("noise_scale", 0.0))
    prefix = f"mp_{jid}_upimg"
    # Stage the image into ComfyUI's input directory (always via docker cp,
    # since the input is a GPU-host / run-dir-relative / staging path).
    img_name = f"{jid}_input{src.suffix}"
    r = subprocess.run(["docker", "cp", str(src), f"{CONTAINER}:/basedir/input/{img_name}"],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"stage image to comfy input failed: {r.stderr[-500:]}")
    if pipeline == "b":
        workflow = wf.upscale_image_seedvr2(img_name, resolution, noise_scale,
                                            seed=seed, prefix=prefix)
    elif pipeline == "a2":
        # For a2, compute target dims preserving aspect ratio
        sw = int(probe.get("width") or 0)
        sh = int(probe.get("height") or 0)
        if not sw or not sh:
            raise ValueError("no video stream found (not an image?)")
        if sw >= sh:
            w, h = resolution, max(1, round(sh * resolution / sw / 2) * 2)
        else:
            h, w = resolution, max(1, round(sw * resolution / sh / 2) * 2)
        workflow = wf.upscale_image_ultrasharp(img_name, w, h, prefix=prefix)
    else:
        raise ValueError(f"unknown pipeline {pipeline!r} (expected 'a2' or 'b')")
    with GPU_LOCK:
        res = cc.comfy_run(workflow, timeout=7200)
    paths = copy_comfy_outputs(jid, res["outputs"], prefix)
    if not paths:
        raise RuntimeError("no image output found")
    out_path = Path(paths[0])
    # Get output dimensions
    out_probe = _probe_summary(out_path)
    width = int(out_probe.get("width") or 0)
    height = int(out_probe.get("height") or 0)
    return {"image": str(out_path), "width": width, "height": height}


def flow_separate_stems(payload: dict, jid: str):
    """T3: stem separation (demucs). Exposes the demucs model already in the
    pipeline (used internally by the transcribe flow) as a first-class job.

    Four-stem mode (default): vocals + accompaniment (drums+bass+other combined).
    six_stems=true: vocals, drums, bass, other (four stems from demucs).
    """
    src = _resolve_src(payload["audio"])
    probe = _probe_summary(src)
    if not _probe_has_audio_stream(probe):
        raise ValueError(f"no audio track: {payload['audio']}")
    model = payload.get("model", "htdemucs")
    if model not in ("htdemucs", "htdemucs_ft"):
        raise ValueError(f"model must be 'htdemucs' or 'htdemucs_ft' (got {model!r})")
    six_stems = bool(payload.get("six_stems", False))
    out_host = JOB_DIR / jid
    out_container = f"{JOB_DIR_CONTAINER}/{jid}"
    # Run demucs in the transcribe venv (which has demucs installed)
    args = ["--path", to_container(src), "--out-dir", out_container,
            "--model", model, "--six-stems", str(six_stems).lower()]
    with GPU_LOCK:
        _ensure_vram_headroom("transcribe", jid)  # demucs needs ~4 GiB VRAM
        run_worker("separate_stems_worker.py", args, timeout=3600)
    # Collect outputs
    if six_stems:
        stems = {}
        for name in ("vocals", "drums", "bass", "other"):
            p = out_host / "stems" / f"{name}.wav"
            if not p.exists():
                raise RuntimeError(f"expected stem missing: {p}")
            stems[name] = str(p)
        return stems
    else:
        vocals = out_host / "stems" / "vocals.wav"
        accompaniment = out_host / "stems" / "accompaniment.wav"
        if not vocals.exists():
            raise RuntimeError(f"vocals stem missing: {vocals}")
        if not accompaniment.exists():
            raise RuntimeError(f"accompaniment stem missing: {accompaniment}")
        return {"vocals": str(vocals), "accompaniment": str(accompaniment)}


def flow_lipsync(payload: dict, jid: str):
    """Films B4: lip-sync (MuseTalk v1.5, dedicated GPU 1 worker container).
    video + wav (+ face_box optional [x1,y1,x2,y2]) -> clip with the lower
    face re-animated to the audio (upper face untouched; the source audio is
    muxed in unchanged). Output duration ~= audio length (MuseTalk generates
    one frame per audio chunk; audio longer than the video cycles the face —
    keep the line shorter than the shot)."""
    video = _resolve_src(payload["video"])
    audio = _resolve_src(payload["audio"])
    vi = _probe_summary(video)
    if not vi["duration_s"] or not vi["width"]:
        raise ValueError("video has no video stream")
    ai = _probe_summary(audio)
    if not ai["audio_codecs"]:
        raise ValueError("audio has no audio stream")
    face_box = payload.get("face_box")
    fb = None
    if face_box is not None:
        try:
            fb = [int(x) for x in face_box]
        except (TypeError, ValueError):
            raise ValueError("face_box must be [x1,y1,x2,y2] pixel ints")
        if len(fb) != 4 or any(x < 0 for x in fb) or fb[2] <= fb[0] or fb[3] <= fb[1]:
            raise ValueError("face_box must be [x1,y1,x2,y2] with x2>x1 and y2>y1")
    save_coord = bool(payload.get("save_coord", False))
    if not _musetalk_running():
        raise RuntimeError(
            f"musetalk worker container is not running "
            f"(docker compose -f compose/comfyui.yml --profile image up -d {MUTETALK_CONTAINER})")
    job = JOB_DIR / jid
    # Stage the inputs under stable names (the job dir is 777 and mounted into
    # the musetalk container at the same host path) so the run is deterministic
    # and all MuseTalk outputs land in the job dir.
    vid_in = job / "input" / "lipsync_src.mp4"
    aud_in = job / "input" / "lipsync_audio.wav"
    shutil.copy2(video, vid_in)
    shutil.copy2(audio, aud_in)
    cfg = job / "musetalk_config.yaml"
    lines = ["task_0:",
             f'  video_path: "{vid_in}"',
             f'  audio_path: "{aud_in}"']
    if fb is not None:
        lines.append(f"  face_box: [{fb[0]},{fb[1]},{fb[2]},{fb[3]}]")
    cfg.write_text("\n".join(lines) + "\n")
    with GPU_LOCK:
        _ensure_vram_headroom("lipsync", jid)
        result_dir = job / "musetalk_results"
        cmd = ["docker", "exec", "-w", MUTETALK_CWD,
               "-e", "TORCH_FORCE_NO_WEIGHTS_ONLY_LOAD=1",
               MUTETALK_CONTAINER, MUTETALK_PY, "-m", "scripts.inference",
               "--inference_config", str(cfg),
               "--result_dir", str(result_dir),
               "--unet_model_path", MUTETALK_UNET,
               "--unet_config", MUTETALK_UNET_CFG,
               "--version", "v15",
               "--ffmpeg_path", MUTETALK_FFMPEG_DIR,
               "--batch_size", "8",
               "--output_vid_name", "lipsync.mp4"]
        if save_coord:
            cmd.append("--saved_coord")
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=MUTETALK_TIMEOUT_S)
        # MuseTalk swallows per-task exceptions (prints the error, exits 0) —
        # surface it in the job error instead of an opaque "no output".
        err_line = next((l for l in r.stdout.splitlines()
                         if l.startswith("Error occurred during processing")), None)
        if r.returncode != 0:
            raise RuntimeError(f"musetalk inference failed: "
                               f"{(r.stderr or r.stdout)[-2000:]}")
        for line in r.stdout.strip().splitlines()[-12:]:
            logger.info("musetalk: %s", line)
    out = result_dir / "v15" / "lipsync.mp4"
    if not out.is_file():
        raise RuntimeError(f"musetalk produced no output (expected {out})"
                           + (f" — {err_line}" if err_line else ""))
    final = job / "lipsync.mp4"
    shutil.copy2(out, final)
    info = _probe_summary(final)
    res = {"video": str(final), "duration_s": info["duration_s"],
           "width": info["width"], "height": info["height"],
           "audio_codecs": info["audio_codecs"]}
    if save_coord:
        pkl = job / "lipsync_src.pkl"
        if pkl.is_file():
            res["face_boxes"] = str(pkl)
    return res


def flow_assemble(payload: dict, jid: str):
    """ffmpeg (in-container): normalize shots, concat, mix audio tracks, output final mp4.

    Backward compatible: string-array shots + single sfx path behave exactly as
    before. New: object shots {path, in?, out?, duration?} (still + duration =
    static clip), sfx as a list of {path, at} for timestamped placement, vo_start
    (VO offset from t=0), loudnorm (EBU R128 on the final mix).

    M1: for object shots with `duration`, in/out define the source window first
    and `duration` then applies to the resulting clip: hold the last frame
    (tpad=stop_mode=clone) when duration > natural, trim the tail when
    duration < natural (tolerance 0.1 s). Every adjustment is reported in the
    job result AND the ledger row as `duration_adjustments` (omitted when no
    shot requested a duration). With upscale_each the adjustment happens
    BEFORE upscaling — the held/trimmed clip is upscaled in one pass.
    M5: in-flight progress (stage/completed/total/label) is exposed on
    GET /jobs/{id}; the terminal progress lands in the result + ledger row.
    """
    shots = payload["shots"]
    vo, music, sfx = payload.get("vo"), payload.get("music"), payload.get("sfx")
    width = int(payload.get("width", 1920))
    height = int(payload.get("height", 1080))
    fps = int(payload.get("fps", 24))
    text_overlays = payload.get("text_overlays", []) or []
    out_host = JOB_DIR / jid / "final.mp4"
    out = to_container(out_host)
    upscale_each = bool(payload.get("upscale_each", False))
    n_shots = len(shots)

    def _progress(stage, completed, label):
        """M5: in-memory in-flight progress (dies with the job; the terminal
        progress in the result/ledger row is the durable record)."""
        JOBS[jid]["progress"] = {"stage": stage, "completed": completed,
                                 "total": n_shots, "label": label}

    def _result():
        r = {"video": _apply_text_overlays(out_host, text_overlays, jid)}
        if adjustments:
            r["duration_adjustments"] = adjustments
        r["progress"] = {"stage": "done", "completed": n_shots, "total": n_shots}
        return r

    def resolve(p):
        p = Path(p)
        return p if p.is_absolute() else RUN_DIR / p

    # 1. Normalize each shot (scale/pad/fps) and apply in/out + M1 duration
    #    hold/trim. Runs BEFORE the optional per-shot upscale so the
    #    held/trimmed clip is upscaled in one pass (M1 rule 5).
    norm = []
    adjustments = []
    for i, s in enumerate(shots):
        spec = _shot_spec(s)
        frame_range = _frame_range(spec)
        sp_host = resolve(spec["path"])
        if not sp_host.exists():
            raise FileNotFoundError(f"shot not found: {sp_host}")
        sp = to_container_any(sp_host)
        n_host = JOB_DIR / jid / f"norm_{i:02d}.mp4"
        n = to_container(n_host)
        cmd = ["-y"]
        vf_hold = ""
        vf_frame = ""
        if not _is_video(sp_host):
            if frame_range is not None:
                raise ValueError(f"shot {i}: frame ranges require a video source")
            # Still image: no duration keeps today's behavior (1-frame ~0s clip);
            # explicit duration renders a pixel-static clip (M2 logic).
            if spec["duration"] is not None:
                cmd += ["-loop", "1", "-t", f"{float(spec['duration']):.3f}"]
            cmd += ["-i", sp]
        else:
            cmd += ["-i", sp]
            if frame_range is not None:
                if any(spec[key] is not None for key in ("in", "out", "duration")):
                    raise ValueError(
                        f"shot {i}: frame ranges cannot be combined with in/out/duration")
                start_frame, end_frame = frame_range
                vf_frame = (f"trim=start_frame={start_frame}:end_frame={end_frame},"
                            "setpts=PTS-STARTPTS,")
            in_s = float(spec["in"]) if spec["in"] is not None else 0.0
            if spec["in"] is not None:
                cmd += ["-ss", f"{in_s:.3f}"]
            # M1: in/out define the source window first; `duration` then applies
            # to the resulting clip (natural length of that window).
            window_s = None
            if spec["out"] is not None:
                window_s = float(spec["out"]) - in_s
                if window_s <= 0:
                    raise ValueError(f"shot {i}: non-positive trim duration")
            if spec["duration"] is not None:
                req_s = float(spec["duration"])
                if req_s <= 0:
                    raise ValueError(f"shot {i}: non-positive duration")
                if window_s is None:
                    window_s = max(0.0, _probe_duration_s(sp_host) - in_s)
                if abs(window_s - req_s) <= DURATION_TOL_S:
                    applied, held_s, trimmed_s = "none", None, None
                    # `out` still defines the source window when duration
                    # matches it; omitting -t here would return the whole clip.
                    if spec["out"] is not None:
                        cmd += ["-t", f"{window_s:.3f}"]
                elif req_s > window_s:
                    # Hold the last frame for the shortfall (the
                    # production-proven tpad=stop_mode=clone fix-forward).
                    applied, held_s, trimmed_s = "hold", req_s - window_s, None
                    if spec["out"] is not None:
                        cmd += ["-t", f"{window_s:.3f}"]
                    vf_hold = f",tpad=stop_mode=clone:stop_duration={held_s:.3f}"
                else:
                    applied, held_s, trimmed_s = "trim", None, window_s - req_s
                    cmd += ["-t", f"{req_s:.3f}"]
                adj = {"shot": i, "natural_s": round(window_s, 3),
                       "requested_s": round(req_s, 3), "applied": applied}
                if held_s is not None:
                    adj["held_s"] = round(held_s, 3)
                if trimmed_s is not None:
                    adj["trimmed_s"] = round(trimmed_s, 3)
                adjustments.append(adj)
            elif spec["out"] is not None:
                cmd += ["-t", f"{window_s:.3f}"]
        cmd += ["-vf",
                vf_frame + f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
                f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps}{vf_hold}",
                "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p"]
        if frame_range is not None:
            cmd += ["-frames:v", str(frame_range[1] - frame_range[0])]
        cmd += ["-an", n]
        run_ffmpeg(cmd, timeout=1800)
        norm.append(n)
        _progress("normalize" if upscale_each else "assemble", i + 1,
                  f"{'normalize ' if upscale_each else ''}shot {i + 1}/{n_shots}")

    # 2. Optionally B-upscale (SeedVR2) each normalized shot for 1080p-quality
    #    assembly — AFTER the M1 duration adjustment (one pass per clip).
    if upscale_each:
        res = int(payload.get("upscale_resolution", 1080))
        ns = float(payload.get("upscale_noise_scale", 0.0))
        ufps = int(payload.get("upscale_fps", fps))
        useed = int(payload.get("upscale_seed", 42))
        up = []
        for i, n in enumerate(norm):
            up.append(_upscale_shot(n, jid, i, res, ns, ufps, useed))
            _progress("upscale", i + 1, f"upscale shot {i + 1}/{n_shots}")
        norm = up

    _progress("concat", n_shots, "concat")
    concat_list_host = JOB_DIR / jid / "concat.txt"
    concat_list = to_container(concat_list_host)
    concat_list_host.write_text("".join(f"file '{n}'\n" for n in norm))
    video_only_host = JOB_DIR / jid / "video_only.mp4"
    video_only = to_container(video_only_host)
    # Films B2: optional grade (3D LUT + temporal grain) applied to the final
    # concat in the same re-encode pass (no extra generation pass).
    grade = _grade_filter(payload)
    concat_cmd = ["-y", "-f", "concat", "-safe", "0", "-i", concat_list]
    if grade:
        concat_cmd += ["-vf", grade]
    concat_cmd += ["-c:v", "libx264", "-preset", "fast", "-crf", "18", video_only]
    run_ffmpeg(concat_cmd, timeout=1800)

    _progress("finalize", n_shots, "finalize")
    vo_start = float(payload.get("vo_start", 0.0) or 0.0)
    loudnorm = str(payload.get("loudnorm", "false")).strip().lower() in ("1", "true", "yes", "on")

    # Audio inputs: (host_path, volume, label, delay_s). Old-style calls (string
    # vo/music/sfx) produce exactly the same graph as before.
    inputs = []
    if vo:
        vp = resolve(vo)
        if not vp.exists():
            raise FileNotFoundError(f"vo not found: {vp}")
        inputs.append((vp, float(payload.get("vo_volume", 1.0)), "vo", vo_start))
    if music:
        mp = resolve(music)
        if not mp.exists():
            raise FileNotFoundError(f"music not found: {mp}")
        inputs.append((mp, float(payload.get("music_volume", 0.35)), "music", 0.0))
    sfx_vol = float(payload.get("sfx_volume", 0.9))
    if sfx:
        if isinstance(sfx, str):
            sfx_entries = [{"path": sfx, "at": 0.0}]
        elif isinstance(sfx, list):
            sfx_entries = []
            for e in sfx:
                if isinstance(e, str):
                    sfx_entries.append({"path": e, "at": 0.0})
                elif isinstance(e, dict) and e.get("path"):
                    sfx_entries.append({"path": e["path"], "at": float(e.get("at", 0.0))})
                else:
                    raise ValueError(f"bad sfx entry: {e!r}")
        else:
            raise ValueError("sfx must be a path or a list of paths/{path, at}")
        for k, e in enumerate(sfx_entries):
            sp = resolve(e["path"])
            if not sp.exists():
                raise FileNotFoundError(f"sfx not found: {sp}")
            inputs.append((sp, sfx_vol, f"sfx{k}", e["at"]))
    if not inputs:
        shutil.copy2(video_only_host, out_host)
        return _result()

    cmd = ["-y", "-i", video_only]
    filters, labels = [], []
    for i, (p, v, l, delay) in enumerate(inputs):
        cmd += ["-i", to_container_any(p)]
        f = f"[{i + 1}:a]aresample=44100,aformat=channel_layouts=stereo,volume={v}"
        if delay > 0:
            ms = int(delay * 1000)
            f += f",adelay={ms}|{ms}"
        f += f"[a{l}]"
        filters.append(f)
        labels.append(l)
    mix = f"{''.join(f'[a{l}]' for l in labels)}amix=inputs={len(labels)}:duration=longest:dropout_transition=0:normalize=0"
    if loudnorm:
        mix += ",loudnorm=I=-16:TP=-1.5:LRA=11"
    # apad: audio must never be the shortest stream, else -shortest truncates
    # the video to the audio length. Video length is the source of truth.
    mix += ",apad,alimiter=limit=0.95[aout]"
    run_ffmpeg(cmd + ["-filter_complex", ";".join(filters + [mix]),
                      "-map", "0:v", "-map", "[aout]", "-c:v", "copy",
                      "-c:a", "aac", "-b:a", "192k", "-shortest", out])
    return _result()


# ------------------------------------------------------------------ audiobooks
# Book ingestion is deterministic and CPU-only.  Narration reuses the existing
# XTTS worker; ffmpeg writes one chaptered M4B only after every chapter has a
# valid audio stream.  The manifest is saved after every unit so a new job can
# resume from a previous job directory without restarting the whole book.


def _writable_media_dir(path: Path, *, root: Path | None = None,
                        exact: bool = False, label: str = "media") -> Path:
    """Create a confined media subdirectory writable by ComfyUI's uid 1024."""
    path = Path(path)
    absolute = Path(os.path.abspath(path))

    def check_confined():
        if path.is_symlink() or (exact and path.resolve() != absolute):
            raise RuntimeError(f"{label} directory must not contain symlinks: {path}")
        if root is not None:
            root_path = Path(root).resolve()
            resolved = path.resolve()
            if resolved != root_path and root_path not in resolved.parents:
                raise RuntimeError(f"{label} directory escapes its work root: {path}")

    check_confined()
    path.mkdir(parents=True, exist_ok=True)
    check_confined()
    try:
        path.chmod(0o777)
    except OSError as e:
        # The host user may not own a directory created by _mkdir_job (uid
        # 1024), while the pipeline container is root.  Use the same docker
        # fallback as the existing job setup when direct chmod is not allowed.
        try:
            r = subprocess.run(["docker", "exec", "-u", "comfy", CONTAINER,
                                "chmod", "777", to_container_any(str(path))],
                               capture_output=True, text=True, timeout=30)
        except Exception:
            r = None
        if r is None or r.returncode != 0:
            detail = r.stderr[-300:] if r is not None else str(e)
            raise RuntimeError(f"could not make {label} directory writable: {path}: {detail}") from e
    return path


def _audiobook_writable_dir(path: Path, *, root: Path | None = None,
                            exact: bool = False) -> Path:
    """Backward-compatible audiobook wrapper for the shared writable helper."""
    return _writable_media_dir(path, root=root, exact=exact, label="audiobook")


def _audiobook_bool(value, default=False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def _audiobook_int(value, name: str, default: int, minimum: int, maximum: int) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
        value = int(value)
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as e:
        raise ValueError(f"{name} must be an integer in {minimum}..{maximum}") from e
    if not minimum <= result <= maximum:
        raise ValueError(f"{name} must be an integer in {minimum}..{maximum}")
    return result


def _validate_audiobook_payload(payload: dict, require_source: bool = True) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("audiobook payload must be a JSON object")
    p = dict(payload)
    resume = str(p.get("resume_job_id") or "").strip()
    if resume and not AUDIOBOOK_RESUME_ID_RE.fullmatch(resume):
        raise ValueError("resume_job_id must be a media job ID")
    source = str(p.get("source") or "").strip()
    if require_source and not source and not resume:
        raise ValueError("source (an EPUB, MOBI, PDF, TXT, MD, or book folder) is required")
    is_resume = bool(resume)
    voice = str(p.get("reference_audio") or p.get("voice") or "").strip()
    if not voice and not is_resume:
        voice = "default"
    if voice:
        # This is the same validation as /tts, including library names and
        # confined reference-wav paths.
        _resolve_voice(voice)
    # An omitted provider on resume inherits the old manifest in flow_audiobook;
    # an explicit provider is still validated before queuing.
    provider = (None if is_resume and not p.get("provider") else
                ab.normalize_provider(str(p.get("provider") or ab.DEFAULT_PROVIDER)))
    style = p.get("style_prompt")
    if style is None:
        style = p.get("style")
    if style is None and not is_resume:
        style = ""
    if style is not None and (not isinstance(style, str)
                              or len(style) > AUDIOBOOK_MAX_STYLE_CHARS
                              or "\x00" in style):
        raise ValueError(f"style_prompt must be text of at most {AUDIOBOOK_MAX_STYLE_CHARS} characters")
    max_chars = p.get("max_chars")
    if max_chars is None and not is_resume:
        max_chars = ab.DEFAULT_MAX_CHARS
    if max_chars is not None:
        max_chars = _audiobook_int(max_chars, "max_chars", ab.DEFAULT_MAX_CHARS, 20, 100000)
    retries = _audiobook_int(p.get("retries"), "retries", 2, 0, 2)
    ocr = p.get("ocr")
    if ocr is None and not is_resume:
        ocr = True
    if ocr is not None:
        ocr = _audiobook_bool(ocr, True)
    p.update({
        "source": source or None,
        "resume_job_id": resume or None,
        "voice": voice or None,
        "provider": provider,
        "style_prompt": style,
        "max_chars": max_chars,
        "retries": retries,
        "ocr": ocr,
    })
    return p


def _resolve_audiobook_source(value) -> Path:
    """Resolve a book path without exposing arbitrary host files.

    Normal callers use media_jobs/RUN_DIR paths or an uploaded file.  An
    operator may explicitly set AUDIOBOOK_SOURCE_ROOT for a read-only local
    Examples/fixture directory (for example the laptop pilot's source area).
    """
    raw = Path(str(value)).expanduser()
    candidates = [raw] if raw.is_absolute() else [RUN_DIR / raw, JOB_DIR / raw]
    source = next((p for p in candidates if p.exists()), candidates[0]).resolve()
    if not source.exists():
        raise FileNotFoundError(f"book source not found: {source}")
    roots = [JOB_DIR.resolve(), RUN_DIR.resolve(), BASEDIR.resolve(),
             ab.DEFAULT_SOURCE_ROOT.resolve()]
    extra_root = os.environ.get("AUDIOBOOK_SOURCE_ROOT", "").strip()
    if extra_root:
        roots.append(Path(extra_root).expanduser().resolve())
    if not any(source == root or root in source.parents for root in roots):
        raise ValueError("book source must be under media_jobs, the ComfyUI run/basedir, "
                         "or AUDIOBOOK_SOURCE_ROOT")
    return source


def _audiobook_output_root(value: str, source: Path) -> Path:
    """Resolve a pickup directory without allowing source/NAS writes."""
    root = Path(value).expanduser().resolve()
    protected = [
        Path("/mnt/lego"),
        Path("/mnt/lego-media-store"),
        Path("/media-store"),
        Path("/publish"),
        Path("/home/chuck/data/media"),
        ab.DEFAULT_SOURCE_ROOT.resolve(),
    ]
    # Do not write new artifacts into the source file's collection or an
    # explicitly configured source root. A parent workspace remains allowed.
    protected.append(source if source.is_dir() else source.parent)
    if source.is_dir():
        protected.append(source.parent)
    source_root = os.environ.get("AUDIOBOOK_SOURCE_ROOT", "").strip()
    if source_root:
        protected.append(Path(source_root).expanduser().resolve())
    protected = [path.resolve() for path in protected]
    if any(root == path or path in root.parents for path in protected):
        raise ValueError(
            "AUDIOBOOK_OUTPUT_DIR must be a local pickup directory outside "
            "source collections and NAS mounts")
    return root


async def _save_audiobook_upload(jid: str, upload: UploadFile) -> Path:
    filename = Path(upload.filename or "book.epub").name
    if Path(filename).suffix.lower() not in ab.SUPPORTED_SUFFIXES:
        raise ValueError("unsupported book format; use EPUB, MOBI, PDF, TXT, or MD")
    job_dir = _audiobook_writable_dir(JOB_DIR / jid, root=JOB_DIR, exact=True)
    ab.assert_folder_confined(job_dir, max_entries=100000)
    dest = job_dir / "input" / filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    ab.assert_folder_confined(job_dir, max_entries=100000)
    cap = UPLOAD_MAX_MB * 1024 * 1024
    written = 0
    fd, tmp_name = tempfile.mkstemp(prefix=".upload-", suffix=".part", dir=dest.parent)
    partial = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as f:
            fd = -1  # the context manager now owns the descriptor
            while True:
                chunk = await upload.read(1 << 20)
                if not chunk:
                    break
                written += len(chunk)
                if written > cap:
                    raise HTTPException(413, f"file exceeds {UPLOAD_MAX_MB}MB cap")
                f.write(chunk)
        if written == 0:
            raise ValueError("uploaded book is empty")
        os.chmod(partial, 0o666)
        partial.replace(dest)
    except Exception:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        partial.unlink(missing_ok=True)
        raise
    return dest


async def _submit_audiobook_payload(payload: dict):
    try:
        p = _validate_audiobook_payload(payload)
        if p.get("source"):
            source = _resolve_audiobook_source(p["source"])
            if source.is_file() and source.stat().st_size > UPLOAD_MAX_MB * 1024 * 1024:
                raise HTTPException(413, f"file exceeds {UPLOAD_MAX_MB}MB cap")
            p["source"] = str(source)
    except HTTPException:
        raise
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    with job_slot():
        jid = new_job("audiobook", p)
        enqueue_job(jid, "audiobook", p, {})
    return {"job_id": jid}


async def _submit_audiobook_upload(upload: UploadFile, form) -> dict:
    p = {str(k): v for k, v in dict(form).items() if k != "file"}
    try:
        # The source is filled after the job directory has been created.  All
        # other settings are validated before reserving a queue slot.
        p = _validate_audiobook_payload(p, require_source=False)
        filename = Path(upload.filename or "book.epub").name
        if Path(filename).suffix.lower() not in ab.SUPPORTED_SUFFIXES:
            raise ValueError("unsupported book format; use EPUB, MOBI, PDF, TXT, or MD")
    except ValueError as e:
        raise HTTPException(400, str(e))
    with job_slot():
        jid = new_job("audiobook", p)
        try:
            dest = await _save_audiobook_upload(jid, upload)
            p["source"] = str(dest)
            JOBS[jid]["payload"] = p
        except Exception as e:
            set_status(jid, "error", error=f"submission failed: {type(e).__name__}: {e}")
            raise
        enqueue_job(jid, "audiobook", p, {})
    return {"job_id": jid}


def _audiobook_resume_dir(resume_id: str) -> Path:
    if not AUDIOBOOK_RESUME_ID_RE.fullmatch(str(resume_id or "")):
        raise ValueError("invalid resume_job_id")
    old = (JOB_DIR / str(resume_id)).resolve()
    if old.parent != JOB_DIR.resolve() or not old.is_dir():
        raise FileNotFoundError(f"resume job directory not found: {resume_id}")
    old_job = JOBS.get(resume_id)
    if old_job and old_job.get("status") in ("queued", "running"):
        raise ValueError("cannot resume a queued or running audiobook job")
    return old


def _resolve_resume_value(root: Path, value, label: str) -> Path:
    """Resolve a manifest path without accepting parent-directory syntax."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"resume manifest has no valid {label}")
    raw = Path(value).expanduser()
    if ".." in raw.parts:
        raise ValueError(f"unsafe path in resume manifest {label}")
    candidate = raw if raw.is_absolute() else root / raw
    return candidate.resolve()


def _hydrate_audiobook_resume(old: Path, work_dir: Path, payload: dict) -> dict:
    """Copy only confined, resumable inputs/state from an earlier job.

    Final M4Bs and job ledgers are deliberately not copied.  Manifest paths are
    resolved and checked before any copy so a tampered manifest cannot read or
    write outside the old job or redirect the new job's source into a collection.
    """
    old = old.resolve()
    work_dir = work_dir.resolve()
    ab.assert_folder_confined(old, max_entries=100000)
    old_manifest = ab.load_manifest(old)
    work_dir.mkdir(parents=True, exist_ok=True)
    for name in ("manifest.json", "text", "prompts", "audio", "tts"):
        src = old / name
        dest = work_dir / name
        if src.is_dir():
            shutil.copytree(src, dest, dirs_exist_ok=True)
        elif src.is_file():
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
    for src in old.glob("cover*"):
        if src.is_file():
            shutil.copy2(src, work_dir / src.name)
    if old_manifest.get("cover"):
        old_cover = _resolve_resume_value(old, old_manifest["cover"], "cover")
        if old_cover != old and old not in old_cover.parents:
            raise ValueError("resume cover escapes the old audiobook job")
        if not old_cover.is_file():
            raise ValueError("resume cover is missing from the old audiobook job")
        resumed_cover = work_dir / old_cover.name
        shutil.copy2(old_cover, resumed_cover)
        old_manifest["cover"] = str(resumed_cover)
        old_manifest = ab.save_manifest(work_dir, old_manifest)
    old_source = _resolve_resume_value(old, old_manifest.get("source"), "source")
    if not payload.get("source"):
        if old_source == old or old in old_source.parents:
            rel = old_source.relative_to(old)
            dest = (work_dir / "input" / rel).resolve()
            if work_dir not in dest.parents:
                raise ValueError("resume source escapes the new audiobook job")
            if old_source.is_file():
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(old_source, dest)
                payload["source"] = str(dest)
            else:
                payload["source"] = str(old_source)
        else:
            # Folder-based books may legitimately live in AUDIOBOOK_SOURCE_ROOT.
            # _resolve_audiobook_source applies the allowlist before ingestion.
            payload["source"] = str(old_source)
    return old_manifest


def _probe_audiobook(path: Path) -> dict:
    """ffprobe an M4B, including chapter markers and embedded cover stream."""
    r = _run_bounded_text([
        "docker", "exec", "-u", "comfy", CONTAINER, "ffprobe", "-v", "error",
        "-show_format", "-show_streams", "-show_chapters", "-of", "json",
        to_container_any(str(path)),
    ], 120)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe audiobook failed: {r.stderr[-500:]}")
    data = json.loads(r.stdout or "{}")
    streams = data.get("streams") or []
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    video = [s for s in streams if s.get("codec_type") == "video"]
    duration = float((data.get("format") or {}).get("duration") or 0)
    if not audio or not math.isfinite(duration) or duration <= 0:
        raise RuntimeError("final M4B has no valid audio stream/duration")
    return {
        "duration_s": round(duration, 3),
        "audio_codecs": [s.get("codec_name") for s in audio],
        "chapter_markers": len(data.get("chapters") or []),
        "cover_embedded": bool(video),
        "size_bytes": int((data.get("format") or {}).get("size") or 0),
    }


def _valid_audiobook_audio(path: Path) -> float | None:
    if not path.is_file() or path.stat().st_size < 44:
        return None
    try:
        duration = _probe_duration_s(path)
    except Exception:
        return None
    return duration if duration > 0 else None


def _audiobook_cover_path(work_dir: Path, manifest: dict) -> Path | None:
    """Return a cover only when it is confined to this job's work directory."""
    raw = manifest.get("cover")
    if not raw:
        return None
    root = work_dir.resolve()
    cover = _resolve_resume_value(root, raw, "cover")
    if cover != root and root not in cover.parents:
        raise ValueError("audiobook cover escapes the work directory")
    return cover if cover.is_file() else None


def flow_audiobook(payload: dict, jid: str):
    work_dir = _audiobook_writable_dir(JOB_DIR / jid, root=JOB_DIR, exact=True)
    ab.assert_folder_confined(work_dir, max_entries=100000)
    resume_id = payload.get("resume_job_id")
    if resume_id:
        _hydrate_audiobook_resume(_audiobook_resume_dir(resume_id), work_dir, payload)
    old_manifest = ab.load_manifest(work_dir) if (work_dir / "manifest.json").is_file() else None
    old_settings = (old_manifest or {}).get("settings") or {}
    voice = str(payload.get("voice") or (old_manifest or {}).get("voice") or "default")
    provider = ab.normalize_provider(
        str(payload.get("provider") or (old_manifest or {}).get("provider")
            or ab.DEFAULT_PROVIDER))
    style = payload.get("style_prompt")
    if style is None:
        style = (old_manifest or {}).get("style_prompt", "")
    max_chars = payload.get("max_chars") or old_settings.get("max_chars", ab.DEFAULT_MAX_CHARS)
    ocr = payload.get("ocr")
    if ocr is None:
        ocr = old_settings.get("ocr", True)
    payload.update({"voice": voice, "provider": provider, "style_prompt": style,
                    "max_chars": max_chars, "ocr": _audiobook_bool(ocr, True)})
    JOBS[jid]["payload"] = payload
    if ab.provider_style_capabilities(provider).supports_style_prompt:
        raise ValueError(
            f"provider {provider!r} needs a provider-specific executor adapter; "
            "the Matrix XTTS-v2 worker cannot apply native style text")
    try:
        source = _resolve_audiobook_source(payload["source"])
        _resolve_voice(str(payload.get("reference_audio") or voice))
        manifest = ab.ingest_book(
            source, work_dir, voice=voice, provider=provider, style_prompt=style,
            max_chars=int(max_chars), ocr=_audiobook_bool(ocr, True),
            allow_work_root=JOB_DIR,
        )
        # A resumed upload may have been copied to a new job directory.  Keep
        # the manifest's source current while retaining its original hash.
        if manifest.get("source") != str(source):
            manifest["source"] = str(source)
            manifest = ab.save_manifest(work_dir, manifest)
    except (ValueError, OSError) as e:
        raise ValueError(str(e)) from e

    chapters = manifest["chapters"]
    total = len(chapters)

    def progress(stage: str, completed: int, label: str):
        JOBS[jid]["progress"] = {"stage": stage, "completed": completed,
                                 "total": total, "label": label}

    progress("ingest", 0, f"ingested {total} chapter(s)")
    resumed = 0
    retries = int(payload.get("retries", 2))
    try:
        timeout = float(os.environ.get("AUDIOBOOK_TTS_TIMEOUT_S", "1800"))
    except (TypeError, ValueError) as e:
        raise ValueError("AUDIOBOOK_TTS_TIMEOUT_S must be a finite positive number") from e
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("AUDIOBOOK_TTS_TIMEOUT_S must be a finite positive number")
    for index, chapter in enumerate(chapters, 1):
        audio = ab.chapter_audio_path(work_dir, chapter)
        duration = _valid_audiobook_audio(audio)
        if duration is not None:
            # Also covers a crash after ffmpeg wrote audio but before the
            # manifest update: validate and adopt it rather than duplicating TTS.
            chapter.update({"status": "done", "duration_s": round(duration, 3),
                            "audio": audio.relative_to(work_dir).as_posix()})
            manifest = ab.save_manifest(work_dir, manifest)
            resumed += 1
            progress("narrate", index, f"reused chapter {index}/{total}")
            continue
        # The Matrix worker is XTTS-v2 only: source text, never style text.
        text_path = ab.narration_text_path(work_dir, chapter)
        text = ab.narration_prompt(work_dir, manifest, chapter)
        if not text:
            raise ValueError(f"chapter {index} has no text")
        _audiobook_writable_dir(work_dir / "tts", root=work_dir)
        _audiobook_writable_dir(audio.parent, root=work_dir)
        tts_out = ab.secure_temp_path(
            work_dir / "tts", prefix=f".{chapter['id']}-", suffix=".wav")
        partial_audio = ab.secure_temp_path(
            audio.parent, prefix=f".{chapter['id']}-", suffix=".partial.wav")
        ref = str(payload.get("reference_audio") or voice)
        kind, value = _resolve_voice(ref)
        # Pass the UTF-8 text through a file, not argv.  Large Unicode books
        # can otherwise exceed the operating system's per-argument size limit.
        args = ["--text-file", to_container_any(str(text_path))]
        if kind == "voice":
            args += ["--voice", value]
        else:
            args += ["--reference-audio", value]
        args += ["--out", to_container_any(str(tts_out))]
        language = str(manifest.get("language") or "en").strip()[:64] or "en"
        args += ["--language", language]
        last_error = None
        for attempt in range(retries + 1):
            chapter.update({"status": "running", "attempts": attempt + 1})
            manifest = ab.save_manifest(work_dir, manifest)
            try:
                # Serialize the actual GPU worker with other ComfyUI flows;
                # the outer FIFO remains the only job-queue authority.
                with GPU_LOCK:
                    _ensure_vram_headroom("tts", jid)
                    run_worker("tts_worker.py", args, timeout=timeout)
                if not tts_out.is_file() or tts_out.stat().st_size == 0:
                    raise RuntimeError(f"TTS did not create {tts_out}")
                run_ffmpeg(["-y", "-i", to_container_any(str(tts_out)),
                            "-ac", "1", "-ar", str(ab.DEFAULT_SAMPLE_RATE),
                            "-c:a", "pcm_s16le", to_container_any(str(partial_audio))],
                           timeout=300)
                duration = _valid_audiobook_audio(partial_audio)
                if duration is None:
                    raise RuntimeError(f"invalid normalized audio for {chapter['id']}")
                partial_audio.replace(audio)
                chapter.update({"status": "done", "audio": audio.relative_to(work_dir).as_posix(),
                                "duration_s": round(duration, 3), "error": None})
                manifest = ab.save_manifest(work_dir, manifest)
                last_error = None
                break
            except Exception as e:  # retry only the current chapter/unit
                last_error = e
                if attempt < retries:
                    time.sleep(min(2 ** attempt, 4))
        if last_error is not None:
            chapter.update({"status": "error", "error": str(last_error)})
            manifest = ab.save_manifest(work_dir, manifest)
            # Keep any previous good M4B and remove only this chapter's partials.
            partial_audio.unlink(missing_ok=True)
            tts_out.unlink(missing_ok=True)
            raise RuntimeError(f"audiobook chapter {index}/{total} failed after "
                               f"{retries + 1} attempt(s): {last_error}")
        progress("narrate", index, f"narrated chapter {index}/{total}")

    durations = []
    for chapter in chapters:
        audio = ab.chapter_audio_path(work_dir, chapter)
        duration = _valid_audiobook_audio(audio)
        if duration is None:
            raise RuntimeError(f"chapter audio is missing or invalid: {audio}")
        chapter["duration_s"] = round(duration, 3)
        durations.append(duration)
    manifest = ab.save_manifest(work_dir, manifest)
    concat = ab.write_concat_file(
        work_dir, manifest, path_transform=lambda p: to_container_any(str(p)))
    ffmeta = ab.write_ffmetadata(work_dir, manifest, durations)
    progress("finalize", total, "writing chaptered M4B")

    cover = _audiobook_cover_path(work_dir, manifest)
    if cover and cover.suffix.lower() not in (".jpg", ".jpeg"):
        jpg_cover = ab.secure_temp_path(work_dir, ".cover-", ".jpg")
        run_ffmpeg(["-y", "-i", to_container_any(str(cover)), "-frames:v", "1",
                    "-q:v", "2", to_container_any(str(jpg_cover))], timeout=300)
        cover = jpg_cover
    final = work_dir / "audiobook.m4b"
    partial = ab.secure_temp_path(work_dir, ".audiobook-", ".partial.m4b")
    cmd = ["-y", "-f", "concat", "-safe", "0", "-i", to_container_any(str(concat))]
    if cover:
        cmd += ["-i", to_container_any(str(cover))]
    cmd += ["-i", to_container_any(str(ffmeta))]
    metadata_index = 2 if cover else 1
    cmd += ["-map", "0:a:0"]
    if cover:
        cmd += ["-map", "1:v:0"]
    cmd += ["-map_metadata", str(metadata_index), "-map_chapters", str(metadata_index),
            "-c:a", "aac", "-b:a", str(manifest["settings"]["audio_bitrate"])]
    if cover:
        cmd += ["-c:v", "copy", "-disposition:v:0", "attached_pic"]
    cmd += ["-movflags", "+faststart", to_container_any(str(partial))]
    local_output = None
    final_backup = None
    local_backup = None
    final_commit_attempted = False
    local_commit_attempted = False

    def cleanup_backup(path):
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                logger.warning("could not remove audiobook backup %s: %s", path, e)

    try:
        run_ffmpeg(cmd, timeout=1800)
        probe = _probe_audiobook(partial)
        if probe["chapter_markers"] != total:
            raise RuntimeError(f"M4B chapter marker mismatch: {probe['chapter_markers']} != {total}")
        if cover and not probe["cover_embedded"]:
            raise RuntimeError("M4B cover was not embedded")

        # Optional operator-configured local pickup directory. It is never a
        # source collection and is never a NAS publish/sync operation.
        output_root = os.environ.get("AUDIOBOOK_OUTPUT_DIR", "").strip()
        if output_root:
            root = _audiobook_output_root(output_root, source)
            root.mkdir(parents=True, exist_ok=True)
            local_output = root / f"{ab.slugify(manifest['title'])}.m4b"
            if local_output == final or local_output.is_symlink():
                raise RuntimeError("audiobook pickup must be a distinct regular file")
            if local_output.exists():
                local_backup = ab.backup_file(
                    local_output, ab.secure_temp_path(root, ".previous-pickup-", ".m4b"))
        if final.is_symlink():
            raise RuntimeError("refusing to replace a symlinked audiobook output")
        if final.exists():
            final_backup = ab.backup_file(
                final, ab.secure_temp_path(work_dir, ".previous-final-", ".m4b"))

        # Both destinations are rolled back if either commit or the manifest
        # update fails.  The pickup is copied from the validated new final file.
        final_commit_attempted = True
        partial.replace(final)
        if local_output is not None:
            local_commit_attempted = True
            ab.atomic_copy(final, local_output)
        manifest["output"] = {"path": str(final), "status": "done",
                              "duration_s": probe["duration_s"],
                              "chapter_markers": probe["chapter_markers"]}
        if local_output:
            manifest["output"]["local_path"] = str(local_output)
        manifest = ab.save_manifest(work_dir, manifest)
    except Exception as original:
        if local_commit_attempted:
            try:
                if local_backup is not None:
                    os.replace(local_backup, local_output)
                    local_backup = None
                else:
                    local_output.unlink(missing_ok=True)
            except OSError as e:
                logger.error("could not roll back pickup %s: %s", local_output, e)
        if final_commit_attempted:
            try:
                if final_backup is not None:
                    os.replace(final_backup, final)
                    final_backup = None
                else:
                    final.unlink(missing_ok=True)
            except OSError as e:
                logger.error("could not roll back job M4B %s: %s", final, e)
        partial.unlink(missing_ok=True)
        if not final_commit_attempted:
            cleanup_backup(final_backup)
        if not local_commit_attempted:
            cleanup_backup(local_backup)
        raise original
    else:
        cleanup_backup(final_backup)
        cleanup_backup(local_backup)

    progress("done", total, "M4B complete")
    return {
        "audiobook": str(final),
        "m4b": str(final),
        "manifest": str(work_dir / "manifest.json"),
        "provider": manifest.get("provider") or ab.DEFAULT_PROVIDER,
        "style_application": manifest.get("style_application") or ab.style_application(
            manifest.get("provider") or ab.DEFAULT_PROVIDER,
            manifest.get("style_prompt", "")),
        "chapters": total,
        "chapter_markers": probe["chapter_markers"],
        "duration_s": probe["duration_s"],
        "resumed_chapters": resumed,
        "cover": str(cover) if cover else None,
        "cover_embedded": probe["cover_embedded"],
        "local_output": str(local_output) if local_output else None,
    }


# ------------------------------------------------------- video continuity

def flow_continuity(payload: dict, jid: str):
    """Run a resumable continuity manifest inside the existing FIFO job.

    The adapter executes child workflow steps synchronously in separate job
    directories.  It never enqueues a child and waits on the same single-slot
    queue, so a parent cannot deadlock behind itself.
    """
    manifest = payload.get("manifest")
    if not isinstance(manifest, dict):
        raise ValueError("continuity manifest must be an object")
    manifest = continuity.validate_manifest(manifest)
    if not payload.get("resume_job_id"):
        # A new submission is always fresh.  Terminal artifacts are restored
        # only by the resume_job_id path, which loads the old job's manifest.
        manifest = continuity.reset_execution(manifest)
    manifest_path = JOB_DIR / jid / "continuity_manifest.json"
    executor = continuity_matrix.MatrixContinuityExecutor(
        jid, manifest_path, user=payload.get("user"), client=payload.get("client"))
    # Persist before the first step, including when a resumed manifest already
    # has reusable terminal artifacts and therefore needs no state transition.
    executor.save_manifest(manifest)
    runner = continuity_runner.ContinuityRunner(
        executor, retries=payload.get("retries", 1), run_qc=payload.get("run_qc", True))
    result = runner.execute(manifest, resume=bool(payload.get("resume_job_id")))
    return {
        "video": result["video"], "assembly": result["assembly"], "qc": result["qc"],
        "resumed_windows": result["resumed_windows"],
        "assembly_reused": result["assembly_reused"],
        "manifest": str(manifest_path), "visual_review": result["visual_review"],
    }


# ------------------------------------------------------------------ runner
FLOW_MAP = {
    "storyboard": flow_storyboard,
    "images": flow_images,
    "images_edit": flow_images_edit,
    "shots": flow_shots,
    "continuity": flow_continuity,
    "tts": flow_tts,
    "audiobook": flow_audiobook,
    "voices_add": flow_voices_add,
    "music": flow_music,
    "sfx": flow_sfx,
    "upscale": flow_upscale,
    "polish": flow_polish,
    "assemble": flow_assemble,
    "trim": flow_trim,
    "freeze": flow_freeze,
    "caption": flow_caption,
    "animatic": flow_animatic,
    "extract_frame": flow_extract_frame,
    "qc_montage": flow_qc_montage,
    "motion_qc": flow_motion_qc,
    "montage": flow_montage,
    "montage_image": flow_montage_image,
    "upscale_image": flow_upscale_image,
    "separate_stems": flow_separate_stems,
    "lipsync": flow_lipsync,
    "transcribe": flow_transcribe,
}



# ------------------------------------------------------------------ routes
@app.get("/health")
def health():
    now = time.time()
    with _qlock:
        running = list(_running)
        queued = [j for (j, *_r) in _queue]
        pending = _pending
        # M3: FIFO wait order (oldest first) with per-job wait age.
        # `running`/`queued` are lists of job IDs (not counts).
        queued_jobs = [
            {"job_id": j,
             "flow": JOBS.get(j, {}).get("flow"),
             "client": JOBS.get(j, {}).get("client"),
             "created": _iso(JOBS.get(j, {}).get("created")),
             "waited_s": round(now - JOBS[j]["created"], 1)
             if JOBS.get(j, {}).get("created") else None}
            for j in queued
        ]
    return {
        "ok": True,
        "gpu_locked": GPU_LOCK.locked(),
        "jobs": len(JOBS),
        "max_concurrent": MAX_CONCURRENT_JOBS,
        "max_queue_depth": MAX_QUEUE_DEPTH,
        "max_pending": MAX_PENDING,
        "pending": pending,
        "running": running,
        "queued": queued,
        "queue_depth": len(queued),
        "queue": {
            "counts": {"running": len(running), "queued": len(queued)},
            "queued_jobs": queued_jobs,
            "oldest_queued": queued_jobs[0] if queued_jobs else None,
        },
        # M3: feature detection for clients.
        "features": ["assemble-duration-hold", "job-kill", "queue-summary",
                     "job-progress", "projects", "storyboard-pages",
                     "animatic", "extract-frame", "assemble-grade",
                     "qc-montage", "motion-qc", "montage", "lipsync",
                     "montage-image", "upscale-image", "separate-stems",
                     "audiobook", "audiobook-resume", "video-continuity"],
        # T4: ACE-Step duration cap (verified via audit; env-overridable).
        "music_max_duration_s": MUSIC_MAX_DURATION_S,
        "retention_days": MEDIA_JOB_RETENTION_DAYS,
        "retention_last_run": RETENTION_STATE["last_run"],
        "retention_last_deleted": RETENTION_STATE["last_deleted"],
        "retention_last_bytes_freed": RETENTION_STATE["last_bytes_freed"],
    }


@app.get("/metrics")
def metrics():
    """Prometheus text format (contract: docs/matrix_media_pipeline_api.md §5).
    404 when MEDIA_METRICS_ENABLED=false (kill switch = zero behavior change)."""
    if not metering.ENABLED:
        raise HTTPException(404, "metrics disabled")
    with _qlock:
        depth, active = len(_queue), len(_running)
    metering.update_gauges(depth, active)
    return Response(metering.render(), media_type=metering.CONTENT_TYPE_LATEST)


# ------------------------------------------------------------------ job listing
# Durable ledger of finished jobs: the metering jobs.jsonl (one line per
# completed job; 10 MB cap with keep-newest rotation; never touched by the
# retention sweeper). The in-memory JOBS table is authoritative for in-flight
# jobs and this process's outputs; the ledger covers finished jobs across
# restarts. GET /jobs merges the two (contract: docs/matrix_media_pipeline_api.md).
JOBS_JSONL = JOB_DIR / "metrics" / "jobs.jsonl"
_LEDGER_MAX_LINES = 5000  # safety bound; the 10 MB cap holds well under this


def _iso(ts) -> str | None:
    """epoch float -> ISO-8601 UTC string (the jobs.jsonl ts format)."""
    if not ts:
        return None
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso(s: str) -> float | None:
    """ISO-8601 (Z suffix ok) -> epoch float, or None."""
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError):
        return None


def _read_jobs_ledger() -> list[dict]:
    """Parse the durable jobs.jsonl ledger (oldest first). Never raises."""
    recs: list[dict] = []
    if not JOBS_JSONL.is_file():
        return recs
    try:
        with open(JOBS_JSONL, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(r, dict) and r.get("job_id"):
                    recs.append(r)
    except OSError:
        return []
    if len(recs) > _LEDGER_MAX_LINES:
        recs = recs[-_LEDGER_MAX_LINES:]  # keep the newest
    return recs


def _job_outputs(jid: str) -> list[str] | None:
    """Run-dir-relative output files of a job dir (excluding input/), or None
    if the dir no longer exists (retention-swept)."""
    jdir = JOB_DIR / jid
    if not jdir.is_dir():
        return None
    outs: list[str] = []
    try:
        for p in sorted(jdir.rglob("*")):
            rel = p.relative_to(JOB_DIR)
            if p.is_file() and "input" not in rel.parts[:1]:
                outs.append(str(rel))
            if len(outs) >= 20:
                break
    except OSError:
        return None
    return outs or None


@app.get("/jobs")
def list_jobs(status: str = None, client: str = None, user: str = None,
              flow: str = None, since: str = None, limit: int = 50):
    """List jobs, newest first (sync, no job_id). Merges the durable
    jobs.jsonl ledger (finished jobs — survives restarts) with the in-memory
    registry (in-flight jobs + this process's outputs). Read-only.

    Filters (all optional, combinable):
      status  comma-separated subset of queued,running,done,error,timeout,killed
              (or 'all')
      client  exact match on the client identity (e.g. 'pi', 'siri')
      user    exact match on the user identity
      flow    exact match on the flow (e.g. 'shots', 'tts')
      since   ISO-8601; keep jobs created at/after this time (for ledger jobs
              created ≈ done − queue_wait − duration, i.e. approximate)
      limit   1..200 (default 50)

    Per-job fields: job_id, flow, status, client, user, created, done,
    queue_position (queued only), model, duration_s, cost_usd (ledger jobs),
    error, output (result dict, this process only), outputs (run-dir-relative
    files from disk; null when the job dir was retention-swept).
    """
    try:
        limit = max(1, min(int(limit or 50), 200))
    except (TypeError, ValueError):
        raise HTTPException(400, "limit must be an integer 1..200")
    statuses = {s.strip() for s in (status or "").lower().split(",") if s.strip()}
    if statuses - {"all", "queued", "running", "done", "error", "timeout", "killed"}:
        raise HTTPException(400, "status must be a comma-separated subset of "
                                 "queued,running,done,error,timeout,killed (or 'all')")
    if "all" in statuses:
        statuses = set()
    since_epoch = None
    if since:
        since_epoch = _parse_iso(since)
        if since_epoch is None:
            raise HTTPException(400, "since must be ISO-8601 (e.g. 2026-11-01T00:00:00Z)")

    merged: dict[str, dict] = {}
    # 1) finished jobs from the durable ledger (oldest first)
    for r in _read_jobs_ledger():
        jid = r["job_id"]
        done_epoch = _parse_iso(r.get("ts"))
        created = (done_epoch - (r.get("queue_wait_s") or 0) - (r.get("duration_s") or 0)
                   if done_epoch is not None else None)
        merged[jid] = {
            "job_id": jid, "flow": r.get("flow"), "status": r.get("status"),
            "client": r.get("client"), "user": r.get("user"),
            "created": _iso(created), "done": r.get("ts"),
            "model": r.get("model"), "duration_s": r.get("duration_s"),
            "cost_usd": r.get("cost_usd"),
            "error": r.get("error"), "output": None,
        }
    # 2) overlay the in-memory registry (authoritative for in-flight + outputs)
    for jid, j in list(JOBS.items()):
        st = j.get("status") or "queued"
        rec = merged.get(jid)
        if rec is not None:
            rec["status"] = st
            if j.get("created"):
                rec["created"] = _iso(j["created"])
            if j.get("finished"):
                rec["done"] = _iso(j["finished"])
            if j.get("error"):
                rec["error"] = str(j["error"])[:500]
            if j.get("output"):
                rec["output"] = j["output"]
        else:
            rec = {
                "job_id": jid, "flow": j.get("flow"), "status": st,
                "client": j.get("client"), "user": j.get("user"),
                "created": _iso(j.get("created")),
                "done": _iso(j.get("finished")),
                "model": None, "duration_s": None, "cost_usd": None,
                "error": str(j["error"])[:500] if j.get("error") else None,
                "output": j.get("output"),
            }
        if st == "queued":
            rec["queue_position"] = queue_position(jid)
        merged[jid] = rec

    # 3) filter
    rows = []
    for rec in merged.values():
        if statuses and rec["status"] not in statuses:
            continue
        if client and rec.get("client") != client:
            continue
        if user and rec.get("user") != user:
            continue
        if flow and rec.get("flow") != flow:
            continue
        if since_epoch is not None:
            c = _parse_iso(rec.get("created"))
            if c is None or c < since_epoch:
                continue
        rows.append(rec)

    # 4) newest first (missing created sorts last)
    rows.sort(key=lambda r: _parse_iso(r.get("created")) or 0.0, reverse=True)
    rows = rows[:limit]

    # 5) attach on-disk outputs (works across restarts; null when swept)
    for rec in rows:
        rec["outputs"] = _job_outputs(rec["job_id"])
    return {"count": len(rows), "jobs": rows}


@app.get("/jobs/{jid}")
def job_status(jid: str):
    if jid not in JOBS:
        raise HTTPException(404, {
            "error": "unknown_job",
            "message": f"job {jid} is not in the live registry",
            "hint": "it may have finished before this process started or its "
                    "dir been retention-swept; list recent jobs with "
                    "GET /jobs?since=<iso>&limit=100 (durable ledger)",
        })
    j = dict(JOBS[jid])
    if j.get("status") == "queued":
        j["queue_position"] = queue_position(jid)
    return j


# ------------------------------------------------------------------ M2: job kill
# Only QUEUED jobs can be killed (frees the FIFO slot so the next job starts).
# Running jobs are never killed (GPU work in progress) — 409. Terminal jobs
# (done/error/timeout/killed) are a 200 no-op. Client scoping is nominal
# (the pipeline is unauthenticated by design): optional ?client= tag check.
@app.delete("/jobs/{jid}")
def kill_job(jid: str, client: str = None):
    return _kill_job(jid, client)


@app.post("/jobs/{jid}/kill")
def kill_job_alias(jid: str, client: str = None):
    return _kill_job(jid, client)


def _kill_job(jid: str, client: str | None) -> dict:
    with _qcond:  # same lock as the worker pop — no race between kill and start
        job = JOBS.get(jid)
        if job is None:
            # Terminal jobs from before a restart live only in the ledger.
            for r in reversed(_read_jobs_ledger()):
                if r.get("job_id") == jid:
                    job = {"id": jid, "status": r.get("status"),
                           # "unknown" is the ledger's no-tag placeholder
                           "client": r.get("client")
                           if r.get("client") not in (None, "unknown") else None}
                    break
        if job is None:
            raise HTTPException(404, {
                "error": "unknown_job",
                "message": f"job {jid} not found",
                "hint": "list jobs with GET /jobs",
            })
        if client and job.get("client") and job["client"] != client:
            raise HTTPException(403, {
                "error": "client_mismatch",
                "message": f"job {jid} belongs to client {job['client']!r}, "
                           f"not {client!r}",
            })
        if jid in _running:
            raise HTTPException(409, {
                "error": "job is running (GPU work in progress); kill is queued-only",
                "status": "running",
            })
        if job.get("status") != "queued":
            # done/error/timeout/killed: nothing to kill (idempotent no-op).
            return {"job_id": jid, "killed": False, "status": job.get("status")}
        pos = next((i for i, (j, *_r) in enumerate(_queue) if j == jid), 0)
        if pos < len(_queue):
            _queue.pop(pos)
        job["status"] = "killed"
        job["killed"] = True
        job["finished"] = time.time()
    # Slot release + ledger write happen OUTSIDE the queue lock: release_slot
    # takes _qlock (a non-reentrant threading.Lock) — calling it while holding
    # _qcond would deadlock. The job was already popped from _queue above and
    # the worker's killed-guard skips it, so there is no double release.
    release_slot()
    logger.info("job killed: %s (queue position %d freed)", jid, pos)
    metering.record_job(job)  # durable ledger row (status=killed)
    return {"job_id": jid, "killed": True, "status": "killed",
            "queue_position_freed": pos}


@app.get("/files/{name:path}")
def get_file(name: str):
    p = (JOB_DIR / name).resolve()
    if not str(p).startswith(str(JOB_DIR.resolve())) or not p.exists():
        raise HTTPException(404, "not found")
    return FileResponse(p)


@app.post("/storyboard")
async def api_storyboard(payload: dict):
    with job_slot():
        jid = new_job("storyboard", payload)
        enqueue_job(jid, "storyboard", payload, {})
    return {"job_id": jid}


@app.post("/images")
async def api_images(payload: dict):
    with job_slot():
        jid = new_job("images", payload)
        enqueue_job(jid, "images", payload, {})
    return {"job_id": jid}


@app.post("/images/edit")
async def api_images_edit(file: UploadFile = File(...), prompt: str = Form(...),
                          seed: int = Form(42), steps: int = Form(None),
                          model: str = Form(None),
                          references: str = Form(None),
                          user: str = Form(None), client: str = Form(None)):
    # model: 'qwen21' (default) | 'legacy' (2511 GGUF + Lightning).
    # references: comma-separated; each = ComfyUI input/ filename OR a
    # media_jobs-relative path (qwen21 only; max 9 + the edit target).
    with job_slot():
        payload = {"prompt": prompt, "seed": seed, "steps": steps,
                   "model": model, "references": references,
                   "user": user, "client": client}
        jid = new_job("images_edit", payload)
        try:
            await save_upload(jid, file)
            copy_to_comfy_input(jid, file.filename)
        except Exception as e:  # M4: failed submission = error, not zombie "queued"
            set_status(jid, "error", error=f"submission failed: {type(e).__name__}: {e}")
            raise
        enqueue_job(jid, "images_edit", payload, {"image_name": file.filename})
    return {"job_id": jid}


@app.post("/shots")
async def api_shots(file: UploadFile = File(...), prompt: str = Form(...),
                    width: int = Form(None), height: int = Form(None),
                    frames: int = Form(None), fps: float = Form(None),
                    seed: int = Form(42), steps: int = Form(8),
                    strength: float = Form(0.7), model: str = Form(None),
                    end_keyframe: UploadFile = File(None),
                    project: str = Form(None), shot_id: str = Form(None),
                    user: str = Form(None), client: str = Form(None)):
    # model: 'ltxv2b' (fast, ~8 s) | 'wan14b' (Wan 2.2 14B quality, ~10 min,
    # 480p only — 720p failed the VRAM gate) | 'wan14b_fast' (same experts +
    # lightx2v 4-step distilled LoRA, ~2 min at 480p, equal-or-better
    # sharpness — 2026-12-13 measurement). Validate up front so a bad name
    # is a clean 400, not a job error. Omitted dims/frames/fps -> model-native
    # defaults (ltxv2b: 768x512/97f/25fps; wan14b[_fast]: 832x480/81f/16fps).
    # steps/strength are LTXV-only (Wan sampling is fixed: base 20+20 steps
    # cfg 5 / fast 4 steps cfg 1 via WAN_FAST_* env).
    # project/shot_id (Films B1): optional — register the finished take in the
    # project's takes.json + production/clips/. Absent = legacy behavior.
    # end_keyframe (Films B2): optional second keyframe -> FLF2V (wan14b only);
    # the clip interpolates from `file` to `end_keyframe` (exact end-pose).
    try:
        m = wf.resolve_shot_model({"model": model})
    except ValueError as e:
        raise HTTPException(400, str(e))
    if end_keyframe is not None and m == "ltxv2b":
        raise HTTPException(400, "end_keyframe is wan14b/wan14b_fast-only (FLF2V); omit it for ltxv2b")
    if project and not projects.exists(project):
        raise HTTPException(400, f"project not found: {project}")
    d = wf.SHOT_MODEL_DEFAULTS[m]
    w = int(width) if width is not None else d["width"]
    h = int(height) if height is not None else d["height"]
    f = int(frames) if frames is not None else d["frames"]
    r = float(fps) if fps is not None else d["fps"]
    if m in ("wan14b", "wan14b_fast"):
        if (w, h) not in wf.WAN_RESOLUTIONS:
            raise HTTPException(400, f"{m} supports {sorted(wf.WAN_RESOLUTIONS)} only")
        if (f - 1) % 4 != 0:
            raise HTTPException(400, f"{m} frames must be 4k+1 (e.g. 49, 81, 121)")
    # collision-free name for the end keyframe (the start keyframe keeps its
    # own filename; both land in ComfyUI input/ under distinct names).
    end_name = None
    if end_keyframe is not None:
        end_name = "end_" + Path(end_keyframe.filename or "end_keyframe.png").name
    with job_slot():
        payload = {"prompt": prompt, "model": m, "width": w, "height": h,
                   "frames": f, "fps": r, "seed": seed,
                   "steps": steps, "strength": strength,
                   "end_keyframe_name": end_name,
                   "project": project, "shot_id": shot_id,
                   "user": user, "client": client}
        jid = new_job("shots", payload)
        try:
            await save_upload(jid, file)
            copy_to_comfy_input(jid, file.filename)
            if end_name:
                data = await end_keyframe.read()
                (JOB_DIR / jid / "input" / end_name).write_bytes(data)
                copy_to_comfy_input(jid, end_name)
        except Exception as e:  # M4: failed submission = error, not zombie "queued"
            set_status(jid, "error", error=f"submission failed: {type(e).__name__}: {e}")
            raise
        enqueue_job(jid, "shots", payload, {"keyframe_name": file.filename})
    return {"job_id": jid}


@app.post("/tts")
async def api_tts(payload: dict):
    # Validate the voice up front so a bad name is a clean 400, not a job error.
    ref = str(payload.get("reference_audio") or payload.get("voice") or "trailer").strip()
    try:
        _resolve_voice(ref)
    except ValueError as e:
        raise HTTPException(400, str(e))
    with job_slot():
        jid = new_job("tts", payload)
        enqueue_job(jid, "tts", payload, {})
    return {"job_id": jid}


@app.post("/audiobook")
async def api_audiobook(request: Request):
    """Submit a book as JSON or multipart form data.

    JSON: ``{source, voice?, provider="xtts-v2", style_prompt?, max_chars?,
    retries?, ocr?}``.  XTTS-v2 records but does not apply style text.
    Multipart: ``file`` plus the same settings as form fields.  A book folder
    can be used as ``source`` when it is under an approved source root.  The
    response follows every other flow: ``{job_id}``; poll ``/jobs/{job_id}``.
    ``resume_job_id`` may be supplied instead of ``source`` to resume the
    chapter manifest from an earlier terminal audiobook job.
    """
    content_type = request.headers.get("content-type", "").lower()
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        upload = form.get("file")
        if upload is not None and hasattr(upload, "read"):
            return await _submit_audiobook_upload(upload, form)
        payload = {str(k): v for k, v in dict(form).items() if k != "file"}
    else:
        try:
            payload = await request.json()
        except Exception as e:
            raise HTTPException(400, f"invalid JSON body: {e}")
    return await _submit_audiobook_payload(payload)


@app.post("/audiobook/upload")
async def api_audiobook_upload(request: Request):
    """Explicit multipart alias for clients that prefer a separate upload route."""
    return await api_audiobook(request)


@app.post("/transcribe")
async def api_transcribe(payload: dict):
    """Song -> guitar tab + timestamped lyrics (job flow; spec:
    docs/transcribe_pipeline_spec.md). v1: instrument=guitar, tuning=standard."""
    instrument = str(payload.get("instrument", "guitar")).strip()
    if instrument != "guitar":
        raise HTTPException(400, "v1 supports instrument=guitar only")
    tuning = str(payload.get("tuning", "standard")).strip()
    if tuning != "standard":
        raise HTTPException(400, "v1 supports tuning=standard only")
    if not str(payload.get("path", "")).strip():
        raise HTTPException(400, "path (media_jobs file) is required")
    transpose = payload.get("transpose_semitones", 0)
    if isinstance(transpose, bool) or not isinstance(transpose, int) \
            or not (-12 <= transpose <= 12):
        raise HTTPException(400, "transpose_semitones must be an integer in -12..12")
    target_key = str(payload.get("target_key") or "").strip()
    if target_key and not re.match(r"^[A-G][#b]?m?$", target_key):
        raise HTTPException(400, "target_key must be a tonic like 'E', 'Bb', 'F#m'")
    if str(payload.get("chord_style", "as_detected")).strip().lower() \
            not in ("as_detected", "triads", "power"):
        raise HTTPException(400, "chord_style must be as_detected|triads|power")
    if not isinstance(payload.get("shape_hints", True), bool):
        raise HTTPException(400, "shape_hints must be a boolean")
    if not isinstance(payload.get("capo", False), bool):
        raise HTTPException(400, "capo must be a boolean")
    with job_slot():
        jid = new_job("transcribe", payload)
        enqueue_job(jid, "transcribe", payload, {})
    return {"job_id": jid}


# ------------------------------------------------------------------ TTS voice library
@app.get("/voices")
def api_voices():
    """List the TTS voice library (sync)."""
    return {"voices": _list_voices()}


@app.post("/voices")
async def api_voices_add(payload: dict):
    """Register a TTS voice (job). XTTS-v2 is zero-shot cloning: every voice
    is a 3-15s single-speaker reference clip. The job QC's the clip
    (duration + audio), normalizes it to 16k mono, installs it in the
    library, and generates a sample with the new voice.

    payload: {name, source, description?, gender?, style?, sample_text?,
              user?, client?}
      name     [a-z0-9_] 2-32 chars; trailer/default are protected
      source   absolute host path to the reference clip (e.g. a media_jobs
               file from POST /upload)
    output: {voice, ref, sample, ref_duration_s}
    """
    name = str(payload.get("name", "")).strip()
    if not VOICES_NAME_RE.match(name):
        raise HTTPException(400, f"invalid voice name {name!r} (use [a-z0-9_] 2-32 chars)")
    if name in VOICES_PROTECTED:
        raise HTTPException(400, f"voice {name!r} is protected")
    with job_slot():
        jid = new_job("voices_add", payload)
        enqueue_job(jid, "voices_add", payload, {})
    return {"job_id": jid}


@app.delete("/voices/{name}")
def api_voices_delete(name: str):
    """Remove a TTS voice (sync). trailer/default are protected."""
    if name in VOICES_PROTECTED:
        raise HTTPException(400, f"voice {name!r} is protected")
    m = _load_voices_manifest()
    if name not in m["voices"]:
        raise HTTPException(404, f"voice {name!r} not found")
    del m["voices"][name]
    _save_voices_manifest(m)
    for f in (f"{name}_ref.wav", f"{name}_sample.wav"):
        pth = VOICES_DIR / f
        if pth.is_file():
            pth.unlink()
    logger.info("voice deleted: %s", name)
    return {"deleted": name}


@app.post("/music")
async def api_music(payload: dict):
    # T4: duration cap validation (loud, never silent — M1 lesson).
    dur = payload.get("duration", 30)
    try:
        dur = int(dur)
    except (TypeError, ValueError):
        raise HTTPException(400, "duration must be an integer (seconds)")
    if dur < 1:
        raise HTTPException(400, "duration must be >= 1 second")
    if dur > MUSIC_MAX_DURATION_S:
        raise HTTPException(400,
            f"duration {dur}s exceeds the verified ACE-Step cap of "
            f"{MUSIC_MAX_DURATION_S}s (see /health music_max_duration_s)")
    with job_slot():
        jid = new_job("music", payload)
        enqueue_job(jid, "music", payload, {})
    return {"job_id": jid}


@app.post("/sfx")
async def api_sfx(file: UploadFile = File(...), duration: float = Form(8.0),
                  steps: int = Form(25), cfg: float = Form(4.5), seed: int = Form(42),
                  prompt: str = Form(""), negative_prompt: str = Form(""), fps: int = Form(24),
                  user: str = Form(None), client: str = Form(None)):
    with job_slot():
        payload = {"duration": duration, "steps": steps, "cfg": cfg, "seed": seed,
                   "prompt": prompt, "negative_prompt": negative_prompt, "fps": fps,
                   "user": user, "client": client}
        jid = new_job("sfx", payload)
        try:
            await save_upload(jid, file)
        except Exception as e:  # M4: failed submission = error, not zombie "queued"
            set_status(jid, "error", error=f"submission failed: {type(e).__name__}: {e}")
            raise
        video_rel = f"media_jobs/{jid}/input/{file.filename}"
        enqueue_job(jid, "sfx", payload, {"video_rel": video_rel})
    return {"job_id": jid}


@app.post("/upscale")
async def api_upscale(file: UploadFile = File(...), pipeline: str = Form("b"),
                      resolution: int = Form(1080), noise_scale: float = Form(0.0),
                      fps: int = Form(24), seed: int = Form(42),
                      user: str = Form(None), client: str = Form(None)):
    with job_slot():
        payload = {"pipeline": pipeline, "resolution": resolution,
                   "noise_scale": noise_scale, "fps": fps, "seed": seed,
                   "user": user, "client": client}
        jid = new_job("upscale", payload)
        try:
            await save_upload(jid, file)
        except Exception as e:  # M4: failed submission = error, not zombie "queued"
            set_status(jid, "error", error=f"submission failed: {type(e).__name__}: {e}")
            raise
        video_rel = f"media_jobs/{jid}/input/{file.filename}"
        enqueue_job(jid, "upscale", payload, {"video_rel": video_rel})
    return {"job_id": jid}


@app.post("/polish")
async def api_polish(file: UploadFile = File(...), fps_in: float = Form(16.0),
                     multiplier: int = Form(2), scale: float = Form(2.0),
                     quality: str = Form("ULTRA"), fg_mode: str = Form("MEDIUM"),
                     user: str = Form(None), client: str = Form(None)):
    # RTX finishing pass (NVIDIA VFX nodes): interpolated frame-rate bump +
    # AI super-resolution. Validate ranges at submit so a bad request is a
    # clean 400. fps_in is the source clip's rate (wan shots: 16); output is
    # fps_in*multiplier at scale x resolution.
    if not (2 <= multiplier <= 16):
        raise HTTPException(400, "multiplier must be 2-16")
    if not (1.0 <= scale <= 4.0):
        raise HTTPException(400, "scale must be 1.0-4.0")
    if quality not in ("LOW", "MEDIUM", "HIGH", "ULTRA"):
        raise HTTPException(400, "quality must be LOW|MEDIUM|HIGH|ULTRA")
    if fg_mode not in ("LOW", "MEDIUM", "HIGH"):
        raise HTTPException(400, "fg_mode must be LOW|MEDIUM|HIGH")
    with job_slot():
        payload = {"fps_in": fps_in, "multiplier": multiplier, "scale": scale,
                   "quality": quality, "fg_mode": fg_mode,
                   "user": user, "client": client}
        jid = new_job("polish", payload)
        try:
            await save_upload(jid, file)
        except Exception as e:  # M4: failed submission = error, not zombie "queued"
            set_status(jid, "error", error=f"submission failed: {type(e).__name__}: {e}")
            raise
        video_rel = f"media_jobs/{jid}/input/{file.filename}"
        enqueue_job(jid, "polish", payload, {"video_rel": video_rel})
    return {"job_id": jid}


@app.post("/assemble")
async def api_assemble(payload: dict):
    # Films B2: validate the optional grade (lut/grain) up front so a bad value
    # is a clean 400 at submit, not a job error. Absent = today's behavior.
    if payload.get("lut"):
        try:
            resolve_lut(str(payload["lut"]))
        except ValueError as e:
            raise HTTPException(400, str(e))
    if payload.get("grain") is not None:
        try:
            g = float(payload["grain"])
        except (TypeError, ValueError):
            raise HTTPException(400, "grain must be a number in [0.0, 1.0]")
        if not (0.0 <= g <= 1.0):
            raise HTTPException(400, "grain must be in [0.0, 1.0]")
    with job_slot():
        jid = new_job("assemble", payload)
        enqueue_job(jid, "assemble", payload, {})
    return {"job_id": jid}


# ------------------------------------------------------------------ M1-M3: ffmpeg job flows
CONTINUITY_RESUME_ID_RE = re.compile(r"^[a-f0-9]{12}$")


def _load_continuity_resume(resume_id: str) -> dict:
    """Load only a terminal continuity job's own durable manifest."""
    if not CONTINUITY_RESUME_ID_RE.fullmatch(str(resume_id or "")):
        raise ValueError("resume_job_id must be a 12-character media job ID")
    base = JOB_DIR.resolve()
    job_dir = base / str(resume_id)
    if job_dir.is_symlink():
        raise ValueError("continuity resume job directory must not be a symlink")
    old = job_dir.resolve()
    if old != job_dir or old.parent != base or not old.is_dir():
        raise FileNotFoundError(f"continuity resume job directory not found: {resume_id}")
    # The live registry is authoritative while this process is running.  After
    # a restart, use the durable ledger as well: a directory containing a JSON
    # file is not, by itself, proof that the job was a continuity job.
    old_job = JOBS.get(resume_id)
    if old_job is None:
        old_job = next((r for r in reversed(_read_jobs_ledger())
                        if r.get("job_id") == resume_id), None)
    if not old_job or old_job.get("flow") != "continuity":
        raise ValueError("resume_job_id is not a continuity job")
    if old_job.get("status") in ("queued", "running"):
        raise ValueError("cannot resume a queued or running continuity job")
    if old_job.get("status") not in ("done", "error", "timeout", "killed"):
        raise ValueError("resume_job_id does not have a terminal continuity job status")
    path = (old / "continuity_manifest.json").resolve()
    if path.parent != old or not path.is_file():
        raise FileNotFoundError(f"continuity manifest not found: {path}")
    try:
        # Bound the read before parsing; do not follow a manifest symlink or
        # consume an unbounded file from a LAN caller.
        raw = ab.read_file_bounded(path, CONTINUITY_MAX_BODY_BYTES)
    except OSError as e:
        raise FileNotFoundError(f"continuity manifest not found: {path}") from e
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"continuity manifest is invalid JSON: {e}") from e
    if not isinstance(manifest, dict):
        raise ValueError("continuity manifest must be an object")
    return continuity.validate_manifest(manifest)


@app.post("/continuity")
async def api_continuity(request: Request):
    """Submit a schema-1 continuity manifest as one resumable Matrix job.

    JSON body: ``{manifest, retries?, run_qc?, user?, client?}``.  To resume,
    use ``{resume_job_id, retries?, run_qc?, ...}``; the saved manifest is
    loaded from that job's directory.  Reference keyframes and generated
    artifacts must be existing files under ``media_jobs``. Submission creates
    one queued parent job; rendering happens when that job runs. Resume and
    artifact-reuse rules are documented in ``docs/matrix_video_continuity_phase1b.md``.
    """
    try:
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > CONTINUITY_MAX_BODY_BYTES:
            raise HTTPException(413, "continuity request exceeds 8 MiB")
        body = await request.body()
        if len(body) > CONTINUITY_MAX_BODY_BYTES:
            raise HTTPException(413, "continuity request exceeds 8 MiB")
        payload = json.loads(body)
    except HTTPException:
        raise
    except (ValueError, TypeError) as e:
        raise HTTPException(400, f"invalid JSON body: {e}")
    if not isinstance(payload, dict):
        raise HTTPException(400, "continuity payload must be a JSON object")
    resume = str(payload.get("resume_job_id") or "").strip()
    try:
        if resume:
            if payload.get("manifest") is not None:
                raise ValueError("use resume_job_id without a replacement manifest")
            manifest = _load_continuity_resume(resume)
        else:
            manifest = payload.get("manifest")
            if not isinstance(manifest, dict):
                raise ValueError("manifest must be an object")
            manifest = continuity.reset_execution(continuity.validate_manifest(manifest))
        if manifest.get("polish", {}).get("enabled", False):
            raise ValueError("polish execution is deferred; set polish.enabled=false")
        retries = payload.get("retries", 1)
        if isinstance(retries, bool) or not isinstance(retries, int) or not 0 <= retries <= 4:
            raise ValueError("retries must be an integer in 0..4")
        run_qc = payload.get("run_qc", True)
        if not isinstance(run_qc, bool):
            raise ValueError("run_qc must be boolean")
    except (ValueError, OSError, continuity.ContinuityError) as e:
        raise HTTPException(400, str(e))
    job_payload = {
        "manifest": manifest, "retries": retries, "run_qc": run_qc,
        "user": payload.get("user"), "client": payload.get("client"),
        "resume_job_id": resume or None,
    }
    with job_slot():
        jid = new_job("continuity", job_payload)
        enqueue_job(jid, "continuity", job_payload, {})
    return {"job_id": jid}


@app.post("/trim")
async def api_trim(payload: dict):
    with job_slot():
        jid = new_job("trim", payload)
        enqueue_job(jid, "trim", payload, {})
    return {"job_id": jid}


@app.post("/freeze")
async def api_freeze(payload: dict):
    with job_slot():
        jid = new_job("freeze", payload)
        enqueue_job(jid, "freeze", payload, {})
    return {"job_id": jid}


@app.post("/caption")
async def api_caption(payload: dict):
    with job_slot():
        jid = new_job("caption", payload)
        enqueue_job(jid, "caption", payload, {})
    return {"job_id": jid}


# ------------------------------------------------------------------ Films B2: production tools
@app.post("/animatic")
async def api_animatic(payload: dict):
    # Validate the manifest up front so a bad move / shape is a clean 400 at
    # submit, not a job error (the flow re-validates as a backstop).
    manifest = payload.get("shots") or payload.get("manifest")
    if not isinstance(manifest, list) or not manifest:
        raise HTTPException(400, "shots: non-empty list of {image, duration, move} required")
    for i, shot in enumerate(manifest):
        if not isinstance(shot, dict) or not shot.get("image"):
            raise HTTPException(400, f"shots[{i}]: {{image, duration, move}} object required")
        move = str(shot.get("move", "static")).strip().lower()
        if move not in ANIMATIC_MOVES:
            raise HTTPException(400, f"shots[{i}].move: unknown move '{move}' "
                                     f"(valid: {', '.join(ANIMATIC_MOVES)})")
    with job_slot():
        jid = new_job("animatic", payload)
        enqueue_job(jid, "animatic", payload, {})
    return {"job_id": jid}


def validate_extract_frame_payload(payload: dict):
    """Submit-time validation for POST /extract_frame (Films B2).

    Pure function (no I/O, no ffmpeg, no GPU) so it can be unit-tested
    without the server. Returns an error string (for a clean 400) or None
    when the payload is valid. Rules, first failure wins:
      1. exactly one of frame/time/positions/n present (key in body, value
         not null) — zero or two-plus present is an error
      2. frame: int, or a string that parses as int (bool is NOT an int)
      3. n: int, or a string that parses as int (bool rejected)
      4. time: JSON number (int/float; bool and strings rejected)
      5. positions: list, every element exactly "first"/"middle"/"last"
    The worker flow (flow_extract_frame) re-validates as a backstop; this
    only rejects bad submits early with a clean 400 instead of a mid-flight
    ValueError (e.g. frame="last" -> int() failure)."""
    def _int_like(v):
        if isinstance(v, bool):
            return False
        if isinstance(v, int):
            return True
        if isinstance(v, str):
            try:
                int(v)
            except ValueError:
                return False
            return True
        return False

    present = [k for k in ("frame", "time", "positions", "n")
               if payload.get(k) is not None]
    if len(present) != 1:
        return ("provide exactly one of: frame (int), time (s), "
                "positions (list), n (int even-spacing)")
    k = present[0]
    if k in ("frame", "n"):
        if _int_like(payload[k]):
            return None
        if k == "frame":
            return ("frame must be an int frame index - use positions: "
                    "[\"last\"] for named frames")
        return "n must be an int (evenly-spaced frame count)"
    if k == "time":
        v = payload[k]
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return None
        return "time must be a number (seconds)"
    # positions
    v = payload[k]
    if isinstance(v, list) and all(
            isinstance(p, str) and p in ("first", "middle", "last")
            for p in v):
        return None
    return 'positions must be a list of "first"/"middle"/"last"'


@app.post("/extract_frame")
async def api_extract_frame(payload: dict):
    if "source" not in payload:
        raise HTTPException(400, "source is required")
    err = validate_extract_frame_payload(payload)
    if err:
        raise HTTPException(400, err)
    with job_slot():
        jid = new_job("extract_frame", payload)
        enqueue_job(jid, "extract_frame", payload, {})
    return {"job_id": jid}


@app.post("/motion_qc")
async def api_motion_qc(payload: dict):
    """Submit deterministic motion analysis for an approved video source."""
    if "source" not in payload:
        raise HTTPException(400, "source is required")
    try:
        options = motion_qc_lib.normalize_options(
            payload, default_enabled=True, require_direction=True)
        if not options["enabled"]:
            raise ValueError("motion QC must be enabled")
        _resolve_motion_source(payload["source"])
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc))
    payload = dict(payload)
    payload.update(options)
    with job_slot():
        jid = new_job("motion_qc", payload)
        enqueue_job(jid, "motion_qc", payload, {})
    return {"job_id": jid}


@app.post("/qc_montage")
async def api_qc_montage(payload: dict):
    # Films B3: clip QC montage (ffmpeg only). source + n (2..12, default 3) +
    # label (bool, default true) -> single hstack PNG with index labels.
    if "source" not in payload:
        raise HTTPException(400, "source is required")
    try:
        n = int(payload.get("n", 3))
    except (TypeError, ValueError):
        raise HTTPException(400, "n must be an int (2..12)")
    if not 2 <= n <= 12:
        raise HTTPException(400, "n: 2..12")
    with job_slot():
        jid = new_job("qc_montage", payload)
        enqueue_job(jid, "qc_montage", payload, {})
    return {"job_id": jid}


@app.post("/montage")
async def api_montage(payload: dict):
    # Films B5: generic video -> montage grid (ffmpeg only). source + n (2..36,
    # default 9 = 3x3) + label (bool, default true) -> grid PNG of even-spaced frames.
    if "source" not in payload:
        raise HTTPException(400, "source is required")
    try:
        n = int(payload.get("n", 9))
    except (TypeError, ValueError):
        raise HTTPException(400, "n must be an int (2..36)")
    if not 2 <= n <= 36:
        raise HTTPException(400, "n: 2..36")
    with job_slot():
        jid = new_job("montage", payload)
        enqueue_job(jid, "montage", payload, {})
    return {"job_id": jid}


@app.post("/montage_image")
async def api_montage_image(payload: dict):
    """T1: still-image montage (contact sheet / review grid from N panel images).

    Payload: {images: [<path>...], cols?: int, rows?: int, width?: int (480),
    height?: int (270), label?: bool (true), gutter?: int (4), client?: str}
    Returns: {job_id} (poll GET /jobs/{id} for {path, location, cells, grid}).
    """
    images = payload.get("images")
    if not isinstance(images, list) or not images:
        raise HTTPException(400, "images must be a non-empty list of paths")
    n = len(images)
    if not 2 <= n <= 36:
        raise HTTPException(400, f"images: 2..36 (got {n})")
    with job_slot():
        jid = new_job("montage_image", payload)
        enqueue_job(jid, "montage_image", payload, {})
    return {"job_id": jid}


@app.post("/upscale_image")
async def api_upscale_image(payload: dict):
    """T2: still-image upscaler (SeedVR2 quality / 4xUltrasharp fast).

    Payload: {image: <path>, resolution?: int (1080), pipeline?: 'a2'|'b',
    noise_scale?: float, seed?: int, client?: str}
    Returns: {job_id} (poll GET /jobs/{id} for {path, location, width, height}).
    """
    if "image" not in payload:
        raise HTTPException(400, "image is required")
    pipeline = payload.get("pipeline", "a2")
    if pipeline not in ("a2", "b"):
        raise HTTPException(400, "pipeline must be 'a2' (4xUltrasharp) or 'b' (SeedVR2)")
    resolution = payload.get("resolution", 1080)
    try:
        resolution = int(resolution)
    except (TypeError, ValueError):
        raise HTTPException(400, "resolution must be an integer")
    if resolution < 64:
        raise HTTPException(400, "resolution must be >= 64")
    with job_slot():
        jid = new_job("upscale_image", payload)
        enqueue_job(jid, "upscale_image", payload, {})
    return {"job_id": jid}


@app.post("/separate_stems")
async def api_separate_stems(payload: dict):
    """T3: stem separation (demucs). Exposes the demucs model already in the
    pipeline (used internally by transcribe) as a first-class job.

    Payload: {audio: <path>, model?: 'htdemucs'|'htdemucs_ft' (htdemucs),
    six_stems?: bool (false), client?: str}
    Returns: {job_id} (poll GET /jobs/{id} for stem paths).
    """
    if "audio" not in payload:
        raise HTTPException(400, "audio is required")
    model = payload.get("model", "htdemucs")
    if model not in ("htdemucs", "htdemucs_ft"):
        raise HTTPException(400, "model must be 'htdemucs' or 'htdemucs_ft'")
    with job_slot():
        jid = new_job("separate_stems", payload)
        enqueue_job(jid, "separate_stems", payload, {})
    return {"job_id": jid}


@app.post("/lipsync")
async def api_lipsync(payload: dict):
    # Films B4: MuseTalk v1.5 lip-sync (dedicated GPU 1 worker container).
    # video + wav (+ face_box optional [x1,y1,x2,y2]) -> clip with the lower
    # face synced to the audio. Submit-time validation: presence + face_box
    # shape (bad file paths surface as job errors, like the other flows).
    if "video" not in payload:
        raise HTTPException(400, "video is required")
    if "audio" not in payload:
        raise HTTPException(400, "audio is required")
    fb = payload.get("face_box")
    if fb is not None:
        try:
            fb = [int(x) for x in fb]
        except (TypeError, ValueError):
            raise HTTPException(400, "face_box must be [x1,y1,x2,y2] pixel ints")
        if len(fb) != 4 or any(x < 0 for x in fb) or fb[2] <= fb[0] or fb[3] <= fb[1]:
            raise HTTPException(400, "face_box must be [x1,y1,x2,y2] with x2>x1 and y2>y1")
    with job_slot():
        jid = new_job("lipsync", payload)
        enqueue_job(jid, "lipsync", payload, {})
    return {"job_id": jid}


# ------------------------------------------------------------------ M5-M7: sync helpers
@app.get("/info")
def api_info(path: str):
    p = Path(path)
    if not p.is_absolute():
        p = RUN_DIR / p
    p = p.resolve()
    if not p.is_file():
        raise HTTPException(404, "not found")
    try:
        return _probe_summary(p)
    except Exception as e:
        raise HTTPException(400, f"probe failed: {e}")


@app.post("/upload_local")
def api_upload_local(payload: dict):
    src = Path(str(payload.get("source", ""))).expanduser()
    if not src.is_absolute() or not src.is_file():
        raise HTTPException(400, "source must be an existing absolute path on this host")
    # Confinement: only ComfyUI's input/output tree may be bridged in. The
    # endpoint is unauthenticated (LAN-trust) — arbitrary host files (e.g.
    # /etc/passwd) must NOT become media_jobs files (then /dl_token could
    # exfiltrate them).
    base = BASEDIR.resolve()
    rp = src.resolve()
    if not str(rp).startswith(str(base) + "/"):
        raise HTTPException(400, "source must be under the ComfyUI basedir "
                                 f"({base})")
    dest = _unique(_uploads_dir(payload.get("subdirectory")) / f"{_ts()}_{src.name}")
    shutil.copy2(src, dest)
    return {"path": str(dest)}


@app.post("/download")
def api_download(payload: dict):
    url = str(payload.get("url", ""))
    if not url.startswith(("http://", "https://")):
        raise HTTPException(400, "url must be http(s)")
    filename = os.path.basename(str(payload.get("filename") or
                                    urllib.parse.urlparse(url).path)) or "download"
    dest = _unique(_uploads_dir(payload.get("subdirectory")) / f"{_ts()}_{filename}")
    cap = UPLOAD_MAX_MB * 1024 * 1024
    with urllib.request.urlopen(url, timeout=600) as r:
        data = r.read()
    if len(data) > cap:
        raise HTTPException(413, f"file exceeds {UPLOAD_MAX_MB}MB cap")
    dest.write_bytes(data)
    return {"path": str(dest)}


# ------------------------------------------------------------------ M8: client file transfer
@app.post("/upload")
async def api_upload(file: UploadFile = File(...), subdirectory: str = Form(None)):
    dest = _unique(_uploads_dir(subdirectory) / f"{_ts()}_{os.path.basename(file.filename or 'upload')}")
    cap = UPLOAD_MAX_MB * 1024 * 1024
    written = 0
    with open(dest, "wb") as f:
        while True:
            chunk = file.file.read(1 << 20)
            if not chunk:
                break
            written += len(chunk)
            if written > cap:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, f"file exceeds {UPLOAD_MAX_MB}MB cap")
            f.write(chunk)
    return {"path": str(dest)}


@app.post("/dl_token")
def api_dl_token(payload: dict):
    if not MEDIA_DL_SECRET:
        raise HTTPException(503, "MEDIA_DL_SECRET not configured")
    p = _safe_media_jobs_path(str(payload.get("path", "")))
    if p is None or not p.is_file():
        raise HTTPException(404, "not found")
    ttl_h = float(payload.get("ttl_hours", 24))
    if not (0 < ttl_h <= 168):
        raise HTTPException(400, "ttl_hours must be in (0, 168]")
    expiry = int(time.time()) + int(ttl_h * 3600)
    token = _mint_token(str(p), expiry)
    logger.info("dl_token minted: path=%s expires_at=%s",
                p, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expiry)))
    return {"token": token, "url_path": f"/dl/{token}",
            "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expiry))}


@app.get("/dl/{token}")
def api_dl(token: str):
    p = _verify_token(token)
    if p is None or not p.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(p)


# ------------------------------------------------------------------ Films B1: project store
# The "project bible": one dir per film under RUN_DIR/media_projects (env
# MEDIA_PROJECTS_ROOT), mirrored append-only to the NAS (projects.nas_sync).
# media_projects/ is OUTSIDE media_jobs/ — the retention sweeper never touches
# it (projects are durable by design; see the API doc).
# All routes below are SYNC (fast CPU/ffmpeg ops, no job queue).

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def _project_register_shot(slug: str, shot_id: str, payload: dict, jid: str,
                            video_host: str) -> dict:
    """Copy a finished shot clip into production/clips/<shot_id>_<take>.mp4
    (takes are never overwritten) and append it to takes.json."""
    root = projects.project_dir(slug)
    tp = root / "takes.json"
    takes = json.loads(tp.read_text()) if tp.is_file() else {}
    n = len(takes.get(shot_id, [])) + 1
    dest = root / "production" / "clips" / f"{shot_id}_{n:02d}.mp4"
    shutil.copy2(video_host, dest)
    entry = projects.register_take(slug, shot_id, {
        "job_id": jid, "seed": payload.get("seed"), "prompt": payload.get("prompt"),
        "model": payload.get("model"), "path": str(dest),
        "source_job_path": str(video_host)})
    return entry[shot_id][-1]


def _render_storyboard_pages(slug: str, per_page: int, page_size: str) -> dict:
    """Render labeled grid pages from the saved shotplan + existing keyframes
    (ffmpeg-only, no GPU; missing keyframes -> placeholder cell). Deterministic
    ordering = shotplan order. Output: storyboard/pages/page_NN.png."""
    meta = projects.load(slug)
    sp = projects.load_shotplan(slug)
    shots = projects.micro_shots(sp)
    if not shots:
        raise ValueError("shotplan has no micro_shots")
    pw, ph = (int(x) for x in page_size.lower().split("x"))
    cols = math.ceil(math.sqrt(per_page))
    n_pages = math.ceil(len(shots) / per_page)
    root = projects.project_dir(slug)
    caps_dir = projects.PROJECTS_ROOT / ".caps" / f"{slug}_{_ts()}"
    caps_dir.mkdir(parents=True, exist_ok=True)
    fs = max(12, int(ph * 0.06))
    pages = []
    try:
        for pi in range(n_pages):
            cells = shots[pi * per_page:(pi + 1) * per_page]
            n_cells = len(cells)
            rows_pg = math.ceil(n_cells / cols)
            inputs: list[str] = []
            fexprs: list[str] = []
            n_in = 0
            for ci, ms in enumerate(cells):
                sid = str(ms.get("shot_id", f"cell_{ci}"))
                kf = root / "storyboard" / "keyframes" / f"{sid}.png"
                cap = (f"{sid} · {ms.get('shot_type', '?')} · "
                       f"{ms.get('duration_frames', '?')}f · "
                       f"{ms.get('animatic_move', '?')} · risk:{ms.get('risk_level', '?')}")
                cap_f = caps_dir / f"cap_{pi}_{ci}.txt"
                cap_f.write_text(cap)
                idx = n_in
                n_in += 1
                if kf.is_file():
                    inputs += ["-i", to_container(str(kf))]
                else:
                    inputs += ["-f", "lavfi", "-t", "1",
                               "-i", f"color=c=0x2b2b2b:s={pw}x{ph}"]
                f = (f"[{idx}:v]scale={pw}:{ph}:force_original_aspect_ratio=decrease,"
                     f"pad={pw}:{ph}:(ow-iw)/2:(oh-ih)/2:color=black")
                if not kf.is_file():
                    nk_f = caps_dir / f"nk_{pi}_{ci}.txt"
                    nk_f.write_text("no keyframe")
                    f += (f",drawtext=fontfile={FONT_BOLD}:textfile={to_container(nk_f)}:"
                          f"fontsize={int(fs * 1.4)}:fontcolor=0x999999:"
                          f"x=(w-text_w)/2:y=(h-text_h)/2")
                f += (f",drawtext=fontfile={FONT_BOLD}:textfile={to_container(cap_f)}:"
                      f"fontsize={fs}:fontcolor=white:box=1:boxcolor=black@0.6:boxborderw=6:"
                      f"x=(w-text_w)/2:y=h-th-8[c{ci}]")
                fexprs.append(f)
            # grid: rows of hstack, then vstack (each needs >=2 inputs;
            # single-cell rows / single-row pages pass the label through)
            row_exprs = []
            for ri in range(rows_pg):
                row_cells = list(range(ri * cols, min((ri + 1) * cols, n_cells)))
                if len(row_cells) == 1:
                    row_exprs.append(f"[c{row_cells[0]}]null[r{ri}]")
                else:
                    row_exprs.append(
                        f"{''.join(f'[c{c}]' for c in row_cells)}"
                        f"hstack=inputs={len(row_cells)}[r{ri}]")
            fexprs += row_exprs
            if rows_pg == 1:
                fexprs.append("[r0]null[g]")
            else:
                fexprs.append(f"{''.join(f'[r{r}]' for r in range(rows_pg))}vstack=inputs={rows_pg}[g]")
            footer_f = caps_dir / f"footer_{pi}.txt"
            footer_f.write_text(f"{meta.get('title', slug)} — page {pi + 1}/{n_pages}")
            fexprs.append(
                f"[g]pad=iw:ih+28:0:0:color=black,"
                f"drawtext=fontfile={FONT_BOLD}:textfile={to_container(footer_f)}:"
                f"fontsize=18:fontcolor=white:x=(w-text_w)/2:y=h-24[out]")
            out_host = root / "storyboard" / "pages" / f"page_{pi + 1:02d}.png"
            run_ffmpeg(["-y", *inputs, "-filter_complex", ";".join(fexprs),
                        "-map", "[out]", "-frames:v", "1", str(to_container(out_host))], timeout=900)
            pages.append(str(out_host))
        return {"pages": pages, "n_shots": len(shots), "n_pages": n_pages,
                "page_size": f"{pw}x{ph}", "per_page": per_page}
    finally:
        shutil.rmtree(caps_dir, ignore_errors=True)


@app.post("/projects")
def api_projects_create(payload: dict):
    """Create a project (the "project bible" dir + project.json).
    Optional `kind`: film (default) | comic | song | album | art | story |
    presentation — selects the per-kind dir layout + approval gates."""
    slug = str(payload.get("slug", "")).strip()
    title = str(payload.get("title", "")).strip() or slug
    kind = str(payload.get("kind", "film")).strip()
    if not projects.SLUG_RE.match(slug):
        raise HTTPException(400, "slug must match [a-z0-9_] (1-64 chars)")
    try:
        meta = projects.create(slug, title, kind)
    except FileExistsError:
        raise HTTPException(409, f"project exists: {slug}")
    except ValueError as e:
        raise HTTPException(400, str(e))
    projects.nas_sync(slug)  # initial mirror (best-effort; sets pending on failure)
    return {"slug": slug, "project": str(projects.project_dir(slug)),
            "status": meta["status"], "nas_sync": meta["nas_sync"]}


@app.get("/projects")
def api_projects_list():
    """List projects: slug + status + updated + NAS pending flag."""
    return {"projects": projects.list_projects(),
            "root": str(projects.PROJECTS_ROOT),
            "nas_root": str(projects.NAS_ROOT)}


@app.get("/projects/{slug}")
def api_projects_get(slug: str):
    """Manifest (project.json) + tree summary + takes + nas_sync state."""
    try:
        meta = projects.load(slug)
    except FileNotFoundError:
        raise HTTPException(404, f"project not found: {slug}")
    root = projects.project_dir(slug)
    # Per-kind layout: count files in every top-level section (film projects
    # yield exactly bible/storyboard/production — the pre-P0 shape).
    tree = {}
    for top in sorted(p for p in root.iterdir() if p.is_dir()):
        tree[top.name] = sum(1 for p in top.rglob("*") if p.is_file())
    tp = root / "takes.json"
    takes = json.loads(tp.read_text()) if tp.is_file() else {}
    return {**meta, "tree": tree, "takes": takes}


@app.post("/projects/{slug}/assets")
async def api_projects_assets(slug: str, path: str = Form(...),
                              file: UploadFile = File(...)):
    """Register an asset (char sheet / env plate / keyframe / voice ref).
    `path` = project-relative destination (e.g. bible/characters/hero/turnaround.png
    or storyboard/keyframes/s01.png)."""
    if not projects.exists(slug):
        raise HTTPException(404, f"project not found: {slug}")
    rel = str(path).strip().lstrip("/")
    if not rel or ".." in Path(rel).parts:
        raise HTTPException(400, "path must be project-relative (no '..')")
    # P0 creative store: non-film kinds must stay inside their conventional
    # sections (film is left unvalidated — pre-P0 behavior, exactly).
    # Exception: the two project-root durable-record files (takes.json —
    # GPU job ledger; state.json — crash-proofing state) are kind-agnostic:
    # every kind mirrors them via this endpoint (media-film F5 convention,
    # extended to comic-book). Re-registration overwrites (full-file mirror).
    meta = projects.load(slug)
    kind = projects._kind_of(meta)
    if kind != "film" and rel not in projects.DURABLE_RECORD_PATHS:
        sections = projects.KIND_SECTIONS[kind]
        if not any(rel == s or rel.startswith(s + "/") for s in sections):
            raise HTTPException(
                400, f"path for kind {kind!r} must be under one of: "
                     f"{', '.join(sections)}")
    proj_root = projects.project_dir(slug).resolve()
    dest = (proj_root / rel).resolve()
    if not str(dest).startswith(str(proj_root) + "/"):
        raise HTTPException(400, "path must stay inside the project dir")
    data = await file.read()
    cap = UPLOAD_MAX_MB * 1024 * 1024
    if len(data) > cap:
        raise HTTPException(413, f"file exceeds {UPLOAD_MAX_MB}MB cap")
    dest.parent.mkdir(parents=True, exist_ok=True)
    projects._open_up(dest.parent)  # comfy uid must traverse/write project dirs
    dest.write_bytes(data)
    projects.register_asset(slug, rel, len(data))
    return {"path": str(dest), "size": len(data)}


@app.post("/projects/{slug}/shotplan")
def api_projects_shotplan_save(slug: str, payload: dict):
    """Save/replace the two-tier shotplan (validated; 400 with the exact field
    list on failure). Accepts {shotplan: {...}} or a bare shotplan object."""
    if not projects.exists(slug):
        raise HTTPException(404, f"project not found: {slug}")
    sp = payload.get("shotplan") if isinstance(payload, dict) and "shotplan" in payload else payload
    try:
        return projects.save_shotplan(slug, sp)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/projects/{slug}/shotplan")
def api_projects_shotplan_get(slug: str):
    """Fetch the saved shotplan (incl. schema_warnings + saved ts)."""
    try:
        return projects.load_shotplan(slug)
    except FileNotFoundError:
        raise HTTPException(404, f"no shotplan saved for project {slug}")


@app.post("/projects/{slug}/storyboard_pages")
def api_projects_storyboard_pages(slug: str, payload: dict):
    """Render labeled grid pages from the shotplan + existing keyframes
    (ffmpeg-only; missing keyframes -> placeholder cell). Sync, not a job.
    Pages are a mutation — push to the NAS after a successful render
    (canonical store: the NAS must reflect every mutation)."""
    if not projects.exists(slug):
        raise HTTPException(404, f"project not found: {slug}")
    try:
        per_page = int(payload.get("per_page", 6))
        page_size = str(payload.get("page_size", "640x360"))
        if not (1 <= per_page <= 24):
            raise ValueError("per_page must be 1..24")
        m = re.match(r"^(\d{2,4})x(\d{2,4})$", page_size.lower())
        if not m or not (64 <= int(m.group(1)) <= 2048 and 64 <= int(m.group(2)) <= 2048):
            raise ValueError("page_size must be WxH (64..2048 each), e.g. 640x360")
    except (TypeError, ValueError) as e:
        raise HTTPException(400, str(e))
    try:
        out = _render_storyboard_pages(slug, per_page, page_size)
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(400, str(e))
    projects.nas_sync(slug)  # best-effort; sets pending on failure
    return out


@app.post("/projects/{slug}/approve")
def api_projects_approve(slug: str, payload: dict):
    """Set an approval gate (idempotent). film: what='storyboard' (the
    anti-suck-atude gate: no draft video before this). Other kinds:
    per-kind gates (story/presentation: outline; comic: thumbnails +
    page_<n>; album: concept; art: spec)."""
    if not projects.exists(slug):
        raise HTTPException(404, f"project not found: {slug}")
    what = str(payload.get("what", "")).strip()
    if not what:
        raise HTTPException(400, "what is required (v1: 'storyboard')")
    try:
        meta = projects.approve(slug, what, payload.get("note"), payload.get("by"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"slug": slug, "status": meta["status"], "approval": meta["approval"]}


@app.post("/projects/{slug}/sync")
def api_projects_sync(slug: str):
    """Force the NAS rsync now; returns synced file count + ok."""
    if not projects.exists(slug):
        raise HTTPException(404, f"project not found: {slug}")
    return projects.nas_sync(slug, force=True)


if __name__ == "__main__":
    _seed_voices_manifest()  # idempotent; creates the library manifest on first boot
    stage_luts()  # idempotent; stages bundled LUTs into RUN_DIR/luts/ (Films B2)
    # Start the media_jobs retention sweeper (hourly; see MEDIA_JOB_RETENTION_DAYS).
    threading.Thread(target=_retention_loop, name="retention", daemon=True).start()
    # Bind host is configurable so it can run on the host loopback (127.0.0.1)
    # or on all interfaces (0.0.0.0) for LAN/remote MCP access. Default 0.0.0.0
    # so the remote media-mcp client can reach <gpu-host>:8189 (LAN-only, like
    # ComfyUI — do NOT expose publicly).
    _host = os.environ.get("PIPELINE_HOST", "0.0.0.0")
    _port = int(os.environ.get("PIPELINE_PORT", "8189"))
    uvicorn.run(app, host=_host, port=_port, log_level="info")