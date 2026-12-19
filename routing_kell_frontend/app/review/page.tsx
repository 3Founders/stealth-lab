"use client";
/**
 * `/review` — the expert and verifier queue (S06 §3.7/§3.8).
 *
 * Two tabs, because they are two different jobs: a `human_jobs` row is a step in somebody's run that is waiting for a
 * person, and an unverified Way is a published procedure nobody has tested yet. Both are "work a reviewer can take";
 * neither is moderation. `/moderation` keeps its own queue for internal review and is not touched from here.
 *
 * The rows are risk-ordered by the server (`human_jobs.list_open`), so the queue does not re-sort what the ranking
 * already decided. Claiming is atomic on the server; a `409` here means another reviewer won the race, and the row is
 * reloaded rather than argued with.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { formatInrPaise } from "@/lib/money";
import AnimatedHeading from "@/components/AnimatedHeading";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { springVars } from "@/lib/chat/spring";
import { getSession, onSessionChange, type Session } from "@/lib/session";
import {
  claimLeft, reviewApi, rupees, ReviewError, type ReviewJob, type VerificationWay,
} from "@/lib/review-api";
import "@/app/review/review.css";

type Tab = "jobs" | "verify";

const TIER_LABEL: Record<string, string> = { high: "High risk", normal: "Normal", low: "Low" };

export default function ReviewQueuePage() {
  const router = useRouter();
  const slide = useSlideHighlight();
  const motionVars = useMemo(() => springVars(), []);
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [tab, setTab] = useState<Tab>("jobs");
  const [jobs, setJobs] = useState<ReviewJob[] | null>(null);
  const [ways, setWays] = useState<VerificationWay[] | null>(null);
  const [tier, setTier] = useState<string>("low");
  const [error, setError] = useState<string | null>(null);
  const [forbidden, setForbidden] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);

  useEffect(() => {
    // The tab is a URL parameter so a link can land on the verifier queue directly.
    const wanted = new URLSearchParams(window.location.search).get("tab");
    if (wanted === "verify") setTab("verify");
    getSession().then(setSession);
    const off = onSessionChange(setSession);
    return off;
  }, []);

  const load = useCallback(async () => {
    setError(null);
    setForbidden(false);
    try {
      if (tab === "jobs") {
        const got = await reviewApi.jobs();
        setJobs(got.jobs);
        setTier(got.tier);
      } else {
        const got = await reviewApi.verifications();
        setWays(got.ways);
      }
    } catch (e) {
      const status = (e as ReviewError).status;
      if (status === 401) { setSession(null); return; }
      if (status === 403) { setForbidden(true); return; }
      setError(String((e as Error)?.message || e));
    }
  }, [tab]);

  useEffect(() => { if (session) void load(); }, [session, load]);

  const chooseTab = (next: Tab) => {
    setTab(next);
    setJobs(null);
    setWays(null);
    window.history.replaceState(null, "", next === "verify" ? "/review?tab=verify" : "/review");
  };

  const claim = async (job: ReviewJob) => {
    setBusy(job.id);
    setError(null);
    try {
      await reviewApi.claim(job.id);
      router.push(`/review/${encodeURIComponent(job.id)}`);
    } catch (e) {
      // 409 is the lost race, not a failure: somebody else is working it. Reload so the row disappears honestly.
      if ((e as ReviewError).status === 409) {
        setError("Another reviewer claimed that one first. The queue is refreshed.");
        await load();
      } else {
        setError(String((e as Error)?.message || e));
      }
    } finally {
      setBusy(null);
    }
  };

  const claimWay = async (way: VerificationWay) => {
    setBusy(way.procedure_row_id);
    setError(null);
    try {
      await reviewApi.claimVerification(way.procedure_row_id);
      await load();
      setError("Claimed. The verification run is yours; its result appears in /review/mine.");
    } catch (e) {
      if ((e as ReviewError).status === 409) {
        setError("Somebody else is verifying that Way. The list is refreshed.");
        await load();
      } else {
        setError(String((e as Error)?.message || e));
      }
    } finally {
      setBusy(null);
    }
  };

  const rows = useMemo(() => (tab === "jobs" ? jobs : ways), [tab, jobs, ways]);

  return (
    <section className="rv-page frame grid" style={motionVars}>
      <header className="rv-head">
        <div className="marker caption"><b>REVIEW</b></div>
        <h1 className="display"><AnimatedHeading>Work waiting for a person</AnimatedHeading></h1>
        <p className="lead">
          Answer a step a run is paused on, or test a Way nobody has verified yet. You are paid per job; the user
          paid for the run.
        </p>
      </header>

      <div className="rv-tabs" role="tablist" aria-label="Review queues">
        <button
          type="button" role="tab" aria-selected={tab === "jobs"}
          data-active={tab === "jobs" || undefined}
          className="rv-tab"
          onClick={() => chooseTab("jobs")}
        >
          Steps waiting
        </button>
        <button
          type="button" role="tab" aria-selected={tab === "verify"}
          data-active={tab === "verify" || undefined}
          className="rv-tab"
          onClick={() => chooseTab("verify")}
        >
          Unverified Ways
        </button>
      </div>

      {session === undefined && <p className="rv-note" role="status">Checking your session…</p>}
      {session === null && (
        <p className="rv-note">
          <Link href="/sign-in?redirect=%2Freview">Sign in</Link> to take work from the queue.
        </p>
      )}
      {forbidden && (
        <p className="rv-note rv-bad" role="alert">
          This queue is for approved reviewers. Ask an admin to add you, then reload.
        </p>
      )}
      {error && <p className="rv-note" role="alert">{error}</p>}

      {session && !forbidden && rows === null && !error && (
        <p className="rv-note" role="status">Loading the queue…</p>
      )}

      {session && !forbidden && rows !== null && rows.length === 0 && (
        <p className="rv-note">
          No pending reviews{tab === "verify" ? " or unverified Ways" : ""}. New work appears here as runs pause.
        </p>
      )}

      {tab === "jobs" && jobs && jobs.length > 0 && (
        <ul className="rv-list" ref={slide('li[role="listitem"]')} aria-label="Steps waiting for a person">
          {jobs.map((job) => {
            const left = claimLeft(job.due_at);
            return (
              <li key={job.id} role="listitem" className="rv-row" data-tier={job.tier}>
                <div className="rv-row-main">
                  <h2>{job.title || `Step ${job.coord}`}</h2>
                  <p className="rv-row-brief">{job.brief || "A step is waiting for a person."}</p>
                  <p className="rv-row-meta">
                    <span className={`rv-tier rv-tier-${job.tier}`}>{TIER_LABEL[job.tier] || job.tier}</span>
                    <span>{rupees(job.reward_paise)}</span>
                    <span>step {job.coord}</span>
                    {left && <span>{left}</span>}
                  </p>
                </div>
                <button
                  type="button"
                  className="rv-primary"
                  disabled={busy === job.id}
                  onClick={() => void claim(job)}
                >
                  {busy === job.id ? "Claiming…" : "Claim"}
                </button>
              </li>
            );
          })}
        </ul>
      )}

      {tab === "verify" && ways && ways.length > 0 && (
        <ul className="rv-list" ref={slide('li[role="listitem"]')} aria-label="Unverified Ways">
          {ways.map((way) => (
            <li key={way.procedure_row_id} role="listitem" className="rv-row">
              <div className="rv-row-main">
                <h2>{way.name}</h2>
                <p className="rv-row-meta">
                  <span>{formatInrPaise(way.price_paise, { zeroLabel: "Free" })} to users</span>
                  <span>cost {formatInrPaise(way.measured_cost_paise, { zeroLabel: "Unmeasured" })}</span>
                  <span>{way.verifiers ?? 0} verifier{(way.verifiers ?? 0) === 1 ? "" : "s"}</span>
                </p>
              </div>
              <button
                type="button"
                className="rv-primary"
                disabled={busy === way.procedure_row_id}
                onClick={() => void claimWay(way)}
              >
                {busy === way.procedure_row_id ? "Claiming…" : "Verify"}
              </button>
            </li>
          ))}
        </ul>
      )}

      {session && <p className="rv-fine">Your tier: {tier}. Higher-risk steps need a higher tier.</p>}
    </section>
  );
}
