"use client";
/**
 * The review queue (backend: app/services/way_objections.py, GET /v1/goals/objections). Each objection shows what was
 * objected to, why, what the automatic re-check did, and the screenshot; a decision applies to every open objection
 * on the same target. Held uploads (the image screen was unsure) are decided here too.
 *
 * Images in the queue are private: they are fetched with the moderator's token and shown from a blob URL, never
 * linked directly.
 */
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { getAccessToken } from "@/lib/session";
import { MCP_ORIGIN } from "@/lib/connector";
import WayThumb from "@/components/way/WayThumb";

type Objection = {
  id: string;
  submission_id: string;
  goal_name: string;
  target: "way" | "thumbnail";
  category: string;
  category_label: string;
  description: string;
  reporter: string;
  auto: { hid?: string; screen_agreed?: boolean; objections?: number; screen?: { decision?: string; reason?: string } | null } | null;
  status: string;
  created_at: string;
  thumbnail_id: string | null;
  has_screenshot: boolean;
  way_hidden: boolean;
  on_target: number;
};
type Held = { id: string; submission_id: string; goal_name: string; moderation: { categories?: string[]; provider?: string } | null; created_at: string };
type State = { kind: "loading" } | { kind: "signed-out" } | { kind: "forbidden" } | { kind: "error"; message: string }
  | { kind: "ok"; objections: Objection[]; held: Held[] };

async function authed(path: string, init: RequestInit = {}) {
  const token = await getAccessToken();
  if (!token) return null;
  return fetch(`${MCP_ORIGIN}${path}`, {
    ...init,
    headers: { Accept: "application/json", Authorization: `Bearer ${token}`, ...(init.body ? { "Content-Type": "application/json" } : {}), ...(init.headers || {}) },
  });
}

function PrivateImage({ path, alt }: { path: string; alt: string }) {
  const [src, setSrc] = useState<string | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let url: string | null = null;
    let live = true;
    void (async () => {
      const res = await authed(path);
      if (!live) return;
      if (!res || !res.ok) return setFailed(true);
      url = URL.createObjectURL(await res.blob());
      setSrc(url);
    })();
    return () => { live = false; if (url) URL.revokeObjectURL(url); };
  }, [path]);
  if (failed) return <span className="mod-muted">The image could not be loaded.</span>;
  if (!src) return <span className="mod-muted">Loading the image…</span>;
  return (
    <a href={src} target="_blank" rel="noopener noreferrer" className="mod-img">
      {/* eslint-disable-next-line @next/next/no-img-element */}
      <img src={src} alt={alt} />
    </a>
  );
}

