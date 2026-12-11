# Literature Review: Post-Training Trajectory Cleaning & Procedural Cue Extraction

> Reference synthesis backing `KELL_WAY_AUTHOR_PROMPT` in [`routing_kell_frontend/lib/studio-markdown.ts`](../../routing_kell_frontend/lib/studio-markdown.ts) and [`routing_kell_frontend/app/syntax.md/route.ts`](../../routing_kell_frontend/app/syntax.md/route.ts).

---

## 1. Why Raw Trajectories Fail

Raw multi-turn sessions (web chats or coding agent logs) are poor blueprints for repeatable execution because they mix **high-value domain breakthroughs** with **zero-delta exploration noise**, **covariate-shift detours**, and **lucky session-specific shortcuts**. Across 2024–2026 frontier post-training, agentic RL, and procedural memory literature, labs clean trajectories into **six orthogonal signal classes**.

---

## 2. Six Signal Classes from Frontier Post-Training & Agent Literature

### 2.1 Important User Steers & First-Critical-Error Interventions
- **Key Works:** **SCoRe** (*Student-Centered Reinforced Distillation*), **CAFT** (*Critique-Augmented Agentic Fine-Tuning*), **OEC** (*On-Policy Expert Corrections* / DAgger-style SWE rollouts), **SteerDistill**.
- **Core Insight:** Every mid-task user interruption, rejection, or redirect marks an **irreducible prior failure** where the model's default behavior diverged from true intent.
- **Critical Finding:** **CAFT** demonstrates that distilling the **textual rationale (*why* the correction was made)** alongside the corrected action significantly outperforms action-only cloning (e.g., on $\tau_2$-Bench and WebShop). **SCoRe** targets interventions strictly at the *first critical error*.
- **keळ Mapping:** Universal domain steers become explicit **rules + rationale** inside `- prompt:`; run-specific taste or approval steers become `[human][human:self]` / `[human][human:expert]` checkpoints.

### 2.2 Success After Repeated Trials (Contrastive Pivots & Critical Steps)
- **Key Works:** **PROVER** (*Targeting Pivotal Decisions for Credit Assignment*, Sep 2026), **CSO** (*Verified Critical Step Optimization*), **HPL** (*Hierarchical Preference Learning*), **ETO** (*Exploration-based Trajectory Optimization*), **Reflexion**, **V-STaR**.
- **Core Insight:** Uniform trajectory credit (standard GRPO / ETO) reinforces trivial turns in winning runs and penalizes good prefixes in failed runs. When an agent fails $k-1$ times and succeeds on attempt $k$, **the contrastive diff between the last failing attempt and the first passing attempt is the single highest-value cue in the trace**.
- **keळ Mapping:** Extract the explicit pivot (*"Do X instead of Y, because Y failed when Z"*) into `- prompt:` and pair it with a deterministic `- check:` guarding against the earlier failure mode.

### 2.3 Productive State-Transition Boundaries vs. Zero-Delta Noise
- **Key Works:** **SRFT** (*Step Rejection Fine-Tuning*, 2026), **CLEANER** (*Self-Purified Trajectories* via SAAR rollback), **TRACE** (*Turn-level Reward Assignment via Credit Estimation*, Jul 2026), **GraphGPO** (ICML 2026).
- **Core Insight:** Prune at **state-transition boundaries** (tool calls, file writes, passing assertions). **SRFT** masks erroneous steps while keeping valid prefixes; **CLEANER** splices failed tool-call loops directly into the clean self-corrected action; **GraphGPO / TRACE** attribute credit strictly to actions that reduce graph distance to the goal.
- **keळ Mapping:** Each step in `## Steps` maps to one verifiable state delta with a named `- outputs:` field, pruning dead ends, syntax loops, and apologies.

### 2.4 Negative Constraints, Anti-Patterns & Applicability Preconditions
- **Key Works:** **AutoManual**, **ExpeL**, **Dynamic Cheatsheet (DC)**, **Memᵖ / ReMe**.
- **Core Insight:** **AutoManual** separates learned environmental knowledge into **Rules** (do this), **Negative Constraints** (never do this), and **Applicability Preconditions** (format/OS/schema/API conditions) to prevent source-context overfitting.
- **keळ Mapping:** Preserve explicit `DO NOT` anti-patterns and applicability cues in `- prompt:`.

### 2.5 Long2Short Compression Without Dropping Verification
- **Key Works:** **Kimi k1.5** (*Long2Short*), **SSPO** (*Step-Level Self-Distilled Policy Optimization*, Aug 2026), **CAFE** (*Coupled Agent-Feedback Evolution*, Sep 2026), **V-STaR**.
- **Core Insight:** Compressing verbose exploratory reasoning into concise direct steps improves speed and reliability **only** when **evidence anchors** (SSPO) and **outcome verification** (V-STaR / CAFE) are preserved.
- **keळ Mapping:** Strip exploratory chatter, keep exact upstream evidence anchors in `- prompt:`, and retain per-step `- check:` guards + a final verification step.

### 2.6 Executable Skill Hoisting (Prose → Deterministic Code / Tools)
- **Key Works:** **SkillWeaver**, **AWM** (*Agent Workflow Memory*), **Dynamic Cheatsheet**.
- **Core Insight:** Deterministic scripts, templates, rubrics, and API wrappers discovered in a trace should be hoisted out of prose into standalone parameterized artifacts/tools.
- **keळ Mapping:** Mandatory **2-turn hosting gate** before emitting `procedure.md` — list any created scripts/files/tools, ask the creator to host them and paste links, then wire those exact URLs into `- locator:` / `tool:`.
