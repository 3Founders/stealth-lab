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

const TAB_ORDER: StudioTab[] = ["create", "ways", "supply"];

interface RolloutState {
  stage?: string;
  canary_pct?: number;
  updated_at?: string | null;
}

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
    title: "Earnings & Payouts",
    badge: "S05",
    desc: "Inspect held and payable balances from Way sales, verification bounties, and RazorpayX payouts.",
  },
  {
    href: "/review",
    title: "Expert Review & Verify Queue",
    badge: "S06",
    desc: "Claim parked human: steps or verify unverified Ways to earn verifier shares.",
  },
  {
    href: "/moderation/margins",
    title: "Unit Economics & Alerts",
    badge: "S08",
    desc: "Track GMV, inference gross margin, settlement drift, and 80% COGS alarms (admin).",
  },
  {
    href: "/account/billing",
    title: "Billing & Sponsorships",
    badge: "S09",
    desc: "Manage prepaid credits, plans, and contextual sponsorships on free runs.",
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
        <div className="st-canvas" style={{ maxWidth: 640 }}>
          <h2 style={{ fontSize: 22, marginBottom: 10 }}>Sign in to open Creator Studio</h2>
          <p className="st-card-desc" style={{ marginBottom: 16 }}>
            Author multi-step Ways, import GitHub repositories with upstream royalties, inspect rollouts, and manage your models, tools, and payouts.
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
              ref={slide('button[role="tab"]', '[aria-selected="true"]')}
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
              <Link href="/review" className="st-rail-link"><span>Review Queue</span><span aria-hidden="true">→</span></Link>
            </div>
          </aside>

          <main className="st-canvas" ref={canvasScroll.attach}>
            {tab === "create" && (
              <div key="create" className="st-pane" data-dir={dir}>
                <div className="st-section-head">
                  <h2>{editingId ? "Refine Way draft" : "Create a new Way"}</h2>
                  {editingId && (
                    <button type="button" className="st-btn" onClick={() => setEditingId(undefined)}>
                      + Start fresh draft
                    </button>
                  )}
                </div>
                <div className="submit-import">
                  <GithubImportDialog defaultMode="publish_way" />
                </div>
                <SubmitWay api={api} initial={editingId} key={editingId || "new"} />
                <div style={{ marginTop: 20 }}>
                  <ThumbnailSuggestion />
                </div>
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
                      You have not submitted a Way yet. Start with a 1-line Goal or import a GitHub repository.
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

          <aside className="st-inspector" aria-label="Studio inspector">
            <div className="st-insp-box">
              <h3>Simple Markdown Shorthand</h3>
              <p className="st-card-desc">
                Any 1-line Goal or numbered checklist compiles cleanly to the verified kernel format.
              </p>
              <pre className="st-code mono">{`# Series A Readiness
Needs: financial CSV, stage
1. [Extract metrics][model][auto]
   - group: draft
2. [Verify numbers][human][human:approve]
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
