"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from "react";
import { createPortal } from "react-dom";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  ActionBarPrimitive,
  AssistantRuntimeProvider,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  useExternalStoreRuntime,
  useAuiState,
  type AppendMessage,
  type ThreadMessageLike,
} from "@assistant-ui/react";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { springVars } from "@/lib/chat/spring";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

type QuotaInfo = {
  daily_limit: number;
  used_today: number;
  remaining_today: number;
  minute_limit?: number;
  model?: string;
};

type AssistantTurn = {
  id: string;
  role: "user" | "assistant";
  content: string;
  procedure_md?: string | null;
  goal_md?: string | null;
  preflight_ok?: boolean;
  preflight_error?: string | null;
  repaired?: boolean;
  model?: string;
  applied?: boolean;
  base_procedure_md?: string;
};

type DiffLine = {
  kind: "ctx" | "add" | "del";
  text: string;
};

const WIDTH_STORAGE_KEY = "kell:studio-ai-width";
const DEFAULT_WIDTH = 460;
const MIN_WIDTH = 340;
const MAX_WIDTH = 720;

const STARTER_SUGGESTIONS = [
  {
    title: "Draft a security review Way",
    subtitle: "5-step audit with model + sandbox + verify checks",
    prompt: "Draft a 5-step security & architecture review Way with clear inputs, outputs, and check assertions.",
  },
  {
    title: "Add a coding-agent Q&A step",
    subtitle: "Let a connected coding agent answer repo questions",
    prompt: "Add a coding-agent Q&A step (`- assignee: coding_agent`) that gathers repo architecture context before analysis.",
  },
  {
    title: "Tighten inputs & checks",
    subtitle: "Harden contracts, schemas, and `- check:` rules",
    prompt: "Tighten the inputs, outputs, and `- check:` assertions in my current procedure.md without changing its core goal.",
  },
];

function computeLineDiffSummary(before: string, after: string): { added: number; removed: number } {
  const a = before.split(/\r?\n/);
  const b = after.split(/\r?\n/);
  const aSet = new Map<string, number>();
  for (const line of a) aSet.set(line, (aSet.get(line) || 0) + 1);
  let matched = 0;
  for (const line of b) {
    const c = aSet.get(line) || 0;
    if (c > 0) {
      matched += 1;
      aSet.set(line, c - 1);
    }
  }
  return { added: Math.max(0, b.length - matched), removed: Math.max(0, a.length - matched) };
}

/** Compact LCS line diff capped for fast inline preview inside the drawer. */
function computeUnifiedPreview(before: string, after: string, maxLines = 140): DiffLine[] {
  const a = before.split(/\r?\n/);
  const b = after.split(/\r?\n/);
  if (a.length * b.length > 160_000) {
    const out: DiffLine[] = [];
    const lim = Math.min(maxLines, b.length);
    for (let i = 0; i < lim; i += 1) {
      out.push({ kind: "add", text: b[i] });
    }
    return out;
  }
  const m = a.length;
  const n = b.length;
  const dp: Uint16Array[] = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
  for (let i = m - 1; i >= 0; i -= 1) {
    for (let j = n - 1; j >= 0; j -= 1) {
      dp[i][j] = a[i] === b[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
    }
  }
  const raw: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < m && j < n) {
    if (a[i] === b[j]) {
      raw.push({ kind: "ctx", text: a[i] });
      i += 1;
      j += 1;
    } else if (dp[i + 1][j] >= dp[i][j + 1]) {
      raw.push({ kind: "del", text: a[i] });
      i += 1;
    } else {
      raw.push({ kind: "add", text: b[j] });
      j += 1;
    }
  }
  while (i < m) raw.push({ kind: "del", text: a[i++] });
  while (j < n) raw.push({ kind: "add", text: b[j++] });

  // Keep changed lines plus 1 context line on each side.
  const keep = new Uint8Array(raw.length);
  for (let k = 0; k < raw.length; k += 1) {
    if (raw[k].kind !== "ctx") {
      keep[k] = 1;
      if (k > 0) keep[k - 1] = 1;
      if (k + 1 < raw.length) keep[k + 1] = 1;
    }
  }
  const filtered: DiffLine[] = [];
  let skipping = false;
  for (let k = 0; k < raw.length && filtered.length < maxLines; k += 1) {
    if (keep[k]) {
      skipping = false;
      filtered.push(raw[k]);
    } else if (!skipping) {
      skipping = true;
      filtered.push({ kind: "ctx", text: "···" });
    }
  }
  return filtered;
}

