"use client";

import { useMemo, useState } from "react";
import type { TrialDocument, TrialField, TrialStep, WorkspaceBlobRef } from "@/lib/trials";

export type StepTraceFallbackStep = {
  n: number;
  title?: string;
  kind?: string;
  by?: string;
  imports?: string[];
  produces?: string | string[];
};

export type StepTraceFallbackOutput = {
  order: number;
  title: string;
  output: string;
  actor?: string;
};

type ParsedSandboxTrace = {
  stdout?: string;
  stderr?: string;
  exitCode?: number | null;
  provider?: string;
  harness?: string;
  durationMs?: number | null;
  toolCalls: Array<{ name: string; args?: string; result?: string }>;
  commands: string[];
  error?: string;
  rawFallback?: string;
};

function tryParseJson(raw: unknown): Record<string, unknown> | null {
  if (raw && typeof raw === "object" && !Array.isArray(raw)) {
    return raw as Record<string, unknown>;
  }
  if (typeof raw === "string") {
    const t = raw.trim();
    if (t.startsWith("{") && t.endsWith("}")) {
      try {
        const parsed = JSON.parse(t);
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
          return parsed as Record<string, unknown>;
        }
      } catch {
        return null;
      }
    }
  }
  return null;
}

function extractSandboxTrace(
  writtenFields: Array<[string, TrialField]>,
  fallbackOutput?: StepTraceFallbackOutput,
): ParsedSandboxTrace {
  const trace: ParsedSandboxTrace = { toolCalls: [], commands: [] };
  const candidates: unknown[] = writtenFields.map(([, f]) => f.value);
  if (fallbackOutput?.output) candidates.push(fallbackOutput.output);

  for (const val of candidates) {
    const obj = tryParseJson(val);
    if (!obj) continue;
    if (typeof obj.stdout === "string" && obj.stdout.trim() && !trace.stdout) {
      trace.stdout = obj.stdout.trim();
    }
    if (typeof obj.stderr === "string" && obj.stderr.trim() && !trace.stderr) {
      trace.stderr = obj.stderr.trim();
    }
    if (typeof obj.exit_code === "number" && trace.exitCode === undefined) {
      trace.exitCode = obj.exit_code;
    } else if (typeof obj.returncode === "number" && trace.exitCode === undefined) {
      trace.exitCode = obj.returncode;
    }
    if (typeof obj.provider === "string" && !trace.provider) trace.provider = obj.provider;
    if (typeof obj.harness === "string" && !trace.harness) trace.harness = obj.harness;
    if (typeof obj.duration_ms === "number" && trace.durationMs === undefined) {
      trace.durationMs = obj.duration_ms;
    }
    if (typeof obj.error === "string" && obj.error.trim() && !trace.error) {
      trace.error = obj.error.trim();
    }
    const rawCalls = obj.tool_calls ?? obj.turns ?? obj.trace;
    if (Array.isArray(rawCalls)) {
      for (const item of rawCalls.slice(0, 30)) {
        if (item && typeof item === "object") {
          const rec = item as Record<string, unknown>;
          const name = String(rec.tool || rec.name || rec.action || rec.kind || "call");
          const args = rec.arguments ?? rec.args ?? rec.input ?? rec.command;
          const result = rec.result ?? rec.output ?? rec.stdout;
          trace.toolCalls.push({
            name,
            args: args !== undefined ? (typeof args === "string" ? args : JSON.stringify(args)) : undefined,
            result: result !== undefined ? (typeof result === "string" ? result : JSON.stringify(result)).slice(0, 600) : undefined,
          });
        }
      }
    }
    if (Array.isArray(obj.commands)) {
      for (const c of obj.commands.slice(0, 20)) {
        if (typeof c === "string" && c.trim()) trace.commands.push(c.trim());
      }
    }
  }

  if (
    !trace.stdout &&
    !trace.stderr &&
    trace.toolCalls.length === 0 &&
    trace.commands.length === 0 &&
    !trace.error
  ) {
    const firstText =
      fallbackOutput?.output?.trim() ||
      writtenFields
        .map(([, f]) => (typeof f.value === "string" ? f.value.trim() : JSON.stringify(f.value, null, 2)))
        .find((s) => s && s.length > 0);
    if (firstText) {
      trace.rawFallback = firstText.slice(0, 4000);
    }
  }
  return trace;
}

function formatCompactValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "string") return val.length > 220 ? `${val.slice(0, 220)}…` : val;
  const s = JSON.stringify(val);
  return s.length > 220 ? `${s.slice(0, 220)}…` : s;
}

/**
 * Chrome DevTools-style Two-Level Zoom for Workspace:
 * - Level 1: High-level Procedure DAG (step coord, title, status, quick telemetry pills)
 * - Level 2: Per-step expandable Execution Trace (dataflow reads/writes + IFC sensitivity/integrity,
 *            inner sandbox stdout/stderr/tool calls/commands, workspace_tree mutations & oplog).
 */
export default function StepTraceInspector({
  board,
  commitSteps,
  rawFields,
  wsTree,
  fallbackSteps,
  fallbackOutputs,
}: {
  board: TrialDocument;
  commitSteps: Array<{ coord: string; label: string; status: string }>;
  rawFields: Record<string, TrialField>;
  wsTree: Record<string, WorkspaceBlobRef>;
  fallbackSteps: StepTraceFallbackStep[];
  fallbackOutputs: StepTraceFallbackOutput[];
}) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [copiedCoord, setCopiedCoord] = useState<string | null>(null);

  const stepMetaByCoord = useMemo(() => {
    const map = new Map<string, TrialStep>();
    for (const s of board.steps || []) {
      map.set(s.coord, s);
    }
    return map;
  }, [board.steps]);

  const anyExpanded = commitSteps.some((s) => expanded[s.coord]);

  function toggleOne(coord: string) {
    setExpanded((prev) => ({ ...prev, [coord]: !prev[coord] }));
  }

  function toggleAll() {
    if (anyExpanded) {
      setExpanded({});
    } else {
      const next: Record<string, boolean> = {};
      for (const s of commitSteps) next[s.coord] = true;
      setExpanded(next);
    }
  }

  function copyTrace(coord: string, payload: unknown) {
    try {
      void navigator.clipboard.writeText(JSON.stringify(payload, null, 2));
      setCopiedCoord(coord);
      window.setTimeout(() => setCopiedCoord((cur) => (cur === coord ? null : cur)), 1600);
    } catch {
      /* ignore clipboard refusal */
    }
  }

  return (
    <section className="dg-way-ws-block" aria-label="Step progress and execution traces">
      <div className="dg-trace-head">
        <div>
          <h3 style={{ margin: 0 }}>Step progress &amp; execution trace</h3>
          <p className="wr-meta" style={{ margin: "2px 0 0" }}>
            Click any step to zoom into its dataflow, sandbox trace, and file commits.
          </p>
        </div>
        <button type="button" className="dg-way-swap" onClick={toggleAll}>
          {anyExpanded ? "Collapse all traces" : "Expand all traces"}
        </button>
      </div>

      <ol className="dg-way-dag dg-trace-list">
        {commitSteps.map((s) => {
          const isOpen = !!expanded[s.coord];
          const meta = stepMetaByCoord.get(s.coord);
          const stepAuthor = `step:${s.coord}`;
          const numOrder = Number.parseInt(s.coord, 10);
          const fbStep = fallbackSteps.find((fs) => String(fs.n) === s.coord || fs.n === numOrder);
          const fbOut = fallbackOutputs.find((fo) => String(fo.order) === s.coord || fo.order === numOrder);

          const reads = meta?.reads || fbStep?.imports || [];
          const writtenFields = Object.entries(rawFields).filter(
            ([k, f]) => f.author === stepAuthor || (meta?.writes && meta.writes.includes(k)),
          );
          const stepFiles = Object.entries(wsTree).filter(
            ([, ref]) => ref.author_step === stepAuthor || ref.author_step === s.coord,
          );
          const stepOplog = (board.workspace_oplog || []).filter(
            (op) => String(op.step_coord || "") === s.coord || String(op.step_coord || "") === stepAuthor,
          );
          const sandbox = extractSandboxTrace(writtenFields, fbOut);
          const hasInnerTrace =
            reads.length > 0 ||
            writtenFields.length > 0 ||
            stepFiles.length > 0 ||
            stepOplog.length > 0 ||
            !!sandbox.stdout ||
            !!sandbox.stderr ||
            sandbox.toolCalls.length > 0 ||
            sandbox.commands.length > 0 ||
            !!sandbox.rawFallback;

          return (
            <li
              key={s.coord}
              className="dg-trace-item"
              data-status={String(s.status).toLowerCase()}
              data-open={isOpen ? "true" : "false"}
            >
              {/* Level 1: High-level Procedure DAG row */}
              <div className="dg-trace-row">
                <button
                  type="button"
                  className="dg-trace-toggle"
                  aria-expanded={isOpen}
                  onClick={() => toggleOne(s.coord)}
                >
                  <span className="dg-trace-coord">{s.coord}</span>
                  <span className="dg-way-dag-title">{s.label}</span>
                  <span className="dg-trace-pills">
                    {sandbox.exitCode !== undefined && sandbox.exitCode !== null && (
                      <span className="dg-trace-chip" data-tone={sandbox.exitCode === 0 ? "ok" : "err"}>
                        exit {sandbox.exitCode}
                      </span>
                    )}
                    {sandbox.toolCalls.length > 0 && (
                      <span className="dg-trace-chip">{sandbox.toolCalls.length} calls</span>
                    )}
                    {stepFiles.length > 0 && (
                      <span className="dg-trace-chip">{stepFiles.length} file{stepFiles.length === 1 ? "" : "s"}</span>
                    )}
                    <span className="dg-way-ws-state">{String(s.status).toLowerCase()}</span>
                    <span className="dg-trace-caret" aria-hidden="true">{isOpen ? "▴" : "▾"}</span>
                  </span>
                </button>
              </div>

              {/* Level 2: Inner Execution & Sandbox Trace */}
              {isOpen && (
                <div className="dg-trace-drawer">
                  <div className="dg-trace-meta-bar">
                    <div className="dg-trace-meta-left">
                      {fbStep?.kind && <span className="dg-trace-chip">{fbStep.kind}</span>}
                      {fbOut?.actor && <span className="dg-trace-chip">{fbOut.actor}</span>}
                      {sandbox.harness && <span className="dg-trace-chip">harness: {sandbox.harness}</span>}
                      {sandbox.provider && <span className="dg-trace-chip">sandbox: {sandbox.provider}</span>}
                      {typeof sandbox.durationMs === "number" && (
                        <span className="dg-trace-chip">{(sandbox.durationMs / 1000).toFixed(1)}s</span>
                      )}
                      {meta?.depends_on && meta.depends_on.length > 0 && (
                        <span className="dg-trace-chip">after: {meta.depends_on.join(", ")}</span>
                      )}
                    </div>
                    <button
                      type="button"
                      className="dg-way-swap"
                      onClick={() =>
                        copyTrace(s.coord, {
                          coord: s.coord,
                          label: s.label,
                          status: s.status,
                          reads,
                          writes: writtenFields.map(([k]) => k),
                          files: stepFiles.map(([p, r]) => ({ path: p, uri: r.uri, size_bytes: r.size_bytes })),
                          oplog: stepOplog,
                          sandbox,
                        })
                      }
                    >
                      {copiedCoord === s.coord ? "Copied" : "Copy trace"}
                    </button>
                  </div>

                  {!hasInnerTrace && (
                    <p className="wr-meta" style={{ margin: "6px 0 0" }}>
                      No inner trace recorded for this step yet.
                    </p>
                  )}

                  {/* Dataflow: Reads -> Writes with IFC badges */}
                  {(reads.length > 0 || writtenFields.length > 0) && (
                    <div className="dg-trace-section">
                      <span className="dg-trace-label">Dataflow &amp; IFC</span>
                      {reads.length > 0 && (
                        <div className="dg-trace-kv">
                          <span className="wr-meta">Reads</span>
                          <div className="dg-trace-chips">
                            {reads.map((rk) => {
                              const rf = rawFields[rk];
                              return (
                                <span key={rk} className="dg-trace-chip">
                                  <code>{rk}</code>
                                  {rf?.sensitivity ? ` · ${rf.sensitivity.toLowerCase()}` : ""}
                                </span>
                              );
                            })}
                          </div>
                        </div>
                      )}
                      {writtenFields.length > 0 && (
                        <div className="dg-trace-kv">
                          <span className="wr-meta">Writes</span>
                          <ul className="dg-trace-writes">
                            {writtenFields.map(([wk, wf]) => (
                              <li key={wk}>
                                <div className="dg-trace-write-head">
                                  <code>{wk}</code>
                                  <span className="wr-meta">
                                    {wf.sensitivity.toLowerCase()}
                                    {wf.integrity ? ` · ${wf.integrity}` : ""}
                                    {wf.pinned ? " · pinned" : ""}
                                  </span>
                                </div>
                                <span className="dg-trace-write-val">{formatCompactValue(wf.value)}</span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}
                    </div>
                  )}

                  {/* Inner Sandbox / Tool Call Stack */}
                  {(sandbox.commands.length > 0 ||
                    sandbox.toolCalls.length > 0 ||
                    sandbox.stderr ||
                    sandbox.stdout ||
                    sandbox.error ||
                    sandbox.rawFallback) && (
                    <div className="dg-trace-section">
                      <span className="dg-trace-label">Inner sandbox / execution log</span>

                      {sandbox.error && (
                        <pre className="dg-trace-pre" data-tone="err">
                          {`ERROR: ${sandbox.error}`}
                        </pre>
                      )}

                      {sandbox.commands.length > 0 && (
                        <pre className="dg-trace-pre">
                          {sandbox.commands.map((c) => `$ ${c}`).join("\n")}
                        </pre>
                      )}

                      {sandbox.toolCalls.length > 0 && (
                        <ol className="dg-trace-calls">
                          {sandbox.toolCalls.map((tc, i) => (
                            <li key={`${tc.name}-${i}`}>
                              <strong>{tc.name}</strong>
                              {tc.args && <code className="dg-trace-call-args">{tc.args.slice(0, 260)}</code>}
                              {tc.result && <pre className="dg-trace-pre">{tc.result}</pre>}
                            </li>
                          ))}
                        </ol>
                      )}

                      {sandbox.stdout && (
                        <pre className="dg-trace-pre">{sandbox.stdout.slice(0, 4000)}</pre>
                      )}

                      {sandbox.stderr && (
                        <pre className="dg-trace-pre" data-tone="err">
                          {sandbox.stderr.slice(0, 2500)}
                        </pre>
                      )}

                      {sandbox.rawFallback && (
                        <pre className="dg-trace-pre">{sandbox.rawFallback}</pre>
                      )}
                    </div>
                  )}

                  {/* Workspace File Commits & Oplog */}
                  {(stepFiles.length > 0 || stepOplog.length > 0) && (
                    <div className="dg-trace-section">
                      <span className="dg-trace-label">Workspace commits</span>
                      {stepFiles.length > 0 && (
                        <ul className="dg-trace-files">
                          {stepFiles.map(([p, ref]) => (
                            <li key={p}>
                              <code>{p}</code>
                              <span className="wr-meta">
                                {ref.mime} · {ref.sensitivity.toLowerCase()} · {ref.uri.slice(0, 18)}…
                              </span>
                            </li>
                          ))}
                        </ul>
                      )}
                      {stepOplog.length > 0 && (
                        <ul className="dg-trace-files">
                          {stepOplog.map((op, idx) => (
                            <li key={`op-${idx}`}>
                              <code>{String(op.op || "op")}</code>
                              <span className="wr-meta">
                                {op.rev ? `r${String(op.rev)}` : ""}
                                {op.tree_hash ? ` · tree ${String(op.tree_hash).slice(0, 10)}` : ""}
                                {op.reason ? ` · ${String(op.reason)}` : ""}
                              </span>
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  )}
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}
