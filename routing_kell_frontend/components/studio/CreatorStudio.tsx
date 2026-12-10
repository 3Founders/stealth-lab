"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import AnimatedHeading from "@/components/AnimatedHeading";
import SubmitWay from "@/components/submit/SubmitWay";
import ThumbnailSuggestion from "@/components/submit/ThumbnailSuggestion";
import GithubImportDialog from "@/components/trial/GithubImportDialog";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { useSmoothScroll } from "@/components/chat/useSmoothScroll";
import { springVars } from "@/lib/chat/spring";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";
import { submissionsApi, type SubmissionRow } from "@/lib/submissions-api";
import "./studio.css";

type StudioTab = "create" | "ways" | "supply";
type AuthorMode = "guided" | "markdown";
type DocKind = "procedure" | "goal";

const TAB_ORDER: StudioTab[] = ["create", "ways", "supply"];

interface RolloutState {
  stage?: string;
  canary_pct?: number;
  updated_at?: string | null;
}

const DEFAULT_PROCEDURE_MD = `# Series A Readiness for Biotech
Goal: Series A Readiness for Biotech
Needs: financial_csv (file), stage (Seed or Series A)

## Steps
1. [Extract metrics and runway][model][auto]
   - prompt: Parse the uploaded financial CSV and compute burn, runway months, and cohort margins.
   - group: draft
2. [Tighten narrative for clinical milestones][model][auto]
   - prompt: Draft a concise Series A memo tailored to biotech investors.
   - group: draft
   - check: $.runway_months > 0
3. [Self-check assumptions][human][human:self]
   - assignee: buyer
`;

const DEFAULT_GOAL_MD = `# Series A Readiness for Biotech

## Verify
1. [Check runway and clinical milestones][model][auto]
   - check: $.verified == true
`;

