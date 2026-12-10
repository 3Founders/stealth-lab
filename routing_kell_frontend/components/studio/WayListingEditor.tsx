"use client";

import { useState } from "react";
import Link from "next/link";
import FilePick from "@/components/chat/FilePick";
import { MCP_ORIGIN } from "@/lib/connector";
import type { SubmissionRow, SubmissionsApi } from "@/lib/submissions-api";

export function resolveThumbUrl(url?: string | null): string | null {
  if (!url) return null;
  if (/^https?:\/\//i.test(url)) return url;
  return `${MCP_ORIGIN}${url.startsWith("/") ? "" : "/"}${url}`;
}

async function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onerror = () => reject(new Error("Could not read image file."));
    reader.onload = () => {
      const result = String(reader.result || "");
      const idx = result.indexOf(",");
      resolve(idx >= 0 ? result.slice(idx + 1) : result);
    };
    reader.readAsDataURL(file);
  });
}

export default function WayListingEditor({
  way,
  api,
  onSaved,
  onExtend,
  onClose,
}: {
  way: SubmissionRow;
  api: SubmissionsApi;
  onSaved: () => void;
  onExtend?: () => void;
  onClose: () => void;
}) {
  const [description, setDescription] = useState(way.description || "");
  const [hidden, setHidden] = useState(Boolean(way.hidden_at));
  const [thumbUrl, setThumbUrl] = useState<string | null>(resolveThumbUrl(way.thumb_url));
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ tone: "ok" | "bad"; text: string } | null>(null);

  const handleSaveListing = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy("saving");
    setNotice(null);
    try {
      await api.updateListing(way.id, { description, hidden });
      setNotice({ tone: "ok", text: "Listing details saved." });
      onSaved();
    } catch (err) {
      setNotice({ tone: "bad", text: err instanceof Error ? err.message : "Could not save listing." });
    } finally {
      setBusy(null);
    }
  };

  const handleUploadThumb = async (file: File | null) => {
    if (!file) return;
    setBusy("uploading");
    setNotice(null);
    try {
      const b64 = await fileToBase64(file);
      const res = await api.uploadThumbnail(way.id, b64);
      if (res.thumb_url) setThumbUrl(resolveThumbUrl(res.thumb_url));
      if (res.status === "ready") {
        setNotice({ tone: "ok", text: "Thumbnail updated and live." });
      } else if (res.status === "held") {
        setNotice({ tone: "ok", text: "Thumbnail uploaded and queued for quick moderation review." });
      } else {
        setNotice({ tone: "bad", text: res.reason || `Thumbnail status: ${res.status}` });
      }
      onSaved();
    } catch (err) {
      setNotice({ tone: "bad", text: err instanceof Error ? err.message : "Thumbnail upload failed." });
    } finally {
      setBusy(null);
    }
  };

  const handleRegenerate = async () => {
    setBusy("regenerating");
    setNotice(null);
    try {
      const res = await api.regenerateThumbnail(way.id);
      if (res.thumb_url) setThumbUrl(resolveThumbUrl(res.thumb_url));
      setNotice({ tone: "ok", text: "Generated a fresh thumbnail." });
      onSaved();
    } catch (err) {
      setNotice({ tone: "bad", text: err instanceof Error ? err.message : "Could not regenerate thumbnail." });
    } finally {
      setBusy(null);
    }
  };

  const handleReset = async () => {
    setBusy("resetting");
    setNotice(null);
    try {
      const res = await api.resetThumbnail(way.id);
      setThumbUrl(resolveThumbUrl(res.thumb_url ?? null));
      setNotice({ tone: "ok", text: "Reverted to the default generated thumbnail." });
      onSaved();
    } catch (err) {
      setNotice({ tone: "bad", text: err instanceof Error ? err.message : "Could not reset thumbnail." });
    } finally {
      setBusy(null);
    }
  };

  return (
    <section className="st-listing-editor" aria-label="Edit Way listing">
      <div className="st-listing-head">
        <div>
          <h3 className="st-listing-title">{way.goal_name}</h3>
          <p className="st-card-desc">
            Update the public thumbnail, description, and catalog visibility without re-reviewing verified steps.
          </p>
        </div>
        <div className="st-way-actions">
          <Link href={`/way/${encodeURIComponent(way.id)}`} className="st-btn">
            View public page →
          </Link>
          <button type="button" className="st-btn" onClick={onClose}>
            Back to My Ways
          </button>
        </div>
      </div>

      {notice && (
        <p className="st-listing-notice" data-tone={notice.tone} role="status">
          {notice.text}
        </p>
      )}

      <div className="st-listing-grid">
        <div className="st-listing-card">
          <h4>Thumbnail</h4>
          <div className="st-listing-thumb-box">
            {thumbUrl ? (
              <img src={thumbUrl} alt={`Thumbnail for ${way.goal_name}`} className="st-listing-thumb-img" />
            ) : (
              <span className="st-card-desc">No thumbnail yet</span>
            )}
          </div>
          <FilePick
            accept="image/png,image/jpeg,image/webp"
            read={false}
            label={busy === "uploading" ? "Uploading…" : "Drop or choose a thumbnail image"}
            hint="PNG, JPEG or WebP, up to 5 MB. Cropped to 16:9."
            disabled={busy !== null}
            onChange={(_ev, results) => void handleUploadThumb(results[0]?.file ?? null)}
          />
          <div className="st-listing-thumb-actions">
            <button type="button" className="st-btn" disabled={busy !== null} onClick={() => void handleRegenerate()}>
              {busy === "regenerating" ? "Generating…" : "Regenerate AI look"}
            </button>
            <button type="button" className="st-btn" disabled={busy !== null} onClick={() => void handleReset()}>
              {busy === "resetting" ? "Resetting…" : "Reset to default"}
            </button>
          </div>
        </div>

        <form className="st-listing-card" onSubmit={(e) => void handleSaveListing(e)}>
          <h4>Public details &amp; visibility</h4>
          <label className="st-listing-field">
            <span>Description</span>
            <textarea
              className="st-listing-textarea"
              rows={5}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder="Explain what this Way produces, what inputs it needs, and when to use it."
              disabled={busy !== null}
            />
          </label>
          <label className="st-listing-toggle">
            <input
              type="checkbox"
              checked={!hidden}
              onChange={(e) => setHidden(!e.target.checked)}
              disabled={busy !== null}
            />
            <span>
              <b>Listed in public catalog</b>
              <small>Uncheck to hide this Way from Browse while keeping direct links working.</small>
            </span>
          </label>
          <div className="st-listing-save-row">
            <button type="submit" className="st-btn st-btn-primary" disabled={busy !== null}>
              {busy === "saving" ? "Saving…" : "Save listing"}
            </button>
            {onExtend ? (
              <button type="button" className="st-btn" onClick={onExtend}>
                Extend (+ add steps) →
              </button>
            ) : (
              <Link href={`/studio?extend=${encodeURIComponent(way.id)}`} className="st-btn">
                Extend (+ add steps) →
              </Link>
            )}
          </div>
        </form>
      </div>
    </section>
  );
}
