"use client";

import { useEffect, useMemo, useState } from "react";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import {
  fetchRoomTrace,
  type RunSpan,
  type TraceResponse,
  type TrialDocument,
  type TrialField,
  type TrialStep,
  type WorkspaceBlobRef,
} from "@/lib/trials";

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
        .map(([, f]) => {
          const claimed = unwrapClaimPreview(f.value);
          if (claimed !== null) return claimed;
          return typeof f.value === "string" ? f.value.trim() : JSON.stringify(f.value, null, 2);
        })
        .find((s) => s && s.length > 0);
    if (firstText) {
      trace.rawFallback = firstText.slice(0, 4000);
    }
  }
  return trace;
}

function unwrapClaimPreview(val: unknown): string | null {
  if (val && typeof val === "object" && !Array.isArray(val)) {
    const o = val as Record<string, unknown>;
    if (typeof o.$bb_claim === "string") {
      const sz = typeof o.bytes === "number" ? ` (${Math.round(o.bytes / 1024)} KB artifact)` : "";
      const prev = typeof o.preview === "string" ? o.preview.trim() : "";
      return prev ? `${prev}${sz}` : `Stored artifact ${o.$bb_claim.slice(0, 24)}${sz}`;
    }
  }
  return null;
}

function formatCompactValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  const claimed = unwrapClaimPreview(val);
  if (claimed !== null) return claimed.length > 220 ? `${claimed.slice(0, 220)}…` : claimed;
  if (typeof val === "string") return val.length > 220 ? `${val.slice(0, 220)}…` : val;
  const s = JSON.stringify(val);
  return s.length > 220 ? `${s.slice(0, 220)}…` : s;
}