function when(iso: string) {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

export default function ModerationQueue() {
  const [state, setState] = useState<State>({ kind: "loading" });
  const [view, setView] = useState<"open" | "upheld" | "dismissed">("open");
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);

  const load = useCallback(async () => {
    setState({ kind: "loading" });
    try {
      const res = await authed(`/v1/goals/objections?status=${view}`);
      if (!res) return setState({ kind: "signed-out" });
      if (res.status === 403) return setState({ kind: "forbidden" });
      if (!res.ok) return setState({ kind: "error", message: `The server answered ${res.status}.` });
      const body = await res.json();
      setState({ kind: "ok", objections: body.objections || [], held: body.held_thumbnails || [] });
    } catch {
      setState({ kind: "error", message: "Could not reach the server." });
    }
  }, [view]);

  useEffect(() => { void load(); }, [load]);

  async function decideObjection(o: Objection, uphold: boolean) {
    setBusy(o.id);
    setFlash(null);
    try {
      const res = await authed(`/v1/goals/objections/${encodeURIComponent(o.id)}`, {
        method: "POST", body: JSON.stringify({ uphold, note: notes[o.id] || "" }),
      });
      if (!res || !res.ok) return setFlash("That decision was not saved. Try again.");
      const body = await res.json();
      setFlash(`${uphold ? "Upheld" : "Dismissed"}: ${body.decided} objection${body.decided === 1 ? "" : "s"} on "${o.goal_name}".`);
      await load();
    } finally {
      setBusy(null);
    }
  }

  async function decideHeld(h: Held, approve: boolean) {
    setBusy(h.id);
    setFlash(null);
    try {
      const res = await authed(`/v1/goals/thumbnails/${encodeURIComponent(h.id)}`, {
        method: "POST", body: JSON.stringify({ approve, reason: notes[h.id] || "" }),
      });
      if (!res || !res.ok) return setFlash("That decision was not saved. Try again.");
      setFlash(`${approve ? "Approved" : "Refused"} the upload for "${h.goal_name}".`);
      await load();
    } finally {
      setBusy(null);
    }
  }

  return (
    <div className="mod">
      <header className="mod-head">
        <h1 className="h2">Moderation</h1>
        <div className="mod-tabs" role="tablist">
          {(["open", "upheld", "dismissed"] as const).map((v) => (
            <button key={v} type="button" role="tab" aria-selected={view === v} onClick={() => setView(v)}>
              {v === "open" ? "To review" : v === "upheld" ? "Upheld" : "Dismissed"}
            </button>
          ))}
        </div>
      </header>
      {flash && <p className="mod-flash" role="status">{flash}</p>}

      {state.kind === "loading" && <p className="mod-muted" role="status">Loading the queue…</p>}
      {state.kind === "signed-out" && (
        <p>Sign in with a moderator account. <Link href="/sign-in?redirect=%2Fmoderation">Sign in</Link></p>
      )}
      {state.kind === "forbidden" && <p>This account is not one of kell&apos;s moderators.</p>}
      {state.kind === "error" && <p className="mod-muted">{state.message}</p>}

      {state.kind === "ok" && (
        <>
          {view === "open" && state.held.length > 0 && (
            <section className="mod-section" aria-labelledby="mod-held-h">
              <h2 id="mod-held-h">Uploads the image check held back ({state.held.length})</h2>
              <ul className="mod-list">
                {state.held.map((h) => (
                  <li key={h.id} className="mod-item">
                    <div className="mod-media"><PrivateImage path={`/v1/goals/thumbnails/${h.id}/image`} alt={`Held upload for ${h.goal_name}`} /></div>
                    <div className="mod-body">
                      <p className="mod-title"><Link href={`/way/${h.submission_id}`}>{h.goal_name}</Link></p>
                      <p className="mod-muted">
                        Held {when(h.created_at)} · {(h.moderation?.categories || []).join(", ") || "borderline"} · {h.moderation?.provider || "screen"}
                      </p>
                      <input className="mod-note" placeholder="Reason (shown to the author if refused)" value={notes[h.id] || ""}
                        onChange={(e) => setNotes({ ...notes, [h.id]: e.target.value })} />
                      <div className="mod-actions">
                        <button type="button" disabled={busy === h.id} onClick={() => void decideHeld(h, true)}>Approve</button>
                        <button type="button" className="mod-strong" disabled={busy === h.id} onClick={() => void decideHeld(h, false)}>Refuse</button>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            </section>
          )}

          <section className="mod-section" aria-labelledby="mod-obj-h">
            <h2 id="mod-obj-h">Objections ({state.objections.length})</h2>
            {state.objections.length === 0 && <p className="mod-muted">Nothing here.</p>}
            <ul className="mod-list">
              {state.objections.map((o) => (
                <li key={o.id} className="mod-item" data-urgent={o.category === "child_safety" || !!o.auto?.hid || undefined}>
                  <div className="mod-media">
                    {o.has_screenshot ? (
                      <PrivateImage path={`/v1/goals/objections/${o.id}/screenshot`} alt="The reporter's screenshot" />
                    ) : (
                      <span className="mod-muted">No screenshot</span>
                    )}
                    {o.target === "thumbnail" && o.thumbnail_id && o.auto?.hid === "thumbnail" && (
                      <PrivateImage path={`/v1/goals/thumbnails/${o.thumbnail_id}/image`} alt="The thumbnail objected to" />
                    )}
                    {o.target === "thumbnail" && o.auto?.hid !== "thumbnail" && (
                      <WayThumb url={null} title={o.goal_name} />
                    )}
                  </div>
                  <div className="mod-body">
                    <p className="mod-title">
                      <span className="mod-chip" data-tone={o.category === "child_safety" ? "bad" : undefined}>{o.category_label}</span>{" "}
                      on {o.target === "thumbnail" ? "the thumbnail of " : ""}
                      <Link href={`/way/${o.submission_id}`}>{o.goal_name}</Link>
                    </p>
                    <p className="mod-muted">
                      {when(o.created_at)} · {o.on_target} objection{o.on_target === 1 ? "" : "s"} on this {o.target} · reporter {o.reporter.slice(0, 10)}
                    </p>
                    {o.description && <blockquote className="mod-quote">{o.description}</blockquote>}
                    <p className="mod-muted">
                      Automatic: {o.auto?.hid ? `hid the ${o.auto.hid}` : "nothing hidden"}
                      {o.auto?.screen ? ` · re-check said ${o.auto.screen.decision || (o.auto.screen_agreed ? "flag" : "allow")}` : ""}
                      {o.way_hidden ? " · the Way is hidden" : ""}
                    </p>
                    {view === "open" && (
                      <>
                        <input className="mod-note" placeholder="Note (kept with the decision)" value={notes[o.id] || ""}
                          onChange={(e) => setNotes({ ...notes, [o.id]: e.target.value })} />
                        <div className="mod-actions">
                          <button type="button" className="mod-strong" disabled={busy === o.id} onClick={() => void decideObjection(o, true)}>
                            Uphold: remove the {o.target}
                          </button>
                          <button type="button" disabled={busy === o.id} onClick={() => void decideObjection(o, false)}>
                            Dismiss{o.auto?.hid ? `: restore the ${o.auto.hid}` : ""}
                          </button>
                        </div>
                      </>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </>
      )}
    </div>
  );
}
