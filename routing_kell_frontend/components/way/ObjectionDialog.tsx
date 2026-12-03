"use client";
/**
 * "Raise an objection" (owner, 2026-12-03): the automated screens on a Way's text and its thumbnail are not right
 * every time, so anyone signed in can object to either. A standard category, a description, and optionally a
 * screenshot (attach a file or paste one). The server (app/services/way_objections.py) files it, re-checks serious
 * ones at once, may hide what was objected to while kell's team reviews it, and emails the team.
 */
import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { getAccessToken } from "@/lib/session";
import { MCP_ORIGIN } from "@/lib/connector";
import "@/app/way/objection.css";

export type ObjectionTarget = "way" | "thumbnail";
type Category = { key: string; label: string; hint: string };

// The same list the server serves (GET /v1/goals/objections/categories); used until that answers, and if it cannot.
const FALLBACK: Category[] = [
  { key: "sexual", label: "Nudity or sexual content", hint: "Explicit or suggestive images or text." },
  { key: "child_safety", label: "Child sexual exploitation", hint: "Anything that sexualises or endangers a minor." },
  { key: "violence", label: "Violence or graphic content", hint: "Gore, injury, or content that promotes violence." },
  { key: "hate", label: "Hate speech or symbols", hint: "Attacks on people for who they are." },
  { key: "harassment", label: "Harassment, bullying or abuse", hint: "Targets, threatens or demeans a person." },
  { key: "self_harm", label: "Suicide or self-harm", hint: "Promotes or instructs self-harm." },
  { key: "illegal", label: "Illegal or dangerous activity", hint: "Drugs, weapons, or other regulated or dangerous goods." },
  { key: "malicious", label: "Malware, hacking or a security risk", hint: "Steals data, attacks systems, or hides harmful commands." },
  { key: "scam", label: "Scam, fraud or spam", hint: "Tricks people out of money or information, or floods the catalogue." },
  { key: "misleading", label: "Misleading or doesn't do what it says", hint: "The Way or its picture misrepresents what you get." },
  { key: "ip", label: "Copyright or trademark infringement", hint: "Uses someone else's work, logo or brand without permission." },
  { key: "privacy", label: "Private or personal information", hint: "Exposes someone's personal details." },
  { key: "other", label: "Something else", hint: "Tell us what is wrong." },
];
const SHOT_TYPES = ["image/png", "image/jpeg", "image/webp"];
const SHOT_MAX = 8 * 1024 * 1024;

function toBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || "").split(",", 2)[1] || "");
    r.onerror = () => reject(new Error("unreadable"));
    r.readAsDataURL(file);
  });
}

