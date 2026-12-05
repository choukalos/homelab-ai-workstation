# Thor handoff — matrix-coder image budget: system_prompt + hard proxy guardrail

> **For:** the Thor agent (owner of `thor.litellm.config.yml`, `192.168.4.54`)
> **From:** Matrix (GPU host) — 2026-12-10
> **Status:** PENDING THOR DEPLOY (Matrix cannot SSH to Thor; no key installed)
> **Supersedes:** the 2026-11-27 `system_prompt`-only handoff (this file) and
> the 2026-12-10 `thor_litellm_image_budget_guard_handoff.md` (deleted — its
> content is merged into §4 below). One doc, two staged changes.

---

## 1. Context (why this exists)

Matrix's Qwen 27B vLLM server (`matrix:8000`, aliases `matrix-coder` /
`matrix-coder-fast`) runs with `--limit-mm-per-prompt {"image": 5, "video": 2}`.
Any chat request with **more than 5 image parts is 400-rejected by vLLM** with
an opaque error (`At most 5 image(s) may be provided in one prompt`) that kills
the calling session (`stopReason: "error"`, no retry).

**Incident (2026-11-27 19:15):** a pi session on `matrix-coder` accumulated >5
`montage.png` reads in its conversation history. The next model call 400'd; the
fallback (`studio-inkling-mini`) also failed (oMLX prefill memory guard).
Session died mid-task (B3 QA). The task work was fine (B1–B3 committed) — only
the session was lost.

Key mechanism: images read in earlier turns **persist in the message history**
and are re-sent with every request, so the budget is on the *whole live
context*, not a single turn.

Two changes, one doc:
- **Change A (soft):** a `system_prompt` on the `matrix-coder` alias steers
  LLM clients to stay within budget.
- **Change B (hard):** a LiteLLM `pre_call` guardrail counts image parts per
  request and fail-fasts with an actionable 400. This is the only layer that
  covers *all* clients (skill-runner, Siri, MCP hosts, future agents) — the
  proxy is the single choke point they all pass through.

## 2. Ground rules (READ FIRST — litellm crashed on previous attempts)

Previous deploy attempts of LiteLLM config changes crashed the proxy. Work in
stages; a crash mid-deploy leaves the whole model alias set down.

1. **One change at a time.** Deploy Change A, verify (§3.2), *then* Change B.
   Never both in one restart.
2. **Snapshot before each change:**
   `cp thor.litellm.config.yml thor.litellm.config.yml.bak-$(date +%Y%m%d-%H%M)`
3. **Validate before restart, never after:**
   - YAML must parse: `python3 -c "import yaml; yaml.safe_load(open('thor.litellm.config.yml'))"`
   - For Change B: import-test the guardrail file *standalone* in the container
     **before** the config references it (§4.4). A broken import crashes the
     proxy at startup — this is the most likely cause of the previous crashes.
4. **Health-check after every restart** (§3.2 / §4.5): `GET /v1/models` → 200
   and one text-only completion → 200. If either fails: **rollback
   immediately (§5), do not debug live.** Capture `docker logs` for Matrix
   first, then roll back.
5. **If anything unexpected happens: stop, revert, report to Matrix.** Do not
   iterate on a broken proxy.

## 3. Change A — `system_prompt` on `matrix-coder` (soft layer)

Add a `system_prompt` under `litellm_params` of the **`matrix-coder`** alias
(and any other alias that routes to the same `matrix:8000` vLLM endpoint —
e.g. `matrix-coder-fast` if present; `matrix-copywriter` inherits it via its
`model_group_fallbacks → [matrix-coder]`):

```yaml
  - name: matrix-coder
    litellm_params:
      model: <existing model value — do not change>
      api_base: http://matrix:8000/v1
      # ... existing params unchanged ...
      system_prompt: |
        IMAGE BUDGET (hard server limit): this model rejects any prompt
        containing more than 5 images with a 400 error that ends the session.
        1) Never request more than 5 images in a single turn. 2) Images persist
        in the conversation and are re-sent every turn — keep the TOTAL number
        of images in the conversation at 5 or fewer; if you must inspect more,
        say so explicitly so the client can compact or start a fresh session.
        3) Prefer deterministic verification (dimensions, duration, frame
        counts, file hashes, pixel stats) over visual inspection; when a visual
        check is genuinely needed, inspect 1-2 representative images only.
```

