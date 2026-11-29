#!/usr/bin/env python3
"""qa_creative_store.py — P0 creative store (M2/M3) integration test.

Host-runnable (no container needed): exercises projects.py with env-
overridable roots in three configurations:

  1. LEGACY   — no CREATIVE_STORE_ROOT: local truth + append-only mirror
     (regression: film layout, storyboard gate, --ignore-existing push).
  2. CANONICAL — CREATIVE_STORE_ROOT = the real NAS workspace-share tree:
     kind-aware create, per-kind approval gates, push updates, hydrate on
     load (rm local -> re-pull), list union, create-conflict via NAS.
  3. NAS-DOWN — CREATIVE_STORE_ROOT pointed at a plain local dir (df probe
     reports a local device): mutations succeed locally, nas_sync.pending.

Test slugs are m2m3_qa_* and are cleaned from BOTH local and NAS on success.
Run: python3 qa_creative_store.py
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

NAS_REAL = "/mnt/lego-media-store/creative-studio/projects"
SLUGS = ("m2m3_qa_story", "m2m3_qa_comic")
FAILURES: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILURES.append(name)


def load_projects(env: dict):
    """(Re)import projects.py with a fresh env (module reads roots at import)."""
    for k in ("MEDIA_PROJECTS_ROOT", "MEDIA_NAS_ROOT", "CREATIVE_STORE_ROOT"):
        os.environ.pop(k, None)
    os.environ.update(env)
    if "projects" in sys.modules:
        importlib.reload(sys.modules["projects"])
    else:
        import projects  # noqa: F401
    return sys.modules["projects"]


def diff_clean(a: Path, b: Path) -> bool:
    """Content-equal trees. project.json is compared with the volatile
    nas_sync bookkeeping block stripped (nas_sync.last is written locally
    AFTER the push, so it is always one cycle ahead of the NAS snapshot by
    design — not a data-integrity difference)."""
    def norm(p: Path) -> bytes:
        if p.name == "project.json":
            d = json.loads(p.read_text())
            d.pop("nas_sync", None)
            return (json.dumps(d, sort_keys=True) + "").encode()
        return p.read_bytes()
    files_a = {str(x.relative_to(a)) for x in a.rglob("*") if x.is_file()}
    files_b = {str(x.relative_to(b)) for x in b.rglob("*") if x.is_file()}
    if files_a != files_b:
        with open("/tmp/qa_cs_diff.log", "a") as f:
            f.write(f"--- file-set mismatch {a.name} ---\n"
                    f"only-local: {sorted(files_a - files_b)}\n"
                    f"only-nas:   {sorted(files_b - files_a)}\n")
        return False
    for rel in sorted(files_a):
        if norm(a / rel) != norm(b / rel):
            with open("/tmp/qa_cs_diff.log", "a") as f:
                f.write(f"--- content differs: {a.name}/{rel} ---\n")
            return False
    return True


def part1_legacy(tmp: Path) -> None:
    print("\n== 1. LEGACY mode (regression) ==")
    p = load_projects({
        "MEDIA_PROJECTS_ROOT": str(tmp / "local"),
        "MEDIA_NAS_ROOT": str(tmp / "nas"),
    })
    # The fake NAS is a local dir, so the df probe (correctly) reports
    # "not mounted". Patch it so the rsync flag behavior is exercised.
    p._nas_mounted = lambda: True
    p.create("legacy_film", "Legacy Film")
    root = p.project_dir("legacy_film")
    check("film layout (B1)", all((root / s).is_dir() for s in (
        "bible/characters", "bible/environments", "bible/voices",
        "storyboard/keyframes", "storyboard/pages",
        "production/clips", "production/audio", "production/final")))
    meta = p.load("legacy_film")
    check("film kind default", meta.get("kind") == "film")
    check("legacy approval shape", meta["approval"] == {"storyboard": None, "by": None, "note": None})
    meta = p.approve("legacy_film", "storyboard", note="ok", by="qa")
    check("storyboard gate", meta["status"] == "storyboard_approved"
          and bool(meta["approval"]["storyboard"]) and meta["approval"]["by"] == "qa")
    try:
        p.approve("legacy_film", "outline")
        check("film rejects non-storyboard gate", False)
    except ValueError:
        check("film rejects non-storyboard gate", True)
    # Pre-P0 staleness: initial mirror (draft) -> mutation -> second push
    # (--ignore-existing) must NOT update the NAS project.json.
    p2 = load_projects({
        "MEDIA_PROJECTS_ROOT": str(tmp / "local"),
        "MEDIA_NAS_ROOT": str(tmp / "nas"),
    })
    p2._nas_mounted = lambda: True
    p2.create("legacy_film2", "Legacy Film 2")
    r = p2.nas_sync("legacy_film2")  # initial mirror: status draft
    check("legacy initial mirror ok", r["ok"], str(r))
    p2.approve("legacy_film2", "storyboard", by="qa")  # mutation + 2nd push
    check("legacy 2nd push does not update NAS project.json (pre-P0)",
          json.loads((p2.NAS_ROOT / "legacy_film2" / "project.json").read_text())
          .get("status") == "draft")
    # legacy push is append-only: a NAS-side file must survive a re-push
    (p2.NAS_ROOT / "legacy_film2" / "bible").mkdir(parents=True, exist_ok=True)
    (p2.NAS_ROOT / "legacy_film2" / "bible" / "nas_only.txt").write_text("x\n")
    r = p2.nas_sync("legacy_film2", force=True)
    check("legacy --ignore-existing keeps NAS-only file",
          r["ok"] and (p2.NAS_ROOT / "legacy_film2" / "bible" / "nas_only.txt").is_file())
    check("legacy mirror has project.json",
          (p2.NAS_ROOT / "legacy_film2" / "project.json").is_file())
    check("list includes project", any(x["slug"] == "legacy_film"
                                       for x in p.list_projects()))


def part2_canonical() -> None:
    print("\n== 2. CANONICAL mode (real NAS) ==")
    if not Path(NAS_REAL).is_dir():
        check("NAS tree present", False, NAS_REAL + " missing — M1/M4 not done?")
        return
    tmp = Path(tempfile.mkdtemp(prefix="qa_cs_canon_"))
    p = load_projects({
        "MEDIA_PROJECTS_ROOT": str(tmp / "local"),
        "CREATIVE_STORE_ROOT": NAS_REAL,
    })
    check("probe: NAS mounted", p._nas_mounted())

    # --- story kind: layout + gates ---
    p.create("m2m3_qa_story", "QA Story", kind="story")
    root = p.project_dir("m2m3_qa_story")
    check("story layout", all((root / s).is_dir() for s in (
        "story-bible/characters", "drafts", "critiques")))
    meta = p.load("m2m3_qa_story")
    check("story kind recorded", meta.get("kind") == "story")
    check("non-film approval shape", meta["approval"] == {"gates": {}})
    meta = p.approve("m2m3_qa_story", "outline", note="outline ok", by="qa")
    check("story outline gate", meta["status"] == "approved"
          and meta["approval"]["gates"]["outline"]["by"] == "qa")
    try:
        p.approve("m2m3_qa_story", "storyboard")
        check("story rejects film gate", False)
    except ValueError:
        check("story rejects film gate", True)

    # --- comic kind: thumbnails + page_<n> ---
    p.create("m2m3_qa_comic", "QA Comic", kind="comic")
    root = p.project_dir("m2m3_qa_comic")
    check("comic layout", all((root / s).is_dir() for s in (
        "characters", "art-direction", "panels", "pages", "exports")))
    p.approve("m2m3_qa_comic", "thumbnails", by="qa")
    meta = p.approve("m2m3_qa_comic", "page_1", by="qa")
    check("comic thumbnails+page_1 gates",
          set(meta["approval"]["gates"]) == {"thumbnails", "page_1"}
          and meta["status"] == "approved")
    for bad in ("page_x", "concept", "page_"):
        try:
            p.approve("m2m3_qa_comic", bad)
            check(f"comic rejects {bad!r}", False)
        except ValueError:
            check(f"comic rejects {bad!r}", True)

    # --- push: NAS has both, kind field, tree clean ---
    for slug in SLUGS:
        r = p.nas_sync(slug, force=True)
        check(f"push {slug}", r["ok"], str(r))
        nas_pj = p.NAS_ROOT / slug / "project.json"
        check(f"NAS {slug} project.json", nas_pj.is_file())
        check(f"NAS {slug} kind",
              json.loads(nas_pj.read_text()).get("kind")
              == ("story" if slug.endswith("story") else "comic"))
        check(f"push updates NAS project.json (canonical)",
              json.loads(nas_pj.read_text()).get("status") == "approved")
        check(f"diff -r clean {slug}", diff_clean(p.project_dir(slug), p.NAS_ROOT / slug))

    # --- list union: NAS-only project hydrates ---
    shutil.rmtree(p.project_dir("m2m3_qa_comic"))
    lst = p.list_projects()
    check("list union (NAS-only -> hydrated)",
          {x["slug"] for x in lst} >= set(SLUGS))
    check("hydrated comic project.json",
          (p.project_dir("m2m3_qa_comic") / "project.json").is_file())

    # --- hydrate on load: rm local -> re-pull byte-identical ---
    nas_bytes = (p.NAS_ROOT / "m2m3_qa_story" / "project.json").read_bytes()
    shutil.rmtree(p.project_dir("m2m3_qa_story"))
    meta = p.load("m2m3_qa_story")
    check("hydrate on load (missing)", meta["kind"] == "story"
          and meta["status"] == "approved")
    check("hydrated project.json byte-identical",
          (p.project_dir("m2m3_qa_story") / "project.json").read_bytes() == nas_bytes)
    check("hydrated tree diff-clean",
          diff_clean(p.project_dir("m2m3_qa_story"), p.NAS_ROOT / "m2m3_qa_story"))

    # Hydrated dirs must be comfy-writable (777) and files comfy-overwritable
    # (666): CIFS has no real unix modes, so _hydrate re-applies the open-up
    # modes create() establishes (ffmpeg -y overwrites existing pages as comfy).
    modes = [d.stat().st_mode & 0o777 for d in
             (p.project_dir("m2m3_qa_story"),
              p.project_dir("m2m3_qa_story") / "drafts")]
    check("hydrated dirs comfy-writable (777)", all(m == 0o777 for m in modes),
          str([oct(m) for m in modes]))
    fm = (p.project_dir("m2m3_qa_story") / "project.json").stat().st_mode & 0o777
    check("hydrated files comfy-overwritable (666)", fm == 0o666, oct(fm))

    # --- stale local: NAS newer -> NAS wins ---
    loc_pj = p.project_dir("m2m3_qa_story") / "project.json"
    nas_pj = p.NAS_ROOT / "m2m3_qa_story" / "project.json"
    m = json.loads(nas_pj.read_text())
    m["title"] = "QA Story (NAS edit)"
    nas_pj.write_text(json.dumps(m, indent=2) + "\n")
    os.utime(nas_pj, (nas_pj.stat().st_atime, nas_pj.stat().st_mtime + 10))
    meta = p.load("m2m3_qa_story")
    check("stale local -> NAS wins", meta["title"] == "QA Story (NAS edit)")
    # ...and the next push propagates the NAS state back to local->NAS
    # (no divergence: local now equals NAS).
    check("post-hydrate diff-clean",
          diff_clean(p.project_dir("m2m3_qa_story"), p.NAS_ROOT / "m2m3_qa_story"))

    # --- create conflict: slug on NAS, absent locally ---
    shutil.rmtree(p.project_dir("m2m3_qa_story"))
    try:
        p.create("m2m3_qa_story", "again")
        check("create conflicts with NAS-only slug", False)
    except FileExistsError:
        check("create conflicts with NAS-only slug", True)
    check("conflict check hydrated it",
          (p.project_dir("m2m3_qa_story") / "project.json").is_file())

    # --- bad kind ---
    try:
        p.create("m2m3_qa_bad", "x", kind="opera")
        check("bad kind rejected", False)
    except ValueError:
        check("bad kind rejected", True)

    # --- cleanup (test-owned slugs; remove local + NAS) ---
    for slug in SLUGS:
        shutil.rmtree(p.project_dir(slug), ignore_errors=True)
        shutil.rmtree(p.NAS_ROOT / slug, ignore_errors=True)
    shutil.rmtree(tmp, ignore_errors=True)
    check("cleanup", not any((Path(NAS_REAL) / s).exists() for s in SLUGS)
          and not any((tmp / "local" / s).exists() for s in SLUGS))


def part3_nas_down(tmp: Path) -> None:
    print("\n== 3. CANONICAL mode, NAS 'down' (local-dir probe) ==")
    p = load_projects({
        "MEDIA_PROJECTS_ROOT": str(tmp / "local"),
        "CREATIVE_STORE_ROOT": str(tmp / "fake_nas"),
    })
    (tmp / "fake_nas").mkdir(parents=True, exist_ok=True)
    check("probe: fake NAS not a CIFS mount", not p._nas_mounted())
    p.create("nasdown_proj", "NAS Down", kind="art")
    meta = p.approve("nasdown_proj", "spec", by="qa")  # mutation must succeed
    check("mutation succeeds with NAS down", meta["status"] == "approved")
    # approve() returns the pre-sync snapshot; the pending flag lands on disk
    # when nas_sync runs. Reload from disk.
    disk = p.load("nasdown_proj")
    check("nas_pending set", disk["nas_sync"]["pending"] is True,
          str(disk["nas_sync"]))
    # nothing may have leaked into the fake NAS dir
    check("no writes to unmounted NAS", not (tmp / "fake_nas" / "nasdown_proj").exists())
    shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    tmp1 = Path(tempfile.mkdtemp(prefix="qa_cs_legacy_"))
    part1_legacy(tmp1)
    shutil.rmtree(tmp1, ignore_errors=True)
    part2_canonical()
    tmp3 = Path(tempfile.mkdtemp(prefix="qa_cs_down_"))
    part3_nas_down(tmp3)
    print()
    if FAILURES:
        print(f"RESULT: {len(FAILURES)} FAILURE(S): {FAILURES}")
        return 1
    print("RESULT: ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
