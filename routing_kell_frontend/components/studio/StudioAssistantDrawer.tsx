"use client";

import { useEffect, useState } from "react";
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
};

const STARTER_CHIPS = [
  "Draft a 5-step security & architecture review Way",
  "Add a coding-agent Q&A step (`- assignee: coding_agent`)",
  "Tighten inputs, outputs, and `- check:` assertions",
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
  const [turns, setTurns] = useState<AssistantTurn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [quota, setQuota] = useState<QuotaInfo | null>(null);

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
        // Quota badge is best-effort
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open]);

  if (!open) return null;

  async function sendPrompt(textOverride?: string) {
    const prompt = (textOverride ?? input).trim();
    if (!prompt || busy) return;
    setError(null);
    setBusy(true);
    const userTurn: AssistantTurn = {
      id: `u-${Date.now()}`,
      role: "user",
      content: prompt,
    };
    const nextTurns = [...turns, userTurn];
    setTurns(nextTurns);
    if (!textOverride) setInput("");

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
          procedure_md: procedureMd.slice(0, 24000),
          goal_md: goalMd ? goalMd.slice(0, 8000) : null,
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
      };
      setTurns((prev) => [...prev, assistantTurn]);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to reach Studio Assistant");
    } finally {
      setBusy(false);
    }
  }

  function applyTurn(turnId: string, proc?: string | null, goal?: string | null) {
    onApplyDocs(proc, goal);
    setTurns((prev) => prev.map((t) => (t.id === turnId ? { ...t, applied: true } : t)));
  }

  const exhausted = quota !== null && quota.remaining_today <= 0;

  return (
    <section
      aria-label="Studio AI Procedure Assistant"
      style={{
        marginBottom: 14,
        padding: "14px 16px",
        borderRadius: 16,
        background: "var(--surface)",
        boxShadow: "var(--shadow-card)",
        border: 0,
        display: "grid",
        gap: 10,
      }}
    >
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <b style={{ fontSize: 14 }}>Studio AI Assistant</b>
          <span style={{ fontSize: 12, color: "var(--text-2)" }}>
            Draft &amp; edit <code>procedure.md</code> with live compiler preflight
          </span>
          {quota && (
            <span
              style={{
                fontSize: 11.5,
                padding: "2px 9px",
                borderRadius: 999,
                background: exhausted ? "rgba(185,28,28,0.10)" : "var(--soft)",
                color: exhausted ? "#b91c1c" : "var(--ink)",
                fontWeight: 500,
              }}
            >
              {quota.remaining_today}/{quota.daily_limit} free edits left today
            </span>
          )}
        </div>
        <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
          {canUndo && (
            <button type="button" className="st-btn" onClick={onUndoLastApply}>
              Undo last apply
            </button>
          )}
          <button type="button" className="st-btn" onClick={onClose}>
            Close
          </button>
        </div>
      </div>

      {turns.length === 0 && (
        <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
          {STARTER_CHIPS.map((chip) => (
            <button
              key={chip}
              type="button"
              className="st-btn"
              disabled={busy || exhausted}
              onClick={() => void sendPrompt(chip)}
              style={{ fontSize: 12 }}
            >
              {chip}
            </button>
          ))}
        </div>
      )}

      {turns.length > 0 && (
        <div style={{ display: "grid", gap: 8, maxHeight: 280, overflowY: "auto", paddingRight: 4 }}>
          {turns.map((t) => {
            const diff = t.procedure_md ? computeLineDiffSummary(procedureMd, t.procedure_md) : null;
            return (
              <div
                key={t.id}
                style={{
                  padding: "10px 12px",
                  borderRadius: 12,
                  background: t.role === "user" ? "var(--paper)" : "rgba(25, 58, 112, 0.05)",
                  fontSize: 13,
                  display: "grid",
                  gap: 6,
                }}
              >
                <div style={{ fontSize: 11, color: "var(--grey)", fontWeight: 600, textTransform: "uppercase" }}>
                  {t.role === "user" ? "You" : `Assistant${t.repaired ? " · auto-repaired" : ""}`}
                </div>
                <div style={{ whiteSpace: "pre-wrap", lineHeight: 1.45 }}>{t.content}</div>
                {(t.procedure_md || t.goal_md) && (
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap", marginTop: 2 }}>
                    {diff && (
                      <span style={{ fontSize: 12, color: "var(--text-2)" }}>
                        <code>procedure.md</code> (+{diff.added} / -{diff.removed} lines)
                      </span>
                    )}
                    <span
                      style={{
                        fontSize: 11.5,
                        padding: "2px 8px",
                        borderRadius: 999,
                        background: t.preflight_ok ? "rgba(22,163,74,0.12)" : "rgba(185,28,28,0.10)",
                        color: t.preflight_ok ? "#15803d" : "#b91c1c",
                      }}
                    >
                      {t.preflight_ok ? "Preflight ✓" : "Preflight warning"}
                    </span>
                    <button
                      type="button"
                      className={t.applied ? "st-btn" : "st-btn st-btn-primary"}
                      onClick={() => applyTurn(t.id, t.procedure_md, t.goal_md)}
                      style={{ padding: "4px 12px", fontSize: 12 }}
                    >
                      {t.applied ? "Applied ✓" : "Apply to editor"}
                    </button>
                  </div>
                )}
                {t.preflight_error && !t.preflight_ok && (
                  <div style={{ fontSize: 11.5, color: "#b91c1c" }}>{t.preflight_error}</div>
                )}
              </div>
            );
          })}
        </div>
      )}

      {error && (
        <div role="alert" style={{ fontSize: 12.5, color: "#b91c1c", padding: "6px 10px", borderRadius: 10, background: "rgba(185,28,28,0.08)" }}>
          {error}
        </div>
      )}

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void sendPrompt();
        }}
        style={{ display: "flex", gap: 8, alignItems: "center" }}
      >
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          disabled={busy || exhausted}
          placeholder={
            exhausted
              ? "Daily free limit reached — edit directly or return tomorrow"
              : "Describe the Way to build or edit (e.g. 'add a coding-agent step for repo scope')…"
          }
          style={{
            flex: 1,
            padding: "9px 14px",
            borderRadius: 999,
            border: 0,
            background: "var(--paper)",
            color: "var(--ink)",
            fontSize: 13.5,
            boxShadow: "inset 0 1px 2px rgba(23,23,23,0.08)",
          }}
        />
        <button
          type="submit"
          className="st-btn st-btn-primary"
          disabled={busy || exhausted || !input.trim()}
          style={{ minWidth: 96 }}
        >
          {busy ? "Thinking…" : "Send"}
        </button>
      </form>
    </section>
  );
}