const SUPPLY_CARDS = [
  {
    href: "/account/models",
    title: "Models & BYO Keys",
    badge: "S03",
    desc: "List specialized models (DeepInfra, Hinoki, Hugging Face, custom endpoints) or manage your own API keys.",
  },
  {
    href: "/account/tools",
    title: "Registered Tools & MCP",
    badge: "S04",
    desc: "Register remote MCP or HTTPS tools with pinned manifests, host-bound credentials, and OAuth.",
  },
  {
    href: "/account/earnings",
    title: "Earnings & Settlements",
    badge: "S05",
    desc: "Track estimated earnings, monthly reconciled statements, and scheduled payouts to your bank or UPI.",
  },
  {
    href: "/account/billing",
    title: "Billing & Sponsorships",
    badge: "S09",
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

export default function CreatorStudio() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [tab, setTab] = useState<StudioTab>("create");
  const [authorMode, setAuthorMode] = useState<AuthorMode>("guided");
  const [docKind, setDocKind] = useState<DocKind>("procedure");
  const [procedureMd, setProcedureMd] = useState(DEFAULT_PROCEDURE_MD);
  const [goalMd, setGoalMd] = useState(DEFAULT_GOAL_MD);
  const [mdStatus, setMdStatus] = useState<string | null>(null);
  const [dir, setDir] = useState<"next" | "prev">("next");
  const [editingId, setEditingId] = useState<string | undefined>(undefined);
  const [ways, setWays] = useState<SubmissionRow[]>([]);
  const [waysState, setWaysState] = useState<"idle" | "loading" | "ok" | "error">("idle");
  const [waysError, setWaysError] = useState<string>("");
  const [rollout, setRollout] = useState<RolloutState | null>(null);

  const api = useMemo(() => submissionsApi({ token: getAccessToken }), []);
  const slide = useSlideHighlight();
  const railScroll = useSmoothScroll();
  const canvasScroll = useSmoothScroll();
  const inspectorScroll = useSmoothScroll();
  const vars = useMemo(() => springVars(), []);
  const prevTab = useRef<StudioTab>("create");

  useEffect(() => {
    void getSession().then(setSession);
    const params = new URLSearchParams(window.location.search);
    const id = params.get("id");
    const t = params.get("tab") as StudioTab | null;
    if (id) setEditingId(id);
    if (t && TAB_ORDER.includes(t)) {
      prevTab.current = t;
      setTab(t);
    }
    return onSessionChange(setSession);
  }, []);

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

  const switchTab = (next: StudioTab) => {
    if (next === tab) return;
    setDir(TAB_ORDER.indexOf(next) >= TAB_ORDER.indexOf(prevTab.current) ? "next" : "prev");
    prevTab.current = next;
    setTab(next);
    canvasScroll.scrollTo(0);
  };

  const openForEdit = (id: string) => {
    setEditingId(id);
    switchTab("create");
  };

  const activeMd = docKind === "procedure" ? procedureMd : goalMd;
  const setActiveMd = (value: string) => {
    setMdStatus(null);
    if (docKind === "procedure") setProcedureMd(value);
    else setGoalMd(value);
  };

  const copyMarkdown = async () => {
    try {
      await navigator.clipboard.writeText(activeMd);
      setMdStatus(`Copied ${docKind}.md to clipboard.`);
    } catch {
      setMdStatus("Could not copy automatically — select the text and copy.");
    }
  };

  const downloadMarkdown = () => {
    const blob = new Blob([activeMd], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = docKind === "procedure" ? "procedure.md" : "goal.md";
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    setMdStatus(`Downloaded ${docKind}.md.`);
  };

  return (
    <section className="frame st-page" style={vars}>
      <header className="st-head">
        <div>
          <div className="marker caption"><b>CREATOR STUDIO</b></div>
          <h1 className="display" style={{ marginTop: 8 }}>
            <AnimatedHeading>Build, test, and ship Ways.</AnimatedHeading>
          </h1>
        </div>
        <div className="st-head-meta">
          <span className="st-pill">
            <span className="st-pill-dot" aria-hidden="true" />
            Canonical <code className="mono">human:</code> · <code className="mono">goal:</code> · <code className="mono">tool:</code>
          </span>
          <Link href="/task" className="st-btn">Browse Goals →</Link>
        </div>
      </header>

      {session === undefined && (
        <p className="small dim" role="status">Checking your session…</p>
      )}

      {session === null && (
        <div className="st-canvas" style={{ maxWidth: 640, height: "auto" }}>
          <h2 style={{ fontSize: 22, marginBottom: 10 }}>Sign in to open Creator Studio</h2>
          <p className="st-card-desc" style={{ marginBottom: 16 }}>
            Author multi-step Ways visually or in procedure.md / goal.md, import GitHub repositories with upstream royalties, and manage your models, tools, and settlements.
          </p>
          <Link href="/sign-in?redirect=/studio" className="st-btn st-btn-primary">Sign in to Studio</Link>
        </div>
      )}

      {session && (
        <div className="st-shell">
          <aside className="st-rail" ref={railScroll.attach} aria-label="Studio navigation">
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
                <span>{editingId ? "Edit Way" : "Author Way"}</span>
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
            </div>
          </aside>

          <main className="st-canvas" ref={canvasScroll.attach}>
            {tab === "create" && (
              <div key="create" className="st-pane" data-dir={dir}>
                <div className="st-section-head">
                  <h2>{editingId ? "Refine Way draft" : "Create a new Way"}</h2>
                  <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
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
                    {editingId && (
                      <button type="button" className="st-btn" onClick={() => setEditingId(undefined)}>
                        + Start fresh
                      </button>
                    )}
                  </div>
                </div>

                {authorMode === "guided" ? (
                  <>
                    <div className="submit-import">
                      <GithubImportDialog defaultMode="publish_way" />
                    </div>
                    <SubmitWay api={api} initial={editingId} key={editingId || "new"} />
                    <div style={{ marginTop: 20 }}>
                      <ThumbnailSuggestion />
                    </div>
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
                      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                        <button type="button" className="st-btn" onClick={() => void copyMarkdown()}>Copy</button>
                        <button type="button" className="st-btn st-btn-primary" onClick={downloadMarkdown}>
                          Download {docKind}.md
                        </button>
                      </div>
                    </div>
                    <textarea
                      className="st-md-area mono"
                      aria-label={`${docKind}.md editor`}
                      value={activeMd}
                      onChange={(e) => setActiveMd(e.target.value)}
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
                  <h2>Your Ways</h2>
                  <button type="button" className="st-btn" onClick={() => void loadWays()}>
                    Refresh
                  </button>
                </div>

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
                    {ways.map((row, i) => (
                      <li
                        key={row.id}
                        className="st-way-row"
                        style={{ ["--st-i" as string]: i }}
                      >
                        <div style={{ minWidth: 0 }}>
                          <div className="st-card-title">{row.goal_name}</div>
                          <div className="st-card-desc mono" style={{ fontSize: 12, marginTop: 4 }}>
                            {row.steps} steps · {formatPrice(row)}
                            {row.rejected > 0 ? ` · ${row.rejected} needs fix` : ""}
                          </div>
                        </div>
                        <div className="st-way-actions">
                          <span className="st-status" data-state={row.status}>{row.status.replace("_", " ")}</span>
                          <button type="button" className="st-btn" onClick={() => openForEdit(row.id)}>
                            Open in Studio
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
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
                        <span className="st-tab-count mono">{card.badge}</span>
                      </div>
                      <p className="st-card-desc">{card.desc}</p>
                    </Link>
                  ))}
                </div>
              </div>
            )}
          </main>

          <aside className="st-inspector" ref={inspectorScroll.attach} aria-label="Studio inspector">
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
                <span className="mono">{rollout?.stage ?? (editingId ? "draft" : "new draft")}</span>
              </div>
              <div className="st-kv">
                <span className="dim">Canary traffic</span>
                <span className="mono">{typeof rollout?.canary_pct === "number" ? `${rollout.canary_pct}%` : "0%"}</span>
              </div>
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
        </div>
      )}
    </section>
  );
}
