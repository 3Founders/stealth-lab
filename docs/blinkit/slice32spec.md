# Slice 32 — Built-In `/studio` AI Procedure Assistant (Low-Limit Free Tier + Compiler-in-the-Loop)

> **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).

## 1. Goal & Problem Statement

Today, creators authoring or editing a Kell `procedure.md` / `goal.md` in `/studio` have to copy a prompt into an external web chat (Gemini Web, Claude.ai Web, ChatGPT Web), explain Kell's syntax, paste the generated markdown back into `/studio`, and manually fix syntax or unregistered tool errors. External web chats cannot `POST` directly to Kell or validate against `kell-kernel`'s parser.

**Slice 32** embeds a **built-in AI Procedure Assistant directly inside `/studio`** powered by ultra-cheap open models (`deepseek-v4.1-flash` with `glm-5.3-flash` fallback on DeepInfra), grounded in Kell's live `syntax.md` + verified tool catalog, validated by `kell-kernel`'s deterministic `POST /api/preflight` compiler, and protected by **very low initial free limits** so cost and abuse stay strictly bounded.

---

## 2. Literature & Industry Review

### A. Compiler-in-the-Loop Workflow Builders (n8n, Zapier Copilot, v0, Lovable)
- **Single-shot LLM DSL generation fails frequently:** Without a deterministic parser in the loop, models invent non-existent tool handles, drop required headers (`Inputs:`, `## Steps`, `- outputs:`), or violate step-ordering/IFC rules.
- **Deterministic Validation + Bounded Self-Repair:** Leading 2025–2026 workflow builders (n8n AI Workflow Builder, v0, Lovable, Martin Fowler's DSL validation pattern) run generated drafts through a real compiler/AST validator and feed semantic errors back to the model—**strictly capped at 1–2 repair iterations** to bound latency and token spend.

### B. Structured Patch Preview, Atomic Apply & One-Click Undo
- **Never silently overwrite the creator's editor:** Production DevEx copilots stage the model's candidate draft as an inspectable preview (line diff summary + preflight validation badge) and require an explicit **Apply to editor** click.
- **Snapshot Undo:** Every applied edit pushes the prior `{procedureMd, goalMd}` snapshot onto an undo stack so a single **Undo** click restores both markdown and the synced Guided form (`WayDraft`) atomically.

### C. Freemium Quota & Abuse Prevention
- **Layered Rate Limiting:** Free AI endpoints are prime abuse targets. Best practice enforces **multi-window limits** (per-user burst/minute + per-user daily cap + global hourly circuit breaker) combined with **strict input/output token caps** (`max_tokens <= 2048`, bounded chat history, bounded markdown size) and **authenticated-only access** (never anonymous).

---

## 3. Repository Review (UI, Backend, & Kernel Audit)

| Layer | Existing Asset | How Slice 32 Integrates |
|---|---|---|
| **Frontend (`/studio`)** | `routing_kell_frontend/components/studio/CreatorStudio.tsx` (`procedureMd`, `goalMd`, `draft`, `handleMarkdownChange`, `st-author-actions`, `st-btn`, `st-btn-primary`) + `lib/studio-markdown.ts` (`parseProcedureMd`, `draftToProcedureMd`) + `docs/design.md` (No-Stroke Rule `border: 0`, `--shadow-card`, `--surface` on `--paper`, mandatory usage registry). | Add a collapsible `StudioAssistantDrawer.tsx` toggled from `.st-author-actions` in `CreatorStudio.tsx`. Reads live `procedureMd`/`goalMd`, displays exact remaining daily free quota, renders proposed draft diff + preflight badge, and applies/undoes atomically via `handleMarkdownChange`. Register new component in `docs/design.md`. |
| **Backend (`/v1/studio`)** | `backend/app/api/studio.py` (`APIRouter(prefix="/v1/studio")`), already routed through `user_app` in `backend/app/mcp_server/rest_routes.py` (`USER_PREFIXES` already contains `"/v1/studio"`!). | Add `GET /v1/studio/assistant/quota` and `POST /v1/studio/assistant` directly to `studio.py`, backed by a dedicated service `backend/app/services/studio_assistant.py`. Zero routing changes needed in `rest_routes.py`. |
| **Rate Limiting & Auth** | `backend/app/api/deps.py` (`require_authenticated_user`) + `backend/app/services/governance.py` (`RateLimiter`, `RateLimit`, `RateLimitExceeded`) + `rate_windows` Postgres table. | Enforce durable Postgres-backed multi-window quotas (`RateLimiter` / `rate_windows` with clean in-memory fallback for unit tests) strictly per authenticated `principal.subject`. |
| **Open-Model Gateway** | `DEEPINFRA_KEY` already configured on `kell-mcp` (`harness_proxy.py` uses `https://api.deepinfra.com/v1/openai/chat/completions` with `deepseek-ai/DeepSeek-V4.1-Flash-1017` and `zai-org/GLM-5.3-Flash`). | Reuse the exact same DeepInfra OpenAI-compatible endpoint with `max_tokens=2048`, `temperature=0.2`, primary `deepseek-ai/DeepSeek-V4.1-Flash-1017`, fallback `zai-org/GLM-5.3-Flash` (~$\$0.001–\$0.003$/turn). |
| **Kernel Preflight** | `htn-kernel/crates/htn-server/src/routes.rs:1486` (`POST /api/preflight` taking `{procedure, procedure_path?}` and running `parse_document` + IFC + budget validation). | `studio_assistant.py` calls `POST {HTN_KERNEL_URL}/api/preflight` on any generated `procedure_md`; if preflight fails, runs **at most 1 hidden self-repair call** with the exact kernel error message before returning to the user. |

---

## 4. Very Low Initial Limits (Cost & Abuse Guardrails)

All limits are env-configurable and intentionally **very low** for launch:

| Limit | Default | Env Override | Purpose |
|---|---|---|---|
| **Per-user daily free turns** | **`5` / 24h** | `STUDIO_ASSISTANT_DAILY_LIMIT` | Keeps initial free-tier cost near zero while giving real creators enough turns to draft & refine a Way. |
| **Per-user burst limit** | **`2` / 60s** | `STUDIO_ASSISTANT_MINUTE_LIMIT` | Stops scripted rapid-fire loops. |
| **Global safety cap** | **`100` / hour** | `STUDIO_ASSISTANT_GLOBAL_HOURLY_LIMIT` | Hard ceiling on total platform spend (~<\$0.30/hr worst case). |
| **Max output tokens / call** | **`2048`** | `STUDIO_ASSISTANT_MAX_TOKENS` | Prevents runaway generations. |
| **Max self-repair retries** | **`1`** | — | At most 2 cheap open-model calls per user turn. |
| **Max input payload** | `procedure_md <= 24 KiB`, `goal_md <= 8 KiB`, last `6` chat messages (`<= 4 KiB` each) | — | Prevents context-stuffing / token-drain attacks. |

*Quota is consumed only on valid authenticated requests (`401` for anonymous, `429` with `retry_after_seconds` and clear message when exhausted).*

---

## 5. API & UX Contract

### Backend Endpoints (`backend/app/api/studio.py`)
1. **`GET /v1/studio/assistant/quota`** *(authenticated)*:
   - Returns `{daily_limit, used_today, remaining_today, minute_limit, model}` so `/studio` displays the live quota badge before the user even sends a message.
2. **`POST /v1/studio/assistant`** *(authenticated)*:
   - Request: `{messages: [{role: "user"|"assistant", content: str}], procedure_md: str, goal_md?: str}`
   - Response:
     ```json
     {
       "reply": "Short explanation of what changed...",
       "procedure_md": "# Updated procedure...",
       "goal_md": null,
       "preflight_ok": true,
       "preflight_error": null,
       "repaired": false,
       "model": "deepseek-ai/DeepSeek-V4.1-Flash-1017",
       "quota": { "daily_limit": 5, "used_today": 1, "remaining_today": 4 }
     }
     ```

### Frontend Drawer (`routing_kell_frontend/components/studio/StudioAssistantDrawer.tsx`)
- Follows `docs/design.md` (no-stroke `border: 0`, `--surface` on `--paper`, `--shadow-card`, `.st-btn` / `.st-btn-primary` pills).
- Toggle button **`AI Assistant`** in `.st-author-actions` on `/studio` (visible in Split, Guided, and Markdown modes).
- Header shows live quota pill (`"5 / 5 free edits today"`).
- Starter chips for empty chats (*"Draft a new Way from an idea"*, *"Add a coding-agent Q&A step"*, *"Add a verification check & example"*).
- Each assistant reply with a proposed `procedure_md` / `goal_md` shows:
  - Line diff summary (`+N / -M lines`) + `Preflight ✓` (or preflight warning)
  - **`Apply to editor`** primary button + **`Undo last apply`** button (atomic snapshot restore).

---

## 6. Acceptance Criteria

1. **Offline Unit Tests (`backend/tests/test_slice32_studio_assistant.py`):**
   - Enforces `daily_limit=5` (6th request raises `429` with `retry_after_seconds`).
   - Enforces `minute_limit=2` burst cap.
   - Enforces payload size caps (`procedure_md > 24 KiB` rejected with `422`).
   - Extracts `<procedure_md>` / fenced markdown cleanly, runs preflight validation, and triggers 1 hidden self-repair turn when preflight returns an error.
2. **TypeScript Check:** `npx tsc --noEmit` passes with `0` errors in `routing_kell_frontend`.
3. **Design System Compliance:** `StudioAssistantDrawer.tsx` uses no-stroke soft elevation (`docs/design.md`) and is registered in `docs/design.md` §2.2.
4. **Live Railway Smoke:** `GET /v1/studio/assistant/quota` and `POST /v1/studio/assistant` verified live on `https://mcp.kell.org.in` (401 without auth, 200 with auth, preflight validated).
