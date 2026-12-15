"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { listPublicWaysPage, type PublicWay } from "@/lib/public-ways";
import { searchGoals, type PublicGoal } from "@/lib/public-goals";
import { MCP_ORIGIN } from "@/lib/connector";
import { springVars } from "@/lib/chat/spring";
import {
  GoalFeedCard,
  ProcedurePostCard,
  type FeedGoalCardItem,
} from "@/components/feed/TwitterFeed";
import "@/components/feed/feed.css";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

type GoalRelationNode = {
  id: string;
  canonical_name: string;
  description: string;
  status: string;
  confidence: number;
  procedure_count: number;
};

type GoalFeedFilter = "all" | "procedures" | "specializes" | "abstracts";

/**
 * Canonical Goal Page (`/goal/[id]`):
 * - Main column: Twitter-style feed containing Procedures for this Goal + its
 *   `Specializes` (more specific) and `Abstracts` (broader) Goals, with a Liquid Glass filter bar.
 * - Sticky right sidebar: Canonical Goal name, description, stats, `Abstracts`, `Specializes`,
 *   related Goals, and Submit CTA.
 */
export default function GoalPage({ id }: { id: string }) {
  const motionVars = useMemo(() => springVars(), []);

  const [goalName, setGoalName] = useState<string>("");
  const [goalDesc, setGoalDesc] = useState<string>("");
  const [ways, setWays] = useState<PublicWay[]>([]);
  const [specializes, setSpecializes] = useState<GoalRelationNode[]>([]);
  const [abstracts, setAbstracts] = useState<GoalRelationNode[]>([]);
  const [relatedGoals, setRelatedGoals] = useState<PublicGoal[]>([]);
  const [filter, setFilter] = useState<GoalFeedFilter>("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    async function loadGoal() {
      setLoading(true);
      setError(null);
      setSpecializes([]);
      setAbstracts([]);

      const params = new URLSearchParams(window.location.search);
      const qName = (params.get("name") || "").trim();
      const qDesc = (params.get("desc") || "").trim();
      const qGid = (params.get("gid") || "").trim();
      const decodedId = decodeURIComponent(id);
      let effectiveGoalId = UUID_RE.test(qGid) ? qGid : UUID_RE.test(decodedId) ? decodedId : "";

      if (qName) setGoalName(qName);
      if (qDesc) setGoalDesc(qDesc);

      // 0. Fetch canonical Goal detail + specializes / abstracts relations from backend
      let canonicalNameFromApi = "";
      let canonicalDescFromApi = "";
      const lookupId = effectiveGoalId || decodedId;
      if (UUID_RE.test(lookupId)) {
        try {
          const relRes = await fetch(
            `${MCP_ORIGIN}/v1/goals/public/${encodeURIComponent(lookupId)}`,
            { headers: { Accept: "application/json" }, cache: "no-store" },
          );
          if (relRes.ok) {
            const relBody = await relRes.json().catch(() => null);
            if (relBody && typeof relBody === "object") {
              if (relBody.goal?.id) effectiveGoalId = String(relBody.goal.id);
              if (relBody.goal?.canonical_name) canonicalNameFromApi = String(relBody.goal.canonical_name);
              if (relBody.goal?.description) canonicalDescFromApi = String(relBody.goal.description);
              if (live) {
                setSpecializes(Array.isArray(relBody.specializes) ? relBody.specializes : []);
                setAbstracts(Array.isArray(relBody.abstracts) ? relBody.abstracts : []);
              }
            }
          }
        } catch {
          /* non-fatal */
        }
      }

      // 1. Load Ways achieving this canonical goal_id
      let fetchedWays: PublicWay[] = [];
      if (effectiveGoalId) {
        const byGoal = await listPublicWaysPage("", 24, 0, effectiveGoalId);
        if (byGoal.kind === "ok" && byGoal.data.ways.length > 0) {
          fetchedWays = byGoal.data.ways;
        }
      }

      // 2. If `id` was a submission ID, fetch it + sibling Ways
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
                goal_name: String(sub.goal_name || canonicalNameFromApi || qName || "Goal"),
                description: String(sub.description || canonicalDescFromApi || qDesc || ""),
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
              const siblings = await listPublicWaysPage(single.goal_name, 16, 0, sub.goal_id || "");
              if (siblings.kind === "ok" && siblings.data.ways.length > 0) {
                const seen = new Set<string>([single.id]);
                fetchedWays = [single, ...siblings.data.ways.filter((w) => !seen.has(w.id))];
              } else {
                fetchedWays = [single];
              }
            }
          }
        } catch {
          /* fall through */
        }
      }

      // 3. Fallback search by name
      if (fetchedWays.length === 0 && (canonicalNameFromApi || qName)) {
        const byName = await listPublicWaysPage(canonicalNameFromApi || qName, 20, 0);
        if (byName.kind === "ok") fetchedWays = byName.data.ways;
      }

      if (!live) return;

      const resolvedTitle = canonicalNameFromApi || qName || fetchedWays[0]?.goal_name || "Goal";
      const resolvedDesc =
        canonicalDescFromApi ||
        qDesc ||
        fetchedWays[0]?.description ||
        "Procedures and verified outcomes contributed for this Goal.";
      setGoalName(resolvedTitle);
      setGoalDesc(resolvedDesc);
      setWays(fetchedWays);
      setLoading(false);

      if (resolvedTitle && resolvedTitle !== "Goal") {
        const rel = await searchGoals(resolvedTitle, 6);
        if (live && rel.kind === "ok") {
          setRelatedGoals(rel.data.filter((g) => g.id !== effectiveGoalId).slice(0, 5));
        }
      }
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

  const contributorCount = useMemo(() => {
    const names = new Set(
      ways.map((w) => w.creator?.sub || w.creator?.username || w.creator?.display_name || "creator"),
    );
    return names.size;
  }, [ways]);

  const specializesCards = useMemo<FeedGoalCardItem[]>(
    () =>
      specializes.map((g) => ({
        key: `spec-${g.id}`,
        name: g.canonical_name,
        description: g.description || "A more specific Goal specializing this Goal.",
        href: `/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`,
        procedureCount: g.procedure_count,
        relationLabel: "Specializes",
      })),
    [specializes],
  );

  const abstractsCards = useMemo<FeedGoalCardItem[]>(
    () =>
      abstracts.map((g) => ({
        key: `abs-${g.id}`,
        name: g.canonical_name,
        description: g.description || "A broader parent Goal that abstracts this Goal.",
        href: `/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`,
        procedureCount: g.procedure_count,
        relationLabel: "Abstracts",
      })),
    [abstracts],
  );

  const relationCards = useMemo(
    () => [...specializesCards, ...abstractsCards],
    [specializesCards, abstractsCards],
  );

  const feedItems = useMemo(() => {
    if (filter === "procedures") return ways.map((way) => ({ kind: "way" as const, way }));
    if (filter === "specializes") return specializesCards.map((goal) => ({ kind: "goal" as const, goal }));
    if (filter === "abstracts") return abstractsCards.map((goal) => ({ kind: "goal" as const, goal }));
    // Interleave Procedures with Specializes/Abstracts Goals so everything is visible in the main feed
    const out: Array<{ kind: "way"; way: PublicWay } | { kind: "goal"; goal: FeedGoalCardItem }> = [];
    let ri = 0;
    for (let wi = 0; wi < ways.length; wi++) {
      out.push({ kind: "way", way: ways[wi] });
      if ((wi + 1) % 2 === 0 && ri < relationCards.length) {
        out.push({ kind: "goal", goal: relationCards[ri++] });
      }
    }
    while (ri < relationCards.length) {
      out.push({ kind: "goal", goal: relationCards[ri++] });
    }
    return out;
  }, [filter, ways, specializesCards, abstractsCards, relationCards]);

  return (
    <section className="frame kf-goal-shell" style={motionVars}>
      {/* Main Twitter-style Goal Feed */}
      <div className="kf-goal-main">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
          <Link href="/task?view=twitter" className="kf-btn-glass">
            ← Back to feed
          </Link>
          <div style={{ display: "flex", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <span className="caption">
              {loading ? "Loading…" : `${ways.length} procedure${ways.length === 1 ? "" : "s"}`}
            </span>
            <Link
              href={`/submit?goal=${encodeURIComponent(goalName || id)}`}
              className="kf-btn-primary"
            >
              Submit a procedure
            </Link>
          </div>
        </div>

        {/* Filter strip for Procedures + Specializes + Abstracts right inside the Goal feed */}
        {!loading && (ways.length > 0 || relationCards.length > 0) && (
          <div className="kf-subfilter-row" role="group" aria-label="Filter Goal feed">
            {(
              [
                { id: "all", label: `All (${ways.length + relationCards.length})` },
                { id: "procedures", label: `Procedures (${ways.length})` },
                ...(specializes.length > 0 ? [{ id: "specializes", label: `Specializes (${specializes.length})` }] : []),
                ...(abstracts.length > 0 ? [{ id: "abstracts", label: `Abstracts (${abstracts.length})` }] : []),
              ] as Array<{ id: GoalFeedFilter; label: string }>
            ).map((f) => (
              <button
                key={f.id}
                type="button"
                className="kf-btn-glass"
                data-active={filter === f.id ? "true" : "false"}
                onClick={() => setFilter(f.id)}
              >
                {f.label}
              </button>
            ))}
          </div>
        )}

        {loading && <p className="caption" role="status">Loading Goal feed…</p>}
        {error && <p className="caption" style={{ color: "var(--critical, #b91c1c)" }}>{error}</p>}

        {!loading && feedItems.length === 0 && (
          <div className="kf-goal-card">
            <p className="kf-goal-desc">No procedures or related Goals found here yet.</p>
            <div>
              <Link
                href={`/submit?goal=${encodeURIComponent(goalName || id)}`}
                className="kf-btn-primary"
              >
                Submit the first procedure
              </Link>
            </div>
          </div>
        )}

        {feedItems.length > 0 && (
          <div className="kf-twitter-list kf-feed-stage">
            {feedItems.map((item) =>
              item.kind === "goal" ? (
                <GoalFeedCard key={item.goal.key} goal={item.goal} />
              ) : (
                <ProcedurePostCard key={item.way.id} way={item.way} hideGoalPill />
              ),
            )}
          </div>
        )}
      </div>

      {/* Sticky Right Sidebar: Canonical Goal, Abstracts, Specializes, & Related Goals */}
      <aside className="kf-goal-sidebar" aria-label="Goal details">
        <div className="kf-goal-card">
          <span className="kf-goal-kicker">Canonical Goal</span>
          <h1 className="kf-goal-name">{goalName || "Loading…"}</h1>
          <p className="kf-goal-desc">{goalDesc}</p>

          <div className="kf-goal-stats">
            <div className="kf-goal-stat">
              <strong>{ways.length}</strong>
              <span>Procedure{ways.length === 1 ? "" : "s"}</span>
            </div>
            <div className="kf-goal-stat">
              <strong>{contributorCount}</strong>
              <span>Creator{contributorCount === 1 ? "" : "s"}</span>
            </div>
          </div>

          <Link
            href={`/submit?goal=${encodeURIComponent(goalName || id)}`}
            className="kf-btn-primary"
            style={{ width: "100%", marginTop: 4 }}
          >
            Submit a procedure
          </Link>
        </div>

        {abstracts.length > 0 && (
          <div className="kf-goal-card">
            <span className="kf-goal-kicker">Abstracts (Broader Goals)</span>
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {abstracts.map((g) => (
                <Link
                  key={g.id}
                  href={`/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`}
                  className="kf-btn-glass"
                  style={{ justifyContent: "space-between", width: "100%" }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {g.canonical_name}
                  </span>
                  <span className="caption">{g.procedure_count}</span>
                </Link>
              ))}
            </div>
          </div>
        )}

        {specializes.length > 0 && (
          <div className="kf-goal-card">
            <span className="kf-goal-kicker">Specializes (More Specific Goals)</span>
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {specializes.map((g) => (
                <Link
                  key={g.id}
                  href={`/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`}
                  className="kf-btn-glass"
                  style={{ justifyContent: "space-between", width: "100%" }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {g.canonical_name}
                  </span>
                  <span className="caption">{g.procedure_count}</span>
                </Link>
              ))}
            </div>
          </div>
        )}

        {relatedGoals.length > 0 && (
          <div className="kf-goal-card">
            <span className="kf-goal-kicker">Related Goals</span>
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {relatedGoals.map((g) => (
                <Link
                  key={g.id}
                  href={`/goal/${encodeURIComponent(g.id)}?name=${encodeURIComponent(g.canonical_name)}&gid=${encodeURIComponent(g.id)}`}
                  className="kf-btn-glass"
                  style={{ justifyContent: "space-between", width: "100%" }}
                >
                  <span style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                    {g.canonical_name}
                  </span>
                  <span className="caption">{g.procedure_count}</span>
                </Link>
              ))}
            </div>
          </div>
        )}
      </aside>
    </section>
  );
}
