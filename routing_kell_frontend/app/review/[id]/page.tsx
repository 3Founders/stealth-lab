"use client";
/**
 * `/review/[id]` — one job, as a console (S06 §3.7).
 *
 * Three columns because that is what the work needs at once: what is being asked and the evidence for it on the left,
 * the form on the right, and the audit log underneath. The job arrives in one request (`evidence` is colocated by the
 * server), so nothing here fans out into a waterfall.
 *
 * A reviewer is not the buyer: the claim grants a `way_run_acl` reviewer row, which is enough to answer this step and
 * not enough to edit the run. That is the kernel's rule, and this page does not offer anything the kernel would refuse.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import AnimatedHeading from "@/components/AnimatedHeading";
import HumanForm, { hasFields, type FormSchema } from "@/components/review/HumanForm";
import { springVars } from "@/lib/chat/spring";
import { getSession, onSessionChange, type Session } from "@/lib/session";
import { claimLeft, reviewApi, rupees, ReviewError, type Decision, type ReviewJob } from "@/lib/review-api";
import "@/app/review/review.css";

const DECISION_LABEL: Record<string, string> = {
  claim: "Claimed", release: "Released", answer: "Answered", escalate: "Escalated", expire: "Expired",
};

/** Evidence, rendered without assuming its shape: text, links, lists, and JSON for anything structured. */
function Evidence({ evidence }: { evidence?: Record<string, unknown> | null }) {
  const entries = Object.entries(evidence || {}).filter(([, value]) => value !== null && value !== undefined && value !== "");
  if (!entries.length) return <p className="rv-note">No evidence was attached to this step.</p>;
  return (
    <dl className="rv-evidence">
      {entries.map(([key, value]) => (
        <div key={key} className="rv-evidence-row">
          <dt>{key.replace(/[_-]+/g, " ")}</dt>
          <dd>
            {typeof value === "string" && /^https?:\/\//.test(value) ? (
              <a href={value} target="_blank" rel="noreferrer noopener">{value}</a>
            ) : typeof value === "string" ? (
              value
            ) : Array.isArray(value) ? (
              <ul>{value.map((item, i) => <li key={i}>{typeof item === "string" ? item : JSON.stringify(item)}</li>)}</ul>
            ) : (
              <pre>{JSON.stringify(value, null, 2)}</pre>
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
}

function Timeline({ job }: { job: ReviewJob }) {
  // The server's append-only log when it is included; otherwise the job's own timestamps, which are facts rather than
  // an invented history.
  const decisions: Decision[] = Array.isArray(job.decisions) ? job.decisions : [];
  const derived: Decision[] = decisions.length
    ? decisions
    : [
        job.created_at ? { kind: "open", at: job.created_at } : null,
        job.claimed_at ? { kind: "claim", at: job.claimed_at, decided_by: job.claimed_by } : null,
        job.answered_at ? { kind: "answer", at: job.answered_at } : null,
      ].filter(Boolean) as Decision[];
  if (!derived.length) return null;
  return (
    <ol className="rv-timeline">
      {derived.map((decision, index) => (
        <li key={`${decision.kind}-${index}`}>
          <span className="rv-timeline-kind">{DECISION_LABEL[decision.kind] || decision.kind}</span>
          {decision.decided_by && <span className="rv-timeline-by">{decision.decided_by}</span>}
          {decision.at && <time dateTime={String(decision.at)}>{new Date(String(decision.at)).toLocaleString()}</time>}
          {decision.note && <p>{decision.note}</p>}
        </li>
      ))}
    </ol>
  );
}

export default function ReviewConsolePage() {
  const params = useParams<{ id: string }>();
  const id = String(params?.id || "");
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [job, setJob] = useState<ReviewJob | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    getSession().then(setSession);
    return onSessionChange(setSession);
  }, []);

  const load = useCallback(async () => {
    if (!id) return;
    setError(null);
    try {
      setJob(await reviewApi.job(id));
    } catch (e) {
      const status = (e as ReviewError).status;
      if (status === 401) { setSession(null); return; }
      setError(status === 403 ? "Another reviewer is working this job." : String((e as Error)?.message || e));
    }
  }, [id]);

  useEffect(() => { if (session) void load(); }, [session, load]);

  const claim = async () => {
    setBusy(true);
    setError(null);
    try {
      setJob(await reviewApi.claim(id));
    } catch (e) {
      setError((e as ReviewError).status === 409
        ? "Another reviewer claimed it first. Reload to see the current state."
        : String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  };

  const release = async () => {
    setBusy(true);
    setError(null);
    try {
      await reviewApi.release(id);
      await load();
    } catch (e) {
      setError(String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  };

  const answer = async (payload: Record<string, unknown>, note: string) => {
    setBusy(true);
    setError(null);
    try {
      await reviewApi.answer(id, payload, note);
      setDone(true);
      await load();
    } catch (e) {
      const status = (e as ReviewError).status;
      // 422 is the schema refusing the payload; the sentence the server sent is the whole message.
      setError(status === 409
        ? "The claim expired or was released. Reload and claim it again."
        : String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  };

  const mine = job?.status === "claimed" && job?.claimed_by && session?.subject === job.claimed_by;
  const motionVars = useMemo(() => springVars(), []);

  return (
    <section className="rv-page rv-console frame grid" style={motionVars}>
      <header className="rv-head">
        <p className="marker caption"><Link href="/review">← Review queue</Link></p>
        <h1 className="display"><AnimatedHeading>{job?.title || "Review"}</AnimatedHeading></h1>
        {job && (
          <p className="rv-row-meta">
            <span className={`rv-tier rv-tier-${job.tier}`}>{job.tier}</span>
            <span>{rupees(job.reward_paise)}</span>
            <span>step {job.coord}</span>
            {claimLeft(job.claim_expires_at) && <span>{claimLeft(job.claim_expires_at)}</span>}
          </p>
        )}
      </header>

      {session === undefined && <p className="rv-note" role="status">Checking your session…</p>}
      {session === null && (
        <p className="rv-note"><Link href={`/sign-in?redirect=${encodeURIComponent(`/review/${id}`)}`}>Sign in</Link> to open this job.</p>
      )}
      {error && <p className="rv-note rv-bad" role="alert">{error}</p>}
      {session && !job && !error && <p className="rv-note" role="status">Opening the job…</p>}

      {job && (
        <>
          {done && <p className="rv-note rv-good" role="status">Answer sent. The run continues from this step.</p>}

          <div className="rv-grid">
            <section className="rv-col" aria-label="What is being asked">
              <h2>Brief</h2>
              <p className="rv-brief">{job.brief || "A step is waiting for a person."}</p>
              <h2>Evidence</h2>
              <Evidence evidence={job.evidence} />
            </section>

            <section className="rv-col" aria-label="Your answer">
              <h2>Answer</h2>
              {job.status === "answered" ? (
                <p className="rv-note">This job was answered. The decision is below.</p>
              ) : mine ? (
                <>
                  {hasFields(job.form_schema as FormSchema) ? (
                    <HumanForm
                      schema={job.form_schema as FormSchema}
                      busy={busy}
                      error={error}
                      submitLabel="Send answer"
                      onSubmit={(payload, note) => void answer(payload, note)}
                    />
                  ) : (
                    <HumanForm schema={{}} busy={busy} error={error} submitLabel="Send answer"
                      onSubmit={(payload, note) => void answer(payload, note)} />
                  )}
                  <button type="button" className="rv-link" onClick={() => void release()} disabled={busy}>
                    Give this job back
                  </button>
                </>
              ) : job.status === "claimed" ? (
                <p className="rv-note">Another reviewer is working this job.</p>
              ) : (
                <button type="button" className="rv-primary" onClick={() => void claim()} disabled={busy}>
                  {busy ? "Claiming…" : "Claim this job"}
                </button>
              )}
            </section>
          </div>

          <section className="rv-col rv-history" aria-label="Decision log">
            <h2>History</h2>
            <Timeline job={job} />
            {!job.decisions?.length && (
              <p className="rv-fine">Times only: this server does not return the decision log with the job.</p>
            )}
          </section>
        </>
      )}
    </section>
  );
}
