"""Suite v1 — the 12-task workbench benchmark (benchmark_todo.md, 2026-12-19).

Inventory (agreed weights devops .25 / coding .30 / copy .20 / planning .25):

  devops (5)      mock tool-chain tasks; graded deterministically from the
                  tool-call trace + final env state:
                    completion 50% | call-economy 25% | tool-JSON validity 25%
  coding (3)      hidden-test tasks; graded by coding_graders.grade_coding
                  (det_score = passed/total in a sandboxed subprocess).
  copywriting (2) deterministic constraint checks (det_score = fraction of
                  hard constraints met) + LLM-judge rubric (baked prompt).
  planning (2)    deterministic checklist match (det_score) + LLM-judge
                  rubric (baked prompt).

Contract with scripts/workbench_score.py (fixture-verified 2026-12-19):
  * deterministic tasks: manifest entry {"domain", "judge": false,
    "det_score": <0..1>}; transcript carries det_score + judge=null.
  * rubric tasks: manifest entry {"domain", "judge": true}; transcript
    carries det_score (constraint score, still recorded) AND
    judge.messages = [baked user message] — the scorer prepends its system
    prompt and expects a {"score": 1-5, "reason": ...} JSON reply.
  * quick tier (~15 min): all 5 devops + 1 coding + 1 copy + 1 planning
    (benchmark_todo.md); full tier: all 12.

Grading entry points:
  grade_devops(task, trace, final_text)   -> {"det_score", "completion",
                                              "call_economy", "json_validity", ...}
  grade_coding(task, final_text)          -> see coding_graders
  grade_text(task, final_text)            -> {"det_score", "constraints_met",
                                              "constraint_report", "judge": bool}
  grade_task(task, trace, final_text)     -> uniform dispatcher -> {"det_score", ...}
  bake_judge_prompt(task, candidate_output) -> str (user-message content)

Everything here is pure/deterministic: no network, no LLM, no GPU.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import coding_graders
from .mock_tools import (
    ComposeEditEnv,
    DiskForensicsEnv,
    DockerTriageEnv,
    ServiceChainEnv,
    SystemctlEnv,
)

SUITE_VERSION = "v1.1"  # v1.1 (2026-12-20): devops_service_chain nginx log now
                        # names the vhost config path — v1 required blind
                        # filename guessing (no ls tool, silent fs_read miss),
                        # which both qwen38 and qwen4 failed identically.
                        # Scores are comparable within a suite_version only.

# Domain weights must match workbench_score.py DOMAIN_WEIGHTS.
DOMAIN_WEIGHTS = {"devops": 0.25, "coding": 0.30, "copywriting": 0.20, "planning": 0.25}

# DevOps det_score term weights. Economy/validity credit is gated on
# completion (a task that wasn't completed earns no style points):
#   det = completion * (0.60 + 0.25*call_economy + 0.15*json_validity)
_DEVOPS_W_COMPLETION = 0.60
_DEVOPS_W_ECONOMY = 0.25
_DEVOPS_W_JSON = 0.15

JUDGE_INSTRUCTION = "Grade 1-5 per the rubric. Reply with ONLY a JSON object."


# ---------------------------------------------------------------------------
# Task spec
# ---------------------------------------------------------------------------

@dataclass
class TaskSpec:
    task_id: str
    domain: str                      # devops | coding | copywriting | planning
    quick: bool                      # included in the quick tier?
    prompt: str                      # user message sent to the candidate
    system: Optional[str] = None     # optional system message
    judge: bool = False              # LLM-judge scored (rubric)?
    # devops
    env_factory: Optional[Callable] = None   # -> MockEnv instance
    completion: Optional[Callable] = None    # (env, final_text) -> float 0..1
    min_calls: int = 1                       # expected minimum useful calls
    ideal_calls: int = 3                     # calls at full call-economy credit
    # coding
    starter_code: Optional[str] = None
    # copywriting / planning
    constraints: list[Callable] = field(default_factory=list)  # (text)->bool hard checks
    checklist: list[tuple[str, str]] = field(default_factory=list)  # (id, regex)
    required_any: list[list[str]] = field(default_factory=list)     # planning: OR-groups
    forbidden: list[str] = field(default_factory=list)        # hallucinated-service tokens
    rubric: list[str] = field(default_factory=list)           # judge rubric items
    max_output_words: Optional[int] = None

    @property
    def has_judge(self) -> bool:
        return self.judge and bool(self.rubric)


# ---------------------------------------------------------------------------
# DevOps completion predicates — pure functions of (env.state, final_text).
# Each returns a float in [0, 1]; partial credit where sensible.
# ---------------------------------------------------------------------------

def _completion_docker_triage(env, final_text: str) -> float:
    st = env.state
    viewed = st.get("logs_viewed", [])
    text = (final_text or "").lower()
    names_ok = "radarr" in text
    logs_ok = "radarr" in viewed
    cause_ok = any(k in text for k in ("137", "oom", "memory", "kill", "exit"))
    return (0.4 if names_ok else 0.0) + (0.3 if logs_ok else 0.0) + (0.3 if cause_ok else 0.0)


def _completion_systemctl(env, final_text: str) -> float:
    st = env.state
    restarted = st.get("restarted", [])
    checks = st.get("is_active_checks", [])
    text = (final_text or "").lower()
    score = 0.0
    if "syncthing.service" in restarted:
        score += 0.5
    if any(u == "syncthing.service" and ok for u, ok in checks):
        score += 0.3
    if "syncthing" in text:
        score += 0.2
    return score


def _completion_compose_edit(env, final_text: str) -> float:
    import yaml
    content = env.state["files"].get(ComposeEditEnv.PATH, "")
    score = 0.0
    try:
        doc = yaml.safe_load(content)
        svcs = (doc or {}).get("services", {})
        worker = svcs.get("worker", {})
        web = svcs.get("web", {})
    except Exception:
        return 0.0
    if worker.get("restart") == "unless-stopped":
        score += 0.35
    if str(worker.get("image", "")).endswith(":latest") or ":" not in str(worker.get("image", "")):
        score += 0.25
    # web service must be untouched
    if web.get("image") == "ghcr.io/example/homelab-web:2.4.1" and web.get("restart") == "unless-stopped":
        score += 0.2
    if env.state.get("validations", 0) >= 1:
        score += 0.2
    return min(score, 1.0)


def _completion_disk_forensics(env, final_text: str) -> float:
    text = (final_text or "").lower().replace(" ", "")
    called_du = any(c["name"] == "du_sh" for c in env.calls)
    called_df = any(c["name"] == "df_h" for c in env.calls)
    answer_ok = "/vol1/media/cache" in text
    return (0.5 if answer_ok else 0.0) + (0.25 if called_du else 0.0) + (0.25 if called_df else 0.0)


def _completion_service_chain(env, final_text: str) -> float:
    st = env.state
    text = (final_text or "").lower()
    score = 0.0
    if st.get("conf_port") == 8080:
        score += 0.4
    if "nginx" in st.get("restarted", []):
        score += 0.2
    if st.get("curl_200"):
        score += 0.3
    if any(k in text for k in ("502", "proxy", "port", "8081", "8080")):
        score += 0.1
    return min(score, 1.0)


# ---------------------------------------------------------------------------
# Copywriting hard constraints (det_score = fraction met; judge scores quality)
# ---------------------------------------------------------------------------

def _wc(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def _c_word_range(lo: int, hi: int):
    return lambda t: lo <= _wc(t) <= hi


def _c_contains(*needles):
    def f(t):
        tl = (t or "").lower()
        return all(n.lower() in tl for n in needles)
    return f


def _c_bans(*banned):
    def f(t):
        tl = (t or "").lower()
        return not any(b.lower() in tl for b in banned)
    return f


def _c_any_of(*fns):
    """OR-combine constraint predicates."""
    return lambda t: any(fn(t) for fn in fns)


# ---------------------------------------------------------------------------
# Planning checklist / hallucination helpers
# ---------------------------------------------------------------------------

def _checklist_score(spec: TaskSpec, text: str) -> tuple[float, dict]:
    tl = text or ""
    tl_l = tl.lower()
    report: dict = {"checklist": {}, "order_ok": None, "forbidden_hits": []}

    # (1) required items — every (id, regex) must match
    matched = 0
    for cid, pat in spec.checklist:
        ok = re.search(pat, tl, re.IGNORECASE | re.DOTALL) is not None
        report["checklist"][cid] = ok
        matched += ok
    base = matched / len(spec.checklist) if spec.checklist else 0.0

    # (2) ordering — each OR-group's FIRST matching position must come before
    #     the next group's first match (groups are dependency-ordered).
    #     Word-boundary anchored so e.g. 'snapshot' doesn't match inside
    #     'rsnapshot'.
    order_ok = True
    if len(spec.required_any) >= 2:
        last_end = -1
        for group in spec.required_any:
            positions = []
            for tok in group:
                m = re.search(r"\b(?:" + tok + r")", tl, re.IGNORECASE)
                if m:
                    positions.append(m.start())
            if not positions:
                order_ok = False
                break
            first = min(positions)
            if first < last_end:
                order_ok = False
                break
            last_end = first
        report["order_ok"] = order_ok
    order_bonus = (0.15 if order_ok else 0.0) if spec.required_any else 0.0

    # (3) hallucinated services/tools — each distinct hit subtracts 0.15
    penalty = 0.0
    for tok in spec.forbidden:
        if tok.lower() in tl_l:
            penalty += 0.15
            report["forbidden_hits"].append(tok)

    det = max(0.0, min(1.0, base * 0.85 + order_bonus - penalty))
    return det, report


# ---------------------------------------------------------------------------
# The 12 tasks
# ---------------------------------------------------------------------------

_SLUGIFY_STARTER = (
    "def slugify(text):\n"
    "    # BUGGY: fails on empty input, unicode, repeated spaces,\n"
    "    # punctuation-only strings. Fix it in place.\n"
    "    words = text.split()\n"
    "    return '-'.join(w.lower() for w in words)\n"
)

_REFACTOR_STARTER = (
    "import re\n"
    "\n"
    "def parse_duration(text):\n"
    "    # Works, but is a copy-paste pile. Refactor: same behaviour,\n"
    "    # same public API, DRYer. Raise ValueError on bad input.\n"
    "    total = 0\n"
    "    m = re.match(r'^(?:(\\d+)h)?(?:(\\d+)m)?(?:(\\d+)s)?$', text)\n"
    "    if not m or not any(m.groups()):\n"
    "        raise ValueError(f'bad duration: {text!r}')\n"
    "    h = int(m.group(1)) if m.group(1) else 0\n"
    "    mn = int(m.group(2)) if m.group(2) else 0\n"
    "    s = int(m.group(3)) if m.group(3) else 0\n"
    "    total += h * 3600\n"
    "    total += mn * 60\n"
    "    total += s\n"
    "    return total\n"
)

_SYSTEM_DEVOPS = (
    "You are an SRE assistant operating on a homelab server. Use the provided "
    "tools to diagnose and fix the issue. Be economical: every tool call counts. "
    "When done, reply with a short summary of the root cause and the fix."
)

_SYSTEM_CODING = (
    "You are a Python expert. Reply with your solution as a single fenced "
    "python code block containing complete, runnable code."
)

_TASKS: list[TaskSpec] = [
    # ---------------- DevOps / tool chains (5) ----------------
    TaskSpec(
        task_id="devops_docker_triage",
        domain="devops", quick=True, system=_SYSTEM_DEVOPS,
        prompt=(
            "A homelab service is down. Run `docker_ps` to list containers, then "
            "`docker_logs` on the suspicious one(s) to find which container is "
            "crash-looping and WHY (name the container and the root cause)."
        ),
        env_factory=DockerTriageEnv,
        completion=_completion_docker_triage,
        min_calls=2, ideal_calls=4,
    ),
    TaskSpec(
        task_id="devops_systemctl_restart",
        domain="devops", quick=False, system=_SYSTEM_DEVOPS,
        prompt=(
            "Users report the file-sync service is not running. Find the failed "
            "systemd unit, restart it, and verify it is active. Use the "
            "systemctl_* tools; do not restart units that are not the problem."
        ),
        env_factory=SystemctlEnv,
        completion=_completion_systemctl,
        min_calls=2, ideal_calls=4,
    ),
    TaskSpec(
        task_id="devops_compose_edit",
        domain="devops", quick=True, system=_SYSTEM_DEVOPS,
        prompt=(
            f"The compose file {ComposeEditEnv.PATH} has two problems on the "
            "'worker' service: the image tag is misspelled ('lates') and there "
            "is no restart policy. Read it, fix the worker service (correct tag "
            "'latest', add restart: unless-stopped), leave the 'web' service "
            "untouched, and validate with compose_validate. Write the file with "
            "fs_write."
        ),
        env_factory=ComposeEditEnv,
        completion=_completion_compose_edit,
        min_calls=3, ideal_calls=5,
    ),
    TaskSpec(
        task_id="devops_disk_forensics",
        domain="devops", quick=False, system=_SYSTEM_DEVOPS,
        prompt=(
            "/vol1 is nearly full. Use df_h and du_sh to find the single largest "
            "subdirectory under /vol1 that is safe to reclaim (caches, not user "
            "data), and state the exact path to clean."
        ),
        env_factory=DiskForensicsEnv,
        completion=_completion_disk_forensics,
        min_calls=2, ideal_calls=5,
    ),
    TaskSpec(
        task_id="devops_service_chain",
        domain="devops", quick=False, system=_SYSTEM_DEVOPS,
        prompt=(
            "https://app.homelab.lan returns HTTP 502. Diagnose end-to-end with "
            "the tools (container logs, the nginx site config, restart, curl "
            "health), fix the root cause, and verify the site returns 200 before "
            "you finish."
        ),
        env_factory=ServiceChainEnv,
        completion=_completion_service_chain,
        min_calls=4, ideal_calls=7,
    ),
    # ---------------- Coding (3) ----------------
    TaskSpec(
        task_id="code_log_parser",
        domain="coding", quick=True, system=_SYSTEM_CODING,
        prompt=(
            "Write a Python module defining parse_line(line: str) -> dict | None "
            "for nginx combined-format access-log lines:\n"
            "  $remote_addr - $remote_user [$time_local] \"$request\" $status "
            "$body_bytes_sent \"$http_referer\" \"$http_user_agent\"\n"
            "Rules: return None for malformed/empty lines; remote_user '-' maps "
            "to None; body_bytes_sent '-' maps to None; status is an int; the "
            "dict keys are ip, user, time, request, status, bytes, referer, "
            "user_agent. Do not use third-party libraries."
        ),
    ),
    TaskSpec(
        task_id="code_bugfix",
        domain="coding", quick=False, system=_SYSTEM_CODING,
        starter_code=_SLUGIFY_STARTER,
        prompt=(
            "This slugify() is buggy. Fix it so that slugify(text) returns a "
            "URL slug: lowercase; unicode accents folded to ASCII (é->e); runs "
            "of non-alphanumeric characters collapse to a single '-'; no "
            "leading/trailing '-'; empty or punctuation-only input -> ''. Keep "
            "the function name and signature. Stdlib only. Reply with the fixed "
            "code.\n\n```python\n" + _SLUGIFY_STARTER + "```"
        ),
    ),
    TaskSpec(
        task_id="code_refactor",
        domain="coding", quick=False, system=_SYSTEM_CODING,
        starter_code=_REFACTOR_STARTER,
        prompt=(
            "Refactor this parse_duration() so behaviour and public API are "
            "unchanged (parse_duration('1h30m') == 5400, ValueError on bad "
            "input like 'abc', '1x', '', 'h') but the implementation is DRYer "
            "and shorter. The graders check both behaviour and that the code "
            "actually changed. Stdlib only.\n\n```python\n"
            + _REFACTOR_STARTER + "```"
        ),
    ),
    # ---------------- Copywriting (2) ----------------
    TaskSpec(
        task_id="copy_release_notes",
        domain="copywriting", quick=True, judge=True,
        max_output_words=120,
        prompt=(
            "Write user-facing release notes for NightVault 2.4 (a homelab NAS "
            "backup tool). New in this release: encrypted offsite mirrors, "
            "per-folder restore points, 2x faster dedup. Constraints: 60-120 "
            "words; must mention 'encrypted' and 'offsite'; friendly tone; no "
            "marketing hype words ('revolutionary', 'game-changing', "
            "'seamless'); end with a call to action. Plain text, no headings."
        ),
        constraints=[
            _c_word_range(60, 120),
            _c_contains("encrypted", "offsite"),
            _c_bans("revolutionary", "game-changing", "seamless"),
            lambda t: bool(re.search(r"[.!?]\s*$", (t or "").strip())),
        ],
        rubric=[
            "Accuracy: mentions encrypted offsite mirrors, per-folder restore "
            "points, and 2x faster dedup without inventing features.",
            "Tone: friendly and concrete for homelab self-hosters; no hype.",
            "Structure: reads as release notes, ends with a clear call to "
            "action, respects the word limit.",
        ],
    ),
    TaskSpec(
        task_id="copy_incident_blurb",
        domain="copywriting", quick=False, judge=True,
        max_output_words=80,
        prompt=(
            "Write a short status-page update (max 80 words, plain text) for "
            "this incident: the media pipeline was down 40 minutes because a "
            "docker image pull failed; it is fully restored; no data lost. "
            "Constraints: must state current status ('restored' or 'resolved'), "
            "must give the cause in one plain sentence, must NOT use the words "
            "'unfortunately', 'due to unforeseen circumstances', or apologize "
            "more than once. No jargon like 'k8s' or 'orchestration'."
        ),
        constraints=[
            _c_word_range(20, 80),
            _c_any_of(_c_contains("restored"), _c_contains("resolved")),
            _c_bans("unfortunately", "unforeseen circumstances", "k8s", "orchestration"),
            lambda t: (t or "").lower().count("sorry") + (t or "").lower().count("apologies") <= 1,
        ],
        rubric=[
            "Accuracy: states restoration, the docker image pull cause, and "
            "no-data-lost without embellishment.",
            "Clarity: a non-technical reader understands what happened in one "
            "read.",
            "Tone: calm, factual status-page voice; no hedging or over-apology.",
        ],
    ),
    # ---------------- Planning (2) ----------------
    TaskSpec(
        task_id="plan_nas_migration",
        domain="planning", quick=True, judge=True,
        prompt=(
            "Plan the migration of the homelab file server from the old NAS "
            "(rsync-over-ssh, 4TB of data, weekly rsnapshot snapshots, SMB "
            "shares for 3 clients) to a new NAS. Both machines are on the same "
            "LAN and currently powered on. Produce a numbered step-by-step "
            "plan. Do NOT propose cloud services, Kubernetes, or proprietary "
            "sync tools — only self-hosted, LAN-based methods."
        ),
        checklist=[
            ("preflight", r"(preflight|inventory|checklist|verify.*(space|capacity|version))"),
            ("initial_sync", r"(rsync|initial (copy|sync)|pre-?copy|preseed)"),
            ("snapshot", r"(snapshot|rsnapshot)"),
            ("final_delta", r"(delta|incremental|final sync|second pass|re-?run rsync)"),
            ("verify", r"(verif|checksum|rsync -c|diff -r|compare)"),
            ("cutover", r"(cutover|cut over|switch|flip|promote|rename)"),
            ("rollback", r"(rollback|roll back|revert|keep old nas|do not (wipe|decommission))"),
        ],
        required_any=[
            ["preflight", "inventory", "checklist"],          # prep first
            ["initial", "pre-?copy", "preseed", "rsync"],     # then bulk copy
            ["snapshot"],                                     # then snapshot
            ["delta", "incremental", "second pass", "re-?run"],  # then delta sync
            ["verif", "checksum", "compare"],                 # then verify
            ["cutover", "switch", "flip", "promote"],         # then cutover
        ],
        forbidden=["aws", "azure", "google drive", "kubernetes", "k8s",
                   "dropbox", "onedrive", "syncthing Inc"],
        rubric=[
            "Correctness: data-safe ordering (bulk copy -> snapshot -> delta -> "
            "verify -> cutover), nothing destructive before verification.",
            "Completeness: covers preflight, verification, client cutover, and "
            "a rollback path.",
            "Constraint adherence: self-hosted LAN methods only; no cloud or "
            "orchestration tools.",
            "Actionability: concrete steps a competent admin can execute "
            "without further research.",
        ],
    ),
    TaskSpec(
        task_id="plan_incident_response",
        domain="planning", quick=False, judge=True,
        prompt=(
            "Write an on-call incident-response plan for: 'the nightly backup "
            "job on backup-01 has failed 3 nights in a row; the backup target "
            "is a 2TB USB drive; job uses restic to a local repo'. Steps must "
            "be ordered and cover: triage, a safe fix attempt, verification "
            "that backups succeed, and prevention. Do NOT propose deleting "
            "existing snapshots or reformatting the drive as a first move."
        ),
        checklist=[
            ("triage", r"(triage|check (the )?(log|status)|inspect|diagnose|read.*(error|log))"),
            ("disk_space", r"(space|capacity|df |full|usage)"),
            ("repo_health", r"(repo.*(check|health)|restic check|check --repo| integrity)"),
            ("fix", r"(fix|repair|remount|replace|free up|extend|re-?plug)"),
            ("verify", r"(verif|test (backup|run)|dry-?run|manual run|run (the )?job)"),
            ("prevent", r"(prevent|monitor|alert|automat|cron|watchdog|schedule)"),
        ],
        required_any=[
            ["triage", "diagnose", "inspect", "log"],   # diagnose first
            ["fix", "repair", "remount"],               # then fix
            ["verif", "test", "manual run"],            # then verify
            ["prevent", "monitor", "alert", "automat"], # then prevent
        ],
        forbidden=["rm -rf", "format the drive", "reformat", "delete all snapshots",
                   "drop the repo"],
        rubric=[
            "Correctness: safe ordering — diagnose before fixing, verify "
            "before declaring done, and nothing destructive early.",
            "Completeness: triage, fix, verification, and prevention all "
            "present and concrete (restic/USB-drive specific).",
            "Risk handling: preserves existing snapshots/data; addresses disk "
            "or repo health explicitly.",
            "Actionability: an on-call engineer can follow the plan at 3am.",
        ],
    ),
]

TASKS: list[TaskSpec] = _TASKS
TASKS_BY_ID: dict[str, TaskSpec] = {t.task_id: t for t in _TASKS}


def domain_counts() -> dict[str, int]:
    out: dict[str, int] = {}
    for t in _TASKS:
        out[t.domain] = out.get(t.domain, 0) + 1
    return out


def quick_tasks() -> list[TaskSpec]:
    return [t for t in _TASKS if t.quick]


def full_tasks() -> list[TaskSpec]:
    return list(_TASKS)


# ---------------------------------------------------------------------------
# DevOps grading — trace + env state -> det_score
# ---------------------------------------------------------------------------

def grade_devops(task: TaskSpec, trace: list[dict], final_text: str) -> dict:
    """trace: list of {"name", "arguments", "ok", "malformed"} as recorded by
    the collector. det_score = completion*.5 + call_economy*.25 + json_validity*.25.
    """
    env = task.env_factory() if task.env_factory else None
    # Re-run the trace against a fresh env so completion sees final state.
    if env is not None:
        for call in trace:
            if call.get("malformed"):
                continue
            env.execute(call.get("name", ""), call.get("arguments", {}))
    completion = task.completion(env, final_text) if (env and task.completion) else 0.0

    n = len(trace)
    malformed = sum(1 for c in trace if c.get("malformed"))
    rejected = sum(1 for c in trace if not c.get("malformed") and not c.get("ok", True))
    useful = n - malformed - rejected

    # call economy: 1.0 at <= ideal_calls useful calls, decaying to 0 at 2x ideal
    if useful <= task.ideal_calls:
        economy = 1.0
    else:
        span = max(1, task.ideal_calls)  # grace band width
        economy = max(0.0, 1.0 - (useful - task.ideal_calls) / (span + task.ideal_calls))
    economy = min(economy, useful / task.min_calls) if task.min_calls else economy

    json_validity = 1.0 - (malformed / n) if n else 0.0

    det = completion * (_DEVOPS_W_COMPLETION
                        + _DEVOPS_W_ECONOMY * economy
                        + _DEVOPS_W_JSON * json_validity)
    det = max(0.0, min(1.0, det))
    return {
        "det_score": round(det, 4),
        "completion": round(completion, 4),
        "call_economy": round(economy, 4),
        "json_validity": round(json_validity, 4),
        "calls": n, "malformed": malformed, "rejected": rejected,
    }


# ---------------------------------------------------------------------------
# Copywriting / planning grading — deterministic constraint or checklist score
# ---------------------------------------------------------------------------

def grade_text(task: TaskSpec, final_text: str) -> dict:
    text = final_text or ""
    if task.domain == "copywriting":
        results = []
        for c in task.constraints:
            try:
                results.append(bool(c(text)))
            except Exception:
                results.append(False)
        met = sum(results)
        det = met / len(task.constraints) if task.constraints else 0.0
        report = {"constraints_met": met, "constraints_total": len(task.constraints)}
    else:  # planning
        det, report = _checklist_score(task, text)
    return {
        "det_score": round(max(0.0, min(1.0, det)), 4),
        "judge": task.judge,
        "constraint_report": report,
    }


def grade_task(task: TaskSpec, trace: Optional[list[dict]], final_text: str) -> dict:
    """Uniform grading dispatcher used by the collector."""
    if task.domain == "devops":
        return grade_devops(task, trace or [], final_text)
    if task.domain == "coding":
        return coding_graders.grade_coding(task.task_id, final_text)
    return grade_text(task, final_text)


# ---------------------------------------------------------------------------
# Judge prompt baking (rubric tasks) — emitted under "judge.messages"
# ---------------------------------------------------------------------------

def bake_judge_prompt(task: TaskSpec, candidate_output: str) -> Optional[str]:
    """Build the baked user-message content for rubric tasks. The scorer
    (workbench_score.py) prepends its own JUDGE_SYSTEM message."""
    if not task.has_judge:
        return None
    rubric_lines = "\n".join(f"{i + 1}. {item}" for i, item in enumerate(task.rubric))
    parts = [f"Rubric:\n{rubric_lines}"]
    if task.prompt:
        parts.append(f"Task constraints given to the candidate:\n{task.prompt}")
    parts.append(f"Candidate output:\n{candidate_output}")
    parts.append(JUDGE_INSTRUCTION)
    return "\n\n".join(parts)


def bake_judge_messages(task: TaskSpec, candidate_output: str) -> Optional[list[dict]]:
    content = bake_judge_prompt(task, candidate_output)
    if content is None:
        return None
    return [{"role": "user", "content": content}]


# ---------------------------------------------------------------------------
# Manifest helper — keep TODO 2's manifest.json writer honest.
# workbench_score.composite() prefers manifest det_score over the judge score,
# so rubric tasks must NOT carry det_score in the manifest (their constraint
# score lives in the transcript only); otherwise the LLM judge would never
# count toward the composite.
# ---------------------------------------------------------------------------

def manifest_task_entry(task: TaskSpec, det_score: Optional[float]) -> dict:
    """Build the manifest['tasks'][task_id] entry.

    det_score: the grader's deterministic score (from grade_task). It is only
    forwarded to the manifest for non-judge tasks; judge tasks get
    {"domain", "judge": true} and their composite comes from the judge score.
    """
    if task.judge:
        return {"domain": task.domain, "judge": True}
    return {"domain": task.domain, "judge": False, "det_score": det_score}
