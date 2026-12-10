"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import SubmitWay from "@/components/submit/SubmitWay";
import WayListingEditor, { resolveThumbUrl } from "@/components/studio/WayListingEditor";
import FilePick from "@/components/chat/FilePick";
import GithubImportDialog from "@/components/trial/GithubImportDialog";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { useSmoothScroll } from "@/components/chat/useSmoothScroll";
import { springVars } from "@/lib/chat/spring";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";
import { submissionsApi, type SubmissionRow } from "@/lib/submissions-api";
import {
  draftToGoalMd,
  draftToProcedureMd,
  INITIAL_STUDIO_DRAFT,
  KELL_WAY_AUTHOR_PROMPT,
  parseGoalMd,
  parseProcedureMd,
  parseUploadedMarkdown,
  STUDIO_TEMPLATES,
  type WayDraft,
} from "@/lib/studio-markdown";
import "./studio.css";

type StudioTab = "create" | "ways" | "supply";
type AuthorMode = "split" | "guided" | "markdown";
type DocKind = "procedure" | "goal";

const TAB_ORDER: StudioTab[] = ["create", "ways", "supply"];
const DRAFT_KEY = "kell:submit-draft";
const GUIDE_SEEN_KEY = "kell:studio-guide-seen";

const STUDIO_DOC_LINKS = [
  {
    href: "/docs#authoring",
    title: "Authoring Ways, procedure.md & goal.md",
    desc: "Step syntax, uploading Markdown files, Specializes hierarchy, and verify checks.",
  },
  {
    href: "/docs#tools",
    title: "MCP & HTTPS Tools (Exa, Parallel, Monid)",
    desc: "1-click free-tier presets, tool:// URIs, OAuth redirects, and async 202 tool jobs.",
  },
  {
    href: "/docs#models",
    title: "Models & BYO API Keys",
    desc: "Pinning DeepInfra / Hugging Face / custom models per step and step-level retries.",
  },
  {
    href: "/docs#billing",
    title: "Pricing, Quality Checks & Payouts",
    desc: "How runs are priced, verified, refunded, and settled monthly to bank or UPI.",
  },
] as const;

interface RolloutState {
  stage?: string;
  canary_pct?: number;
  shadow_report?: { passed?: number; failed?: number; total?: number; summary?: string;
                    [key: string]: unknown } | null;
  updated_at?: string | null;
}

const SUPPLY_CARDS = [
  {
    href: "/account/models",
    title: "Models & BYO Keys",
    desc: "List specialized models (DeepInfra, Hinoki, Hugging Face, custom endpoints) or manage your own API keys.",
  },
  {
    href: "/account/tools",
    title: "Registered Tools & MCP",
    desc: "Register remote MCP or HTTPS tools with pinned manifests, host-bound credentials, and OAuth.",
  },
  {
    href: "/account/earnings",
    title: "Earnings & Settlements",
    desc: "Track estimated earnings, monthly reconciled statements, and scheduled payouts to your bank or UPI.",
  },
  {
    href: "/account/billing",
    title: "Billing & Sponsorships",
    desc: "Manage prepaid credits, plans, and privacy-safe contextual sponsorships on free runs.",
  },
];

function formatPrice(row: SubmissionRow): string {
  const p = row.pricing;
  if (!p) return "Draft";
  if (p.state === "free") return "Free";
  if (p.state === "priced" && typeof p.price_paise === "number") {
    return `₹${(p.price_paise / 100).toFixed(0)}`;
  }
  if (p.state === "pricing") return "Measuring…";
  return "Unpriced";
}

function AiHelperCard({
  copied,
  onCopy,
}: {
  copied: boolean;
  onCopy: () => void;
}) {
  return (
    <div className="st-ai-helper" role="region" aria-label="Generate procedure.md and goal.md with your AI">
      <div className="st-ai-helper-copy">
        <div className="st-ai-logos" aria-hidden="true">
          {/* Gemini 4-point star */}
          <span className="st-ai-logo" title="Gemini">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="currentColor">
              <path d="M12 2c.7 5.2 4.8 9.3 10 10-5.2.7-9.3 4.8-10 10-.7-5.2-4.8-9.3-10-10 5.2-.7 9.3-4.8 10-10Z" />
            </svg>
          </span>
          {/* Claude sunburst */}
          <span className="st-ai-logo" title="Claude">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.1" strokeLinecap="round">
              <path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8M18.4 5.6 5.6 18.4" />
            </svg>
          </span>
          {/* ChatGPT hexagonal blossom */}
          <span className="st-ai-logo" title="ChatGPT">
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 3.2a4.3 4.3 0 0 1 4.1 2.9 4.3 4.3 0 0 1 3.7 6.3 4.3 4.3 0 0 1-1.9 5.7 4.3 4.3 0 0 1-5.9 2.7 4.3 4.3 0 0 1-6.1-2.5 4.3 4.3 0 0 1-1.8-6 4.3 4.3 0 0 1 3.8-6.2A4.3 4.3 0 0 1 12 3.2Z" />
              <circle cx="12" cy="12" r="2.2" />
            </svg>
          </span>
        </div>
        <div className="st-ai-text">
          <b>Draft with Gemini, Claude, or ChatGPT</b>
          <p className="st-ai-desc">
            Copy our format prompt, paste it into your AI along with your workflow, and drop the generated{" "}
            <code>procedure.md</code> &amp; <code>goal.md</code> right back here.
          </p>
        </div>
      </div>
      <button
        type="button"
        className="st-btn st-ai-copy-btn"
        data-copied={copied || undefined}
        onClick={onCopy}
      >
        {copied ? (
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M20 6 9 17l-5-5" />
          </svg>
        ) : (
          <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <rect x="9" y="9" width="13" height="13" rx="2" />
            <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
          </svg>
        )}
        <span>{copied ? "Prompt copied" : "Copy format prompt"}</span>
      </button>
    </div>
  );
}

