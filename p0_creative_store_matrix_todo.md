# Todo — P0 creative store: matrix-side work (mount + NAS-canonical flip + schema)

- date: 2026-11-29
- status: **DONE (2026-11-29) — all matrix-side tasks verified live** (thor-side
  skills P1–P5 remain per the companion todo)
- work host: **MATRIX (192.168.4.55)** — pipeline server source under
  `/home/chuck/data/comfyui/` (git repo; T1–T4 landed here in `982427a`).
  Thor→Matrix SSH is denied — this ran as a session on matrix.
- source: `todo_creative_studio_plan.md` Phase 0 (Creative Studio plan,
  2026-11-29 — all 9 questions answered; NAS = workspace share, chuck's
  read/write share)
- companion: `todo_creative_studio_plan.md` (thor-side: skills P1–P5)

## Thor-side half — DONE (verified 2026-11-29)

- NAS tree created on the workspace share:
  `/mnt/lego-media-store/creative-studio/{projects, library/{music,comics,films,images}}`
  (= `//lego.local/workspace/creative-studio/` on lego).
- Existing film mirror migrated: `//lego.local/backup/media_projects/`
  (6 projects, 57M) **copied** to
  `/mnt/lego-media-store/creative-studio/projects/` — `diff -r` clean.
  The original backup-share mirror is LEFT IN PLACE until the flip is
  verified (M6 below retires it).

## Verified facts (2026-11-29, from thor)

- lego (192.168.5.100, QNAP): one 39T volume, 21T free; shares
  `workspace` + `backup`.
- thor mounts: `workspace` → `/mnt/lego-media-store` (rw, CIFS 2.1,
  `username=backup`), `backup` → `/mnt/lego`.
- matrix mounts: `backup` → `/mnt/lego` (the film-store mirror writes
  there). **Workspace share: not mounted yet (M1).**
- Same NAS user (`backup`) serves both shares — thor's workspace mount
  uses `username=backup`, and matrix's `~/.smbcredentials` already exists
  for the backup share. The matrix session should verify the existing
  creds file also authenticates to the workspace share (M1 write test);
  if not, chuck adds the user to the share's ACL on the QNAP.