type TurnContextValue = {
  turnsById: Map<string, AssistantTurn>;
  currentProcedureMd: string;
  onApplyTurn: (turnId: string, proc?: string | null, goal?: string | null) => void;
};

const TurnContext = createContext<TurnContextValue | null>(null);

function AssistantTextPart({ text }: { text: string }) {
  return (
    <div className="st-ai-md">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
    </div>
  );
}

function UserMessageRow() {
  return (
    <MessagePrimitive.Root className="st-ai-msg st-ai-msg-user">
      <div className="st-ai-bubble st-ai-bubble-user">
        <MessagePrimitive.Content />
      </div>
    </MessagePrimitive.Root>
  );
}

function AssistantMessageRow() {
  const messageId = useAuiState((s) => s.message.id);
  const ctx = useContext(TurnContext);
  const turn = ctx?.turnsById.get(messageId);
  const [diffOpen, setDiffOpen] = useState(false);

  const hasPatch = Boolean(turn?.procedure_md || turn?.goal_md);
  const diffSummary = useMemo(() => {
    if (!turn?.procedure_md) return null;
    const base = turn.base_procedure_md ?? ctx?.currentProcedureMd ?? "";
    return computeLineDiffSummary(base, turn.procedure_md);
  }, [turn, ctx?.currentProcedureMd]);

  const diffLines = useMemo(() => {
    if (!diffOpen || !turn?.procedure_md) return [];
    const base = turn.base_procedure_md ?? ctx?.currentProcedureMd ?? "";
    return computeUnifiedPreview(base, turn.procedure_md);
  }, [diffOpen, turn, ctx?.currentProcedureMd]);

  return (
    <MessagePrimitive.Root className="st-ai-msg st-ai-msg-assistant">
      <div className="st-ai-msg-meta">
        <span className="st-ai-role-label">Assistant</span>
        {turn?.repaired && <span className="st-ai-mini-badge" data-tone="info">Auto-repaired</span>}
        <ActionBarPrimitive.Root className="st-ai-actionbar" autohide="not-last">
          <ActionBarPrimitive.Copy className="st-ai-copy-btn" title="Copy reply">
            Copy
          </ActionBarPrimitive.Copy>
        </ActionBarPrimitive.Root>
      </div>

      <div className="st-ai-bubble st-ai-bubble-assistant">
        <MessagePrimitive.Content components={{ Text: AssistantTextPart }} />
      </div>

      {turn && hasPatch && (
        <div className="st-ai-patch">
          <div className="st-ai-patch-head">
            <div className="st-ai-patch-info">
              {turn.procedure_md && (
                <span className="st-ai-patch-file">
                  <code>procedure.md</code>
                  {diffSummary && (
                    <span className="st-ai-diff-counts">
                      <span className="st-ai-diff-add">+{diffSummary.added}</span>
                      <span className="st-ai-diff-del">-{diffSummary.removed}</span>
                    </span>
                  )}
                </span>
              )}
              {turn.goal_md && (
                <span className="st-ai-patch-file">
                  <code>goal.md</code>
                </span>
              )}
              <span
                className="st-ai-mini-badge"
                data-tone={turn.preflight_ok ? "ok" : "warn"}
              >
                {turn.preflight_ok ? "Preflight ✓" : "Preflight warning"}
              </span>
            </div>

            <div className="st-ai-patch-actions">
              {turn.procedure_md && (
                <button
                  type="button"
                  className="st-btn st-ai-sm-btn"
                  aria-expanded={diffOpen}
                  onClick={() => setDiffOpen((v) => !v)}
                >
                  {diffOpen ? "Hide diff" : "Preview diff"}
                </button>
              )}
              <button
                type="button"
                className={turn.applied ? "st-btn st-ai-sm-btn" : "st-btn-primary st-ai-sm-btn"}
                onClick={() => ctx?.onApplyTurn(turn.id, turn.procedure_md, turn.goal_md)}
              >
                {turn.applied ? "Applied ✓" : "Apply to editor"}
              </button>
            </div>
          </div>

          {turn.preflight_error && !turn.preflight_ok && (
            <div className="st-ai-preflight-err">{turn.preflight_error}</div>
          )}

          {diffOpen && diffLines.length > 0 && (
            <pre className="st-ai-diff-view" aria-label="Unified diff preview">
              {diffLines.map((line, idx) => (
                <div key={idx} className="st-ai-diff-line" data-kind={line.kind}>
                  <span className="st-ai-diff-gutter" aria-hidden="true">
                    {line.kind === "add" ? "+" : line.kind === "del" ? "−" : " "}
                  </span>
                  <span>{line.text || " "}</span>
                </div>
              ))}
            </pre>
          )}
        </div>
      )}
    </MessagePrimitive.Root>
  );
}

