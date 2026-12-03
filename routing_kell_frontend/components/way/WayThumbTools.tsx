"use client";
/**
 * The author's thumbnail controls on their own Way page: upload a picture, try another generated look, or go back
 * to the generated one. Every upload is screened on the server (app/services/way_thumbnails.py) before anyone else
 * sees it; this component checks only what it can say at once (type and size) and then reports what the server
 * decided, in its words: shown, held for a quick review, or refused with the reason.
 */
import { useRef, useState } from "react";
import { getAccessToken } from "@/lib/session";
import { MCP_ORIGIN } from "@/lib/connector";

export type ThumbnailState = {
  source: "generated" | "custom" | null;
  custom: { status: "pending" | "ready" | "held" | "rejected" | "failed"; reason: string; at?: string | null } | null;
  generated: { status: string; reason: string } | null;
  limits?: { max_bytes: number; min_width: number; min_height: number; types: string[] };
};

type Answer = { thumb_url?: string | null; thumb_source?: string | null; thumbnail?: ThumbnailState; status?: string; reason?: string };

const TYPES = ["image/png", "image/jpeg", "image/webp"];

function readAsBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => resolve(String(r.result || "").split(",", 2)[1] || "");
    r.onerror = () => reject(new Error("the file could not be read"));
    r.readAsDataURL(file);
  });
}

function imageSize(file: File): Promise<{ w: number; h: number } | null> {
  return new Promise((resolve) => {
    const url = URL.createObjectURL(file);
    const img = new Image();
    img.onload = () => { resolve({ w: img.naturalWidth, h: img.naturalHeight }); URL.revokeObjectURL(url); };
    img.onerror = () => { resolve(null); URL.revokeObjectURL(url); };
    img.src = url;
  });
}

export default function WayThumbTools({
  wayId,
  state,
  onChange,
}: {
  wayId: string;
  state: ThumbnailState;
  /** The server's answer: the new picture URL and the new state, merged into the page's Way. */
  onChange: (next: { thumb_url: string | null; thumb_source: string | null; thumbnail: ThumbnailState }) => void;
}) {
  const [busy, setBusy] = useState<null | "upload" | "regenerate" | "remove">(null);
  const [note, setNote] = useState<{ text: string; tone: "good" | "warn" | "bad" } | null>(null);
  const input = useRef<HTMLInputElement | null>(null);
  const limits = state.limits ?? { max_bytes: 5 * 1024 * 1024, min_width: 640, min_height: 360, types: TYPES };

  async function call(path: string, method: "POST" | "DELETE", body?: unknown): Promise<Answer | null> {
    const token = await getAccessToken();
    if (!token) {
      setNote({ text: "Sign in again to change the thumbnail.", tone: "bad" });
      return null;
    }
    const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(wayId)}/${path}`, {
      method,
      headers: { Accept: "application/json", Authorization: `Bearer ${token}`, ...(body ? { "Content-Type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const msg = data?.error?.message || data?.error || data?.detail || `The server answered ${res.status}.`;
      setNote({ text: typeof msg === "string" ? msg : "That did not work.", tone: "bad" });
      return null;
    }
    return data as Answer;
  }

  function apply(a: Answer) {
    if (a.thumbnail) onChange({ thumb_url: a.thumb_url ?? null, thumb_source: a.thumb_source ?? null, thumbnail: a.thumbnail });
  }

  async function upload(file: File) {
    setNote(null);
    if (!TYPES.includes(file.type)) return setNote({ text: "Choose a PNG, JPEG or WebP image.", tone: "bad" });
    if (file.size > limits.max_bytes) return setNote({ text: `The image is over ${Math.round(limits.max_bytes / 1048576)} MB.`, tone: "bad" });
    const size = await imageSize(file);
    if (size && (size.w < limits.min_width || size.h < limits.min_height)) {
      return setNote({ text: `The image must be at least ${limits.min_width}×${limits.min_height} pixels.`, tone: "bad" });
    }
    setBusy("upload");
    try {
      const a = await call("thumbnail", "POST", { image_b64: await readAsBase64(file) });
      if (!a) return;
      apply(a);
      if (a.status === "held") setNote({ text: a.reason || "Held for a quick review before it is shown. Your Way keeps its current thumbnail meanwhile.", tone: "warn" });
      else setNote({ text: "Your thumbnail is live.", tone: "good" });
    } catch {
      setNote({ text: "Could not reach the server. Nothing was changed.", tone: "bad" });
    } finally {
      setBusy(null);
      if (input.current) input.current.value = "";
    }
  }

  async function regenerate() {
    setNote(null);
    setBusy("regenerate");
    try {
      const a = await call("thumbnail/regenerate", "POST");
      if (!a) return;
      apply(a);
      if (a.status === "ready") setNote({ text: "A new look is live.", tone: "good" });
      else setNote({ text: "A new picture could not be drawn this time. Try again in a minute.", tone: "bad" });
    } catch {
      setNote({ text: "Could not reach the server. Nothing was changed.", tone: "bad" });
    } finally {
      setBusy(null);
    }
  }

  async function remove() {
    setNote(null);
    setBusy("remove");
    try {
      const a = await call("thumbnail", "DELETE");
      if (!a) return;
      apply(a);
      setNote({ text: "Back to the generated thumbnail.", tone: "good" });
    } catch {
      setNote({ text: "Could not reach the server. Nothing was changed.", tone: "bad" });
    } finally {
      setBusy(null);
    }
  }

  const custom = state.custom;
  const usingCustom = state.source === "custom";
  return (
    <div className="way-thumb-tools" aria-label="Thumbnail">
      <div className="way-thumb-actions">
        <label aria-disabled={!!busy}>
          {busy === "upload" ? "Checking…" : usingCustom ? "Replace your picture" : "Upload your own"}
          <input
            ref={input}
            type="file"
            accept={TYPES.join(",")}
            disabled={!!busy}
            onChange={(e) => { const f = e.target.files?.[0]; if (f) void upload(f); }}
          />
        </label>
        {!usingCustom && (
          <button type="button" disabled={!!busy} onClick={() => void regenerate()}>
            {busy === "regenerate" ? "Drawing…" : "Try another look"}
          </button>
        )}
        {(usingCustom || custom?.status === "held") && (
          <button type="button" disabled={!!busy} onClick={() => void remove()}>
            {busy === "remove" ? "Switching…" : "Use the generated one"}
          </button>
        )}
      </div>
      {note && <p className="way-thumb-note" data-tone={note.tone} role="status">{note.text}</p>}
      {!note && custom?.status === "held" && (
        <p className="way-thumb-note" data-tone="warn">Your upload is held for a quick review before it is shown.</p>
      )}
      {!note && custom?.status === "rejected" && (
        <p className="way-thumb-note" data-tone="bad">Your last upload was not used: {custom.reason || "it did not pass the image check"}.</p>
      )}
      {!note && !state.source && (
        <p className="way-thumb-note">A thumbnail is being drawn from your title and description.</p>
      )}
      <p className="way-thumb-note">
        PNG, JPEG or WebP, up to {Math.round(limits.max_bytes / 1048576)} MB, at least {limits.min_width}×{limits.min_height}. It is cropped to 16:9 and
        checked before anyone else sees it.
      </p>
    </div>
  );
}