export default function ObjectionDialog({
  wayId,
  wayName,
  open,
  initialTarget,
  hasThumbnail,
  onClose,
}: {
  wayId: string;
  wayName: string;
  open: boolean;
  initialTarget: ObjectionTarget;
  hasThumbnail: boolean;
  onClose: () => void;
}) {
  const ref = useRef<HTMLDialogElement | null>(null);
  const [cats, setCats] = useState<Category[]>(FALLBACK);
  const [target, setTarget] = useState<ObjectionTarget>(initialTarget);
  const [category, setCategory] = useState("");
  const [text, setText] = useState("");
  const [shot, setShot] = useState<{ file: Blob; url: string; name: string } | null>(null);
  const [signedIn, setSignedIn] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState<{ note: string; hidden: boolean; id: string | null } | null>(null);

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) {
      setTarget(initialTarget);
      setCategory("");
      setText("");
      setShot(null);
      setError(null);
      setDone(null);
      d.showModal();
      void getAccessToken().then((t) => setSignedIn(!!t));
      void fetch(`${MCP_ORIGIN}/v1/goals/objections/categories`, { headers: { Accept: "application/json" } })
        .then((r) => (r.ok ? r.json() : null))
        .then((b) => { if (Array.isArray(b?.categories) && b.categories.length) setCats(b.categories); })
        .catch(() => {});
    }
    if (!open && d.open) d.close();
  }, [open, initialTarget]);

  useEffect(() => () => { if (shot) URL.revokeObjectURL(shot.url); }, [shot]);

  function attach(file: Blob | null, name = "screenshot") {
    setError(null);
    if (!file) return;
    if (!SHOT_TYPES.includes(file.type)) return setError("Attach the screenshot as a PNG, JPEG or WebP image.");
    if (file.size > SHOT_MAX) return setError("The screenshot is over 8 MB.");
    setShot({ file, url: URL.createObjectURL(file), name: (file as File).name || name });
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError(null);
    if (!category) return setError("Choose what is wrong.");
    if (category === "other" && text.trim().length < 10) return setError("Describe the problem in a sentence or two.");
    const token = await getAccessToken();
    if (!token) return setSignedIn(false);
    setBusy(true);
    try {
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/objections`, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({
          target,
          category,
          description: text.trim(),
          ...(shot ? { screenshot_b64: await toBase64(shot.file) } : {}),
        }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        const msg = body?.error?.message || body?.error || body?.detail;
        return setError(typeof msg === "string" ? msg : `The server answered ${res.status}.`);
      }
      setDone({ note: body?.note || "Thanks: our team will review it.", hidden: !!body?.hidden, id: body?.id ?? null });
    } catch {
      setError("Could not reach the server. Nothing was sent.");
    } finally {
      setBusy(false);
    }
  }

  const chosen = cats.find((c) => c.key === category);
  return (
    <dialog
      ref={ref}
      className="obj-dialog"
      aria-labelledby="obj-title"
      onClose={onClose}
      onCancel={onClose}
      onPaste={(e) => {
        const item = Array.from(e.clipboardData?.items || []).find((i) => i.type.startsWith("image/"));
        if (item) { e.preventDefault(); attach(item.getAsFile(), "pasted screenshot"); }
      }}
    >
      <form method="dialog" className="obj-form" onSubmit={submit}>
        <header className="obj-head">
          <h2 id="obj-title">Raise an objection</h2>
          <button type="button" className="obj-x" aria-label="Close" onClick={onClose}>×</button>
        </header>

        {done ? (
          <div className="obj-done" role="status">
            <p className="obj-done-title">{done.hidden ? "Hidden while we review it" : "Sent to our team"}</p>
            <p>{done.note.charAt(0).toUpperCase() + done.note.slice(1)}.</p>
            {done.id && <p className="obj-muted">Reference: {done.id.slice(0, 8)}</p>}
            <div className="obj-actions"><button type="button" className="obj-primary" onClick={onClose}>Done</button></div>
          </div>
        ) : signedIn === false ? (
          <div className="obj-done">
            <p>Sign in to raise an objection, so our team can follow up and one person cannot flood the queue.</p>
            <div className="obj-actions">
              <Link className="obj-primary" href={`/sign-in?redirect=${encodeURIComponent(`/way/${wayId}`)}`}>Sign in</Link>
              <button type="button" onClick={onClose}>Cancel</button>
            </div>
          </div>
        ) : (
          <>
            <p className="obj-muted">
              About <b>{wayName}</b>. Our automated checks are not perfect; tell us what they missed.
            </p>

            <fieldset className="obj-target">
              <legend>What is the problem with?</legend>
              <label><input type="radio" name="obj-target" checked={target === "way"} onChange={() => setTarget("way")} /> The Way itself</label>
              <label aria-disabled={!hasThumbnail}>
                <input type="radio" name="obj-target" disabled={!hasThumbnail} checked={target === "thumbnail"} onChange={() => setTarget("thumbnail")} /> Its thumbnail
              </label>
            </fieldset>

            <fieldset className="obj-cats">
              <legend>What is wrong?</legend>
              <div className="obj-cat-list">
                {cats.map((c) => (
                  <label key={c.key} className="obj-cat" data-on={category === c.key || undefined}>
                    <input type="radio" name="obj-cat" value={c.key} checked={category === c.key} onChange={() => setCategory(c.key)} />
                    <span>{c.label}</span>
                  </label>
                ))}
              </div>
              {chosen && <p className="obj-muted obj-hint">{chosen.hint}</p>}
            </fieldset>

            <label className="obj-field">
              <span>Describe the issue{category === "other" ? "" : " (optional)"}</span>
              <textarea
                value={text}
                maxLength={2000}
                rows={4}
                placeholder="What did you see, and where? The more specific, the faster we can act."
                onChange={(e) => setText(e.target.value)}
              />
              <span className="obj-count">{text.length}/2000</span>
            </label>

            <div className="obj-field">
              <span>Screenshot (optional)</span>
              {shot ? (
                <div className="obj-shot">
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={shot.url} alt="Your screenshot" />
                  <div>
                    <span className="obj-muted">{shot.name}</span>
                    <button type="button" onClick={() => setShot(null)}>Remove</button>
                  </div>
                </div>
              ) : (
                <label className="obj-drop">
                  <input type="file" accept={SHOT_TYPES.join(",")} onChange={(e) => attach(e.target.files?.[0] ?? null)} />
                  <span>Attach an image, or paste one here (Ctrl+V). PNG, JPEG or WebP, up to 8 MB.</span>
                </label>
              )}
              <span className="obj-muted">Only our review team sees the screenshot.</span>
            </div>

            {error && <p className="obj-error" role="alert">{error}</p>}
            <div className="obj-actions">
              <button type="submit" className="obj-primary" disabled={busy}>{busy ? "Sending…" : "Send objection"}</button>
              <button type="button" onClick={onClose} disabled={busy}>Cancel</button>
            </div>
          </>
        )}
      </form>
    </dialog>
  );
}
