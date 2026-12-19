"use client";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  cleanInputs, pricingLabel, runnable, STATUS_LABEL, type MatchStepsResponse, type RefineMode, type RefineResult,
  type Run, type StepIn, type StepInput, type StepMatch, type Submission, type SubmissionRow, type SubmissionsApi,
  type Suggestion,
} from "@/lib/submissions-api";
import type { WayDataClass, WayDraft, WayVisibility } from "@/lib/studio-markdown";
import LocatorField from "./LocatorField";
import "./submit.css";

// The step-swap animation only exists in a browser; useLayoutEffect warns during the server render, so the server takes useEffect.
const useIsoLayoutEffect = typeof window !== "undefined" ? useLayoutEffect : useEffect;

/**
 * Submit a Way (docs/goal_submission.md): the goal, then its steps in order, each done by a person or automated. The mode it is filed
 * under (Fully Human, Human+AI, Fully AI) is worked out from the steps and shown, never asked. After submitting, each step shows its
 * review; a rejected one shows why and can be fixed on its own. An approved Way can be run from here, pausing at the steps a person does.
 * One component for the website's /submit page and the rooms' panel (the desktop app's Rooms pane is the same page).
 */
type View = { kind: "new" } | { kind: "list" } | { kind: "one"; id: string };

/** A step in the form, with a key of its own so React can move the card itself when ↑/↓ swap two steps (and animate it). The key is
 *  local: cleanStep drops it before anything is sent. */
type DraftStep = StepIn & { id: string };

let seq = 0;
const newStepId = () => `step-${Date.now().toString(36)}-${++seq}`;
const blank = (kind: StepIn["kind"] = "automated"): DraftStep => ({ id: newStepId(), kind, title: "", description: "", prompt: "", locator: "" });
const DRAFT_KEY = "kell:submit-draft";

export default function SubmitWay({
  api,
  compact = false,
  initial,
  initialView,
  draft,
  rawMarkdown,
  onDraftChange,
  onSubmitted,
  onBack,
  onRunInRoom,
  hideTabs = false,
}: {
  api: SubmissionsApi;
  compact?: boolean;
  initial?: string;
  initialView?: "new" | "list";
  draft?: WayDraft;
  rawMarkdown?: string;
  onDraftChange?: (next: WayDraft) => void;
  onSubmitted?: (id: string) => void;
  onBack?: () => void;
  onRunInRoom?: (id: string) => Promise<void> | void;
  hideTabs?: boolean;
}) {
  const [view, setView] = useState<View>(
    initial ? { kind: "one", id: initial } : initialView === "list" ? { kind: "list" } : { kind: "new" },
  );
  return (
    <div className="sw" data-compact={compact || undefined}>
      {!hideTabs && (
        <nav className="sw-tabs" aria-label="Submissions">
          <button type="button" aria-pressed={view.kind === "new"} onClick={() => setView({ kind: "new" })}>New Way</button>
          <button type="button" aria-pressed={view.kind === "list" || view.kind === "one"} onClick={() => setView({ kind: "list" })}>My submissions</button>
        </nav>
      )}
      {view.kind === "new" && (
        <NewWay
          api={api}
          draft={draft}
          rawMarkdown={rawMarkdown}
          onDraftChange={onDraftChange}
          onDone={(id) => {
            if (onSubmitted) onSubmitted(id);
            else setView({ kind: "one", id });
          }}
        />
      )}
      {view.kind === "list" && <Mine api={api} onOpen={(id) => setView({ kind: "one", id })} />}
      {view.kind === "one" && (
        <One
          api={api}
          id={view.id}
          onOpen={(id) => setView({ kind: "one", id })}
          onBack={onBack ?? (hideTabs ? () => setView({ kind: "list" }) : undefined)}
          onRunInRoom={onRunInRoom}
        />
      )}
    </div>
  );
}

// ------------------------------------------------------------------------------------------------------------ the form

/** The rewrite as a person reads it: the goal, the description and every step, with the actions the caller supplies.
 *  Shared by the new-Way form and by a submitted Way being rewritten, so the two always look the same. */
function ProposalCard({ p, children }: { p: RefineResult; children: ReactNode }) {
  return (
    <div className="sw-proposal" role="region" aria-label={`Proposed ${p.mode_label} Way`}>
      <p className="sw-proposal-kicker">{p.mode_label}: {p.mode_note}</p>
      <p className="sw-proposal-goal">{p.goal}</p>
      {p.description && <p className="sw-dim">{p.description}</p>}
      <ol className="sw-proposal-steps">
        {p.steps.map((s, i) => (
          <li key={i}>
            <b>{s.title || `Step ${i + 1}`}</b>
            <span className="sw-proposal-who">{s.kind === "human" ? "a person" : "automated"}</span>
            <span>{s.kind === "human" ? s.description : s.prompt || (typeof s.locator === "string" ? s.locator : s.locator?.value)}</span>
          </li>
        ))}
      </ol>
      <div className="sw-row">{children}</div>
      <p className="sw-dim">Submitting sends the goal and every step together, exactly as reviewed here.</p>
    </div>
  );
}

/** The rewrite as its own page: the Way as it stands, what should change, the mode, and the proposal. Opened from the
 *  three buttons at the end of the form and from a submission's view, so both take the same screen. */