const convertTurnToMessage = (turn: AssistantTurn): ThreadMessageLike => ({
  id: turn.id,
  role: turn.role,
  content: [{ type: "text", text: turn.content }],
});

export default function StudioAssistantDrawer({
  open,
  onClose,
  procedureMd,
  goalMd,
  onApplyDocs,
  onUndoLastApply,
  canUndo,
}: {
  open: boolean;
  onClose: () => void;
  procedureMd: string;
  goalMd: string;
  onApplyDocs: (nextProcedureMd?: string | null, nextGoalMd?: string | null) => void;
  onUndoLastApply: () => void;
  canUndo: boolean;
}) {
  const [mounted, setMounted] = useState(open);
  const [shown, setShown] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [turns, setTurns] = useState<AssistantTurn[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [quota, setQuota] = useState<QuotaInfo | null>(null);

  const sheetRef = useRef<HTMLElement | null>(null);
  const widthRef = useRef<number>(DEFAULT_WIDTH);
  const procedureRef = useRef(procedureMd);
  const goalRef = useRef(goalMd);
  const turnsRef = useRef(turns);
  procedureRef.current = procedureMd;
  goalRef.current = goalMd;
  turnsRef.current = turns;

  const slide = useSlideHighlight();

  // Restore saved drawer width on mount.
  useEffect(() => {
    if (typeof window === "undefined") return;
    try {
      const saved = Number(window.localStorage.getItem(WIDTH_STORAGE_KEY));
      if (Number.isFinite(saved) && saved >= MIN_WIDTH && saved <= MAX_WIDTH) {
        widthRef.current = saved;
      }
    } catch { /* ignore */ }
  }, []);

  // iOS sheet enter/exit lifecycle (docs/ios_animation.md §4.4): two nested rAFs in, 340ms slide out.
  useEffect(() => {
    if (open) {
      setMounted(true);
      let raf1 = 0;
      let raf2 = 0;
      raf1 = requestAnimationFrame(() => {
        if (sheetRef.current) {
          sheetRef.current.style.setProperty("--st-ai-w", `${widthRef.current}px`);
        }
        raf2 = requestAnimationFrame(() => setShown(true));
      });
      return () => {
        cancelAnimationFrame(raf1);
        cancelAnimationFrame(raf2);
      };
    }
    setShown(false);
    const timer = window.setTimeout(() => setMounted(false), 360);
    return () => window.clearTimeout(timer);
  }, [open]);

  // Escape key closes drawer.
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  // Fetch live quota when opened.
  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    (async () => {
      try {
        const tok = await getAccessToken();
        if (!tok) return;
        const r = await fetch(`${MCP_ORIGIN}/v1/studio/assistant/quota`, {
          headers: { Authorization: `Bearer ${tok}` },
        });
        if (r.ok && !cancelled) {
          setQuota((await r.json()) as QuotaInfo);
        }
      } catch {
        // Quota badge is best-effort.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open]);

  const onNew = useCallback(async (message: AppendMessage) => {
    const prompt = message.content
      .filter((p): p is { type: "text"; text: string } => p.type === "text")
      .map((p) => p.text)
      .join("\n")
      .trim();
    if (!prompt) return;

    setError(null);
    setBusy(true);
    const userTurn: AssistantTurn = {
      id: `u-${Date.now()}`,
      role: "user",
      content: prompt,
    };
    const nextTurns = [...turnsRef.current, userTurn];
    setTurns(nextTurns);

    const snapshotProc = procedureRef.current;
    const snapshotGoal = goalRef.current;

    try {
      const tok = await getAccessToken();
      if (!tok) {
        throw new Error("Sign in to use the Studio AI Assistant.");
      }
      const apiMessages = nextTurns.slice(-6).map((t) => ({ role: t.role, content: t.content }));
      const resp = await fetch(`${MCP_ORIGIN}/v1/studio/assistant`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${tok}`,
        },
        body: JSON.stringify({
          messages: apiMessages,
          procedure_md: snapshotProc.slice(0, 24000),
          goal_md: snapshotGoal ? snapshotGoal.slice(0, 8000) : null,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        const detail = data?.detail;
        const msg =
          typeof detail === "string"
            ? detail
            : detail?.message || `Studio Assistant failed (${resp.status})`;
        throw new Error(msg);
      }
      if (data.quota) setQuota(data.quota as QuotaInfo);
      const assistantTurn: AssistantTurn = {
        id: `a-${Date.now()}`,
        role: "assistant",
        content: String(data.reply || "Ready to apply."),
        procedure_md: data.procedure_md || null,
        goal_md: data.goal_md || null,
        preflight_ok: Boolean(data.preflight_ok),
        preflight_error: data.preflight_error || null,
        repaired: Boolean(data.repaired),
        model: data.model || undefined,
        applied: false,
        base_procedure_md: snapshotProc,
      };
      setTurns((prev) => [...prev, assistantTurn]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to reach Studio Assistant");
    } finally {
      setBusy(false);
    }
  }, []);

  const runtime = useExternalStoreRuntime({
    isRunning: busy,
    messages: turns,
    convertMessage: convertTurnToMessage,
    onNew,
  });

  const handleApplyTurn = useCallback(
    (turnId: string, proc?: string | null, goal?: string | null) => {
      onApplyDocs(proc, goal);
      setTurns((prev) => prev.map((t) => (t.id === turnId ? { ...t, applied: true } : t)));
    },
    [onApplyDocs],
  );

  const turnsById = useMemo(() => {
    const map = new Map<string, AssistantTurn>();
    for (const t of turns) map.set(t.id, t);
    return map;
  }, [turns]);

  const turnCtxValue = useMemo<TurnContextValue>(
    () => ({
      turnsById,
      currentProcedureMd: procedureMd,
      onApplyTurn: handleApplyTurn,
    }),
    [turnsById, procedureMd, handleApplyTurn],
  );

  // Pointer-capture drag resize handle (docs/ios_animation.md §4.4 & §6.5).
  const onResizeStart = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || !sheetRef.current) return;
    e.preventDefault();
    const target = e.currentTarget;
    target.setPointerCapture(e.pointerId);
    setDragging(true);
    const startX = e.clientX;
    const startW = widthRef.current;
    let raf = 0;

    const onMove = (ev: PointerEvent) => {
      const next = Math.max(MIN_WIDTH, Math.min(MAX_WIDTH, Math.round(startW + (startX - ev.clientX))));
      widthRef.current = next;
      if (!raf) {
        raf = requestAnimationFrame(() => {
          raf = 0;
          sheetRef.current?.style.setProperty("--st-ai-w", `${widthRef.current}px`);
        });
      }
    };

    const onUp = () => {
      setDragging(false);
      if (raf) cancelAnimationFrame(raf);
      try {
        window.localStorage.setItem(WIDTH_STORAGE_KEY, String(widthRef.current));
      } catch { /* ignore */ }
      target.removeEventListener("pointermove", onMove);
      target.removeEventListener("pointerup", onUp);
      target.removeEventListener("pointercancel", onUp);
    };

    target.addEventListener("pointermove", onMove);
    target.addEventListener("pointerup", onUp);
    target.addEventListener("pointercancel", onUp);
  }, []);

  if (!mounted || typeof document === "undefined") return null;

  const exhausted = quota !== null && quota.remaining_today <= 0;
  const procLines = procedureMd ? procedureMd.split(/\r?\n/).length : 0;

  return createPortal(
    <aside
      ref={sheetRef}
      className="st-ai-sheet"
      style={springVars()}
      data-shown={shown || undefined}
      data-dragging={dragging || undefined}
      role="complementary"
      aria-label="Studio AI Procedure Assistant"
    >
      <div
        className="st-ai-resize"
        onPointerDown={onResizeStart}
        role="separator"
        aria-orientation="vertical"
        aria-label="Resize AI Assistant drawer"
        title="Drag to resize"
      />

      <div className="st-ai-grabber" aria-hidden="true" />

      <header className="st-ai-head">
        <div className="st-ai-head-title">
          <div className="st-ai-title-row">
            <span className="st-ai-spark" aria-hidden="true">✦</span>
            <h2 className="st-ai-title">Studio AI Assistant</h2>
            {quota && (
              <span className="st-ai-quota" data-exhausted={exhausted || undefined}>
                {quota.remaining_today}/{quota.daily_limit} left
              </span>
            )}
          </div>
          <div className="st-ai-context-row">
            <span className="st-ai-ctx-chip">
              <code>procedure.md</code> · {procLines} lines
            </span>
            {goalMd.trim().length > 0 && (
              <span className="st-ai-ctx-chip">
                <code>goal.md</code>
              </span>
            )}
          </div>
        </div>

        <div className="st-ai-head-actions">
          {canUndo && (
            <button type="button" className="st-btn st-ai-sm-btn" onClick={onUndoLastApply}>
              Undo
            </button>
          )}
          {turns.length > 0 && !busy && (
            <button
              type="button"
              className="st-btn st-ai-sm-btn"
              onClick={() => {
                setTurns([]);
                setError(null);
              }}
              title="Start a fresh assistant thread"
            >
              Clear
            </button>
          )}
          <button
            type="button"
            className="st-ai-close"
            onClick={onClose}
            aria-label="Close AI Assistant"
            title="Close (Esc)"
          >
            ×
          </button>
        </div>
      </header>

      <AssistantRuntimeProvider runtime={runtime}>
        <TurnContext.Provider value={turnCtxValue}>
          <ThreadPrimitive.Root className="st-ai-thread">
            <ThreadPrimitive.Viewport className="st-ai-viewport" data-lenis-prevent>
              <ThreadPrimitive.Empty>
                <div className="st-ai-empty">
                  <p className="st-ai-empty-lead">
                    Draft or refine your <code>procedure.md</code> with live compiler preflight and 1-click diff apply.
                  </p>
                  <div
                    className="st-ai-suggestions dg-slide"
                    ref={slide("button.st-ai-suggestion")}
                  >
                    {STARTER_SUGGESTIONS.map((s) => (
                      <ThreadPrimitive.Suggestion
                        key={s.title}
                        prompt={s.prompt}
                        method="replace"
                        autoSend
                        disabled={busy || exhausted}
                        className="st-ai-suggestion"
                      >
                        <span className="st-ai-sug-title">{s.title}</span>
                        <span className="st-ai-sug-sub">{s.subtitle}</span>
                      </ThreadPrimitive.Suggestion>
                    ))}
                  </div>
                </div>
              </ThreadPrimitive.Empty>

              <ThreadPrimitive.Messages
                components={{
                  UserMessage: UserMessageRow,
                  AssistantMessage: AssistantMessageRow,
                }}
              />

              {busy && (
                <div className="st-ai-thinking" role="status" aria-live="polite">
                  <span className="st-ai-dots" aria-hidden="true">
                    <i />
                    <i />
                    <i />
                  </span>
                  <span className="st-ai-thinking-label">Drafting &amp; checking preflight…</span>
                </div>
              )}

              <ThreadPrimitive.ScrollToBottom className="st-btn st-ai-scroll-btn">
                ↓ Latest
              </ThreadPrimitive.ScrollToBottom>
            </ThreadPrimitive.Viewport>

            {error && (
              <div className="st-ai-error" role="alert">
                {error}
              </div>
            )}

            <ComposerPrimitive.Root className="st-ai-composer">
              <ComposerPrimitive.Input
                className="st-ai-input"
                rows={1}
                disabled={busy || exhausted}
                placeholder={
                  exhausted
                    ? "Daily free limit reached — edit directly or return tomorrow"
                    : "Ask to draft, add a step, or tighten checks…"
                }
              />
              <ComposerPrimitive.Send
                className="st-btn-primary st-ai-send"
                disabled={busy || exhausted}
              >
                {busy ? "Working…" : "Send"}
              </ComposerPrimitive.Send>
            </ComposerPrimitive.Root>
          </ThreadPrimitive.Root>
        </TurnContext.Provider>
      </AssistantRuntimeProvider>
    </aside>,
    document.body,
  );
}
