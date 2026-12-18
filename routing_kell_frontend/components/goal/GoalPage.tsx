"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import LoadMore from "@/components/LoadMore";
import { listPublicWaysPage, type PublicWay } from "@/lib/public-ways";
import { MCP_ORIGIN } from "@/lib/connector";
import { priceLabel } from "@/lib/way-rate";
import { springVars } from "@/lib/chat/spring";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { outputSnippetOf, useWayFeedDetails } from "@/lib/feed-enrichment";
import {
  ArrowLeftIcon,
  ArrowRightIcon,
  FileDocIcon,
  PlayProcedureIcon,
} from "@/components/feed/FeedIcons";
import DiscriminatedThreadPanel from "@/components/feed/DiscriminatedThreadPanel";
import "@/components/feed/feed.css";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

type GoalRelationNode = {
  id: string;
  canonical_name: string;
  procedure_count: number;
};

/** Hover output preview panel showing the outputs attached on the hovered procedure's Solution page. */
function HoveredOutputPreview({ way }: { way: PublicWay }) {
  const { details } = useWayFeedDetails(way.id);
  const snippet = outputSnippetOf(details.sample_run);
  const authorImage =
    details.output?.thumb_url ||
    (details.thumbSource === "custom" ? details.thumbUrl || way.thumb_url || null : null);
  const creator = way.creator?.display_name || way.creator?.username || "kell creator";

  return (
    <div key={way.id} className="kf-hover-preview">
      <div className="kf-attach-meta">
        <span style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
          <FileDocIcon size={13} />
          Attached Output
        </span>
        <span>{creator}</span>
      </div>

      {!details.loaded && <p className="caption" style={{ margin: 0 }}>Loading output preview…</p>}

      {authorImage && (
        <div className="kf-attach-media">
          <img src={authorImage} alt={`${way.goal_name} attached output`} />
        </div>
      )}

      {details.loaded && (snippet || details.output) ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <div className="kf-attach-meta">
            <span>
              {details.output?.kind === "pdf" || snippet?.pdfUrl
                ? "PDF Deliverable"
                : `${(snippet?.kind || details.output?.kind || "Output").toUpperCase()}`}
            </span>
            {snippet && snippet.count > 1 && <span>{snippet.count} deliverables</span>}
          </div>
          <p className="kf-attach-snippet">
            {snippet?.text || details.output?.title || "Verified output attached."}
          </p>
        </div>
      ) : details.loaded && !authorImage ? (
        <p className="caption" style={{ margin: 0 }}>No output preview attached for this procedure yet.</p>
      ) : null}

      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, paddingTop: 4 }}>
        <Link href={`/solution/${encodeURIComponent(way.id)}`} className="kf-nav-pill">
          Open solution
        </Link>
        <Link href={`/way/${encodeURIComponent(way.id)}`} className="kf-btn-primary">
          <PlayProcedureIcon />
          <span>Run</span>
        </Link>
      </div>
    </div>
  );
}

/**
 * Part 3 — The Goal Page (`/goal/[id]`):
 * Minimal continuous layout: just the Goal title + ranked list of procedures.
 * Hovering over any procedure reveals the outputs attached on its Solution page.
 */