LiteLLM prepends this to the request as a system message; it is additive and
changes no existing flow's behavior.

### 3.1 Deploy A

1. Snapshot (§2.2) → edit → YAML-parse (§2.3).
2. `docker restart <litellm container>` (or the config-reload path you use).
3. Health-check (§3.2). On failure → rollback A (§5.1).

### 3.2 Verify A

1. `GET /v1/models` → 200, alias list unchanged.
2. Smoke: one text-only chat completion on `matrix-coder` → 200, normal answer.
3. Confirm the system prompt is applied: LiteLLM call logs (or `/v2/models`
   dump) show the `system_prompt` on the alias.
4. **Do not touch Matrix containers** (`qwen38`, `comfyui_backend`, `ollama`,
   `media_pipeline`) — the vLLM limit stays at 5; Change A is client-guidance
   only.

## 4. Change B — hard `pre_call` guardrail (proxy-side enforcement)

### 4.1 Design decision — fail fast, do NOT truncate

| Option | Behavior | Verdict |
|---|---|---|
| **Fail fast (400, clear message)** | Client gets a clean, actionable error; can compact / re-batch / retry | ✅ **Chosen** |
| Truncate to 5 | Request "succeeds" but the model analyzes frames it can't see → silent hallucination in video analysis | ❌ Silently degrades the exact work this exists to protect |

The error message itself carries the remediation, so even a dumb client logs
something useful.

**Scope:** the guardrail runs on all requests (`default_on: true`) but only
enforces for aliases in `IMAGE_BUDGETS` (the two vision aliases). Every other
model passes through untouched, so global registration is safe.

### 4.2 Pre-flight (before writing anything)

Check the installed litellm supports the guardrail API:

```bash
docker exec <litellm container> python3 -c \
  "from litellm.integrations.custom_guardrail import CustomGuardrail; \
   from litellm.exceptions import GuardrailRaisedException; \
   print('guardrail API ok')"
```

- Prints `guardrail API ok` → proceed.
- Any ImportError → **stop and report to Matrix.** Deploy Change A only; do
  not attempt Change B on an older litellm without a version check.

### 4.3 New file: `image_budget_guard.py`

Drop this in the litellm container's config dir — **same directory as
`thor.litellm.config.yml`** (the proxy imports the dotted path from its working
directory).