- Pipeline project store: operational root
  `/home/chuck/data/comfyui/run/media_projects`, NAS mirror root
  `/mnt/lego/media_projects` (today's `nas_root`). Local store has
  **8** projects; the NAS mirror has **6** (`qa_smoke_b1`,
  `qa_smoke_b1b` missing from the mirror) — reconcile in M4.
- CIFS quirks (measured, `docs/backup-audit-2026-09-26.md`): SMB 2.1 only
  (pin `vers=2.1`), no real Unix modes (rsync `-rt`, `--modify-window=1`),
  mtime truncated to 100 ns, D-state `cifsd` → reboot (rare).

## Tasks

### M1 — CIFS mount: workspace share on matrix  [one-time, sudo]

- Reuse matrix's existing `~/.smbcredentials` (same `backup` user).
- fstab entry (mirror thor's mount options; use the same server name as
  matrix's existing backup-share fstab line):

  ```
  //lego.local/workspace  /mnt/lego-media-store  cifs  vers=2.1,uid=1000,gid=1000,forceuid,forcegid,file_mode=0755,dir_mode=0755,credentials=/home/chuck/.smbcredentials,soft,noauto,_netdev  0 0
  ```

- `sudo mkdir -p /mnt/lego-media-store && sudo mount -v /mnt/lego-media-store`
- **Acceptance:** `mount | grep lego` shows both shares; write test
  `touch /mnt/lego-media-store/.write-test-matrix && rm` succeeds AND the
  file is visible from thor during the test; the existing
  `creative-studio/` tree (from thor) is visible on matrix.

### M4 — Reconcile + complete the migration  [data first, before the flip]

- Push ALL local projects (8) from
  `/home/chuck/data/comfyui/run/media_projects/` to
  `/mnt/lego-media-store/creative-studio/projects/` (rsync `-rt`,
  `--modify-window=1` per the CIFS quirks). The 6 thor-copied projects
  should diff clean; the 2 missing ones (`qa_smoke_b1`, `qa_smoke_b1b`)
  land from the local store.
- **Acceptance:** 8 project dirs in the new tree; `diff -r` clean for all
  8 vs the local store; `project.json` present in each.

### M2 — Flip the store to NAS-canonical  [the core change]

- New canonical root: `/mnt/lego-media-store/creative-studio/projects`
  (env-overridable, e.g. `CREATIVE_STORE_ROOT`).
- Local `/home/chuck/data/comfyui/run/media_projects` becomes a **working
  cache**:
  - **Hydrate on load:** project read with missing/stale local state →
    pull from the NAS (compare `project.json` mtime/hash; NAS wins).
  - **Push after every mutation:** existing `nas_sync` mechanism, pointed
    at the new root. NAS failure never fails a mutation —
    `nas_pending` + hourly retry (status quo semantics; the NAS copy is
    now the durable one, the local copy is rebuildable).
- `media_project_list` reports the new `nas_root`; `media_project_get`
  unchanged in shape.
- **Acceptance:** (a) `rm -rf` the local cache of `rooftop_run` →
  `media_project_get("rooftop_run")` fully re-hydrates from the NAS
  (project.json + assets byte-identical); (b) unmount the NAS mid-mutation
  → mutation succeeds locally, `nas_pending` set, retry lands it;
  (c) existing film flows (media-storyboard happy path on `rooftop_run`)
  pass unchanged.

### M3 — Schema extension: `kind` + per-kind sections + gates  [additive]

- `kind` field on the project: `film | comic | song | album | art | story |
  presentation` (default `film` — existing projects untouched).
- Conventional per-kind asset subpaths (enforced by validation, not by
  new endpoints):

  | kind | sections |
  |---|---|
  | `story` | `story-bible/` (canon.json, characters/, timeline.json, threads.json), `drafts/`, `critiques/` |
  | `comic` | `characters/` (registry + sheets), `art-direction/`, `panels/`, `pages/`, `exports/` |
  | `song` / `album` | `briefs/`, `takes/`, `masters/`, `artwork/` |
  | `art` | `reference-boards/`, `art-direction/`, `candidates/`, `approved/` |
  | `presentation` | `outline/`, `slides/` |
  | `film` | (existing: `storyboard/`, `production/`, `bible/`) |

- Approval gates: extend the existing `approve(what)` enum — film:
  `storyboard` (existing); story: `outline`; comic: `thumbnails`,
  `page_<n>`; album: `concept`; art: `spec`; presentation: `outline`.
  Gate state + history in `project.json` (existing mechanism).
- **Acceptance:** create a `story`-kind project → appears in the new NAS
  tree with `kind: story` from both machines; `approve(slug, "outline")`
  records the gate; a `comic` project accepts `thumbnails` then
  `page_1` gates; film projects behave exactly as before.

### M6 — Retire the old mirror  [after M2/M3 verified]

- Stop writing to `/mnt/lego/media_projects` (the backup-share mirror).
  Leave the directory in place (the backup chain may still replicate it;
  it becomes a stale legacy copy — note this in the store docstring).
- **Acceptance:** a new mutation leaves `/mnt/lego/media_projects/`
  unchanged.

## Risk + rollback

Low–medium. M1 is additive (new mount). M2 changes the store root — the old
path stays behind the env flag so rollback = revert image + unset
`CREATIVE_STORE_ROOT`. Old image kept (tier-2): `media-pipeline:latest` pre-
flip = `bd7209e8049b` (dangling after the flip; re-tag + `up -d` to roll
back). The old mirror stayed untouched until M6, so a pre-M6 rollback loses
nothing.

## Suggested order

M1 (mount) → M4 (reconcile/migrate — complete the canonical tree first) →
M2 (flip) → M3 (schema) → M6 (retire old mirror). M1+M4 are safe to batch
in one session; M2+M3 in a second (code change, verified per the
acceptance criteria); M6 after both are live for a day.

## Matrix-side completion log (2026-11-29, all verified live)

### M1 — DONE (with two deviations from the suggested line)

- **autofs, not plain `noauto`** (deviation 1): the pipeline container
  bind-mounts the host mountpoint; a plain CIFS mount would leave the
  container holding a detached mount after any host-side unmount (silent
  divergence). `x-systemd.automount` (same pattern as the backup share)
  keeps the mountpoint a stable local dir; the existing `df` mount-probe
  works unchanged; survives reboots.
- **systemd unit-name escape** (gotcha): fstab-generator names the unit
  `mnt-lego\x2dmedia\x2dstore.automount` (literal backslash) because
  `/mnt/lego-media-store` collides with `/mnt/lego/media-store` in
  unit-name space. `scripts/m1_workspace_mount.sh` discovers the real name
  instead of hardcoding it. No `autofs` daemon on this box — systemd-native
  automount only.
- Acceptance met: both shares in `mount`, write test + independent SMB
  cross-check, `creative-studio/` visible.

### M4 — DONE

- **9** local projects pushed (not 8 — `qa_smoke_b1c` landed after the todo
  was written; it is an empty aborted-QA dir with no project.json on either
  side — harmless, ignored by the store).
- `.caps/` scratch dir excluded from the canonical tree.
- `qa_final_mirror/bible/mirror_probe.txt` (NAS-only B1 QA probe) KEPT —
  canonical pushes never `--delete`; NAS-only files survive by design.
- `diff -r` clean on all 9; 8/8 real projects have `project.json`.

### M2 — DONE (code: `media-pipeline/projects.py`, `compose/comfyui.yml`)

- `CREATIVE_STORE_ROOT` env = canonical root; **unset = legacy behavior**
  (the rollback path). Compose sets it + bind-mounts `/mnt/lego-media-store`.
- Hydrate on load (`_hydrate`): local missing/stale (NAS project.json newer
  beyond 2 s tolerance) → `rsync -rt --modify-window=1` pull, NAS wins; no
  `--delete` (a partial NAS tree never wipes local). Hooked into
  `load`/`exists`/`create` (conflict) + `list_projects` (union; NAS-only
  slugs hydrate).
- Push after every mutation: canonical = `-rt --modify-window=1` (updates
  changed files — the legacy `--ignore-existing` mirror had a latent
  stale-`project.json` bug, now fixed for the canonical store); never
  `--delete` (a local cache deletion must never destroy canonical data).
- **Container mount nuance (measured):** the container's bind is a CIFS
  mount snapshot from container-creation time (same as the existing
  `/mnt/lego`). Host-side umount does NOT blind the container — its CIFS
  client keeps writing to the NAS (verified in acceptance b). A reboot
  with the share not yet active at container start degrades to
  pending-sync (same pre-existing behavior as `/mnt/lego`); a
  `compose up -d` after boot restores it.
- **Fixes found during verification:** (1) `api_projects_storyboard_pages`
  was the one mutation endpoint without a `nas_sync` — harmless in the
  append-only legacy mirror, wrong in canonical mode; now pushes after
  render. (2) Hydration must restore open-up modes — CIFS has no real unix
  modes, so a hydrated tree came back root 755/644 and comfy (uid 1024)
  could not write storyboard pages or overwrite existing ones; `_hydrate`
  now chmods dirs 777 / files 666 (matches `create()`'s `_open_up`).
- Acceptance (a): `rm -rf` local `rooftop_run` → `media_project_get`
  re-hydrated byte-identical (27 files, shotplan intact). (b): mutation
  with host share unmounted → succeeded, data landed on the NAS, remount
  converged, forced sync clean; the deterministic NAS-down path (probe
  false → mutation ok → `nas_pending` → no writes to unmounted share →
  retry) is covered by `qa_creative_store.py` part 3. (c): film flow
  (storyboard render, 13 shots → 3 pages, comfy-uid ffmpeg) passes
  unchanged; render auto-pushes to the NAS.

### M3 — DONE (additive; film byte-for-byte pre-P0 behavior)

- `kind` on project.json (default `film`; legacy projects untouched),
  per-kind dir skeleton at create, per-kind approval gates: story/
  presentation `outline`, comic `thumbnails` + `page_<n>`, album `concept`,
  art `spec`, film `storyboard` (legacy shape + `storyboard_approved`
  status exactly as before). Non-film gates live under `approval.gates`,
  status → `approved`.
- Asset-upload path validation for **non-film kinds only** (deviation 2):
  film stays unvalidated so "film behaves exactly as before" holds with
  zero risk. `song` has no gates (todo lists none).
- `GET /projects/{slug}` tree is now dynamic (all top-level sections) —
  film yields exactly `bible`/`storyboard`/`production` (pre-P0 shape).
- Acceptance met via HTTP: story project created → `kind: story` on the
  NAS tree from both machines, `outline` gate recorded, comic accepted
  `thumbnails` then `page_1` (rejected `page_x`/`concept`), film
  regression clean.

### M6 — DONE (verified)

- Canonical mode writes only to the new root; the docstring in
  `projects.py` marks `/mnt/lego/media_projects` as a stale legacy copy.
- Acceptance met: zero files in the old mirror modified post-flip.

### Test + deploy artifacts

- `media-pipeline/qa_creative_store.py` — host-runnable integration suite
  (legacy regression / canonical on the real NAS / NAS-down), 40+ checks,
  self-cleaning `m2m3_qa_*` slugs. Note: `nas_sync.last` is written locally
  AFTER the push, so a byte-exact `diff -r` of `project.json` is expected
  to differ in that one field — the suite normalizes it.
- Deploy: image tag `media-pipeline:creative-store` (also tagged
  `:latest`); sidecar-verified on 8190 before the production flip.
- **Thor-side follow-up (companion todo):** `mcp_media`'s
  `media_project_create` needs the `kind` param passed through (REST
  accepts it; the MCP tool is a thin pass-through in the harness repo).
- **Ops note:** after a matrix reboot, if the workspace share isn't active
  when the container starts, the container's NAS view degrades (pending
  syncs) until `docker compose -f compose/comfyui.yml --profile image
  up -d media-pipeline` — same behavior as the pre-existing `/mnt/lego`.