export default function GoalPage({ id }: { id: string }) {
  const motionVars = useMemo(() => springVars(), []);
  const slide = useSlideHighlight();
  const [goalName, setGoalName] = useState<string>("");
  const [ways, setWays] = useState<PublicWay[]>([]);
  const [specializes, setSpecializes] = useState<GoalRelationNode[]>([]);
  const [abstracts, setAbstracts] = useState<GoalRelationNode[]>([]);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [discussingProcedureId, setDiscussingProcedureId] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pageCtx = useRef({ query: "", goalId: "", offset: 0, busy: false });

  useEffect(() => {
    let live = true;
    async function loadGoal() {
      setLoading(true);
      setError(null);
      setSpecializes([]);
      setAbstracts([]);

      const params = new URLSearchParams(window.location.search);
      const qName = (params.get("name") || "").trim();
      const qGid = (params.get("gid") || "").trim();
      const decodedId = decodeURIComponent(id);
      let effectiveGoalId = UUID_RE.test(qGid) ? qGid : UUID_RE.test(decodedId) ? decodedId : "";

      if (qName) setGoalName(qName);

      let canonicalName = "";
      const lookupId = effectiveGoalId || decodedId;
      if (UUID_RE.test(lookupId)) {
        try {
          const relRes = await fetch(
            `${MCP_ORIGIN}/v1/goals/public/${encodeURIComponent(lookupId)}`,
            { headers: { Accept: "application/json" }, cache: "no-store" },
          );
          if (relRes.ok) {
            const relBody = await relRes.json().catch(() => null);
            if (relBody?.goal?.id) effectiveGoalId = String(relBody.goal.id);
            if (relBody?.goal?.canonical_name) canonicalName = String(relBody.goal.canonical_name);
            if (live) {
              setSpecializes(Array.isArray(relBody?.specializes) ? relBody.specializes : []);
              setAbstracts(Array.isArray(relBody?.abstracts) ? relBody.abstracts : []);
            }
          }
        } catch {
          /* non-fatal */
        }
      }

      let fetchedWays: PublicWay[] = [];
      let nextHasMore = false;
      let nextOffset = 0;
      let pageQuery = "";
      let pageGoalId = "";
      if (effectiveGoalId) {
        const byGoal = await listPublicWaysPage("", 16, 0, effectiveGoalId);
        if (byGoal.kind === "ok" && byGoal.data.ways.length > 0) {
          fetchedWays = byGoal.data.ways;
          nextHasMore = byGoal.data.hasMore;
          nextOffset = byGoal.data.nextOffset;
          pageGoalId = effectiveGoalId;
        }
      }

      if (fetchedWays.length === 0) {
        try {
          const subRes = await fetch(
            `${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(decodedId)}`,
            { headers: { Accept: "application/json" }, cache: "no-store" },
          );
          if (subRes.ok) {
            const sub = await subRes.json().catch(() => null);
            if (sub && typeof sub === "object") {
              const single: PublicWay = {
                id: String(sub.id || decodedId),
                goal_name: String(sub.goal_name || canonicalName || qName || "Goal"),
                description: String(sub.description || ""),
                mode: String(sub.mode || "publish_way"),
                mode_label: String(sub.mode_label || "Way"),
                status: String(sub.status || "approved"),
                created_at: String(sub.created_at || ""),
                parent_procedure_id: sub.parent_procedure_id ?? null,
                price_paise: typeof sub.price_paise === "number" ? sub.price_paise : null,
                price_currency: String(sub.price_currency || "INR"),
                step_count: Number(sub.step_count || (Array.isArray(sub.steps) ? sub.steps.length : 0)),
                thumb_url: sub.thumb_url ?? null,
                creator: sub.creator ?? null,
              };
              const siblings = await listPublicWaysPage(single.goal_name, 20, 0, sub.goal_id || "");
              if (siblings.kind === "ok" && siblings.data.ways.length > 0) {
                const seen = new Set<string>([single.id]);
                fetchedWays = [single, ...siblings.data.ways.filter((w) => !seen.has(w.id))];
              } else {
                fetchedWays = [single];
              }
            }
          }
        } catch {
          /* ignore */
        }
      }

      if (fetchedWays.length === 0 && (canonicalName || qName)) {
        const term = canonicalName || qName;
        const byName = await listPublicWaysPage(term, 16, 0);
        if (byName.kind === "ok") {
          fetchedWays = byName.data.ways;
          nextHasMore = byName.data.hasMore;
          nextOffset = byName.data.nextOffset;
          pageQuery = term;
        }
      }

      if (!live) return;

      const ranked = [...fetchedWays].sort((a, b) => {
        const aApp = a.status === "approved" ? 1 : 0;
        const bApp = b.status === "approved" ? 1 : 0;
        if (bApp !== aApp) return bApp - aApp;
        return (b.step_count || 0) - (a.step_count || 0);
      });

      pageCtx.current = { query: pageQuery, goalId: pageGoalId, offset: nextOffset, busy: false };
      setGoalName(canonicalName || qName || ranked[0]?.goal_name || "Goal");
      setWays(ranked);
      setHasMore(nextHasMore);
      setHoveredId(ranked[0]?.id ?? null);
      setLoading(false);
    }

    void loadGoal().catch(() => {
      if (live) {
        setError("Could not load this Goal right now.");
        setLoading(false);
      }
    });
    return () => {
      live = false;
    };
  }, [id]);

  const loadMoreWays = useCallback(async () => {
    const ctx = pageCtx.current;
    if (ctx.busy || !hasMore) return;
    ctx.busy = true;
    setLoadingMore(true);
    const page = await listPublicWaysPage(ctx.query, 16, ctx.offset, ctx.goalId);
    ctx.busy = false;
    setLoadingMore(false);
    if (page.kind !== "ok") return;
    ctx.offset = page.data.nextOffset;
    setHasMore(page.data.hasMore);
    setWays((prev) => {
      const seen = new Set(prev.map((w) => w.id));
      return [...prev, ...page.data.ways.filter((w) => !seen.has(w.id))];
    });
  }, [hasMore]);

  const activeWay = ways.find((w) => w.id === hoveredId) || ways[0] || null;
  const firstSpec = specializes[0] || null;
  const firstAbs = abstracts[0] || null;

  return (
    <section className="frame kf-split-shell kf-feed-stage" style={motionVars}>
      {/* Main Column: Just the Goal Title + Ranked Procedures List */}
      <div className="kf-sol-main">
        {(firstSpec || firstAbs) && (
          <nav className="kf-rel-bar" aria-label="Goal hierarchy">
            {firstSpec ? (
              <Link
                href={`/goal/${encodeURIComponent(firstSpec.id)}?name=${encodeURIComponent(firstSpec.canonical_name)}&gid=${encodeURIComponent(firstSpec.id)}`}
                className="kf-rel-arrow"
              >
                <ArrowLeftIcon />
                <span>Specializes · {firstSpec.canonical_name}</span>
              </Link>
            ) : <span />}
            {firstAbs && (
              <Link
                href={`/goal/${encodeURIComponent(firstAbs.id)}?name=${encodeURIComponent(firstAbs.canonical_name)}&gid=${encodeURIComponent(firstAbs.id)}`}
                className="kf-rel-arrow"
              >
                <span>{firstAbs.canonical_name} · Generalises</span>
                <ArrowRightIcon />
              </Link>
            )}
          </nav>
        )}

        <div style={{ display: "flex", alignItems: "baseline", justifyContent: "space-between", gap: 14, flexWrap: "wrap", marginBottom: 18 }}>
          <h1 className="kf-sol-title" style={{ margin: 0 }}>{goalName || "Loading…"}</h1>
          <Link href={`/submit?goal=${encodeURIComponent(goalName || id)}`} className="kf-nav-pill">
            + Submit procedure
          </Link>
        </div>

        {loading && <p className="caption" role="status">Loading ranked procedures…</p>}
        {error && <p className="caption" style={{ color: "var(--critical, #b91c1c)" }}>{error}</p>}

        {!loading && ways.length === 0 && (
          <p className="caption">No procedures published for this Goal yet.</p>
        )}

        {ways.length > 0 && (
          <ol
            ref={slide(".kf-ranked-row")}
            className="kf-ranked-list kell-slide"
            aria-label="Ranked procedures"
          >
            {ways.map((w, idx) => {
              const price = w.price_paise && w.price_paise > 0 ? priceLabel(w.price_paise, w.price_currency) : "Free";
              const creator = w.creator?.display_name || w.creator?.username || "kell creator";
              const isHovered = activeWay?.id === w.id;
              return (
                <li
                  key={w.id}
                  onMouseEnter={() => setHoveredId(w.id)}
                  onFocus={() => setHoveredId(w.id)}
                >
                  <div className="kf-ranked-row" data-hovered={isHovered ? "true" : "false"} data-active={isHovered ? "true" : undefined}>
                    <span className="kf-rank-num">#{idx + 1}</span>
                    <Link
                      href={`/solution/${encodeURIComponent(w.id)}`}
                      style={{ minWidth: 0, textDecoration: "none", color: "inherit" }}
                    >
                      <p className="kf-ranked-title">{w.goal_name}</p>
                      <div className="kf-ranked-sub">
                        {creator} · {w.step_count} step{w.step_count === 1 ? "" : "s"} · {price}
                      </div>
                    </Link>
                    <div className="kf-ranked-actions">
                      <button
                        type="button"
                        className="kf-nav-pill"
                        onClick={() =>
                          setDiscussingProcedureId((cur) => (cur === w.id ? null : w.id))
                        }
                        aria-expanded={discussingProcedureId === w.id}
                        aria-label={`Discuss procedure ${w.goal_name}`}
                      >
                        Discuss
                      </button>
                      <Link
                        href={`/way/${encodeURIComponent(w.id)}`}
                        className="kf-nav-pill"
                        title="Open procedure to buy or run"
                        aria-label={`Open procedure ${w.goal_name}`}
                      >
                        <PlayProcedureIcon size={12} />
                      </Link>
                    </div>
                  </div>
                  {discussingProcedureId === w.id && (
                    <div className="kf-thread-drawer">
                      <DiscriminatedThreadPanel
                        subjectType="procedure"
                        subjectId={w.id}
                        heading={`Procedure discussion · ${w.goal_name}`}
                        placeholder="Share version-specific results, reproducible issues, or questions…"
                      />
                    </div>
                  )}
                </li>
              );
            })}
          </ol>
        )}

        {!loading && (
          <LoadMore
            hasMore={hasMore}
            busy={loadingMore}
            onMore={loadMoreWays}
            label="more procedures"
          />
        )}

        {/* Goal Directory Discussion — strictly bound to canonical goal_id, never to first ranked procedure */}
        <DiscriminatedThreadPanel
          subjectType="goal"
          subjectId={id}
          heading="Goal discussion (problem, constraints & benchmarks)"
          placeholder="Discuss requirements, benchmarks, or compare approaches across procedures…"
        />
      </div>

      {/* Right Column: Live Hover Output Preview */}
      <aside className="kf-rail-sticky" aria-label="Procedure output preview">
        <span className="kf-rail-kicker">Output preview (hover a procedure)</span>
        {activeWay ? (
          <HoveredOutputPreview way={activeWay} />
        ) : (
          <p className="caption">Hover over a procedure on the left to inspect its attached output.</p>
        )}
      </aside>
    </section>
  );
}