```python
"""
image_budget_guard.py — hard per-model image-count guardrail (LiteLLM proxy).

Why:
  Matrix's Qwen 27B vLLM server (matrix:8000, aliases matrix-coder /
  matrix-coder-fast) runs with --limit-mm-per-prompt {"image": 5, "video": 2}.
  Any chat request with more than 5 image parts is 400-rejected by vLLM with
  an opaque error that kills the calling session (incident 2026-11-27 19:15,
  see docs/thor_litellm_image_budget_handoff.md §1).

What:
  pre_call guardrail that counts image parts across the WHOLE request (all
  messages — images persist in conversation history and are re-sent every
  turn, so the budget is per-request, not per-turn) and fails fast with a
  clear, actionable error before the request reaches vLLM.

Scope:
  Only models listed in IMAGE_BUDGETS (alias names, exactly as the client
  requests them). All other models pass through untouched.

Fail-fast, not truncate:
  Silently dropping images would let the model "analyze" frames it cannot
  see and hallucinate. A clean 400 with remediation text is strictly better.
"""
from typing import Final, Optional, Union

from litellm.caching.caching import DualCache
from litellm.integrations.custom_guardrail import CustomGuardrail
from litellm.proxy._types import UserAPIKeyAuth
from litellm.types.utils import CallTypesLiteral

try:
    from litellm.exceptions import GuardrailRaisedException

    def _reject(guardrail_name: str, message: str) -> Exception:
        return GuardrailRaisedException(guardrail_name=guardrail_name, message=message)
except ImportError:  # older litellm — plain 400 still works
    from litellm.exceptions import BadRequestError

    def _reject(guardrail_name: str, message: str) -> Exception:
        return BadRequestError(message=f"[{guardrail_name}] {message}")

# Alias name (as requested by the client) -> max image parts per request.
# Mirrors the vLLM flag --limit-mm-per-prompt {"image": 5, "video": 2} on
# matrix:8000. Edit here when vision aliases come and go.
IMAGE_BUDGETS: Final[dict] = {
    "matrix-coder": 5,
    "matrix-coder-fast": 5,
}

# Content-block types that count as one image part (OpenAI chat format; the
# proxy normalizes other client formats before this hook). The endswith()
# clause is a safety net for provider-specific variants.
_IMAGE_TYPES: Final[frozenset] = frozenset(
    {"image", "image_url", "input_image", "image_file"}
)


def _count_image_parts(messages) -> int:
    """Count image parts across ALL messages (the budget is per-request)."""
    n = 0
    if not isinstance(messages, list):
        return 0
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        for block in content:
            if isinstance(block, dict):
                btype = block.get("type")
                if isinstance(btype, str) and (
                    btype in _IMAGE_TYPES or btype.endswith("image")
                ):
                    n += 1
    return n


class ImageBudgetGuard(CustomGuardrail):
    """pre_call guardrail: reject requests over the model's image budget."""

    def __init__(self, **kwargs):
        self.optional_params = kwargs
        super().__init__(**kwargs)

    async def async_pre_call_hook(
        self,
        user_api_key_dict: UserAPIKeyAuth,
        cache: DualCache,
        data: dict,
        call_type: CallTypesLiteral,
    ) -> Optional[Union[Exception, str, dict]]:
        model = data.get("model")
        budget = IMAGE_BUDGETS.get(model)
        if not budget:
            return data  # not a budgeted alias — pass through untouched

        n = _count_image_parts(data.get("messages"))
        if n <= budget:
            return data

        raise _reject(
            self.guardrail_name or "image-budget-guard",
            f"image budget exceeded for model '{model}': request carries {n} "
            f"image(s), hard limit is {budget} (vLLM --limit-mm-per-prompt on "
            f"matrix:8000). Images persist in conversation history and are "
            f"re-sent every turn. Remediation: compact the context or start a "
            f"fresh session, then retry with <= {budget} images; for video "
            f"analysis batch frames across multiple short requests (one "
            f"session per batch) or montage frames into grid images.",
        )
```

### 4.4 Config + import test (before restart)

Add a top-level `guardrails:` block to `thor.litellm.config.yml` (next to
`model_list:` / `litellm_settings:`). If a `guardrails:` block already exists,
append the entry instead of adding a second block:

```yaml
guardrails:
  - guardrail_name: "image-budget-guard"
    litellm_params:
      guardrail: image_budget_guard.ImageBudgetGuard
      mode: "pre_call"
      default_on: true   # apply to ALL requests, not just opted-in clients
```

- `default_on: true` is required — otherwise only clients that opt in via
  `metadata: {"guardrails": [...]}` get the check, which defeats the point.

**Before restarting, prove the file imports cleanly in the container's
environment** (this is the step that must not be skipped — a broken import
crashes the proxy at startup):

```bash
docker exec -w <config dir> <litellm container> python3 -c \
  "import image_budget_guard; print('import ok:', image_budget_guard.ImageBudgetGuard)"
```

Expect `import ok: <class 'image_budget_guard.ImageBudgetGuard'>`.
Any error → fix the file, re-test, do NOT restart.

Then: YAML-parse (§2.3) → restart → health-check (§4.5).

### 4.5 Verify B

1. `GET /v1/models` → 200, alias list unchanged.
2. **Pass-through (text-only, budgeted alias):** text-only chat completion on
   `matrix-coder` → 200, normal answer.