/** S07 3.5: view and adjust the rollout stage/canary, and read the shadow-replay verdict. */
export function RolloutControls({ rollout, disabled = false, onSave }: {
  rollout: RolloutState | null;
  disabled?: boolean;
  onSave: (stage: string, canaryPct: number) => void;
}) {
  const pct = typeof rollout?.canary_pct === "number" ? rollout.canary_pct : 0;
  const [draftPct, setDraftPct] = useState(pct);
  useEffect(() => { setDraftPct(pct) }, [pct]);
  return (
    <div className="st-rollout" style={{ display: "grid", gap: 6, marginTop: 6 }}>
      <label htmlFor="st-canary" className="dim">Canary traffic</label>
      <input id="st-canary" type="range" min={0} max={100} step={5} value={draftPct} disabled={disabled}
             onChange={(e) => setDraftPct(Number(e.target.value))}
             onPointerUp={(e) => onSave(rollout?.stage ?? "stable", Number((e.currentTarget as HTMLInputElement).value))}
             onKeyUp={(e) => onSave(rollout?.stage ?? "stable", Number((e.currentTarget as HTMLInputElement).value))} />
      <p className="small dim">
        {rollout?.shadow_report
          ? `Shadow replay: ${rollout.shadow_report.passed ?? 0} passed / ${rollout.shadow_report.failed ?? 0} failed`
            + (typeof rollout.shadow_report.total === "number" ? ` of ${rollout.shadow_report.total}` : "")
          : "No shadow replay yet."}
      </p>
    </div>
  );
}