function RefinePage({ api, draft, startMode, onBack, children }: {
  api: SubmissionsApi;
  draft: { goal: string; description?: string; steps: StepIn[] };
  startMode: RefineMode;
  onBack: () => void;
  children: (p: RefineResult) => ReactNode;
}) {
  const [mode, setMode] = useState<RefineMode>(startMode);
  const [note, setNote] = useState("");
  const [proposal, setProposal] = useState<RefineResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const ready = !!draft.goal.trim() && draft.steps.length > 0;
  const run = async () => {
    setError(""); setBusy(true);
    try { setProposal(await api.refine(draft, mode, note)); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };
  const MODES: { id: RefineMode; label: string; hint: string }[] = [
    { id: "improve", label: "Improve", hint: "The same job, said precisely: a goal that names the outcome, steps that each do one thing." },
    { id: "specialize", label: "Specialize", hint: "Narrower: one concrete case (a repository, language, format or audience), named in the goal." },
    { id: "abstract", label: "Abstract", hint: "Broader: the family of jobs this Way belongs to, with the case details taken out." },
  ];
  return (
    <div className="sw-refine-page">
      <div className="sw-refine-top">
        <button type="button" className="btn-line sw-btn" onClick={onBack}>← Back</button>
        <h3 className="sw-refine-title">Rewrite this Way</h3>
      </div>
      <div className="sw-draft">
        <b>{draft.goal || "(no goal yet)"}</b>
        {draft.description && <p className="sw-dim">{draft.description}</p>}
        <ol>
          {draft.steps.map((s, i) => (
            <li key={i}><b>{s.title || `Step ${i + 1}`}</b>{" "}
              <span className="sw-dim">{s.kind === "human" ? "a person" : "automated"}</span></li>
          ))}
        </ol>
      </div>
      <label className="sw-field">
        <span>What should change? <em>(optional)</em></span>
        <textarea rows={3} value={note} onChange={(e) => setNote(e.target.value)} maxLength={300}
          placeholder="e.g. make it about Python repos, or split the first step" />
      </label>
      <span className="sw-seg" role="radiogroup" aria-label="How to rewrite it">
        {MODES.map((m) => (
          <button key={m.id} type="button" role="radio" aria-checked={mode === m.id} title={m.hint}
            onClick={() => setMode(m.id)}>{m.label}</button>
        ))}
      </span>
      <div className="sw-row">
        <button type="button" className="btn-ink sw-btn" disabled={busy || !ready} data-busy={busy || undefined}
          onClick={() => void run()}>
          <span>{busy ? "Rewriting…" : proposal ? "Rewrite again" : "Rewrite"}</span>
        </button>
      </div>
      {!ready && <p className="sw-dim">Write the goal and at least one step first.</p>}
      {error && <p className="sw-error" role="alert">{error}</p>}
      {proposal && <ProposalCard p={proposal}>{children(proposal)}</ProposalCard>}
    </div>
  );
}

function stripStepIds(list: DraftStep[]): StepIn[] {
  return list.map(({ id: _id, ...rest }) => rest);
}

function NewWay({
  api,
  onDone,
  draft,
  rawMarkdown,
  onDraftChange,
}: {
  api: SubmissionsApi;
  onDone: (id: string) => void;
  draft?: WayDraft;
  rawMarkdown?: string;
  onDraftChange?: (next: WayDraft) => void;
}) {
  const controlled = draft !== undefined && onDraftChange !== undefined;
  const [localGoal, setLocalGoal] = useState("");
  const [localDescription, setLocalDescription] = useState("");
  const [localSteps, setLocalSteps] = useState<DraftStep[]>(() => [blank("human"), blank()]);
  const controlledIdsRef = useRef<string[]>([]);

  const goal = controlled ? draft.goal : localGoal;
  const description = controlled ? draft.description : localDescription;

  // Keep stable React keys when controlled so typing in Markdown or the form never remounts inputs.
  const steps: DraftStep[] = controlled
    ? draft.steps.map((s, idx) => {
        if (!controlledIdsRef.current[idx]) controlledIdsRef.current[idx] = newStepId();
        return { ...s, id: controlledIdsRef.current[idx] };
      })
    : localSteps;
  if (controlled && controlledIdsRef.current.length > draft.steps.length) {
    controlledIdsRef.current = controlledIdsRef.current.slice(0, draft.steps.length);
  }

  const setGoal = (next: string) => {
    if (controlled) onDraftChange({ ...draft, goal: next });
    else setLocalGoal(next);
  };
  const setDescription = (next: string) => {
    if (controlled) onDraftChange({ ...draft, description: next });
    else setLocalDescription(next);
  };
  const patchDraft = (patch: Partial<WayDraft>) => {
    if (controlled) onDraftChange({ ...draft, ...patch });
  };
  const setSteps = (updater: DraftStep[] | ((all: DraftStep[]) => DraftStep[])) => {
    if (controlled) {
      const next = typeof updater === "function" ? updater(steps) : updater;
      controlledIdsRef.current = next.map((s) => s.id);
      onDraftChange({ ...draft, steps: stripStepIds(next) });
    } else {
      setLocalSteps(updater);
    }
  };

  const [mode, setMode] = useState("");
  const [error, setError] = useState("");
  const [sending, setSending] = useState(false);
  const [libraryMatches, setLibraryMatches] = useState<MatchStepsResponse | null>(null);
  const [matchingLibrary, setMatchingLibrary] = useState(false);
  const [dismissedMatches, setDismissedMatches] = useState<Record<string, boolean>>({});
  // Default in /studio: keep the person's submitted step; suggestions stay collapsed until explicitly opened.
  const [expandedMatches, setExpandedMatches] = useState<Record<string, boolean>>({});
  const [reusedUndo, setReusedUndo] = useState<Record<string, StepIn>>({});
  const [wholeDismissed, setWholeDismissed] = useState(false);
  const [acceptedWholeGoal, setAcceptedWholeGoal] = useState<{
    mode: "goal" | "parent";
    title: string;
    prevGoal: string;
    prevSpecializes?: string;
  } | null>(null);
  // Improve / specialize / abstract open their own page (RefinePage): the person adds what should change there, runs the
  // rewrite, and brings the result back here (or submits it straight from that page).
  const [refineMode, setRefineMode] = useState<RefineMode | null>(null);
  const listRef = useRef<HTMLOListElement>(null);
  // The tops of the cards just before a ↑/↓ swap, by step id. After the render moves the cards, the layout effect plays each one from its
  // old place to its new one (a FLIP), so the two steps visibly trade places instead of the text changing in place.
  const pendingFlip = useRef<Map<string, number> | null>(null);

  // a draft survives a reload (this device only) when uncontrolled
  useEffect(() => {
    if (controlled) return;
    try {
      const d = JSON.parse(window.localStorage.getItem(DRAFT_KEY) || "null");
      if (d && typeof d.goal === "string" && Array.isArray(d.steps) && d.steps.length) {
        setLocalGoal(d.goal); setLocalDescription(d.description || "");
        setLocalSteps((d.steps as StepIn[]).map((s) => ({ ...s, id: newStepId() })));
      }
    } catch { /* storage blocked */ }
  }, [controlled]);
  useEffect(() => {
    if (controlled) return;
    try { window.localStorage.setItem(DRAFT_KEY, JSON.stringify({ goal: localGoal, description: localDescription, steps: localSteps })); } catch { /* storage blocked */ }
  }, [controlled, localGoal, localDescription, localSteps]);

  // Slice 33 P0-3: Compute mode locally (0 RPCs instead of POST /submissions/preview every 500ms).
  const usable = steps.filter((s) => (s.kind === "human" ? s.description?.trim() : s.prompt?.trim() || String(s.locator || "").trim()));
  useEffect(() => {
    if (!goal.trim() || !usable.length) { setMode(""); return; }
    const hasHuman = usable.some((s) => s.kind === "human");
    const hasAuto = usable.some((s) => s.kind !== "human");
    if (hasHuman && hasAuto) setMode("Human + AI Way — runs automated steps and pauses for human input.");
    else if (hasHuman) setMode("Human-guided Way — steps are carried out by a person.");
    else setMode("Fully automated Way — every step runs end-to-end without manual pauses.");
  }, [goal, usable.length, JSON.stringify(usable.map((s) => s.kind))]); // eslint-disable-line react-hooks/exhaustive-deps

  const put = (i: number, s: StepIn) => setSteps((all) => all.map((x, j) => (j === i ? { ...s, id: x.id } : x)));

  // Slice 23 ("Mathlib for Ways"): debounced, non-blocking upload-time library check.
  const matchSignature = useMemo(
    () =>
      JSON.stringify({
        goal: goal.trim(),
        steps: steps.map((s, idx) => ({
          c: s.coord || String(idx + 1),
          k: s.kind,
          t: (s.title || "").trim(),
          l: typeof s.locator === "string" ? s.locator : s.locator?.value || "",
        })),
      }),
    [goal, steps],
  );

  useEffect(() => {
    const hasAutomatedTitle = steps.some((s) => s.kind !== "human" && (s.title || "").trim().length >= 4);
    if (!hasAutomatedTitle) {
      setLibraryMatches(null);
      return;
    }
    let cancelled = false;
    const timer = window.setTimeout(() => {
      setMatchingLibrary(true);
      void api
        .matchSteps({ title: goal.trim(), description: description.trim(), steps })
        .then((res) => {
          if (cancelled) return;
          setLibraryMatches(res);
          // Slice 29: log public `shown` telemetry (position + exploration_slot) for Thompson Sampling + IPS.
          if (api.recordReuseEvent && res?.step_matches) {
            Object.values(res.step_matches).forEach((matches) => {
              const top = matches?.[0];
              if (!top?.procedure_row_id) return;
              void api
                .recordReuseEvent({
                  event_kind: "shown",
                  recommended_id: top.procedure_row_id,
                  creator_user_id: top.creator_user_id || undefined,
                  reason_tag: top.confidence || "step_reuse",
                  position: typeof top.position === "number" ? top.position : 0,
                  exploration_slot: Boolean(top.exploration_slot),
                })
                .catch(() => {});
            });
          }
        })
        .catch(() => {
          // Non-blocking: never interfere with publishing if library search is unavailable.
        })
        .finally(() => {
          if (!cancelled) setMatchingLibrary(false);
        });
    }, 1500);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [matchSignature]);

  const applyLibraryReuse = (stepIndex: number, stepId: string, match: StepMatch) => {
    const prev = steps[stepIndex];
    if (!prev) return;
    setReusedUndo((u) => ({ ...u, [stepId]: { ...prev } }));
    const targetUrl = match.pinned_way_url || match.way_url;
    const bindingLines = Object.entries(match.input_bindings || {})
      .map(([k, v]) => `${k}=${v}`)
      .join(", ");
    const nextPrompt = bindingLines
      ? `Reuse verified Way "${match.title}" (${bindingLines}).`
      : `Reuse verified Way "${match.title}".`;
    put(stepIndex, {
      ...prev,
      kind: "automated",
      locator: targetUrl,
      sub_goal: targetUrl,
      prompt: prev.prompt?.trim() ? prev.prompt : nextPrompt,
    });
    if (api.recordReuseEvent && match.procedure_row_id) {
      void api
        .recordReuseEvent({
          event_kind: "reused",
          recommended_id: match.procedure_row_id,
          creator_user_id: match.creator_user_id || undefined,
          reason_tag: match.confidence || "step_reuse",
          position: typeof match.position === "number" ? match.position : 0,
          exploration_slot: Boolean(match.exploration_slot),
        })
        .catch(() => {});
    }
  };

  const applyWholeGoal = (match: StepMatch, targetMode: "goal" | "parent") => {
    const prevGoal = goal;
    const prevSpecializes = controlled ? draft.specializes : undefined;
    if (targetMode === "goal") {
      setGoal(match.title);
    } else if (controlled) {
      patchDraft({ specializes: match.title });
    }
    setAcceptedWholeGoal({
      mode: targetMode,
      title: match.title,
      prevGoal,
      prevSpecializes,
    });
    if (api.recordReuseEvent && match.procedure_row_id) {
      void api
        .recordReuseEvent({
          event_kind: "reused",
          recommended_id: match.procedure_row_id,
          creator_user_id: match.creator_user_id || undefined,
          reason_tag: targetMode === "goal" ? "whole_goal_accept" : "whole_goal_parent",
          position: typeof match.position === "number" ? match.position : 0,
          exploration_slot: Boolean(match.exploration_slot),
        })
        .catch(() => {});
    }
  };

  const undoWholeGoal = () => {
    if (!acceptedWholeGoal) return;
    if (acceptedWholeGoal.mode === "goal") {
      setGoal(acceptedWholeGoal.prevGoal);
    } else if (controlled) {
      patchDraft({ specializes: acceptedWholeGoal.prevSpecializes });
    }
    setAcceptedWholeGoal(null);
  };

  const undoLibraryReuse = (stepIndex: number, stepId: string) => {
    const saved = reusedUndo[stepId];
    if (!saved) return;
    put(stepIndex, saved);
    setReusedUndo((u) => {
      const next = { ...u };
      delete next[stepId];
      return next;
    });
  };
  const move = (i: number, by: number) => {
    const j = i + by;
    if (j < 0 || j >= steps.length) return;
    const list = listRef.current;
    if (list) {
      const tops = new Map<string, number>();
      steps.forEach((s, k) => {
        const el = list.children[k] as HTMLElement | undefined;
        if (el) tops.set(s.id, el.offsetTop);
      });
      pendingFlip.current = tops;
    }
    setSteps((all) => { const next = [...all]; [next[i], next[j]] = [next[j], next[i]]; return next; });
  };
  // FLIP: after the swap has moved the two cards, start each at its old top and let the card's own transition carry it to the new one.
  useIsoLayoutEffect(() => {
    const tops = pendingFlip.current;
    if (!tops) return;
    pendingFlip.current = null;
    const list = listRef.current;
    if (!list) return;
    steps.forEach((s, k) => {
      const el = list.children[k] as HTMLElement | undefined;
      const before = tops.get(s.id);
      if (!el || before === undefined) return;
      const dy = before - el.offsetTop;
      if (!dy) return;
      el.style.transition = "none";
      el.style.transform = `translateY(${dy}px)`;
      void el.offsetHeight;
      el.style.transition = "";
      el.style.transform = "";
    });
  }, [steps]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError("");
    if (!goal.trim()) { setError("Say what the goal is."); return; }
    if (!usable.length) { setError("Add at least one step."); return; }
    const missingExamples: string[] = [];
    for (const s of usable) {
      for (const inp of s.inputs || []) {
        if (inp.required !== false && !(inp.example || "").trim()) {
          missingExamples.push((inp.label || inp.key || "input").trim());
        }
      }
    }
    if (missingExamples.length > 0) {
      setError(`Add an example value for every required input before submitting: ${missingExamples.join(", ")}.`);
      return;
    }
    setSending(true);
    try {
      const out = await api.submit({
        goal,
        description,
        steps: usable,
        specializes: controlled ? draft.specializes : undefined,
        forked_from_id: controlled ? draft.forked_from_id : undefined,
        raw_markdown: rawMarkdown?.trim() || undefined,
      });
      const failed = await saveDeclaredInputs(api, out.id, usable);
      try { window.localStorage.removeItem(DRAFT_KEY); } catch { /* storage blocked */ }
      if (failed.length) {
        // The Way IS submitted, so the form is no longer the right place to fix this: the inputs live on the Way's own
        // page from here. Say so and stay put, rather than navigating away and letting the loss go unmentioned.
        setError(`Submitted, but these inputs were not saved -- add them on the Way's page: ${failed.join("; ")}`);
        return;
      }
      onDone(out.id);
    } catch (err) { setError((err as Error).message); }
    finally { setSending(false); }
  };

  const useProposal = (p: RefineResult) => {
    if (controlled) {
      controlledIdsRef.current = p.steps.map(() => newStepId());
      onDraftChange({ goal: p.goal, description: p.description, steps: p.steps });
    } else {
      setLocalGoal(p.goal); setLocalDescription(p.description);
      setLocalSteps(p.steps.map((s) => ({ ...s, id: newStepId() })));
    }
  };

  // "Use this and submit": the proposal is already a valid Way (the server checked it), so the goal and its steps go
  // to review together in one action. The form is not changed on the way out; the submission view is what follows.
  const submitProposal = async (p: RefineResult) => {
    setError("");
    setSending(true);
    try {
      const out = await api.submit({
        goal: p.goal,
        description: p.description,
        steps: p.steps,
        specializes: controlled ? draft.specializes : undefined,
        forked_from_id: controlled ? draft.forked_from_id : undefined,
      });
      await saveDeclaredInputs(api, out.id, p.steps);
      try { window.localStorage.removeItem(DRAFT_KEY); } catch { /* storage blocked */ }
      onDone(out.id);
    } catch (err) { setError((err as Error).message); }
    finally { setSending(false); }
  };

  // The rewrite has a page of its own: it shows the Way as it stands, takes what should change, runs the rewrite and
  // offers the result back to this form (or straight to review). Going Back leaves the draft exactly as it was.
  if (refineMode) {
    return (
      <RefinePage api={api} draft={{ goal, description, steps: usable }} startMode={refineMode}
        onBack={() => setRefineMode(null)}>
        {(p) => (
          <>
            <button type="button" className="btn-ink sw-btn" disabled={sending}
              onClick={() => { useProposal(p); setRefineMode(null); }}>Use this</button>
            <button type="button" className="btn-line sw-btn" disabled={sending}
              onClick={() => void submitProposal(p)}>Use this and submit</button>
          </>
        )}
      </RefinePage>
    );
  }

  return (
    <form className="sw-form" onSubmit={(e) => void submit(e)}>
      <label className="sw-field">
        <span>Goal</span>
        <input value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="e.g. Summarise recent ML papers on a topic" maxLength={200} />
      </label>
      <label className="sw-field">
        <span>What it is for <em>(optional)</em></span>
        <textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} placeholder="One or two sentences" />
      </label>

      {controlled && (
        <details className="sw-advanced">
          <summary>Way settings &amp; verification <em>(parent goal, visibility, pricing, data class, goal.md verify)</em></summary>
          <div className="sw-advanced-grid">
            <label className="sw-field">
              <span>Parent Goal / Specializes <em>(optional)</em></span>
              <input
                value={draft.specializes || ""}
                onChange={(e) => patchDraft({ specializes: e.target.value })}
                placeholder="e.g. Series A Readiness"
              />
            </label>

            <div className="sw-meta-row">
              <div className="sw-meta-group">
                <span className="sw-meta-label">Visibility</span>
                <span className="sw-seg" role="radiogroup" aria-label="Way visibility">
                  {(["public", "unlisted", "private"] as WayVisibility[]).map((v) => (
                    <button
                      key={v}
                      type="button"
                      role="radio"
                      aria-checked={(draft.visibility || "public") === v}
                      onClick={() => patchDraft({ visibility: v })}
                    >
                      {v[0].toUpperCase() + v.slice(1)}
                    </button>
                  ))}
                </span>
              </div>

              <div className="sw-meta-group">
                <span className="sw-meta-label">Data class</span>
                <span className="sw-seg" role="radiogroup" aria-label="Data class">
                  {([
                    { id: "standard", label: "Standard" },
                    { id: "strict_zdr", label: "Strict ZDR" },
                  ] as { id: WayDataClass; label: string }[]).map((dc) => (
                    <button
                      key={dc.id}
                      type="button"
                      role="radio"
                      aria-checked={(draft.data_class || "standard") === dc.id}
                      onClick={() => patchDraft({ data_class: dc.id })}
                    >
                      {dc.label}
                    </button>
                  ))}
                </span>
              </div>
            </div>

            <label className="sw-field">
              <span>Outcome verification (<code>goal.md</code>) <em>(one check per line)</em></span>
              <textarea
                rows={2}
                value={draft.verify || ""}
                onChange={(e) => patchDraft({ verify: e.target.value })}
                placeholder="$.verified == true"
              />
            </label>
          </div>
        </details>
      )}

      {matchingLibrary && (
        <p className="sw-dim sw-reuse-status" aria-live="polite">Checking Kell library for reusable steps…</p>
      )}
      {acceptedWholeGoal && (
        <div className="sw-reuse-card sw-reuse-banner" role="status" aria-live="polite">
          <div className="sw-reuse-head">
            <span className="sw-reuse-badge" data-conf="exact">
              {acceptedWholeGoal.mode === "goal" ? "Existing goal accepted" : "Parent goal linked"}
            </span>
            <strong className="sw-reuse-title">{acceptedWholeGoal.title}</strong>
          </div>
          <div className="sw-reuse-acts">
            <button type="button" className="btn-line sw-btn" onClick={undoWholeGoal}>
              Undo
            </button>
          </div>
        </div>
      )}
      {libraryMatches?.whole_way_match && !wholeDismissed && !acceptedWholeGoal && (
        <div className="sw-reuse-card sw-reuse-banner" role="region" aria-label="Similar verified Way found">
          <div className="sw-reuse-head">
            <span className="sw-reuse-badge" data-conf={libraryMatches.whole_way_match.confidence}>
              Similar Way exists
            </span>
            <strong className="sw-reuse-title">{libraryMatches.whole_way_match.title}</strong>
            <span className="sw-dim">
              {libraryMatches.whole_way_match.verified_runs > 0
                ? `${Math.round(libraryMatches.whole_way_match.pass_rate * 100)}% pass · ${libraryMatches.whole_way_match.verified_runs} runs`
                : "Verified"}
              {libraryMatches.whole_way_match.price_paise
                ? ` · ₹${Math.round(libraryMatches.whole_way_match.price_paise / 100)}`
                : " · Free"}
            </span>
          </div>
          <div className="sw-reuse-acts">
            <button
              type="button"
              className="btn-line sw-btn sw-reuse-primary"
              onClick={() => applyWholeGoal(libraryMatches.whole_way_match!, "goal")}
            >
              Use existing goal
            </button>
            {controlled && (
              <button
                type="button"
                className="btn-line sw-btn"
                onClick={() => applyWholeGoal(libraryMatches.whole_way_match!, "parent")}
              >
                Set as parent goal
              </button>
            )}
            <button type="button" className="btn-line sw-btn" onClick={() => setWholeDismissed(true)}>
              Keep &amp; publish mine
            </button>
            <a
              href={`/proc/${encodeURIComponent(libraryMatches.whole_way_match.submission_id)}`}
              target="_blank"
              rel="noopener noreferrer"
              className="btn-line sw-btn"
            >
              Inspect existing Way ↗
            </a>
          </div>
        </div>
      )}

      <ol className="sw-steps" ref={listRef}>
        {steps.map((s, i) => {
          const coordKey = s.coord || String(i + 1);
          const stepMatches = libraryMatches?.step_matches?.[coordKey] || [];
          const topMatch = stepMatches[0];
          const isReused = Boolean(reusedUndo[s.id]);
          const hasOptionalMatch = Boolean(topMatch && !dismissedMatches[s.id] && !isReused);
          const showMatch = Boolean(hasOptionalMatch && expandedMatches[s.id]);
          const bindingsPreview = topMatch
            ? Object.entries(topMatch.input_bindings || {}).map(([k, v]) => `${k} ← ${v}`).join(" · ")
            : "";
          return (
          <li key={s.id} className="sw-step" data-status={s.review_status || undefined}>
            <StepEditor step={s} n={i + 1} onChange={(x) => put(i, x)} />
            <div className="sw-step-tools">
              <button type="button" aria-label={`Move step ${i + 1} up`} title="Move step up" disabled={i === 0} onClick={() => move(i, -1)}>↑</button>
              <button type="button" aria-label={`Move step ${i + 1} down`} title="Move step down" disabled={i === steps.length - 1} onClick={() => move(i, 1)}>↓</button>
              <button type="button" aria-label={`Remove step ${i + 1}`} title="Remove step" disabled={steps.length === 1} onClick={() => setSteps((all) => all.filter((_, j) => j !== i))}>−</button>
            </div>
            {isReused && (
              <div className="sw-reuse-card sw-reuse-applied" role="status">
                <span>Replaced with optional library Way (pinned).</span>
                <button type="button" className="btn-line sw-btn" onClick={() => undoLibraryReuse(i, s.id)}>
                  Restore my step
                </button>
              </div>
            )}
            {hasOptionalMatch && !showMatch && topMatch && (
              <div className="sw-reuse-card" role="region" aria-label={`Optional library suggestion for step ${i + 1}`}>
                <div className="sw-reuse-head">
                  <span className="sw-dim">Keeping your submitted step (default) · 1 optional library suggestion</span>
                  <button
                    type="button"
                    className="btn-line sw-btn"
                    onClick={() => setExpandedMatches((m) => ({ ...m, [s.id]: true }))}
                  >
                    View optional suggestion
                  </button>
                </div>
              </div>
            )}
            {showMatch && topMatch && (
              <div className="sw-reuse-card" role="region" aria-label={`Library match for step ${i + 1}`}>
                <div className="sw-reuse-head">
                  <span className="sw-reuse-badge" data-conf={topMatch.confidence}>
                    Optional suggestion
                  </span>
                  <strong className="sw-reuse-title">{topMatch.title}</strong>
                  <span className="sw-dim">
                    {topMatch.verified_runs > 0
                      ? `${Math.round(topMatch.pass_rate * 100)}% pass · ${topMatch.verified_runs} runs`
                      : "Verified"}
                    {topMatch.price_paise ? ` · ₹${Math.round(topMatch.price_paise / 100)}/run` : " · Free"}
                  </span>
                </div>
                <p className="sw-reuse-reason">{topMatch.match_reason}</p>
                {bindingsPreview && (
                  <p className="sw-reuse-diff">
                    <code>{bindingsPreview}</code>
                  </p>
                )}
                <div className="sw-reuse-acts">
                  <button
                    type="button"
                    className="btn-line sw-btn sw-reuse-primary"
                    onClick={() => {
                      setExpandedMatches((m) => ({ ...m, [s.id]: false }));
                      setDismissedMatches((d) => ({ ...d, [s.id]: true }));
                      if (api.recordReuseEvent && topMatch?.procedure_row_id) {
                        void api
                          .recordReuseEvent({
                            event_kind: "dismissed",
                            recommended_id: topMatch.procedure_row_id,
                            creator_user_id: topMatch.creator_user_id || undefined,
                            reason_tag: topMatch.confidence || "step_reuse",
                            position: typeof topMatch.position === "number" ? topMatch.position : 0,
                            exploration_slot: Boolean(topMatch.exploration_slot),
                          })
                          .catch(() => {});
                      }
                    }}
                  >
                    Keep my step (default)
                  </button>
                  <button
                    type="button"
                    className="btn-line sw-btn"
                    onClick={() => applyLibraryReuse(i, s.id, topMatch)}
                  >
                    Replace with this Way
                  </button>
                  <a
                    href={`/proc/${encodeURIComponent(topMatch.submission_id)}`}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="btn-line sw-btn"
                  >
                    Inspect ↗
                  </a>
                </div>
              </div>
            )}
          </li>
          );
        })}
      </ol>
      <div className="sw-row">
        <button type="button" className="btn-line sw-btn" onClick={() => setSteps((all) => [...all, blank("human")])}>+ A step a person does</button>
        <button type="button" className="btn-line sw-btn" onClick={() => setSteps((all) => [...all, blank()])}>+ An automated step</button>
        <button
          type="button"
          className="btn-line sw-btn"
          title="Add a sibling step that runs concurrently with the previous step (e.g. 2a + 2b)"
          onClick={() =>
            setSteps((all) => {
              if (all.length === 0) return [{ ...blank(), coord: "1a" }];
              const copy = [...all];
              const prev = copy[copy.length - 1];
              const raw = (prev.coord || String(copy.length)).trim().toLowerCase();
              const m = raw.match(/^(\d+)([a-z]?)$/);
              if (m) {
                const stage = m[1];
                const letter = m[2];
                if (!letter) {
                  copy[copy.length - 1] = { ...prev, coord: `${stage}a` };
                  return [...copy, { ...blank(), coord: `${stage}b` }];
                }
                const nextLetter = String.fromCharCode(letter.charCodeAt(0) + 1);
                return [...copy, { ...blank(), coord: `${stage}${nextLetter}` }];
              }
              return [...copy, { ...blank(), coord: `${copy.length + 1}a` }];
            })
          }
        >
          + Parallel branch
        </button>
      </div>

      {mode && <p className="sw-mode" role="status" key={mode}>{mode}</p>}
      {error && <p className="sw-error" role="alert" key={error}>{error}</p>}
      <div className="sw-row">
        <button type="submit" className="btn-ink sw-btn" disabled={sending} data-busy={sending || undefined}><span>{sending ? "Submitting… kell is reviewing each step" : "Submit for review"}</span></button>
      </div>
      {/* Three buttons at the end: each opens the rewrite page, where the person says what should change before kell
          runs. Nothing is submitted from here; the page brings the result back or files it. */}
      <div className="sw-row" aria-label="Rewrite this Way before submitting">
        <span className="sw-dim">Or rewrite the goal and steps:</span>
        <button type="button" className="btn-line sw-btn" disabled={sending} onClick={() => setRefineMode("improve")}
          title="Open a page that shows this Way and takes what should change; kell says the same job more precisely.">Improve</button>
        <button type="button" className="btn-line sw-btn" disabled={sending} onClick={() => setRefineMode("specialize")}
          title="Open a page that narrows this Way to one concrete case, named in the goal.">Specialize</button>
        <button type="button" className="btn-line sw-btn" disabled={sending} onClick={() => setRefineMode("abstract")}
          title="Open a page that widens this Way to the family of jobs it belongs to.">Abstract</button>
      </div>
      <p className="sw-dim">Each step becomes its own reusable goal. kell's AI reviewer checks every step; approved steps go into search marked “AI approved”, and a rejected step comes back with the reason so you fix just that one.</p>
    </form>
  );
}

function StepEditor({ step, n, onChange }: { step: StepIn; n: number; onChange: (s: StepIn) => void }) {
  const set = (k: keyof StepIn, v: string) => onChange({ ...step, [k]: v });
  const locator = typeof step.locator === "string" ? step.locator : step.locator?.value || "";
  // Switching who does the step carries the words across instead of leaving them behind: the two kinds write to different
  // fields (a person has a description, kell has a prompt), so the text used to look deleted when the field changed
  // (2026-11-18). The text MOVES rather than being kept in both, because the server refuses a human step that still
  // carries a prompt (submissions/intake.py:145).
  const setKind = (kind: StepIn["kind"]) => {
    if (kind === step.kind) return;
    const words = kind === "human" ? (step.prompt || "").trim() : (step.description || "").trim();
    const next: StepIn = { ...step, kind };
    if (kind === "human") {
      next.description = words || step.description || "";
      delete next.prompt;
      delete next.locator;
    } else {
      next.prompt = words || step.prompt || "";
      delete next.description;
    }
    onChange(next);
  };
  return (
    <div className="sw-step-body">
      <div className="sw-step-head">
        <div className="sw-step-head-left">
          <b>Step {step.coord || n}</b>
          {step.coord && /\d+[a-z]/i.test(step.coord) && (
            <span className="sw-step-badge sw-step-badge-reviewing" title="Runs concurrently with sibling lettered steps">Parallel</span>
          )}
          {step.sweep?.trim() && (
            <span className="sw-step-badge sw-step-badge-reviewing" title={`Sweeps over ${step.sweep.trim()} in parallel`}>Sweep</span>
          )}
          {step.review_status === "rejected" && (
            <span className="sw-step-badge sw-step-badge-rejected" role="status">Needs fix</span>
          )}
          {(step.review_status === "approved" || step.review_status === "ai_approved") && (
            <span className="sw-step-badge sw-step-badge-ok">Approved</span>
          )}
          {step.review_status === "reviewing" && (
            <span className="sw-step-badge sw-step-badge-reviewing">Reviewing</span>
          )}
        </div>
        <span className="sw-seg" role="radiogroup" aria-label={`Who does step ${n}`}>
          <button type="button" role="radio" aria-checked={step.kind === "human"} onClick={() => setKind("human")}>A person</button>
          <button type="button" role="radio" aria-checked={step.kind === "automated"} onClick={() => setKind("automated")}>Automated</button>
        </span>
      </div>
      {step.review_status === "rejected" && (
        <div className="sw-step-reason" role="alert">
          <strong>Why this step was flagged:</strong>{" "}
          {step.review_reason?.trim() || "This step was rejected during review and needs changes."}
        </div>
      )}
      {/* The step's heading, first: it is what the person is naming, and everything below is what happens under that
          name. Always editable (2026-11-18); kell fills it in from the words when it is left out, so it stays optional. */}
      <input aria-label={`Heading for step ${n}`} value={step.title || ""} onChange={(e) => set("title", e.target.value)}
        placeholder="Heading for this step (optional: kell writes one from the words below)" />
      {step.kind === "human" ? (
        <>
          <textarea rows={2} aria-label={`What the person does in step ${n}`} value={step.description || ""} onChange={(e) => set("description", e.target.value)}
            placeholder="Exactly what the person does, e.g. Search 'diffusion transformers' on arxiv.org and copy the top 5 links" />
          <input
            aria-label={`Example input or reply for step ${n} (used in example run)`}
            value={step.example_response || ""}
            onChange={(e) => onChange({ ...step, example_response: e.target.value })}
            placeholder="Example reply for example run (optional — helps kell produce an accurate example output)"
          />
          {Array.isArray(step.inputs) && step.inputs.length > 0 && (
            <div className="sw-step-opts-grid" aria-label={`Example inputs for step ${n}`}>
              {step.inputs.map((inp, idx) => (
                <input
                  key={inp.key || idx}
                  aria-label={`Example value for ${inp.label || inp.key}`}
                  value={inp.example || ""}
                  onChange={(e) => {
                    const nextInputs = (step.inputs || []).map((item, j) =>
                      j === idx ? { ...item, example: e.target.value } : item,
                    );
                    onChange({ ...step, inputs: nextInputs });
                  }}
                  placeholder={
                    inp.required === false
                      ? `Optional example for "${inp.label || inp.key}"`
                      : `Required example for "${inp.label || inp.key}" (used for example output & judging)`
                  }
                />
              ))}
            </div>
          )}
          <div className="sw-step-meta">
            <span className="sw-seg" role="radiogroup" aria-label={`Who is assigned step ${n}`}>
              <button
                type="button"
                role="radio"
                aria-checked={(step.assignee || "buyer") === "buyer"}
                onClick={() => onChange({ ...step, assignee: "buyer" })}
                title="The person running this Way completes this step (human:self — great for study or self-check)"
              >
                User (self)
              </button>
              <button
                type="button"
                role="radio"
                aria-checked={step.assignee === "reviewer"}
                onClick={() => onChange({ ...step, assignee: "reviewer" })}
                title="Dispatched to a specialist reviewer in the review queue (human:expert)"
              >
                Expert reviewer
              </button>
            </span>
          </div>
          <details className="sw-step-opts">
            <summary>Step options <em>(branch #, TTL, outputs, check)</em></summary>
            <div className="sw-step-opts-grid">
              <input
                aria-label={`Step coordinate or parallel branch for step ${n}`}
                value={step.coord || ""}
                onChange={(e) => onChange({ ...step, coord: e.target.value })}
                placeholder="Branch #, e.g. 2a, 2b (parallel)"
              />
              <input
                aria-label={`Max wait TTL for step ${n}`}
                value={step.ttl || ""}
                onChange={(e) => onChange({ ...step, ttl: e.target.value })}
                placeholder="Max wait TTL, e.g. 24h"
              />
              <input
                aria-label={`Outputs for step ${n}`}
                value={step.outputs || ""}
                onChange={(e) => onChange({ ...step, outputs: e.target.value })}
                placeholder="Outputs, e.g. approved_notes"
              />
              <input
                aria-label={`Verification check for step ${n}`}
                value={step.check || ""}
                onChange={(e) => onChange({ ...step, check: e.target.value })}
                placeholder="Check, e.g. $.approved == true"
              />
            </div>
          </details>
        </>
      ) : (
        <>
          <textarea rows={2} aria-label={`Prompt for step ${n}`} value={step.prompt || ""} onChange={(e) => set("prompt", e.target.value)}
            placeholder="A prompt for kell, e.g. For each link from step 1, write its method and main result in two lines" />
          <LocatorField n={n} value={locator} onChange={(v) => onChange({ ...step, locator: v })} />
          <details className="sw-step-opts">
            <summary>Execution options <em>(parallel branch, sweep fan-out, model, check, outputs, sub-Way)</em></summary>
            <div className="sw-step-opts-grid">
              <input
                aria-label={`Step coordinate or parallel branch for step ${n}`}
                value={step.coord || ""}
                onChange={(e) => onChange({ ...step, coord: e.target.value })}
                placeholder="Branch #, e.g. 2a, 2b (runs in parallel)"
              />
              <input
                aria-label={`Sweep list expression for step ${n}`}
                value={step.sweep || ""}
                onChange={(e) => onChange({ ...step, sweep: e.target.value })}
                placeholder="Sweep over list, e.g. $.queries or $.step_2"
              />
              <input
                aria-label={`Model for step ${n}`}
                value={step.model || ""}
                onChange={(e) => onChange({ ...step, model: e.target.value })}
                placeholder="Model (default: auto, or pin model id)"
              />
              <select
                aria-label={`Agent harness for step ${n}`}
                value={step.harness || "none"}
                onChange={(e) => onChange({ ...step, harness: e.target.value === "none" ? undefined : e.target.value })}
              >
                <option value="none">Harness: None (single-turn)</option>
                <option value="auto">Harness: Auto (Pi)</option>
                <option value="pi">Harness: Pi</option>
                <option value="opencode">Harness: OpenCode</option>
                <option value="dsh">Harness: DeepSeek (dsh)</option>
                <option value="kell-loop">Harness: Kell Loop</option>
                <option value="claude-code">Harness: Claude Code</option>
                <option value="codex">Harness: Codex</option>
                <option value="openhands">Harness: OpenHands</option>
              </select>
              <input
                aria-label={`Context group for step ${n}`}
                value={step.context_group || ""}
                onChange={(e) => onChange({ ...step, context_group: e.target.value })}
                placeholder="Context group, e.g. draft"
              />
              <input
                aria-label={`Assertion check for step ${n}`}
                value={step.check || ""}
                onChange={(e) => onChange({ ...step, check: e.target.value })}
                placeholder="Check / assertion, e.g. $.runway_months > 0"
              />
              <input
                aria-label={`Outputs for step ${n}`}
                value={step.outputs || ""}
                onChange={(e) => onChange({ ...step, outputs: e.target.value })}
                placeholder="Outputs, e.g. runway_months, memo_md"
              />
              <input
                aria-label={`Sub-Way or Goal for step ${n}`}
                value={step.sub_goal || ""}
                onChange={(e) => onChange({ ...step, sub_goal: e.target.value })}
                placeholder="Sub-Way child room, e.g. goal:extract-financials"
              />
              <input
                type="number"
                min={1}
                max={100}
                aria-label={`Budget share percent for step ${n}`}
                value={step.budget_pct ?? ""}
                onChange={(e) =>
                  onChange({
                    ...step,
                    budget_pct: e.target.value ? Number(e.target.value) : undefined,
                  })
                }
                placeholder="Child budget % (optional)"
              />
            </div>
          </details>
        </>
      )}
      <InputsEditor n={n} inputs={step.inputs || []} onChange={(inputs) => onChange({ ...step, inputs })} />
    </div>
  );
}

/**
 * The values this step asks the person running it for (owner, 2026-12-01: "we should be able to accept inputs").
 *
 * The step's own words are frozen once approved; these are the part a run fills in, so a Way that says "write the
 * speaker script" can ask which talk, rather than guessing. They are optional to declare -- a Way that asks nothing is
 * still the normal case -- and a required one refuses the run by its label until it is answered.
 *
 * The key is generated from the label and not shown: nobody should have to name the same thing twice, and the only
 * consumer of the key is the run. Renaming the label therefore keeps the run working.
 */
/**
 * Write the inputs each step declared, once the submission exists.
 *
 * They cannot ride along with `submit`: `goal_submission_steps.inputs` is not part of the reviewed step (the reviewer
 * judges what the step does, not what it is handed), so the server takes them through their own call after the row is
 * there -- the same path `submit_goal` uses. A failure here is reported, not thrown: the Way is already submitted and
 * under review, and losing that behind an input error would be worse than a step with no inputs.
 */
async function saveDeclaredInputs(api: SubmissionsApi, id: string, steps: StepIn[]): Promise<string[]> {
  const failed: string[] = [];
  // The order is the one the SERVER stores: `steps` here is what was sent, and the server numbers those 1..n in the same
  // order, so the position in this array is the step order. (Counted over the sent list, not the draft, because the draft
  // can hold half-written steps the submit drops.)
  for (let i = 0; i < steps.length; i += 1) {
    // Cleaned the same way the submit cleans its steps: the draft holds an empty key until cleanStep derives one from
    // the label, and the server refuses an empty key.
    const inputs = cleanInputs(steps[i].inputs);
    if (!inputs?.length) continue;
    try {
      await api.saveInputs(id, i + 1, inputs);
    } catch (err) {
      failed.push(`step ${i + 1} (${(err as Error).message})`);
    }
  }
  return failed;
}

function InputsEditor({ n, inputs, onChange }: { n: number; inputs: StepInput[]; onChange: (i: StepInput[]) => void }) {
  const put = (k: number, patch: Partial<StepInput>) => onChange(inputs.map((x, j) => (j === k ? { ...x, ...patch } : x)));
  const drop = (k: number) => onChange(inputs.filter((_, j) => j !== k));
  return (
    <div className="sw-inputs">
      {inputs.map((x, k) => (
        <div className="sw-input-row" key={k}>
          {/* An answer or a file (owner, 2026-12-01: "inputs like files and answers"). A file is answered with an upload,
              and the run writes those bytes into the workspace under the name the person gave it. */}
          <button type="button" className="sw-input-kind" aria-pressed={x.kind === "file"}
            title={x.kind === "file" ? "They upload a file" : "They type an answer"}
            onClick={() => put(k, { kind: x.kind === "file" ? "text" : "file" })}>
            {x.kind === "file" ? "File" : "Answer"}
          </button>
          <input aria-label={`Value step ${n} asks for, ${k + 1}`} value={x.label || ""}
            onChange={(e) => put(k, { label: e.target.value })}
            placeholder={x.kind === "file" ? "Which file do you need, e.g. Your source document" : "What you need from the person, e.g. Which talk is this for?"} />
          {x.kind === "file" && (
            <input
              className="sw-input-accept"
              aria-label={`Accepted file types for value ${k + 1} in step ${n}`}
              value={x.accept || ""}
              onChange={(e) => put(k, { accept: e.target.value })}
              placeholder=".pdf,.csv"
            />
          )}
          <button
            type="button"
            className="sw-input-kind"
            aria-pressed={x.required !== false}
            title={x.required === false ? "Optional input" : "Required before run starts"}
            onClick={() => put(k, { required: x.required === false })}
          >
            {x.required === false ? "Optional" : "Required"}
          </button>
          <button type="button" className="sw-input-drop" onClick={() => drop(k)}
            aria-label={`Remove value ${k + 1} from step ${n}`} title="Remove this value">×</button>
        </div>
      ))}
      <button type="button" className="sw-input-add" onClick={() => onChange([...inputs, { key: "", label: "", required: true }])}>
        {inputs.length ? "Ask for something else" : "Ask more questions"}
      </button>
    </div>
  );
}

const LOCATOR_LABEL: Record<string, string> = { url: "Link", file: "File", script: "Script", tool: "Tool" };

/** A step's link, file, script or tool on its own line; anything web-reachable opens in a new tab. */
function LocatorLine({ locator }: { locator: { type: string; value: string } }) {
  const web = /^https?:\/\//i.test(locator.value);
  return (
    <p className="sw-loc">
      <b>{LOCATOR_LABEL[locator.type] || "Link"}:</b>{" "}
      {web ? <a href={locator.value} target="_blank" rel="noopener noreferrer">{locator.value}</a> : <code>{locator.value}</code>}
    </p>
  );
}

// ------------------------------------------------------------------------------------------------------- my submissions

function Mine({ api, onOpen }: { api: SubmissionsApi; onOpen: (id: string) => void }) {
  const [rows, setRows] = useState<SubmissionRow[] | null>(null);
  const [error, setError] = useState("");
  useEffect(() => { void api.list().then(setRows).catch((e) => setError((e as Error).message)); }, [api]);
  if (error) return <p className="sw-error" role="alert">{error}</p>;
  if (!rows) return <p className="sw-dim">Loading…</p>;
  if (!rows.length) return <p className="sw-dim">Nothing submitted yet.</p>;
  return (
    <ul className="sw-list">
      {rows.map((r) => (
        <li key={r.id}>
          <button type="button" onClick={() => onOpen(r.id)}>
            <span className="sw-name">{r.goal_name}</span>
            <span className="sw-pill" data-status={r.status} key={r.status}>{STATUS_LABEL[r.status]}</span>
            {pricingLabel(r.pricing) && <span className="sw-dim" data-pricing={r.pricing?.state}>{pricingLabel(r.pricing)}</span>}
            <span className="sw-dim">{r.steps} step{r.steps === 1 ? "" : "s"}{r.rejected ? ` · ${r.rejected} to fix` : ""} · {new Date(r.created_at).toLocaleDateString()}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

// --------------------------------------------------------------------------------------------------------- one submission

function One({ api, id, onOpen, onBack, onRunInRoom }: {
  api: SubmissionsApi;
  id: string;
  onOpen: (id: string) => void;
  onBack?: () => void;
  onRunInRoom?: (id: string) => Promise<void> | void;
}) {
  const [sub, setSub] = useState<Submission | null>(null);
  const [error, setError] = useState("");
  const [fixing, setFixing] = useState<{ order: number; step: StepIn } | null>(null);
  const [busy, setBusy] = useState(false);
  // Which rewrite page is open, if any: the three buttons at the end set it.
  const [rewriteMode, setRewriteMode] = useState<RefineMode | null>(null);
  // Better Ways for the rejected steps, searched when this opens (never stored: a deleted Way must not linger here).
  const [better, setBetter] = useState<Record<string, Suggestion[]>>({});
  const [searched, setSearched] = useState(false);

  const load = useCallback(async () => {
    try { setSub(await api.get(id)); setError(""); } catch (e) { setError((e as Error).message); }
  }, [api, id]);
  useEffect(() => { void load(); }, [load]);
  // still being reviewed: look again every few seconds
  useEffect(() => {
    if (sub?.status !== "reviewing") return;
    const t = window.setInterval(() => void load(), 4000);
    return () => window.clearInterval(t);
  }, [sub?.status, load]);

  const anyRejected = !!sub?.steps.some((s) => s.status === "rejected");
  useEffect(() => {
    if (!anyRejected || searched) return;
    setSearched(true);
    void api.suggestions(id).then(setBetter).catch(() => setBetter({}));
  }, [anyRejected, searched, api, id]);

  const fix = async () => {
    if (!fixing) return;
    setBusy(true); setError("");
    try { setSub(await api.fix(id, fixing.order, fixing.step)); setFixing(null); setSearched(false); setBetter({}); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  // "Ask kell to fix it": one sentence (or none: the reviewer's reasons are the instruction) -> kell's rewrite of the steps,
  // shown as editable proposals. Nothing is stored until "Send these fixes"; the changed steps are then reviewed together.
  const [ask, setAsk] = useState("");
  const [proposal, setProposal] = useState<{ steps: Record<number, StepIn>; note: string } | null>(null);
  const [asking, setAsking] = useState(false);
  const askKell = async () => {
    setAsking(true); setError("");
    try {
      const r = await api.rewrite(id, ask.trim() || "Fix what the reviewer rejected.");
      const changed = Object.fromEntries(r.steps.filter((s) => r.changed.includes(s.order)).map(({ order, ...s }) => [order, s as StepIn]));
      if (!Object.keys(changed).length) setError(r.note || "kell had nothing to change. Say what to change, or fix a step by hand.");
      else { setProposal({ steps: changed, note: r.note }); setFixing(null); }
    } catch (e) { setError((e as Error).message); }
    finally { setAsking(false); }
  };
  const sendProposal = async () => {
    if (!proposal) return;
    setBusy(true); setError("");
    try {
      const steps = Object.entries(proposal.steps).map(([order, s]) => ({ ...s, order: Number(order) }));
      setSub(await api.fixSteps(id, steps)); setProposal(null); setAsk(""); setSearched(false); setBetter({});
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  const remove = async (order: number) => {
    setBusy(true); setError("");
    try { setSub(await api.removeStep(id, order)); setSearched(false); setBetter({}); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  // A submission is a reviewed record, so the rewrite is filed as a new Way rather than written over this one.
  const submitRewrite = async (p: RefineResult) => {
    setBusy(true); setError("");
    try { const out = await api.submit({ goal: p.goal, description: p.description, steps: p.steps }); onOpen(out.id); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  };

  if (error && !sub) return <p className="sw-error" role="alert">{error}</p>;
  if (!sub) return <p className="sw-dim">Loading…</p>;
  if (rewriteMode) {
    return (
      <RefinePage api={api} startMode={rewriteMode} onBack={() => setRewriteMode(null)}
        draft={{ goal: sub.goal_name, description: sub.description,
          steps: sub.steps.map((s) => ({ kind: s.kind, title: s.title, description: s.description, prompt: s.prompt,
            locator: s.locator ?? undefined })) }}>
        {(p) => (
          <button type="button" className="btn-ink sw-btn" disabled={busy} onClick={() => void submitRewrite(p)}>Submit as a new Way</button>
        )}
      </RefinePage>
    );
  }
  return (
    <div className="sw-one">
      {onBack && (
        <div>
          <button type="button" className="btn-line sw-btn" onClick={onBack}>← Back to My Ways</button>
        </div>
      )}
      <div className="sw-one-head">
        <h3>{sub.goal_name}</h3>
        <span className="sw-pill" data-status={sub.status} key={sub.status}>{STATUS_LABEL[sub.status]}</span>
        <span className="sw-dim">{sub.mode_label}</span>
        {pricingLabel(sub.pricing) && <span className="sw-dim" data-pricing={sub.pricing?.state}>{pricingLabel(sub.pricing)}</span>}
      </div>
      {sub.description && <p className="sw-dim">{sub.description}</p>}
      <ol className="sw-steps">
        {sub.steps.map((s) => (
          <li key={s.order} className="sw-step" data-status={s.status}>
            <div className="sw-step-body">
              <div className="sw-step-head">
                <b>Step {s.order}: {s.title}</b>
                <span className="sw-pill" data-status={s.status} key={s.status}>{STATUS_LABEL[s.status]}</span>
              </div>
              <p className="sw-dim">{s.kind === "human" ? `A person: ${s.description}` : s.prompt}</p>
              {s.kind !== "human" && s.locator?.value && <LocatorLine locator={s.locator} />}
              {matchNote(s) && <p className="sw-dim">{matchNote(s)}</p>}
              {s.status === "rejected" && s.reason && <p className="sw-reason"><b>Why:</b> {s.reason}</p>}
              {(better[String(s.order)] ?? []).length > 0 && (
                // Searched for this look, not remembered: a Way renamed or deleted since cannot show up here.
                <div className="sw-better" aria-label={`Ways that could do step ${s.order} instead`}>
                  <p className="sw-dim">kell found {better[String(s.order)].length === 1 ? "a Way" : "Ways"} that could do this step instead:</p>
                  <ul>
                    {better[String(s.order)].map((b) => (
                      <li key={`${b.way_id || b.name}-${s.order}`}>
                        <b>{b.name}</b>
                        {b.why && <span className="sw-dim"> — {b.why}</span>}
                        {b.steps?.length ? <span className="sw-dim"> ({b.steps.slice(0, 4).join(" · ")})</span> : null}
                        <button type="button" className="btn-line sw-btn" disabled={busy}
                          title="Start this step from that Way's words; kell reviews it again"
                          onClick={() => setFixing({ order: s.order, step: {
                            kind: "automated", title: b.name, prompt: b.steps?.length ? b.steps.join("\n") : b.name } })}>
                          Change this step to it
                        </button>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {proposal?.steps[s.order] && (
                <div className="sw-fix sw-proposal" aria-label={`kell's rewrite of step ${s.order}`}>
                  <p className="sw-dim"><b>kell&rsquo;s rewrite</b> (edit it if you like; nothing is sent yet)</p>
                  <StepEditor step={proposal.steps[s.order]} n={s.order}
                    onChange={(x) => setProposal((p) => p && { ...p, steps: { ...p.steps, [s.order]: x } })} />
                </div>
              )}
              {s.status !== "reviewing" && !proposal?.steps[s.order] && (fixing?.order === s.order ? (
                <div className="sw-fix">
                  <StepEditor step={fixing.step} n={s.order} onChange={(x) => setFixing({ order: s.order, step: x })} />
                  {s.status !== "rejected" && <p className="sw-dim">kell reviews the change; once it passes, the Way gets its next version and runs use it.</p>}
                  <div className="sw-row">
                    <button type="button" className="btn-ink sw-btn" disabled={busy} data-busy={busy || undefined} onClick={() => void fix()}><span>{busy ? "Reviewing…" : "Send the fix"}</span></button>
                    <button type="button" className="btn-line sw-btn" onClick={() => setFixing(null)}>Cancel</button>
                  </div>
                </div>
              ) : (
                <div className="sw-row">
                  <button type="button" className="btn-line sw-btn" onClick={() => setFixing({ order: s.order, step: {
                    kind: s.kind, title: s.title, description: s.description, prompt: s.prompt, locator: s.locator?.value || "" } })}>
                    {s.status === "rejected" ? "Fix this step" : "Change this step"}</button>
                  {/* A step can always be taken out, except the last one: a Way with no steps is not a Way (the server
                      refuses it too, so this is a courtesy, not the rule). Removing one re-reviews the rest. */}
                  {sub.steps.length > 1 && (
                    <button type="button" className="btn-line sw-btn" disabled={busy}
                      title="Remove this step; the others are re-reviewed, because a Way that lost a step is not the Way that passed"
                      onClick={() => void remove(s.order)}>Remove this step</button>
                  )}
                </div>
              ))}
            </div>
          </li>
        ))}
      </ol>
      {sub.status !== "reviewing" && (proposal ? (
        <div className="sw-askfix" role="status">
          {proposal.note && <p className="sw-dim">{proposal.note}</p>}
          <div className="sw-row">
            <button type="button" className="btn-ink sw-btn" disabled={busy} data-busy={busy || undefined} onClick={() => void sendProposal()}>
              <span>{busy ? "Reviewing…" : `Send ${Object.keys(proposal.steps).length === 1 ? "this fix" : "these fixes"}`}</span></button>
            <button type="button" className="btn-line sw-btn" disabled={busy} onClick={() => setProposal(null)}>Discard</button>
          </div>
        </div>
      ) : (
        <div className="sw-askfix">
          <label className="sw-field">
            <span>Ask kell to {anyRejected ? "fix it" : "change it"}</span>
            <div className="sw-row">
              <input value={ask} onChange={(e) => setAsk(e.target.value)} maxLength={2000} disabled={asking || busy}
                onKeyDown={(e) => { if (e.key === "Enter" && !asking) { e.preventDefault(); void askKell(); } }}
                placeholder={anyRejected ? "What to change, or leave empty to fix what was rejected" : "What to change, e.g. make step 2 use the arXiv API"} />
              <button type="button" className="btn-line sw-btn" disabled={asking || busy || (!anyRejected && !ask.trim())}
                data-busy={asking || undefined} onClick={() => void askKell()}><span>{asking ? "Rewriting…" : "Rewrite"}</span></button>
            </div>
          </label>
        </div>
      ))}
      {error && <p className="sw-error" role="alert" key={error}>{error}</p>}
      {runnable(sub) && (
        onRunInRoom ? (
          <section className="sw-run" aria-label="Run this Way">
            <div className="sw-row">
              <button
                type="button"
                className="btn-ink sw-btn"
                disabled={busy}
                onClick={async () => {
                  setBusy(true);
                  setError("");
                  try { await onRunInRoom(sub.id); }
                  catch (e) { setError((e as Error).message || "Could not open room."); }
                  finally { setBusy(false); }
                }}
              >
                <span>{busy ? "Opening room…" : "Run in Room →"}</span>
              </button>
            </div>
          </section>
        ) : (
          <RunBox api={api} id={sub.id} />
        )
      )}
      {/* Three buttons at the end: each opens the rewrite page, seeded with this submission, where the person says what
          should change. Submitting there files a new Way; this one stays as it is. */}
      <div className="sw-row" aria-label="Rewrite this Way">
        <span className="sw-dim">Rewrite it:</span>
        <button type="button" className="btn-line sw-btn" disabled={busy} onClick={() => setRewriteMode("improve")}
          title="Open a page that shows this Way and takes what should change; kell says the same job more precisely.">Improve</button>
        <button type="button" className="btn-line sw-btn" disabled={busy} onClick={() => setRewriteMode("specialize")}
          title="Open a page that narrows this Way to one concrete case, named in the goal.">Specialize</button>
        <button type="button" className="btn-line sw-btn" disabled={busy} onClick={() => setRewriteMode("abstract")}
          title="Open a page that widens this Way to the family of jobs it belongs to.">Abstract</button>
      </div>
    </div>
  );
}

function matchNote(s: Submission["steps"][number]): string {
  const d = s.goal_match?.decision || "";
  const name = s.goal_match?.goal;
  if ((d === "exact" || d.startsWith("same")) && name) return `Joins kell's existing goal “${name}”.`;
  if (d.startsWith("possible_duplicate")) return "Kept as a new goal (it may be close to an existing one).";
  return "";
}

// --------------------------------------------------------------------------------------------------------------- a run

function RunBox({ api, id }: { api: SubmissionsApi; id: string }) {
  const [input, setInput] = useState("");
  const [run, setRun] = useState<Run | null>(null);
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);

  const go = async (f: () => Promise<Run>) => {
    setBusy(true); setError("");
    try { const r = await f(); if (alive.current) setRun(r); }
    catch (e) { if (alive.current) setError((e as Error).message); }
    finally { if (alive.current) setBusy(false); }
  };

  return (
    <section className="sw-run" aria-label="Run this Way">
      <h4>Run this Way</h4>
      {!run || run.status === "done" || run.status === "failed" ? (
        <div className="sw-row">
          <input aria-label="What to run it on" value={input} onChange={(e) => setInput(e.target.value)} placeholder="What to run it on (optional), e.g. diffusion transformers" />
          <button type="button" className="btn-ink sw-btn" disabled={busy} data-busy={busy || undefined} onClick={() => void go(() => api.run(id, input))}><span>{busy ? "Running…" : run ? "Run again" : "Run"}</span></button>
        </div>
      ) : null}
      {run && <RunOut run={run} note={note} setNote={setNote} busy={busy}
        onDone={() => void go(async () => { const r = await api.done(run.id, note); setNote(""); return r; })} />}
      {error && <p className="sw-error" role="alert" key={error}>{error}</p>}
    </section>
  );
}

/** A run's steps so far and, when it waits on the person, their turn. */
function RunOut({ run, note, setNote, busy, onDone }: {
  run: Run; note: string; setNote: (v: string) => void; busy: boolean; onDone: () => void;
}) {
  return (
    <div className="sw-run-out">
      {run.outputs.map((o) => (
        <div key={o.order} className="sw-out">
          <b>Step {o.order}: {o.title}</b> <span className="sw-dim">{o.actor === "human" ? "done by you" : "done by kell"}</span>
          <pre>{o.output}</pre>
        </div>
      ))}
      {run.status === "waiting_human" && run.waiting_on && (
        <div className="sw-wait">
          <p><b>Your turn, step {run.waiting_on.order}: {run.waiting_on.title}</b></p>
          {run.waiting_on.kind === "signin" && run.waiting_on.link
            ? <p>Sign in to the tool first: <a href={run.waiting_on.link} target="_blank" rel="noopener noreferrer">open the sign-in</a>, then mark it done.</p>
            : <p>{run.waiting_on.description}</p>}
          <textarea rows={2} aria-label="What you did or found" value={note} onChange={(e) => setNote(e.target.value)} placeholder="What you did or found (passed to the next steps)" />
          <button type="button" className="btn-ink sw-btn" disabled={busy} data-busy={busy || undefined} onClick={onDone}><span>{busy ? "Continuing…" : "Done, continue"}</span></button>
        </div>
      )}
      {run.status === "waiting_session" && (
        <p className="sw-dim">The next step is done by the AI in the chat that started this run (the desktop app or your assistant): say “continue” there.</p>
      )}
      {run.status === "done" && <p className="sw-mode" role="status">Done.</p>}
      {run.status === "failed" && <p className="sw-error" role="alert">The run stopped: {run.error}</p>}
      {run.status === "cancelled" && <p className="sw-dim" role="status">Cancelled.</p>}
    </div>
  );
}