3. **Pass-through (non-budgeted alias):** text-only completion on a non-vision
   alias (e.g. `matrix-gemma4-moe`) → 200.
4. **At-limit:** chat completion on `matrix-coder` with **exactly 5** tiny
   images → 200.
5. **Over-limit:** chat completion on `matrix-coder` with **6** tiny images →
   400 whose body contains `image budget exceeded for model 'matrix-coder'`
   (the guardrail's message — **not** vLLM's `At most 5 image(s)`).
6. Proxy logs show the guardrail rejection for step 5.

Tiny test image (1×1 transparent PNG, base64) — repeat the message block N
times for steps 4/5:

```
iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==
```

Example over-limit request (6 images):

```bash
IMG='data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=='
python3 - "$IMG" <<'EOF'
import json, sys, urllib.request
img = sys.argv[1]
msgs = [{"role": "user", "content": [
    {"type": "text", "text": "hi"},
    *[{"type": "image_url", "image_url": {"url": img}} for _ in range(6)],
]}]
req = urllib.request.Request(
    "http://localhost:4000/v1/chat/completions",
    data=json.dumps({"model": "matrix-coder", "messages": msgs}).encode(),
    headers={"Content-Type": "application/json",
             "Authorization": "Bearer <litellm-master-key>"},
)
try:
    urllib.request.urlopen(req, timeout=60)
except urllib.error.HTTPError as e:
    print(e.code, e.read().decode()[:500])
EOF
```

Expect: `400 ... image budget exceeded for model 'matrix-coder': request
carries 6 image(s), hard limit is 5 ...`

## 5. Rollback

- **5.1 Rollback A:** remove the `system_prompt` block from the `matrix-coder`
  alias (or restore the pre-A snapshot), restart, health-check.
- **5.2 Rollback B:** remove the `guardrails:` entry (or restore the
  pre-B snapshot), restart, health-check. Leaving `image_budget_guard.py` on
  disk is harmless — it is only loaded when referenced from the config.
- **5.3 Full rollback:** restore the original (pre-deploy) snapshot, restart,
  health-check.

After any rollback: capture `docker logs <litellm container>` (last ~200
lines) and send them to Matrix before investigating further.

## 6. Out of scope / notes

- **Video parts** are not counted (vLLM also caps `video: 2`). No client
  currently sends video parts through the proxy; add a `VIDEO_BUDGETS` dict
  mirroring `IMAGE_BUDGETS` if that changes.
- **Fallback edge case:** `matrix-copywriter` (text-only Ollama) falls back to
  `matrix-coder` via `model_group_fallbacks`. A >5-image request to
  `matrix-copywriter` passes the guardrail (alias not in `IMAGE_BUDGETS`) and
  could 400 at vLLM on the fallback hop. No known client sends images to
  `matrix-copywriter`; if one does, add the alias to `IMAGE_BUDGETS` with its
  own budget (or 0 to hard-block).
- **Raising the vLLM limit is NOT recommended** (multimodal prefill budget —
  see the oMLX memory-guard failure in the 2026-11-27 incident).
- Do **not** touch Matrix containers (`qwen38`, `comfyui_backend`, `ollama`,
  `media_pipeline`) — the vLLM limit stays at 5; both changes are Thor-side
  only.
- **Companion changes already done on Matrix:** pi extension
  `~/.pi/agent/extensions/image-budget.ts` (hard client guardrail, live
  2026-11-30) + AGENTS.md rules + `docs/matrix_inventory.md` qwen38 section.

## 7. Guard-layer status after full deploy

| Layer | Where | Covers | Status |
|---|---|---|---|
| pi extension `image-budget.ts` | Matrix, `~/.pi/agent/extensions/` | pi agents (Matrix) | live 2026-11-30 |
| `system_prompt` on `matrix-coder` alias (Change A) | Thor LiteLLM | any LLM client (soft) | this handoff |
| `image-budget-guard` pre_call guardrail (Change B) | Thor LiteLLM | all clients (hard) | this handoff |
| AGENTS.md / video-analyze skill rules | Matrix / agents-skills | pi agents (soft) | live |
