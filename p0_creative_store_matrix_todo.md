# Todo — P0 creative store: matrix-side work (mount + NAS-canonical flip + schema)

- date: 2026-11-29
- status: **DONE (2026-11-29) — all matrix-side tasks (M1–M6) verified live.**
  Committed `8e843ed`. Thor-side skills P1–P5 remain per the companion todo.
- work host: **MATRIX (192.168.4.55)** — pipeline source `homelab/media-pipeline/`,
  deployed as `media-pipeline:creative-store` (also tagged `:latest`).
- source: `todo_creative_studio_plan.md` Phase 0 (Creative Studio plan,
  2026-11-29 — NAS = lego workspace share, `backup` user, chuck read/write)
- companion: `todo_creative_studio_plan.md` (thor-side: skills P1–P5)

## Result

The creative project store is **NAS-canonical**:
`//lego.local/workspace/creative-studio/projects/` (host mount
`/mnt/lego-media-store/creative-studio/projects`) is the durable,
cross-machine store. The local
`/home/chuck/data/comfyui/run/media_projects` is a rebuildable working
cache: **hydrate on load** (NAS wins), **push after every mutation**
(NAS failure never fails a mutation — `nas_pending` + hourly retry).
The old backup-share mirror `/mnt/lego/media_projects` is a **stale legacy
copy** (untouched post-flip; the backup chain may still replicate it).

| Task | Outcome |
|---|---|
| M1 mount | Workspace share automounted on matrix (systemd-native autofs); write test + independent SMB cross-check passed |
| M4 reconcile | 9 projects pushed (not 8 — `qa_smoke_b1c` appeared later; empty aborted-QA dir, no manifest, harmless); `diff -r` clean; `.caps/` scratch excluded; NAS-only `mirror_probe.txt` kept (no `--delete`) |
| M2 flip | `CREATIVE_STORE_ROOT` env = canonical root; **unset = legacy behavior (rollback path)**; hydrate-on-load + push-after-mutation; acceptance a/b/c verified live |
| M3 schema | `kind` (default `film`) + per-kind sections + approval gates; film byte-for-byte pre-P0 behavior |
| M6 retire | Old mirror verified untouched post-flip; docstring marks it stale-legacy |

## Deviations from the original plan (deliberate)

1. **M1 fstab: autofs (`x-systemd.automount`), not the plain `noauto` line.**
   The pipeline container bind-mounts the host mountpoint; a plain CIFS
   mount would leave the container holding a detached mount after any
   host-side unmount (silent divergence). Autofs matches the existing
   backup-share pattern; the existing `df` mount-probe works unchanged.
2. **M3 asset-path validation for non-film kinds only** — film stays
   100% unvalidated so "film behaves exactly as before" holds with zero risk.
3. `song` kind has no approval gates (the plan lists none).

## Gotchas found (kept for the next person)

- **systemd unit-name escape:** the fstab generator names the automount unit
  `mnt-lego\x2dmedia\x2dstore.automount` (literal backslash) because
  `/mnt/lego-media-store` collides with `/mnt/lego/media-store` in
  unit-name space. `scripts/m1_workspace_mount.sh` discovers the real name
  instead of hardcoding it. No `autofs` daemon on this box — systemd-native
  automount only (`systemctl restart autofs` fails).
- **Container CIFS snapshot:** the container's bind is a CIFS mount snapshot
  from container-creation time (same as the pre-existing `/mnt/lego`).
  Host-side umount does NOT blind the container — its CIFS client keeps
  writing to the NAS (verified in acceptance b). **After a matrix reboot**,
  if the share isn't active when the container starts, the container's NAS
  view degrades (pending syncs) until
  `docker compose -f compose/comfyui.yml --profile image up -d media-pipeline`
  — same behavior as `/mnt/lego`.
- **Hydration must restore open-up modes:** CIFS has no real unix modes, so a
  hydrated tree comes back root 755/644 and comfy (uid 1024) cannot write
  storyboard pages or overwrite existing ones. `_hydrate` chmods dirs 777 /
  files 666 (matches `create()`'s `_open_up`).
- **`storyboard_pages` was the one mutation endpoint without `nas_sync`** —
  harmless in the append-only legacy mirror, wrong in canonical mode; now
  pushes after render.
- **`nas_sync.last` is written locally AFTER the push** — a byte-exact
  `diff -r` of `project.json` is expected to differ in that one field;
  `qa_creative_store.py` normalizes it.
- **Pre-P0 latent bug (fixed for canonical):** the legacy `--ignore-existing`
  mirror never updated `project.json` on the NAS after the initial mirror.
  Canonical pushes use `-rt --modify-window=1` (update + add, never delete).

## Verification (all live, 2026-11-29)

- **M2 (a):** `rm -rf` local `rooftop_run` → `media_project_get` re-hydrated
  byte-identical (27 files, shotplan intact).
- **M2 (b):** mutation with host share unmounted → succeeded, data landed on
  the NAS, remount converged, forced sync clean. Deterministic NAS-down path
  (probe false → mutation ok → `nas_pending` → no writes to unmounted share
  → retry) covered by `qa_creative_store.py` part 3.
- **M2 (c):** film flow (storyboard render, 13 shots → 3 pages, comfy-uid
  ffmpeg) passes unchanged; render auto-pushes to the NAS.
- **M3 via HTTP:** story project → `kind: story` on the NAS tree from both
  machines; `outline` gate recorded; comic accepted `thumbnails` then
  `page_1` (rejected `page_x`/`concept`); film regression clean.
- **M6:** zero files in the old mirror modified post-flip.
- `media-pipeline/qa_creative_store.py`: 40+ checks (legacy regression /
  canonical on the real NAS / NAS-down), self-cleaning `m2m3_qa_*` slugs,
  5/5 clean runs.

## Rollback + follow-ups

- **Rollback:** pre-flip image `bd7209e8049b` (re-tag `:latest` + `up -d`), or
  unset `CREATIVE_STORE_ROOT` (legacy mode).
- **Thor-side follow-up (companion todo) — owned by thor, in progress
  (2026-11-29; smoke tests being prepped):** `mcp_media`'s
  `media_project_create` needs the `kind` param passed through (REST accepts
  it; the MCP tool is a thin pass-through in the harness repo — which is
  already behind the deployed image per `docs/thor_films_handoff.md`).
- **Docs updated:** `docs/matrix_media_pipeline_api.md` (projects surface),
  `docs/thor_films_handoff.md` (B1 tool table + status),
  `docs/matrix_backup.md` (workspace mount + stale-mirror note).
