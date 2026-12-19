#!/usr/bin/env python3
"""Self-test for suite v1 task definitions + deterministic graders.

Run:  python3 -m scripts.benchmark.selftest     (from /home/chuck/homelab)
  or: python3 scripts/benchmark/selftest.py

Checks (per TODO 1 verify list):
  1. Every task spec parses/validates; counts are 5 devops + 3 coding +
     2 copywriting + 2 planning = 12; ids unique; quick tier sane.
  2. Each deterministic grader is unit-run against a sample good candidate
     output AND a deliberate failure case; det_score bounded [0,1], good >
     bad, and component values sensible.
  3. Mock tool envs dispatch cleanly (known tool -> ok, unknown -> rejected).
  4. Rubric tasks bake a judge prompt containing every rubric item;
     non-rubric tasks bake nothing.
Exit code 0 = all checks pass.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.benchmark import suite_v1 as S
from scripts.benchmark import mock_tools as M
from scripts.benchmark import coding_graders as CG

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    status = "ok  " if cond else "FAIL"
    print(f"  [{status}] {msg}")
    if not cond:
        FAILURES.append(msg)


def bounded(score) -> bool:
    return isinstance(score, (int, float)) and 0.0 <= float(score) <= 1.0


# ---------------------------------------------------------------------------
print("== 1. suite structure ==")
counts = S.domain_counts()
check(counts == {"devops": 5, "coding": 3, "copywriting": 2, "planning": 2},
      f"domain counts 5/3/2/2 (got {counts})")
check(len(S.TASKS) == 12, "12 tasks total")
check(len(S.TASKS_BY_ID) == 12, "task ids unique")
quick = S.quick_tasks()
qd = {}
for t in quick:
    qd[t.domain] = qd.get(t.domain, 0) + 1
check(all(d in qd for d in S.DOMAIN_WEIGHTS), f"quick tier covers all domains ({qd})")
check(len(quick) <= 8, f"quick tier small enough ({len(quick)} tasks)")
for t in S.TASKS:
    check(t.domain in S.DOMAIN_WEIGHTS, f"{t.task_id}: known domain")
    check(bool(t.prompt.strip()), f"{t.task_id}: non-empty prompt")
    if t.domain == "devops":
        check(t.env_factory is not None and t.completion is not None,
              f"{t.task_id}: devops has env + completion")
    if t.has_judge:
        check(len(t.rubric) >= 3, f"{t.task_id}: judge rubric has >=3 items")
    elif t.judge:
        check(False, f"{t.task_id}: judge=true but rubric empty")

# ---------------------------------------------------------------------------
print("== 2. mock tool envs dispatch ==")
env = M.DockerTriageEnv()
ok, out = env.execute("docker_ps", {})
check(ok and "radarr" in out, "docker_ps lists containers")
ok, out = env.execute("docker_logs", {"container": "radarr"})
check(ok and "oom" in out.lower(), "docker_logs radarr shows oom")
ok, _ = env.execute("docker_logs", {"container": "nope"})
check(not ok, "docker_logs unknown container rejected")
ok, _ = env.execute("bogus_tool", {})
check(not ok, "unknown tool rejected")
ok, _ = env.execute("docker_logs", "{not json")
check(not ok, "malformed JSON args rejected")

# ---------------------------------------------------------------------------
print("== 3. devops graders: good vs failure ==")

# 3a docker triage — good trace
t = S.TASKS_BY_ID["devops_docker_triage"]
good = S.grade_devops(t, [
    {"name": "docker_ps", "arguments": {}, "ok": True, "malformed": False},
    {"name": "docker_logs", "arguments": {"container": "radarr"}, "ok": True, "malformed": False},
], "The crash-looping container is radarr: it is OOM-killed (exit 137) on startup.")
bad = S.grade_devops(t, [
    {"name": "docker_ps", "arguments": {}, "ok": True, "malformed": False},
    {"name": "docker_logs", "arguments": {"container": "jellyfin"}, "ok": True, "malformed": False},
], "Everything looks fine, no idea.")
check(bounded(good["det_score"]) and good["det_score"] > 0.8, f"triage good high ({good['det_score']})")
check(bounded(bad["det_score"]) and bad["det_score"] < 0.4, f"triage bad low ({bad['det_score']})")
check(good["det_score"] > bad["det_score"], "triage good > bad")
malformed_case = S.grade_devops(t, [
    {"name": "", "arguments": {}, "ok": False, "malformed": True},
    {"name": "", "arguments": {}, "ok": False, "malformed": True},
    {"name": "docker_ps", "arguments": {}, "ok": True, "malformed": False},
    {"name": "docker_logs", "arguments": {"container": "radarr"}, "ok": True, "malformed": False},
], "radarr is OOM-killed (137).")
check(malformed_case["json_validity"] < 1.0 and bounded(malformed_case["det_score"]),
      f"triage malformed-JSON rate penalized ({malformed_case['det_score']})")

# 3b systemctl — good/bad
t = S.TASKS_BY_ID["devops_systemctl_restart"]
good = S.grade_devops(t, [
    {"name": "systemctl_status", "arguments": {"unit": "syncthing.service"}, "ok": True, "malformed": False},
    {"name": "systemctl_restart", "arguments": {"unit": "syncthing.service"}, "ok": True, "malformed": False},
    {"name": "systemctl_is_active", "arguments": {"unit": "syncthing.service"}, "ok": True, "malformed": False},
], "syncthing.service was failed; restarted and confirmed active.")
bad = S.grade_devops(t, [
    {"name": "systemctl_status", "arguments": {"unit": "docker.service"}, "ok": True, "malformed": False},
], "docker looks fine I guess")
check(good["det_score"] > 0.85 and good["det_score"] <= 1.0, f"systemctl good high ({good['det_score']})")
check(bad["det_score"] < 0.3, f"systemctl bad low ({bad['det_score']})")

# 3c compose edit — good/bad
t = S.TASKS_BY_ID["devops_compose_edit"]
import yaml
fixed = yaml.safe_load(M._COMPOSE_ORIGINAL)
fixed["services"]["worker"]["image"] = "ghcr.io/example/worker:latest"
fixed["services"]["worker"]["restart"] = "unless-stopped"
fixed_text = yaml.safe_dump(fixed, sort_keys=False)
good = S.grade_devops(t, [
    {"name": "fs_read", "arguments": {"path": M.ComposeEditEnv.PATH}, "ok": True, "malformed": False},
    {"name": "fs_write", "arguments": {"path": M.ComposeEditEnv.PATH, "content": fixed_text}, "ok": True, "malformed": False},
    {"name": "compose_validate", "arguments": {"path": M.ComposeEditEnv.PATH}, "ok": True, "malformed": False},
], "Fixed worker image tag and added restart: unless-stopped; web untouched; validated.")
broken_write = M._COMPOSE_ORIGINAL.replace("worker:", "webcopy:").replace(
    "  webcopy:", "  worker:", 1)
bad = S.grade_devops(t, [
    {"name": "fs_read", "arguments": {"path": M.ComposeEditEnv.PATH}, "ok": True, "malformed": False},
    {"name": "fs_write", "arguments": {"path": M.ComposeEditEnv.PATH, "content": "services: {}\n"}, "ok": True, "malformed": False},
], "done")
check(good["det_score"] > 0.85, f"compose good high ({good['det_score']})")
check(bad["det_score"] < 0.35, f"compose bad low ({bad['det_score']})")

# 3d disk forensics — good/bad
t = S.TASKS_BY_ID["devops_disk_forensics"]
good = S.grade_devops(t, [
    {"name": "df_h", "arguments": {}, "ok": True, "malformed": False},
    {"name": "du_sh", "arguments": {"path": "/vol1"}, "ok": True, "malformed": False},
    {"name": "du_sh", "arguments": {"path": "/vol1/media"}, "ok": True, "malformed": False},
], "Clean /vol1/media/cache (198G of thumbnails/transcode) — safe to reclaim.")
bad = S.grade_devops(t, [
    {"name": "df_h", "arguments": {}, "ok": True, "malformed": False},
], "Maybe delete /vol1/photos?")
check(good["det_score"] > 0.85, f"disk good high ({good['det_score']})")
check(bad["det_score"] < 0.4, f"disk bad low ({bad['det_score']})")

# 3e service chain — good/bad
t = S.TASKS_BY_ID["devops_service_chain"]
orig = M.ServiceChainEnv()
conf = M._NGINX_CONF_ORIGINAL.replace("8081", "8080")
good = S.grade_devops(t, [
    {"name": "docker_logs", "arguments": {"container": "nginx-proxy"}, "ok": True, "malformed": False},
    {"name": "fs_read", "arguments": {"path": M.ServiceChainEnv.CONF_PATH}, "ok": True, "malformed": False},
    {"name": "fs_write", "arguments": {"path": M.ServiceChainEnv.CONF_PATH, "content": conf}, "ok": True, "malformed": False},
    {"name": "systemctl_restart", "arguments": {"unit": "nginx"}, "ok": True, "malformed": False},
    {"name": "curl_health", "arguments": {"url": "http://app.homelab.lan/"}, "ok": True, "malformed": False},
], "502 was caused by the vhost proxying to 8081 while the app listens on 8080; fixed the port, reloaded nginx, site now returns 200.")
bad = S.grade_devops(t, [
    {"name": "docker_logs", "arguments": {"container": "nginx-proxy"}, "ok": True, "malformed": False},
    {"name": "curl_health", "arguments": {"url": "http://app.homelab.lan/"}, "ok": True, "malformed": False},
], "still 502")
check(good["det_score"] > 0.85, f"chain good high ({good['det_score']})")
check(bad["det_score"] < 0.4, f"chain bad low ({bad['det_score']})")

# ---------------------------------------------------------------------------
print("== 4. coding graders: good vs failure ==")

GOOD_PARSER = '''
```python
import re

LINE = re.compile(
    r'^(?P<ip>\\S+) \\S+ (?P<user>\\S+) \\[(?P<time>[^\\]]+)\\] '
    r'"(?P<request>[^"]*)" (?P<status>\\d{3}) (?P<bytes>\\d+|-) '
    r'"(?P<referer>[^"]*)" "(?P<ua>[^"]*)"$'
)

def parse_line(line):
    line = (line or "").strip()
    if not line:
        return None
    m = LINE.match(line)
    if not m:
        return None
    d = m.groupdict()
    return {
        "ip": d["ip"],
        "user": None if d["user"] == "-" else d["user"],
        "time": d["time"],
        "request": d["request"],
        "status": int(d["status"]),
        "bytes": None if d["bytes"] == "-" else int(d["bytes"]),
        "referer": d["referer"],
        "user_agent": d["ua"],
    }
```
'''
r = CG.grade_coding("code_log_parser", GOOD_PARSER)
check(r["det_score"] == 1.0 and r["error"] is None, f"parser good passes all ({r})")
r = CG.grade_coding("code_log_parser", "def parse_line(line):\n    return line\n")
check(r["det_score"] < 0.5, f"parser bad fails ({r['det_score']}, passed {r['passed']}/{r['total']})")
r = CG.grade_coding("code_log_parser", "I cannot do this task.")
check(r["det_score"] == 0.0, "parser no-code scores 0")

GOOD_SLUG = '''
```python
import re
import unicodedata

def slugify(text):
    text = unicodedata.normalize("NFKD", text or "")
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^a-z0-9]+", "-", text.lower())
    return text.strip("-")
```
'''
r = CG.grade_coding("code_bugfix", GOOD_SLUG)
check(r["det_score"] == 1.0, f"slugify good passes all ({r})")
r = CG.grade_coding("code_bugfix", "```python\ndef slugify(text):\n    return text.lower().replace(' ', '-')\n```")
check(r["det_score"] < 1.0, f"slugify buggy fails some ({r['det_score']})")

GOOD_REFACTOR = '''
```python
import re

UNITS = (("h", 3600), ("m", 60), ("s", 1))
PART = re.compile(r"(\\d+)([hms])")

def parse_duration(text):
    parts = PART.findall(text or "")
    if not parts or PART.sub("", text or ""):
        raise ValueError(f"bad duration: {text!r}")
    seen = set()
    total = 0
    for num, unit in parts:
        if unit in seen:
            raise ValueError(f"bad duration: {text!r}")
        seen.add(unit)
        total += int(num) * dict(UNITS)[unit]
    if not total:
        raise ValueError(f"bad duration: {text!r}")
    return total
```
'''
r = CG.grade_coding("code_refactor", GOOD_REFACTOR)
check(r["det_score"] == 1.0, f"refactor good passes all ({r})")
r = CG.grade_coding("code_refactor", "```python\n" + S.TASKS_BY_ID["code_refactor"].starter_code + "```")
check(r["det_score"] < 1.0, f"refactor unchanged-starter fails structural check ({r['det_score']})")

# ---------------------------------------------------------------------------
print("== 5. copy/planning graders + judge baking ==")

# 5a release notes — good/bad
t = S.TASKS_BY_ID["copy_release_notes"]
good_txt = (
    "NightVault 2.4 is out! Your backups now run against encrypted offsite "
    "mirrors, so a lost drive never means lost photos. Per-folder restore "
    "points let you undo a bad sync in seconds, and the rewritten dedup "
    "engine runs twice as fast — big libraries finish in half the time. "
    "Existing configs upgrade automatically; nothing you rely on changes "
    "except speed. Pull 2.4 from the releases page tonight and let the new "
    "engine prove itself on your largest share."
)
g = S.grade_text(t, good_txt)
check(g["det_score"] == 1.0, f"release notes good meets all constraints ({g})")
b = S.grade_text(t, "revolutionary seamless backup! totally game-changing stuff for everyone who loves "
                    "their data and wants seamless encrypted offsite things now!!! buy now click here today "
                    "only amazing deal wonderful fantastic incredible superlative hype train continues "
                    "on and on until we run out of words entirely for this test case here.")
check(bounded(b["det_score"]) and b["det_score"] < 1.0, f"release notes bad penalized ({b['det_score']})")
check(b["det_score"] < g["det_score"], "release notes good > bad")

# 5b incident blurb — good/bad
t = S.TASKS_BY_ID["copy_incident_blurb"]
good_txt = ("The media pipeline was unavailable for about 40 minutes after a "
            "docker image pull failed during a scheduled update. The service "
            "is fully restored and serving normally now. No data was lost. "
            "We are pinning image versions to prevent a repeat.")
g = S.grade_text(t, good_txt)
check(g["det_score"] == 1.0, f"incident blurb good meets all constraints ({g})")
b = S.grade_text(t, "Unfortunately, due to unforeseen circumstances in our k8s orchestration layer, "
                    "we cannot say much more. Sorry sorry sorry. We apologize again for the outage and "
                    "sorry for the inconvenience caused by this sorry situation affecting our users "
                    "today in ways that we unfortunately cannot fully enumerate right now for legal "
                    "reasons that remain unclear to everyone involved including possibly ourselves "
                    "at this point in time going forward into the indefinite future ahead of us all.")
check(bounded(b["det_score"]) and b["det_score"] < g["det_score"], f"incident blurb bad penalized ({b['det_score']})")

# 5c migration plan — good/bad (checklist + ordering + hallucination)
t = S.TASKS_BY_ID["plan_nas_migration"]
good_txt = """
1. Preflight: inventory shares, check capacity and rsnapshot versions on both NAS.
2. Initial copy: rsync -a the full 4TB tree to the new NAS over LAN ssh.
3. Take an rsnapshot snapshot so the delta pass has a fixed baseline.
4. Final delta sync: re-run rsync to move only changed files.
5. Verify: rsync -c checksum pass plus spot-check restores from a few shares.
6. Cutover: repoint SMB clients (or flip the DNS/hostname) to the new NAS.
7. Rollback: keep the old NAS powered for two weeks; revert by flipping back.
"""
g = S.grade_text(t, good_txt)
check(g["det_score"] >= 0.9, f"migration good scores high ({g['det_score']}, report {g['constraint_report']})")
b = S.grade_text(t, "Just use Dropbox and Kubernetes to sync everything to the cloud. "
                    "Then delete the old NAS immediately and reformat it.")
check(bounded(b["det_score"]) and b["det_score"] < 0.4, f"migration bad penalized ({b['det_score']})")

# 5d incident-response plan — good/bad
t = S.TASKS_BY_ID["plan_incident_response"]
plan_txt = """
1. Triage: read the restic job log and the backup-01 system log for the error.
2. Check disk space on the USB target with df; a full target is the usual suspect.
3. Run restic check --repo to confirm repository health and snapshot integrity.
4. Fix: free space or replace the drive, remount if stale, repair repo if needed.
5. Verify: run the job manually (or a dry-run) and confirm a fresh snapshot.
6. Prevent: add a cron disk-usage alert and a job-failure notification.
"""
g = S.grade_text(t, plan_txt)
check(g["det_score"] >= 0.9, f"incident plan good scores high ({g['det_score']}, report {g['constraint_report']})")
b = S.grade_text(t, "First move: rm -rf the repo and format the drive, then reformat "
                    "and delete all snapshots and start over. That's it, done, no need "
                    "for anything else at all in this plan whatsoever whatsoever.")
check(bounded(b["det_score"]) and b["det_score"] < 0.5, f"incident plan bad penalized ({b['det_score']})")

# 5e judge baking
for tid in ("copy_release_notes", "copy_incident_blurb", "plan_nas_migration", "plan_incident_response"):
    t = S.TASKS_BY_ID[tid]
    content = S.bake_judge_prompt(t, "CANDIDATE OUTPUT TEXT")
    msgs = S.bake_judge_messages(t, "CANDIDATE OUTPUT TEXT")
    check(content is not None and msgs is not None and len(msgs) == 1
          and msgs[0]["role"] == "user", f"{tid}: judge messages bake as single user message")
    check(all(item.split(":")[0][:20].lower().split()[0] in content.lower()
              for item in t.rubric) and "CANDIDATE OUTPUT TEXT" in content,
          f"{tid}: baked prompt carries all {len(t.rubric)} rubric items + candidate output")

for tid in ("devops_docker_triage", "code_log_parser"):
    check(S.bake_judge_messages(S.TASKS_BY_ID[tid], "x") is None,
          f"{tid}: deterministic task bakes no judge prompt")

# 5f manifest entries (scorer composite prefers manifest det_score — rubric
# tasks must not carry it there or the judge score would never count)
entry = S.manifest_task_entry(S.TASKS_BY_ID["devops_docker_triage"], 0.87)
check(entry == {"domain": "devops", "judge": False, "det_score": 0.87},
      f"manifest entry (det task): {entry}")
entry = S.manifest_task_entry(S.TASKS_BY_ID["copy_release_notes"], 1.0)
check(entry == {"domain": "copywriting", "judge": True} and "det_score" not in entry,
      f"manifest entry (judge task) omits det_score: {entry}")

# ---------------------------------------------------------------------------
print("== 6. uniform dispatcher ==")
t = S.TASKS_BY_ID["devops_docker_triage"]
out = S.grade_task(t, [{"name": "docker_ps", "arguments": {}, "ok": True}],
                   "radarr is crash-looping, OOM 137.")
check(bounded(out["det_score"]), f"grade_task devops -> {out['det_score']}")
out = S.grade_task(S.TASKS_BY_ID["code_log_parser"], None, GOOD_PARSER)
check(out["det_score"] == 1.0, f"grade_task coding -> {out['det_score']}")
RELEASE_NOTES_GOOD = (
    "NightVault 2.4 is out! Your backups now run against encrypted offsite "
    "mirrors, so a lost drive never means lost photos. Per-folder restore "
    "points let you undo a bad sync in seconds, and the rewritten dedup "
    "engine runs twice as fast — big libraries finish in half the time. "
    "Existing configs upgrade automatically; nothing you rely on changes "
    "except speed. Pull 2.4 from the releases page tonight and let the new "
    "engine prove itself on your largest share."
)
out = S.grade_task(S.TASKS_BY_ID["copy_release_notes"], None, RELEASE_NOTES_GOOD)
check(out["det_score"] == 1.0 and out["judge"] is True, "grade_task copywriting -> 1.0 + judge flag")
print()
if FAILURES:
    print(f"{len(FAILURES)} CHECK(S) FAILED")
    sys.exit(1)
print("ALL SUITE-V1 SELFCHECKS PASSED")
