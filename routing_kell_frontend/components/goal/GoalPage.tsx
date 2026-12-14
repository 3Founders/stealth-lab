"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { listPublicWaysPage, type PublicWay } from "@/lib/public-ways";
import { searchGoals, type PublicGoal } from "@/lib/public-goals";
import { MCP_ORIGIN } from "@/lib/connector";
import { springVars } from "@/lib/chat/spring";
import FilePick, { type ReadResult } from "@/components/chat/FilePick";
import { ProcedurePostCard } from "@/components/feed/TwitterFeed";
import "@/components/feed/feed.css";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Canonical Goal Page (`/goal/[id]`):
 * - Main column: Twitter-style procedure & outcome feed (reusing `ProcedurePostCard`)
 *   plus a Goal submission composer with canonical `FilePick` media/file attachment.
 * - Sticky right sidebar: Canonical Goal name, description, stats, related Goals, and Submit CTA.
 */
export default function GoalPage({ id }: { id: string }) {
  const router = useRouter();
  const motionVars = useMemo(() => springVars(), []);

  const [goalName, setGoalName] = useState<string>("");
  const [goalDesc, setGoalDesc] = useState<string>("");
  const [ways, setWays] = useState<PublicWay[]>([]);
  const [relatedGoals, setRelatedGoals] = useState<PublicGoal[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Composer state for sharing a procedure / attaching an image or deliverable preview
  const [note, setNote] = useState("");
  const [attached, setAttached] = useState<{ name: string; type: string; dataUrl: string | null } | null>(null);

  useEffect(() => {
    let live = true;
    async function loadGoal() {
      setLoading(true);
      setError(null);

      const params = new URLSearchParams(window.location.search);
      const qName = (params.get("name") || "").trim();
      const qDesc = (params.get("desc") || "").trim();
      const qGid = (params.get("gid") || "").trim();
      const decodedId = decodeURIComponent(id);
      const effectiveGoalId = UUID_RE.test(qGid) ? qGid : UUID_RE.test(decodedId) ? decodedId : "";

      if (qName) setGoalName(qName);
      if (qDesc) setGoalDesc(qDesc);

      // 1. Try loading Ways by canonical goal_id first
      let fetchedWays: PublicWay[] = [];
      if (effectiveGoalId) {
        const byGoal = await listPublicWaysPage("", 24, 0, effectiveGoalId);
        if (byGoal.kind === "ok" && byGoal.data.ways.length > 0) {
          fetchedWays = byGoal.data.ways;
        }
      }

      // 2. If `id` was a submission ID (when a Way had no explicit goal_id), fetch that submission
      //    and also find sibling Ways sharing the same Goal name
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
                goal_name: String(sub.goal_name || qName || "Goal"),
                description: String(sub.description || qDesc || ""),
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
              if (!qName && single.goal_name) setGoalName(single.goal_name);
              if (!qDesc && single.description) setGoalDesc(single.description);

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
          /* fall through to search */
        }
      }

      // 3. Fallback: search by qName if still empty
      if (fetchedWays.length === 0 && qName) {
        const byName = await listPublicWaysPage(qName, 20, 0);
        if (byName.kind === "ok") fetchedWays = byName.data.ways;
      }

      if (!live) return;

      const resolvedTitle = qName || fetchedWays[0]?.goal_name || "Goal";
      const resolvedDesc =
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

  function openSubmitWithGoal(e: React.FormEvent) {
    e.preventDefault();
    const params = new URLSearchParams();
    if (goalName) params.set("goal", goalName);
    if (note.trim()) params.set("summary", note.trim());
    router.push(`/submit?${params.toString()}`);
  }

  return (
    <section className="frame kf-goal-shell" style={motionVars}>
      {/* Main Twitter-style Goal Feed */}
      <div className="kf-goal-main">
        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
          <Link href="/task?view=twitter" className="kf-btn-glass">
            ← Back to feed
          </Link>
          <span className="caption">
            {loading ? "Loading procedures…" : `${ways.length} procedure${ways.length === 1 ? "" : "s"} for this Goal`}
          </span>
        </div>

        {/* Share a procedure / attach image or output preview composer */}
        <form className="kf-goal-composer" onSubmit={openSubmitWithGoal}>
          <textarea
            className="kf-textarea"
            value={note}
            onChange={(e) => setNote(e.target.value)}
            placeholder={`Share a procedure or verified outcome for “${goalName || "this Goal"}”…`}
            rows={2}
          />
          {attached && (
            <div className="kf-attached-preview">
              {attached.dataUrl && attached.type.startsWith("image/") && (
                <img src={attached.dataUrl} alt={attached.name} />
              )}
              <span style={{ flex: 1, minWidth: 0, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                {attached.name}
              </span>
              <button
                type="button"
                className="kf-btn-glass"
                onClick={() => setAttached(null)}
              >
                Remove
              </button>
            </div>
          )}
          <div className="kf-goal-composer-foot">
            <FilePick
              compact
              as="url"
              accept="image/*,.pdf,.md,.txt"
              label="Attach image or output"
              value={attached?.name}
              onClear={() => setAttached(null)}
              onChange={(_, results: ReadResult[]) => {
                const first = results[0];
                if (!first) return;
                setAttached({
                  name: first.file.name,
                  type: first.file.type || "",
                  dataUrl: typeof first.result === "string" ? first.result : null,
                });
              }}
            />
            <button type="submit" className="kf-btn-primary">
              Post procedure
            </button>
          </div>
        </form>

        {loading && <p className="caption" role="status">Loading Goal feed…</p>}
        {error && <p className="caption" style={{ color: "var(--critical, #b91c1c)" }}>{error}</p>}

        {!loading && ways.length === 0 && (
          <div className="kf-goal-card">
            <p className="kf-goal-desc">No procedures have been published for this Goal yet.</p>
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

        {ways.length > 0 && (
          <div className="kf-twitter-list kf-feed-stage">
            {ways.map((way) => (
              <ProcedurePostCard key={way.id} way={way} hideGoalPill />
            ))}
          </div>
        )}
      </div>

      {/* Sticky Right Sidebar: Canonical Goal Name, Description, Stats, & Related Goals */}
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
