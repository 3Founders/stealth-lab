# Agent Rules

All agents working in this repository **must** follow these rules before writing code, editing specs, or deploying.

## 1. Spec & Progress Tracking (`progress.md`)
1. **Check `progress.md` first:** Before starting any slice or spec, read [`progress.md`](./progress.md) to see what is already `DONE`, `IN_PROGRESS`, or `BLOCKED` so parallel agents do not duplicate or overwrite each other's work.
2. **Claim before editing:** When you begin working on a spec, update its row in `progress.md` to `IN_PROGRESS` with the date, your scope, and the target files.
3. **Update on every milestone:** Whenever you finish a phase, commit, deploy, or hit a blocker, update `progress.md` with:
   - Status (`SPEC` | `IN_PROGRESS` | `VERIFIED` | `DEPLOYED` | `BLOCKED`)
   - Commit SHA(s) pushed to `origin/main`
   - Test results & deployment status (`kell-mcp`, `kell-kernel`, frontend)
   - Any open gaps or follow-up items
4. **Future spec docs:** Every new spec file (e.g., `docs/blinkit/sliceNNspec.md`) **must** include this header line directly below the `# Title`:
   ```markdown
   > **Agents:** Read [`rules.md`](../../rules.md) before starting work and record spec status in [`progress.md`](../../progress.md).
   ```

## 2. Repository Hygiene & Parallel-Agent Safety
- Never stage unrelated dirty files from other sessions; `git add` only the exact files you modified.
- Always `git pull --rebase --autostash origin main` before pushing.
- Never delete `goals`, `goal_relations`, or `procedure_relations`.
- UI changes must follow `docs/design.md` and `docs/ios_animation.md`.
- Always verify changes with offline unit tests (`pytest`, `cargo test`, `npx tsc --noEmit`) before committing.