function formatDurMs(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return "0ms";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(ms < 10_000 ? 2 : 1)}s`;
  const m = Math.floor(ms / 60_000);
  const s = Math.round((ms % 60_000) / 1000);
  return `${m}m ${s}s`;
}

/** Map a wall-clock timestamp onto a compressed [0, 100]% axis that splices out idle gaps. */
function mapElasticPct(
  ts: number,
  traceStart: number,
  activeTotal: number,
  idleGaps: Array<{ start_ms: number; end_ms: number; duration_ms: number }>,
): number {
  if (activeTotal <= 0) return 0;
  let removed = 0;
  for (const g of idleGaps) {
    if (ts >= g.end_ms) {
      removed += g.duration_ms;
    } else if (ts > g.start_ms) {
      removed += ts - g.start_ms;
    }
  }
  const effective = Math.max(0, ts - traceStart - removed);
  return Math.min(100, Math.max(0, (effective / activeTotal) * 100));
}

function TraceWaterfallPanel({
  trace,
  onSelectStepCoord,
}: {
  trace: TraceResponse;
  onSelectStepCoord?: (coord: string) => void;
}) {
  const [selectedSpanId, setSelectedSpanId] = useState<string | null>(null);
  const slide = useSlideHighlight();
  const { rollup, spans } = trace;
  const criticalSet = useMemo(() => new Set(rollup.critical_span_ids || []), [rollup.critical_span_ids]);
  const idleGaps = rollup.idle_gaps || [];
  const totalIdleRemoved = idleGaps.reduce((acc, g) => acc + g.duration_ms, 0);
  const compressedTotalMs = Math.max(1, rollup.wall_duration_ms - totalIdleRemoved);
  const selectedSpan: RunSpan | undefined = spans.find((s) => s.span_id === selectedSpanId);

  return (
    <div className="dg-wf" aria-label="Execution timeline waterfall">
      <div className="dg-wf-meta">
        <strong>OTel Waterfall</strong>
        <span className="dg-wf-pill">{rollup.span_count} span{rollup.span_count === 1 ? "" : "s"}</span>
        <span className="dg-wf-pill">Active {formatDurMs(rollup.active_compute_ms)}</span>
        <span className="dg-wf-pill" data-tone="critical">Critical {formatDurMs(rollup.critical_path_ms)}</span>
        {rollup.total_cost_inr > 0 && (
          <span className="dg-wf-pill">₹{rollup.total_cost_inr.toFixed(2)}</span>
        )}
        {(rollup.total_input_tokens + rollup.total_output_tokens) > 0 && (
          <span className="dg-wf-pill">
            {(rollup.total_input_tokens + rollup.total_output_tokens).toLocaleString()} tok
          </span>
        )}
        {rollup.total_fuel_consumed > 0 && (
          <span className="dg-wf-pill">
            {rollup.total_fuel_consumed.toLocaleString()} fuel
          </span>
        )}
        {idleGaps.length > 0 && (
          <span className="dg-wf-pill">
            ⏸ {idleGaps.length} idle gap{idleGaps.length === 1 ? "" : "s"} spliced ({formatDurMs(totalIdleRemoved)})
          </span>
        )}
      </div>

      <div ref={slide("button.dg-wf-row")} className="dg-wf-rows dg-slide">
        {spans.map((sp) => {
          const leftPct = mapElasticPct(sp.start_ms, rollup.trace_start_ms, compressedTotalMs, idleGaps);
          const rightPct = mapElasticPct(sp.end_ms, rollup.trace_start_ms, compressedTotalMs, idleGaps);
          const widthPct = Math.max(1.5, rightPct - leftPct);
          const isCritical = criticalSet.has(sp.span_id);
          const statusKind = sp.status?.kind || "ok";
          const isSelected = sp.span_id === selectedSpanId;

          return (
            <button
              key={sp.span_id}
              type="button"
              className="dg-wf-row"
              data-critical={isCritical ? "true" : undefined}
              data-status={statusKind}
              data-active={isSelected ? "true" : undefined}
              onClick={() => setSelectedSpanId(isSelected ? null : sp.span_id)}
            >
              <span
                className="dg-wf-name"
                title={`${sp.name} (${sp.executor}${sp.harness ? `/${sp.harness}` : ""})`}
              >
                {sp.step_coord ? `[${sp.step_coord}] ` : ""}
                {sp.name}
                {sp.security?.redacted ? " 🔒" : ""}
              </span>
              <span className="dg-wf-track">
                <span
                  className="dg-wf-bar"
                  data-critical={isCritical ? "true" : undefined}
                  data-status={statusKind}
                  style={{ left: `${leftPct}%`, width: `${widthPct}%` }}
                />
              </span>
              <span className="dg-wf-dur">{formatDurMs(sp.end_ms - sp.start_ms)}</span>
            </button>
          );
        })}
      </div>

      {selectedSpan && (
        <div className="dg-wf-detail">
          {onSelectStepCoord && selectedSpan.step_coord && (
            <div style={{ display: "flex", justifyContent: "flex-end", marginBottom: 8 }}>
              <button
                type="button"
                className="dg-way-swap"
                onClick={() => onSelectStepCoord(selectedSpan.step_coord!)}
              >
                Open Step {selectedSpan.step_coord} commit →
              </button>
            </div>
          )}
          <pre style={{ margin: 0, overflowX: "auto" }}>
            {JSON.stringify(
              {
                span_id: selectedSpan.span_id,
                parent_span_id: selectedSpan.parent_span_id,
                executor: selectedSpan.executor,
                harness: selectedSpan.harness,
                operation: selectedSpan.operation,
                status: selectedSpan.status,
                usage: selectedSpan.usage,
                security: selectedSpan.security,
                attrs: selectedSpan.attrs,
              },
              null,
              2,
            )}
          </pre>
        </div>
      )}
    </div>
  );
}

/**
 * Chrome DevTools-style Two-Level Zoom for Workspace:
 * - Level 1: High-level Procedure DAG (step coord, title, status, quick telemetry pills) + Slice 27 OTel Waterfall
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
  roomId,
  focusCoord,
  onSelectStepCoord,
}: {
  board: TrialDocument;
  commitSteps: Array<{ coord: string; label: string; status: string }>;
  rawFields: Record<string, TrialField>;
  wsTree: Record<string, WorkspaceBlobRef>;
  fallbackSteps: StepTraceFallbackStep[];
  fallbackOutputs: StepTraceFallbackOutput[];
  roomId?: string;
  focusCoord?: string | null;
  onSelectStepCoord?: (coord: string) => void;
}) {
  const [expanded, setExpanded] = useState<Record<string, boolean>>({});
  const [copiedCoord, setCopiedCoord] = useState<string | null>(null);
  const [traceData, setTraceData] = useState<TraceResponse | null>(null);
  const [showWaterfall, setShowWaterfall] = useState(true);

  useEffect(() => {
    if (!roomId) return;
    let cancelled = false;
    void fetchRoomTrace(roomId, true).then((res) => {
      if (!cancelled && res.kind === "ok" && res.data.spans.length > 0) {
        setTraceData(res.data);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [roomId, board.revision]);

  // Scope steps & OTel spans to the selected commit's step when `focusCoord` is set
  // so every commit tab shows ONLY its own execution trace instead of duplicating the whole run.
  const visibleSteps = useMemo(() => {
    if (!focusCoord) return commitSteps;
    const match = commitSteps.filter((s) => String(s.coord) === String(focusCoord));
    return match.length > 0 ? match : commitSteps;
  }, [commitSteps, focusCoord]);

  const scopedTrace = useMemo<TraceResponse | null>(() => {
    if (!traceData) return null;
    if (!focusCoord) return traceData;
    const directIds = new Set(
      traceData.spans
        .filter((sp) => sp.step_coord && String(sp.step_coord) === String(focusCoord))
        .map((sp) => sp.span_id),
    );
    const filtered = traceData.spans.filter(
      (sp) =>
        (sp.step_coord && String(sp.step_coord) === String(focusCoord)) ||
        (sp.parent_span_id && directIds.has(sp.parent_span_id)),
    );
    if (filtered.length === 0) return null;
    const startMs = Math.min(...filtered.map((s) => s.start_ms));
    const endMs = Math.max(...filtered.map((s) => s.end_ms));
    return {
      ...traceData,
      spans: filtered,
      rollup: {
        ...traceData.rollup,
        span_count: filtered.length,
        trace_start_ms: startMs,
        trace_end_ms: endMs,
        wall_duration_ms: Math.max(0, endMs - startMs),
        active_compute_ms: filtered.reduce((acc, s) => acc + Math.max(0, s.end_ms - s.start_ms), 0),
        total_cost_inr: filtered.reduce((acc, s) => acc + (s.usage?.cost_inr || 0), 0),
        total_input_tokens: filtered.reduce((acc, s) => acc + (s.usage?.input_tokens || 0), 0),
        total_output_tokens: filtered.reduce((acc, s) => acc + (s.usage?.output_tokens || 0), 0),
        total_fuel_consumed: filtered.reduce((acc, s) => acc + (s.usage?.fuel_consumed || 0), 0),
        idle_gaps: [],
      },
    };
  }, [traceData, focusCoord]);

  const stepMetaByCoord = useMemo(() => {
    const map = new Map<string, TrialStep>();
    for (const s of board.steps || []) {
      map.set(s.coord, s);
    }
    return map;
  }, [board.steps]);

  const anyExpanded = visibleSteps.some((s) => expanded[s.coord]);

  function toggleOne(coord: string) {
    setExpanded((prev) => ({ ...prev, [coord]: !prev[coord] }));
  }

  function toggleAll() {
    if (anyExpanded) {
      setExpanded({});
    } else {
      const next: Record<string, boolean> = {};
      for (const s of visibleSteps) next[s.coord] = true;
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

  const singleStepMode = Boolean(focusCoord && visibleSteps.length === 1);

  return (
    <section className="dg-way-ws-block" aria-label="Step execution trace and telemetry">
      <div className="dg-trace-head">
        <div>
          <h3 style={{ margin: 0 }}>
            {singleStepMode ? `Step ${focusCoord} telemetry & trace` : "Run telemetry & waterfall"}
          </h3>
          <p className="wr-meta" style={{ margin: "2px 0 0" }}>
            {singleStepMode
              ? "Dataflow reads/writes, OTel spans, sandbox output, and file commits for this step."
              : "End-to-end OTel timeline across all steps and child rooms. Click any bar to inspect."}
          </p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          {scopedTrace && (
            <button type="button" className="dg-way-swap" onClick={() => setShowWaterfall((v) => !v)}>
              {showWaterfall ? "Hide waterfall" : "Show waterfall"}
            </button>
          )}
          {!singleStepMode && (
            <button type="button" className="dg-way-swap" onClick={toggleAll}>
              {anyExpanded ? "Collapse all traces" : "Expand all traces"}
            </button>
          )}
        </div>
      </div>

      {scopedTrace && showWaterfall && (
        <TraceWaterfallPanel
          trace={scopedTrace}
          onSelectStepCoord={!singleStepMode ? onSelectStepCoord : undefined}
        />
      )}

      {(singleStepMode || !scopedTrace) && (
      <ol className="dg-way-dag dg-trace-list">
        {visibleSteps.map((s) => {
          const isOpen = singleStepMode ? expanded[s.coord] !== false : !!expanded[s.coord];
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
      )}
    </section>
  );
}
