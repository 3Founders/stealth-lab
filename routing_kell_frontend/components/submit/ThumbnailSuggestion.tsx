"use client";
/**
 * "Suggest a thumbnail" for a Way you do not own, on /submit.
 *
 * The creator's picture is theirs (backend: app/services/way_thumbnails.py _owned). This form sends a
 * private suggestion instead: it is screened, stored for the creator only, and does nothing until they
 * accept it. A Way page links here with ?thumbnail=<way id>.
 */
import { useEffect, useState } from "react";

import FilePick from "@/components/chat/FilePick";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

const TYPES = ["image/png", "image/jpeg", "image/webp"];
const MAX_BYTES = 5 * 1024 * 1024;

function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || "").split(",", 2)[1] || "");
    reader.onerror = () => reject(new Error("the file could not be read"));
    reader.readAsDataURL(file);
  });
}

/** Accepts a Way id or a full /way/<id> URL. */
function wayIdFrom(value: string): string {
  const text = value.trim();
  try {
    const url = new URL(text);
    const match = url.pathname.match(/\/way\/([^/]+)/);
    if (match) return decodeURIComponent(match[1]);
  } catch { /* not a URL */ }
  return text;
}

export default function ThumbnailSuggestion() {
  const [way, setWay] = useState("");
  const [note, setNote] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [open, setOpen] = useState(false);
  const [message, setMessage] = useState<{ tone: "good" | "bad"; text: string } | null>(null);

  useEffect(() => {
    const fromWayPage = new URLSearchParams(window.location.search).get("thumbnail");
    if (fromWayPage) {
      setWay(fromWayPage);
      setOpen(true);
    }
    if (window.location.hash === "#suggest-thumbnail") {
      setOpen(true);
      requestAnimationFrame(() => document.getElementById("suggest-thumbnail")?.scrollIntoView({ block: "start" }));
    }
  }, []);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setMessage(null);
    const id = wayIdFrom(way);
    if (!id) return setMessage({ tone: "bad", text: "Enter the Way's link or id." });
    if (!file) return setMessage({ tone: "bad", text: "Choose a picture first." });
    if (!TYPES.includes(file.type)) return setMessage({ tone: "bad", text: "Choose a PNG, JPEG or WebP image." });
    if (file.size > MAX_BYTES) return setMessage({ tone: "bad", text: "The image is over 5 MB." });
    const token = await getAccessToken();
    if (!token) return setMessage({ tone: "bad", text: "Sign in first. A suggestion belongs to an account." });

    setBusy(true);
    try {
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(id)}/thumbnail/suggestions`, {
        method: "POST",
        headers: { Accept: "application/json", "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ image_b64: await readAsBase64(file), note }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) {
        const text = body?.error?.message || body?.error || body?.detail || `The server answered ${res.status}.`;
        return setMessage({ tone: "bad", text: typeof text === "string" ? text : "That did not work." });
      }
      setFile(null);
      setNote("");
      setMessage({ tone: "good", text: "Suggestion sent. The creator decides whether to use it." });
    } catch {
      setMessage({ tone: "bad", text: "Could not reach the server. Nothing was sent." });
    } finally {
      setBusy(false);
    }
  }

  return (
    <details
      className="thumb-suggest"
      id="suggest-thumbnail"
      open={open}
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
    >
      <summary className="thumb-suggest-summary">
        <span>Suggest a thumbnail for another Way</span>
        <em>Optional · PNG, JPEG or WebP (16:9)</em>
      </summary>
      <header className="thumb-suggest-head">
        <p className="small dim">
          The creator sees the picture on their Way page and decides whether to use it. Nothing changes
          on the Way until they accept it.
        </p>
      </header>
      <form className="thumb-suggest-form" onSubmit={submit}>
        <label>
          Way link or id
          <input
            className="thumb-suggest-input"
            value={way}
            onChange={(event) => setWay(event.target.value)}
            placeholder="https://kell.org.in/way/... or the Way id"
            autoComplete="off"
          />
        </label>
        <div>
          <FilePick
            accept={TYPES.join(",")}
            read={false}
            label="Drop or choose a thumbnail image"
            hint="PNG, JPEG or WebP, up to 5 MB. Cropped to 16:9 and screened before the creator sees it."
            value={file?.name}
            onClear={() => setFile(null)}
            onChange={(_ev, results) => setFile(results[0]?.file ?? null)}
          />
        </div>
        <label>
          Note for the creator (optional)
          <textarea
            className="thumb-suggest-input"
            value={note}
            onChange={(event) => setNote(event.target.value)}
            rows={3}
            maxLength={500}
            placeholder="Why this picture fits the Way."
          />
        </label>
        {message && <p className="thumb-suggest-note" data-tone={message.tone} role="status">{message.text}</p>}
        <div className="thumb-suggest-actions">
          <button type="submit" className="btn-ink" disabled={busy || !way.trim() || !file}>
            {busy ? "Sending…" : "Send to the creator"}
          </button>
        </div>
      </form>
    </details>
  );
}