export default function CreatorStudio() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [tab, setTab] = useState<StudioTab>("create");
  const [authorMode, setAuthorMode] = useState<AuthorMode>("split");
  const [docKind, setDocKind] = useState<DocKind>("procedure");
  const [draft, setDraft] = useState<WayDraft>(INITIAL_STUDIO_DRAFT);
  const [procedureMd, setProcedureMd] = useState<string>(() => draftToProcedureMd(INITIAL_STUDIO_DRAFT));
  const [goalMd, setGoalMd] = useState<string>(() => draftToGoalMd(INITIAL_STUDIO_DRAFT));
  const [uploadedName, setUploadedName] = useState<string>("");
  const [forkSource, setForkSource] = useState<{ id: string; goal: string; mode: "fork" | "extend" } | null>(null);
  const [promptCopied, setPromptCopied] = useState(false);
  const [mdStatus, setMdStatus] = useState<string | null>(null);
  const [dir, setDir] = useState<"next" | "prev">("next");
  const [editingId, setEditingId] = useState<string | undefined>(undefined);
  const [editingListingId, setEditingListingId] = useState<string | undefined>(undefined);
  const [ways, setWays] = useState<SubmissionRow[]>([]);
  const [waysState, setWaysState] = useState<"idle" | "loading" | "ok" | "error">("idle");
  const [waysError, setWaysError] = useState<string>("");
  const [rollout, setRollout] = useState<RolloutState | null>(null);
  const [guideOpen, setGuideOpen] = useState(false);
  const guideDialogRef = useRef<HTMLDialogElement>(null);

  // Open the Studio Guide popup once on a creator's first browser visit (never blocks returning creators or jsdom tests).
  useEffect(() => {
    if (!session) return;
    try {
      const seen = window.localStorage.getItem(GUIDE_SEEN_KEY);
      if (!seen && typeof HTMLDialogElement !== "undefined" && typeof HTMLDialogElement.prototype.showModal === "function") {
        setGuideOpen(true);
      }
    } catch { /* storage blocked */ }
  }, [session]);

  useEffect(() => {
    const d = guideDialogRef.current;
    if (!d) return;
    if (guideOpen && !d.open && typeof d.showModal === "function") {
      d.showModal();
    } else if (!guideOpen && d.open && typeof d.close === "function") {
      d.close();
    }
  }, [guideOpen]);

  const closeGuide = useCallback(() => {
    try { window.localStorage.setItem(GUIDE_SEEN_KEY, "1"); } catch { /* storage blocked */ }
    setGuideOpen(false);
  }, []);

  const api = useMemo(() => submissionsApi({ token: getAccessToken }), []);
  const slide = useSlideHighlight();
  const railScroll = useSmoothScroll();
  const canvasScroll = useSmoothScroll();
  const formPaneScroll = useSmoothScroll();
  const mdPaneScroll = useSmoothScroll();
  const inspectorScroll = useSmoothScroll();
  const vars = useMemo(() => springVars(), []);
  const prevTab = useRef<StudioTab>("create");

  // Restore saved draft once on mount and keep both Markdown buffers in sync.
  useEffect(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(DRAFT_KEY) || "null");
      if (saved && typeof saved.goal === "string" && Array.isArray(saved.steps) && saved.steps.length) {
        const next: WayDraft = {
          goal: saved.goal,
          description: saved.description || "",
          steps: saved.steps,
        };
        setDraft(next);
        setProcedureMd(draftToProcedureMd(next));
        setGoalMd(draftToGoalMd(next));
      }
    } catch { /* storage blocked */ }
  }, []);

  useEffect(() => {
    try {
      window.localStorage.setItem(DRAFT_KEY, JSON.stringify(draft));
    } catch { /* storage blocked */ }
  }, [draft]);

  const handleFormDraftChange = useCallback((next: WayDraft) => {
    setDraft(next);
    setProcedureMd(draftToProcedureMd(next));
    setGoalMd(draftToGoalMd(next));
    setMdStatus(null);
  }, []);

  const handleMarkdownChange = useCallback((raw: string) => {
    setMdStatus(null);
    if (docKind === "procedure") {
      setProcedureMd(raw);
      setDraft((prev) => {
        const parsed = parseProcedureMd(raw, prev);
        setGoalMd(draftToGoalMd(parsed));
        return parsed;
      });
    } else {
      setGoalMd(raw);
      setDraft((prev) => {
        const parsed = parseGoalMd(raw, prev);
        setProcedureMd(draftToProcedureMd(parsed));
        return parsed;
      });
    }
  }, [docKind]);

  const handleUploadFile = useCallback((filename: string, text: string) => {
    const { kind, draft: parsed } = parseUploadedMarkdown(filename, text, draft);
    setUploadedName(filename);
    setDraft(parsed);
    setProcedureMd(kind === "procedure" ? text : draftToProcedureMd(parsed));
    setGoalMd(kind === "goal" ? text : draftToGoalMd(parsed));
    setDocKind(kind === "goal" ? "goal" : "procedure");
    setMdStatus(`Loaded ${filename} (${parsed.steps.length} ${parsed.steps.length === 1 ? "step" : "steps"}).`);
  }, [draft]);

  const applyTemplate = useCallback((tplDraft: WayDraft, label: string) => {
    const cloned: WayDraft = {
      ...tplDraft,
      steps: tplDraft.steps.map((s) => ({ ...s, inputs: s.inputs ? s.inputs.map((i) => ({ ...i })) : [] })),
    };
    setUploadedName("");
    setDraft(cloned);
    setProcedureMd(draftToProcedureMd(cloned));
    setGoalMd(draftToGoalMd(cloned));
    setMdStatus(`Loaded "${label}" starter template.`);
  }, []);

  const loadWayIntoEditor = useCallback(async (sourceId: string, mode: "fork" | "extend") => {
    setEditingId(undefined);
    setEditingListingId(undefined);
    prevTab.current = "create";
    setTab("create");
    try {
      const token = await getAccessToken();
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(sourceId)}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) return;
      const orig = (await res.json()) as {
        id?: string;
        goal_name?: string;
        description?: string;
        steps?: Array<{
          kind?: string;
          title?: string;
          description?: string;
          prompt?: string;
          locator?: string | { type: "url" | "file" | "script" | "tool"; value: string } | null;
          inputs?: Array<{ key: string; label?: string; required?: boolean; help?: string; kind?: "text" | "file"; accept?: string }>;
        }>;
      };
      const origGoal = (orig.goal_name || "").trim();
      if (!origGoal) return;
      const mappedSteps = Array.isArray(orig.steps) && orig.steps.length > 0
        ? orig.steps.map((s) => ({
            kind: (s.kind === "human" ? "human" : "automated") as "human" | "automated",
            title: s.title || "",
            description: s.kind === "human" ? (s.description || "") : undefined,
            prompt: s.kind === "human" ? undefined : (s.prompt || ""),
            locator: s.locator ?? "",
            inputs: Array.isArray(s.inputs) ? s.inputs : [],
          }))
        : INITIAL_STUDIO_DRAFT.steps;
      const steps = mode === "extend"
        ? [...mappedSteps, { kind: "automated" as const, title: "", prompt: "", locator: "", inputs: [] }]
        : mappedSteps;
      const nextDraft: WayDraft = {
        ...INITIAL_STUDIO_DRAFT,
        goal: origGoal,
        description: orig.description || "",
        specializes: "",
        forked_from_id: sourceId,
        steps,
      };
      setForkSource({ id: sourceId, goal: origGoal, mode });
      setDraft(nextDraft);
      setProcedureMd(draftToProcedureMd(nextDraft));
      setGoalMd(draftToGoalMd(nextDraft));
      setMdStatus(
        mode === "extend"
          ? `Extending "${origGoal}" — all ${mappedSteps.length} steps loaded + a new step appended at the end.`
          : `Forked "${origGoal}" — linked via a FORKED_FROM procedure edge (same Goal).`,
      );
    } catch { /* ignore fetch errors */ }
  }, []);

  const appendTexPdfSteps = useCallback(() => {
    setDraft((prev) => {
      const cleaned = prev.steps.filter((s, idx) => idx < prev.steps.length - 1 || s.title?.trim() || s.prompt?.trim() || s.description?.trim() || s.locator);
      const next: WayDraft = {
        ...prev,
        steps: [
          ...cleaned,
          {
            kind: "automated",
            title: "Convert report to publication-ready LaTeX (.tex)",
            prompt: "Convert the prior step's final report into a clean, self-contained LaTeX (.tex) document using standard packages (geometry, hyperref, booktabs) with zero undefined macros. Output valid LaTeX source only.",
            locator: "",
            outputs: "paper_tex",
            check: "$.paper_tex != ''",
            inputs: [],
          },
          {
            kind: "automated",
            title: "Compile LaTeX (.tex) to PDF artifact",
            prompt: "Compile {{paper_tex}} into a clean PDF document and return the compiled PDF artifact.",
            locator: "",
            outputs: "paper_pdf",
            check: "$.paper_pdf != ''",
            inputs: [],
          },
        ],
      };
      setProcedureMd(draftToProcedureMd(next));
      setGoalMd(draftToGoalMd(next));
      setMdStatus("Appended LaTeX (.tex) and PDF compilation steps to your extended Way.");
      return next;
    });
  }, []);

  useEffect(() => {
    void getSession().then(setSession);
    const params = new URLSearchParams(window.location.search);
    const id = params.get("id");
    const forkId = params.get("fork");
    const extendId = params.get("extend");
    const t = params.get("tab") as StudioTab | null;
    if (id) {
      setEditingId(id);
      prevTab.current = "ways";
      setTab("ways");
    }
    if (t && TAB_ORDER.includes(t)) {
      prevTab.current = t;
      setTab(t);
    }
    if (extendId) {
      void loadWayIntoEditor(extendId, "extend");
    } else if (forkId) {
      void loadWayIntoEditor(forkId, "fork");
    }
    return onSessionChange(setSession);
  }, [loadWayIntoEditor]);

  const loadWays = useCallback(async () => {
    setWaysState("loading");
    setWaysError("");
    try {
      const rows = await api.list();
      setWays(rows);
      setWaysState("ok");
    } catch (err) {
      setWaysError(err instanceof Error ? err.message : "Could not load your Ways.");
      setWaysState("error");
    }
  }, [api]);

  useEffect(() => {
    if (!session) return;
    void loadWays();
  }, [session, loadWays]);

  useEffect(() => {
    if (!session || !editingId) {
      setRollout(null);
      return;
    }
    const ac = new AbortController();
    void (async () => {
      try {
        const token = await getAccessToken();
        if (!token || ac.signal.aborted) return;
        const r = await fetch(`${MCP_ORIGIN}/v1/studio/rollouts/${encodeURIComponent(editingId)}`, {
          headers: { Authorization: `Bearer ${token}` },
          signal: ac.signal,
        });
        if (!r.ok) {
          setRollout(null);
          return;
        }
        const data = (await r.json()) as RolloutState;
        if (!ac.signal.aborted) setRollout(data);
      } catch {
        if (!ac.signal.aborted) setRollout(null);
      }
    })();
    return () => ac.abort();
  }, [session, editingId]);

  const [rolloutBusy, setRolloutBusy] = useState(false);
  async function saveRollout(stage: string, canaryPct: number) {
    if (!editingId) return;
    setRolloutBusy(true);
    try {
      const token = await getAccessToken();
      if (!token) return;
      const r = await fetch(`${MCP_ORIGIN}/v1/studio/rollouts/${encodeURIComponent(editingId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ stage, canary_pct: Math.max(0, Math.min(100, canaryPct)),
                               shadow_report: rollout?.shadow_report ?? null }),
      });
      if (r.ok) setRollout((await r.json()) as RolloutState);
    } finally {
      setRolloutBusy(false);
    }
  }

  const switchTab = (next: StudioTab) => {
    if (next === tab) return;
    setDir(TAB_ORDER.indexOf(next) >= TAB_ORDER.indexOf(prevTab.current) ? "next" : "prev");
    prevTab.current = next;
    setTab(next);
    canvasScroll.scrollTo(0);
  };

  const openSubmittedWay = (id: string) => {
    setEditingId(id);
    void loadWays();
    switchTab("ways");
  };

  const activeMd = docKind === "procedure" ? procedureMd : goalMd;
  const activeFilename = docKind === "procedure" ? "procedure.md" : "goal.md";
  const isSplit = tab === "create" && authorMode === "split";

  const copyAuthorPrompt = async () => {
    try {
      await navigator.clipboard.writeText(KELL_WAY_AUTHOR_PROMPT);
      setPromptCopied(true);
      setMdStatus("Copied AI prompt — paste it into any AI with your workflow to generate procedure.md & goal.md.");
      window.setTimeout(() => setPromptCopied(false), 2400);
    } catch {
      setMdStatus("Could not copy automatically — clipboard permission was blocked.");
    }
  };

  const copyMarkdown = async () => {
    try {
      await navigator.clipboard.writeText(activeMd);
      setMdStatus(`Copied ${activeFilename} to clipboard.`);
    } catch {
      setMdStatus("Could not copy automatically — select the text and copy.");
    }
  };

  const downloadMarkdown = () => {
    const blob = new Blob([activeMd], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = activeFilename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    setMdStatus(`Downloaded ${activeFilename}.`);
  };

  return (
    <section className="st-page" style={vars}>
      {session === undefined && (
        <p className="small dim" role="status" style={{ padding: 24 }}>Checking your session…</p>
      )}

      {session === null && (
        <div className="st-canvas" style={{ maxWidth: 640, height: "auto", margin: "40px auto", borderRadius: 16 }}>
          <h2 style={{ fontSize: 22, marginBottom: 10 }}>Sign in to open Creator Studio</h2>
          <p className="st-card-desc" style={{ marginBottom: 16 }}>
            Author multi-step Ways visually or in procedure.md / goal.md, import GitHub repositories with upstream royalties, and manage your models, tools, and settlements.
          </p>
          <Link href="/sign-in?redirect=/studio" className="st-btn st-btn-primary">Sign in to Studio</Link>
        </div>
      )}

      {session && (
        <div className="st-shell" data-layout={isSplit ? "split" : "default"}>
          <aside className="st-rail" ref={railScroll.attach} data-lenis-prevent aria-label="Studio navigation">
            <div className="st-rail-brand">
              <div className="st-rail-logo">
                <span className="st-rail-dot" aria-hidden="true" />
                <div className="st-rail-logo-text">
                  <span className="st-rail-brand-title">Creator Studio</span>
                  <span className="st-rail-brand-sub">Author &amp; manage Ways</span>
                </div>
              </div>
              <Link href="/task" className="st-rail-browse">
                <span>← Browse Goals</span>
              </Link>
            </div>
            <nav
              className="st-nav"
              role="tablist"
              aria-label="Studio sections"
              ref={slide('button.st-tab', '[aria-selected="true"]')}
            >
              <button
                type="button"
                role="tab"
                className="st-tab"
                aria-selected={tab === "create"}
                onClick={() => switchTab("create")}
              >
                <span>Author Way</span>
                <span className="st-tab-count mono">01</span>
              </button>
              <button
                type="button"
                role="tab"
                className="st-tab"
                aria-selected={tab === "ways"}
                onClick={() => switchTab("ways")}
              >
                <span>My Ways</span>
                <span className="st-tab-count mono">{ways.length}</span>
              </button>
              <button
                type="button"
                role="tab"
                className="st-tab"
                aria-selected={tab === "supply"}
                onClick={() => switchTab("supply")}
              >
                <span>Supply & Revenue</span>
                <span className="st-tab-count mono">03</span>
              </button>
            </nav>

            <div className="st-rail-links">
              <span className="st-rail-title mono">Quick Surfaces</span>
              <Link href="/account/models" className="st-rail-link"><span>Models</span><span aria-hidden="true">→</span></Link>
              <Link href="/account/tools" className="st-rail-link"><span>Tools & MCP</span><span aria-hidden="true">→</span></Link>
              <Link href="/account/earnings" className="st-rail-link"><span>Earnings</span><span aria-hidden="true">→</span></Link>
              <Link href="/account/billing" className="st-rail-link"><span>Sponsorships</span><span aria-hidden="true">→</span></Link>
              <button type="button" className="st-rail-link st-rail-guide-btn" onClick={() => setGuideOpen(true)}>
                <span>Studio Guide &amp; Docs</span>
                <span aria-hidden="true">?</span>
              </button>
            </div>
          </aside>

          <main
            className="st-canvas"
            data-split={isSplit || undefined}
            ref={isSplit ? undefined : canvasScroll.attach}
            data-lenis-prevent
          >
            {tab === "create" && (
              <div key="create" className={`st-pane${isSplit ? " st-pane-split" : ""}`} data-dir={dir}>
                <div className="st-section-head">
                  <h2>Create a new Way</h2>
                  <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    <button type="button" className="st-btn" onClick={() => setGuideOpen(true)}>
                      Guide &amp; Docs
                    </button>
                    <div
                      className="st-seg"
                      role="tablist"
                      aria-label="Authoring format"
                      ref={slide('button.st-seg-btn', '[aria-selected="true"]')}
                    >
                      <button
                        type="button"
                        role="tab"
                        className="st-seg-btn"
                        aria-selected={authorMode === "split"}
                        onClick={() => setAuthorMode("split")}
                      >
                        Split view
                      </button>
                      <button
                        type="button"
                        role="tab"
                        className="st-seg-btn"
                        aria-selected={authorMode === "guided"}
                        onClick={() => setAuthorMode("guided")}
                      >
                        Guided form
                      </button>
                      <button
                        type="button"
                        role="tab"
                        className="st-seg-btn"
                        aria-selected={authorMode === "markdown"}
                        onClick={() => setAuthorMode("markdown")}
                      >
                        goal.md / procedure.md
                      </button>
                    </div>
                  </div>
                </div>

                {isSplit ? (
                  <div className="st-split">
                    <div className="st-split-pane" ref={formPaneScroll.attach} data-lenis-prevent>
                      {forkSource && (
                        <div className="st-fork-banner" role="status">
                          <span>
                            {forkSource.mode === "extend" ? "Extending" : "Forking from"}{" "}
                            <Link href={`/way/${encodeURIComponent(forkSource.id)}`}><b>{forkSource.goal}</b></Link> · recorded as a <code>FORKED_FROM</code> procedure edge (original stays live; only set <code>Specializes:</code> if narrowing the Goal).
                          </span>
                          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                            {forkSource.mode === "extend" && (
                              <button type="button" className="st-btn" onClick={appendTexPdfSteps}>
                                + Add .tex → PDF steps
                              </button>
                            )}
                            <button type="button" className="st-btn" onClick={() => { setForkSource(null); setDraft((d) => ({ ...d, forked_from_id: undefined })); }}>Dismiss</button>
                          </div>
                        </div>
                      )}
                      <div className="st-import-row">
                        <FilePick
                          compact
                          as="text"
                          accept=".md,.markdown,.txt"
                          label="Upload procedure.md / goal.md"
                          value={uploadedName || undefined}
                          onClear={() => setUploadedName("")}
                          onChange={(_ev, results) => {
                            const first = results[0];
                            if (first && typeof first.result === "string") {
                              handleUploadFile(first.file.name, first.result);
                            }
                          }}
                        />
                        <GithubImportDialog defaultMode="publish_way" />
                      </div>
                      <AiHelperCard copied={promptCopied} onCopy={() => void copyAuthorPrompt()} />
                      <div className="st-templates" aria-label="Starter workflow templates">
                        <span className="st-tpl-label">Start from a workflow:</span>
                        <div className="st-tpl-list">
                          {STUDIO_TEMPLATES.map((tpl) => (
                            <button
                              key={tpl.id}
                              type="button"
                              className="st-tpl-btn"
                              onClick={() => applyTemplate(tpl.draft, tpl.label)}
                            >
                              <span>{tpl.label}</span>
                              <span className="st-tpl-tag">{tpl.tag}</span>
                            </button>
                          ))}
                        </div>
                      </div>
                      <SubmitWay
                        api={api}
                        hideTabs
                        initialView="new"
                        draft={draft}
                        onDraftChange={handleFormDraftChange}
                        onSubmitted={openSubmittedWay}
                        key="new-split"
                      />
                    </div>

                    <div className="st-split-pane st-split-md" ref={mdPaneScroll.attach} data-lenis-prevent>
                      <div className="st-md-bar">
                        <div
                          className="st-seg"
                          role="tablist"
                          aria-label="Document file"
                          ref={slide('button.st-doc-btn', '[aria-selected="true"]')}
                        >
                          <button
                            type="button"
                            role="tab"
                            className="st-seg-btn st-doc-btn mono"
                            aria-selected={docKind === "procedure"}
                            onClick={() => { setDocKind("procedure"); setMdStatus(null); }}
                          >
                            procedure.md
                          </button>
                          <button
                            type="button"
                            role="tab"
                            className="st-seg-btn st-doc-btn mono"
                            aria-selected={docKind === "goal"}
                            onClick={() => { setDocKind("goal"); setMdStatus(null); }}
                          >
                            goal.md
                          </button>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <span className="st-sync-pill mono" role="status">
                            <span className="st-pill-dot" aria-hidden="true" />
                            Live sync · {draft.steps.length} {draft.steps.length === 1 ? "step" : "steps"}
                          </span>
                          <button type="button" className="st-btn" onClick={() => void copyMarkdown()}>Copy</button>
                          <button type="button" className="st-btn st-btn-primary" onClick={downloadMarkdown}>
                            Download
                          </button>
                        </div>
                      </div>
                      <textarea
                        className="st-md-area st-md-area-fill mono"
                        aria-label={`${activeFilename} editor`}
                        value={activeMd}
                        onChange={(e) => handleMarkdownChange(e.target.value)}
                        spellCheck={false}
                      />
                      {mdStatus && <p className="small dim" role="status">{mdStatus}</p>}
                    </div>
                  </div>
                ) : authorMode === "guided" ? (
                  <>
                    <div className="st-import-row">
                      <FilePick
                        compact
                        as="text"
                        accept=".md,.markdown,.txt"
                        label="Upload procedure.md / goal.md / SKILL.md"
                        value={uploadedName || undefined}
                        onClear={() => setUploadedName("")}
                        onChange={(_ev, results) => {
                          const first = results[0];
                          if (first && typeof first.result === "string") {
                            handleUploadFile(first.file.name, first.result);
                          }
                        }}
                      />
                      <GithubImportDialog defaultMode="publish_way" />
                    </div>
                    <AiHelperCard copied={promptCopied} onCopy={() => void copyAuthorPrompt()} />
                    <div className="st-templates" aria-label="Starter workflow templates">
                      <span className="st-tpl-label">Start from a workflow:</span>
                      <div className="st-tpl-list">
                        {STUDIO_TEMPLATES.map((tpl) => (
                          <button
                            key={tpl.id}
                            type="button"
                            className="st-tpl-btn"
                            onClick={() => applyTemplate(tpl.draft, tpl.label)}
                          >
                            <span>{tpl.label}</span>
                            <span className="st-tpl-tag">{tpl.tag}</span>
                          </button>
                        ))}
                      </div>
                    </div>
                    <SubmitWay
                      api={api}
                      hideTabs
                      initialView="new"
                      draft={draft}
                      onDraftChange={handleFormDraftChange}
                      onSubmitted={openSubmittedWay}
                      key="new-guided"
                    />
                  </>
                ) : (
                  <div className="st-md-wrap">
                    <div className="st-md-bar">
                      <div
                        className="st-seg"
                        role="tablist"
                        aria-label="Document file"
                        ref={slide('button.st-doc-btn', '[aria-selected="true"]')}
                      >
                        <button
                          type="button"
                          role="tab"
                          className="st-seg-btn st-doc-btn mono"
                          aria-selected={docKind === "procedure"}
                          onClick={() => { setDocKind("procedure"); setMdStatus(null); }}
                        >
                          procedure.md
                        </button>
                        <button
                          type="button"
                          role="tab"
                          className="st-seg-btn st-doc-btn mono"
                          aria-selected={docKind === "goal"}
                          onClick={() => { setDocKind("goal"); setMdStatus(null); }}
                        >
                          goal.md
                        </button>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <span className="st-sync-pill mono" role="status">
                          <span className="st-pill-dot" aria-hidden="true" />
                          Live sync · {draft.steps.length} {draft.steps.length === 1 ? "step" : "steps"}
                        </span>
                        <button type="button" className="st-btn" onClick={() => void copyMarkdown()}>Copy</button>
                        <button type="button" className="st-btn st-btn-primary" onClick={downloadMarkdown}>
                          Download {activeFilename}
                        </button>
                      </div>
                    </div>
                    <textarea
                      className="st-md-area mono"
                      aria-label={`${activeFilename} editor`}
                      value={activeMd}
                      onChange={(e) => handleMarkdownChange(e.target.value)}
                      spellCheck={false}
                    />
                    {mdStatus && <p className="small dim" role="status">{mdStatus}</p>}
                  </div>
                )}
              </div>
            )}

            {tab === "ways" && (
              <div key="ways" className="st-pane" data-dir={dir}>
                <div className="st-section-head">
                  <h2>My Ways</h2>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                    {(editingId || editingListingId) && (
                      <button
                        type="button"
                        className="st-btn"
                        onClick={() => { setEditingId(undefined); setEditingListingId(undefined); }}
                      >
                        All Ways
                      </button>
                    )}
                    <button type="button" className="st-btn" onClick={() => void loadWays()}>
                      Refresh
                    </button>
                    <button type="button" className="st-btn st-btn-primary" onClick={() => switchTab("create")}>
                      + New Way
                    </button>
                  </div>
                </div>

                {editingListingId ? (
                  (() => {
                    const target = ways.find((w) => w.id === editingListingId);
                    return target ? (
                      <WayListingEditor
                        way={target}
                        api={api}
                        onSaved={() => void loadWays()}
                        onExtend={() => void loadWayIntoEditor(target.id, "extend")}
                        onClose={() => setEditingListingId(undefined)}
                      />
                    ) : (
                      <p className="small dim">Loading Way details…</p>
                    );
                  })()
                ) : editingId ? (
                  <SubmitWay api={api} hideTabs initial={editingId} key={`one-${editingId}`} />
                ) : (
                  <>
                    {waysState === "loading" && <p className="small dim" role="status">Loading your Ways…</p>}
                    {waysState === "error" && <p className="small" role="alert">{waysError}</p>}
                    {waysState === "ok" && ways.length === 0 && (
                      <div>
                        <p className="st-card-desc" style={{ marginBottom: 14 }}>
                          You have not submitted a Way yet. Start with a 1-line Goal, edit procedure.md, or import a GitHub repository.
                        </p>
                        <button type="button" className="st-btn st-btn-primary" onClick={() => switchTab("create")}>
                          Create your first Way
                        </button>
                      </div>
                    )}

                    {ways.length > 0 && (
                      <ul className="st-way-list">
                        {ways.map((row, i) => {
                          const isAccepted = row.status === "approved" || row.status === "ai_approved";
                          const thumb = resolveThumbUrl(row.thumb_url);
                          return (
                            <li
                              key={row.id}
                              className="st-way-row"
                              style={{ ["--st-i" as string]: i }}
                            >
                              <div className="st-way-main">
                                {isAccepted && (
                                  <div className="st-way-thumb" aria-hidden={!thumb}>
                                    {thumb ? (
                                      <img src={thumb} alt={`Thumbnail for ${row.goal_name}`} />
                                    ) : (
                                      <span className="st-way-thumb-empty">No image</span>
                                    )}
                                  </div>
                                )}
                                <div style={{ minWidth: 0 }}>
                                  <div className="st-card-title">{row.goal_name}</div>
                                  <div className="st-card-desc mono" style={{ fontSize: 12, marginTop: 4 }}>
                                    {row.steps} steps · {formatPrice(row)}
                                    {row.hidden_at ? " · Unlisted" : ""}
                                    {row.rejected > 0 ? ` · ${row.rejected} needs fix` : ""}
                                  </div>
                                </div>
                              </div>
                              <div className="st-way-actions">
                                <span className="st-status" data-state={row.status}>{row.status.replace("_", " ")}</span>
                                {isAccepted && (
                                  <>
                                    <button
                                      type="button"
                                      className="st-btn"
                                      onClick={() => void loadWayIntoEditor(row.id, "extend")}
                                    >
                                      Extend (+ steps)
                                    </button>
                                    <button
                                      type="button"
                                      className="st-btn"
                                      onClick={() => { setEditingId(undefined); setEditingListingId(row.id); }}
                                    >
                                      Edit listing
                                    </button>
                                  </>
                                )}
                                <button
                                  type="button"
                                  className="st-btn"
                                  onClick={() => { setEditingListingId(undefined); setEditingId(row.id); }}
                                >
                                  Review &amp; Run →
                                </button>
                              </div>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </>
                )}
              </div>
            )}

            {tab === "supply" && (
              <div key="supply" className="st-pane" data-dir={dir}>
                <div className="st-section-head">
                  <h2>Models, Tools & Revenue</h2>
                </div>
                <div className="st-card-grid">
                  {SUPPLY_CARDS.map((card, i) => (
                    <Link
                      key={card.href}
                      href={card.href}
                      className="st-card"
                      style={{ ["--st-i" as string]: i }}
                    >
                      <div className="st-card-top">
                        <span className="st-card-title">{card.title}</span>
                        <span className="dim" aria-hidden="true">→</span>
                      </div>
                      <p className="st-card-desc">{card.desc}</p>
                    </Link>
                  ))}
                </div>
              </div>
            )}
          </main>

          {!isSplit && (
            <aside className="st-inspector" ref={inspectorScroll.attach} data-lenis-prevent aria-label="Studio inspector">
            <div className="st-insp-box">
              <h3>Simple Markdown Shorthand</h3>
              <p className="st-card-desc">
                Any 1-line Goal or numbered checklist compiles cleanly to the verified kernel format.
              </p>
              <pre className="st-code mono">{`# Series A Readiness
Needs: financial CSV, stage
1. [Extract metrics][model][auto]
   - prompt: Compute burn & runway
   - locator: bb:sha256/...
   - group: draft
2. [Verify numbers][human][human:self]
   - check: $.runway_months > 0`}</pre>
            </div>

            <div className="st-insp-box">
              <h3>Rollout & Preflight</h3>
              <div className="st-kv">
                <span className="dim">Stage</span>
                <select className="st-rollout-select" value={rollout?.stage ?? "stable"}
                        style={{ border: 0, borderRadius: 8, padding: "4px 8px", background: "var(--paper)", color: "var(--ink)" }}
                        disabled={!editingId || rolloutBusy}
                        onChange={(e) => void saveRollout(e.target.value, rollout?.canary_pct ?? 100)}
                        aria-label="Rollout stage">
                  <option value="shadow_replay">Shadow replay</option>
                  <option value="micro_canary">Micro-canary</option>
                  <option value="stable">Stable</option>
                  <option value="rolled_back">Rolled back</option>
                </select>
              </div>
              <div className="st-kv">
                <span className="dim">Canary traffic</span>
                <span className="mono">{typeof rollout?.canary_pct === "number" ? `${rollout.canary_pct}%` : "0%"}</span>
              </div>
              {editingId && (
                <RolloutControls rollout={rollout} disabled={rolloutBusy}
                                 onSave={(stage, pct) => void saveRollout(stage, pct)} />
              )}
              <div className="st-kv">
                <span className="dim">Max nesting depth</span>
                <span className="mono">5 (cycle-checked)</span>
              </div>
              <div className="st-kv">
                <span className="dim">Canonical URNs</span>
                <span className="mono">human: · goal: · tool:</span>
              </div>
            </div>
          </aside>
          )}
        </div>
      )}

      <dialog
        ref={guideDialogRef}
        className="st-guide-dialog"
        data-lenis-prevent
        aria-labelledby="st-guide-title"
        onCancel={(e) => { e.preventDefault(); closeGuide(); }}
        onClick={(e) => { if (e.target === guideDialogRef.current) closeGuide(); }}
      >
        <div className="st-guide-frame">
          <header className="st-guide-head">
            <div>
              <span className="st-guide-kicker mono">Creator Studio · Quick Guide</span>
              <h2 id="st-guide-title">Build &amp; ship executable Ways</h2>
            </div>
            <button type="button" className="st-guide-close" aria-label="Close guide" onClick={closeGuide}>
              ×
            </button>
          </header>

          <div className="st-guide-body">
            <ol className="st-guide-steps">
              <li>
                <b>Write, upload, or import:</b> Author in the Guided Form, live-edit <code>procedure.md</code> / <code>goal.md</code>, drop an existing Markdown file, or import a GitHub repo.
              </li>
              <li>
                <b>Wire MCP tools &amp; models:</b> Switch any automated step to <b>Tool / MCP</b> to pick registered Exa, Parallel, Monid, or custom MCP tools, and pin models per step.
              </li>
              <li>
                <b>Submit &amp; earn:</b> Every step is verified automatically. Buyers run your Way in isolated rooms and you earn through monthly settlements.
              </li>
            </ol>

            <div className="st-guide-docs">
              <span className="st-rail-title mono">Relevant Documentation</span>
              <div className="st-guide-grid">
                {STUDIO_DOC_LINKS.map((item) => (
                  <Link
                    key={item.href}
                    href={item.href}
                    className="st-guide-doc-card"
                    onClick={closeGuide}
                  >
                    <div className="st-card-top">
                      <span className="st-guide-doc-title">{item.title}</span>
                      <span className="dim" aria-hidden="true">→</span>
                    </div>
                    <p className="st-card-desc">{item.desc}</p>
                  </Link>
                ))}
              </div>
            </div>
          </div>

          <footer className="st-guide-foot">
            <Link href="/docs" className="st-btn" onClick={closeGuide}>
              Open full Docs →
            </Link>
            <button type="button" className="st-btn st-btn-primary" onClick={closeGuide}>
              Got it, start building
            </button>
          </footer>
        </div>
      </dialog>
    </section>
  );
}
