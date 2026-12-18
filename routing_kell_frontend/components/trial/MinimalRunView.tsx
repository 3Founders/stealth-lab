"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { BASE_URL, downloadArtifact } from "@/lib/api";
import { PanelToggleIcon } from "@/components/chat/icons";
import { roomsApi, type ServerRoom } from "@/lib/chat/rooms-api";
import { springVars } from "@/lib/chat/spring";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";
import { getDocument, type TrialDocument } from "@/lib/trials";
import "./minimal-run.css";

type ArtifactItem = {
  name: string;
  url: string;
  bytes?: number;
  mime?: string;
  preview?: string;
  authorStep?: string;
};

function extractSha(uri: unknown): string | null {
  if (typeof uri !== "string") return null;
  const m = /^bb:(?:\/\/)?sha256\/([0-9a-f]{64})$/i.exec(uri.trim());
  return m ? m[1].toLowerCase() : null;
}

function formatBytes(n?: number): string {
  if (!n || n <= 0) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function parseClaim(val: unknown): { sha: string; bytes?: number; mime?: string; preview?: string } | null {
  if (!val || typeof val !== "object" || Array.isArray(val)) return null;
  const o = val as Record<string, unknown>;
  if (typeof o.$bb_claim !== "string") return null;
  const sha = extractSha(o.$bb_claim);
  if (!sha) return null;
  return {
    sha,
    bytes: typeof o.bytes === "number" ? o.bytes : undefined,
    mime: typeof o.mime === "string" ? o.mime : undefined,
    preview: typeof o.preview === "string" ? o.preview : undefined,
  };
}

function renderFieldText(val: unknown): string {
  if (val === null || val === undefined) return "";
  const claim = parseClaim(val);
  if (claim) return claim.preview || `Artifact (${formatBytes(claim.bytes) || claim.sha.slice(0, 12)})`;
  if (typeof val === "string") return val;
  try {
    return JSON.stringify(val, null, 2);
  } catch {
    return String(val);
  }
}

export default function MinimalRunView() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [rooms, setRooms] = useState<ServerRoom[]>([]);
  const [roomsLoading, setRoomsLoading] = useState(false);
  const [roomsOpen, setRoomsOpen] = useState(false); // Closed by default
  const [selectedRoomId, setSelectedRoomId] = useState<string | null>(null);
  const [doc, setDoc] = useState<TrialDocument | null>(null);
  const [docLoading, setDocLoading] = useState(false);
  const [docError, setDocError] = useState<string | null>(null);
  const [expandedCoords, setExpandedCoords] = useState<Record<string, boolean>>({});
  const [previewItem, setPreviewItem] = useState<{ name: string; content: string; isHtml: boolean; url: string } | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);

  const rApi = useMemo(() => roomsApi({ token: getAccessToken }), []);

  useEffect(() => {
    void getSession().then(setSession);
    return onSessionChange(setSession);
  }, []);

  const loadRooms = useCallback(async () => {
    setRoomsLoading(true);
    try {
      const list = await rApi.rooms();
      const sorted = [...list].sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
      // Prefer execution rooms first, then recent chats
      const execFirst = [
        ...sorted.filter((r) => r.kind === "execution" || Boolean(r.way_id)),
        ...sorted.filter((r) => r.kind !== "execution" && !r.way_id),
      ];
      setRooms(execFirst);
      setSelectedRoomId((prev) => {
        if (prev) return prev;
        const fromUrl = typeof window !== "undefined" ? new URLSearchParams(window.location.search).get("room") : null;
        if (fromUrl) return fromUrl;
        return execFirst[0]?.id ?? null;
      });
    } catch {
      setRooms([]);
    } finally {
      setRoomsLoading(false);
    }
  }, [rApi]);

  useEffect(() => {
    if (session) void loadRooms();
  }, [session, loadRooms]);

  const loadDoc = useCallback(async (roomId: string) => {
    setDocLoading(true);
    setDocError(null);
    const res = await getDocument(roomId);
    if (res.kind === "ok") {
      setDoc(res.data);
    } else if (res.kind === "error") {
      setDoc(null);
      setDocError(res.message);
    } else {
      setDoc(null);
      setDocError("No execution data found for this room yet.");
    }
    setDocLoading(false);
  }, []);

  useEffect(() => {
    if (!selectedRoomId) return;
    void loadDoc(selectedRoomId);
  }, [selectedRoomId, loadDoc]);

  // Auto-poll every 5s while the selected run is actively running
  useEffect(() => {
    if (!selectedRoomId) return;
    const st = String(doc?.status || "").toLowerCase();
    if (st !== "running" && st !== "queued") return;
    const t = window.setInterval(() => void loadDoc(selectedRoomId), 5000);
    return () => window.clearInterval(t);
  }, [selectedRoomId, doc?.status, loadDoc]);

  const selectedRoom = useMemo(
    () => rooms.find((r) => r.id === selectedRoomId) || null,
    [rooms, selectedRoomId],
  );

  const steps = useMemo(() => doc?.steps || [], [doc]);

  // Label non-parallel steps as normal numbers (1, 2, 3); keep 9a/9b only when siblings share a base.
  const parallelBases = useMemo(() => {
    const byBase = new Map<string, Set<string>>();
    for (const s of steps) {
      const m = /^(\d+)([a-z]+)$/i.exec(String(s.coord || "").trim());
      if (m) {
        const set = byBase.get(m[1]) || new Set<string>();
        set.add(String(s.coord).trim().toLowerCase());
        byBase.set(m[1], set);
      }
    }
    const multi = new Set<string>();
    for (const [b, set] of byBase) if (set.size > 1) multi.add(b);
    return multi;
  }, [steps]);

  const displayNum = (coord: string): string => {
    const t = coord.trim();
    const m = /^(\d+)([a-z]+)$/i.exec(t);
    if (m && !parallelBases.has(m[1])) return m[1];
    return t;
  };

  const artifacts = useMemo<ArtifactItem[]>(() => {
    if (!doc || !selectedRoomId) return [];
    const out: ArtifactItem[] = [];
    const seen = new Set<string>();
    // 1. workspace_tree files (/out/*)
    for (const [path, ref] of Object.entries(doc.workspace_tree || {})) {
      const sha = extractSha(ref.uri);
      if (!sha) continue;
      const name = path.split("/").pop() || path;
      seen.add(sha);
      out.push({
        name,
        url: `/v1/rooms/${encodeURIComponent(selectedRoomId)}/blobs/${sha}`,
        bytes: ref.size_bytes,
        mime: ref.mime,
        authorStep: ref.author_step,
      });
    }
    // 2. $bb_claim outputs from fields
    for (const [key, field] of Object.entries(doc.fields || {})) {
      const claim = parseClaim(field?.value);
      if (!claim || seen.has(claim.sha)) continue;
      seen.add(claim.sha);
      const prev = (claim.preview || "").trim();
      let ext = ".txt";
      if (/^<!doctype html|<html\b/i.test(prev) || (claim.mime || "").includes("html")) ext = ".html";
      else if (/^\\documentclass\b/.test(prev) || (claim.mime || "").includes("tex")) ext = ".tex";
      else if (prev.startsWith("{") || prev.startsWith("[") || (claim.mime || "").includes("json")) ext = ".json";
      out.push({
        name: `${key}${ext}`,
        url: `/v1/rooms/${encodeURIComponent(selectedRoomId)}/blobs/${claim.sha}`,
        bytes: claim.bytes,
        mime: claim.mime,
        preview: claim.preview,
      });
    }
    return out;
  }, [doc, selectedRoomId]);

  const openPreview = async (item: ArtifactItem) => {
    setRoomsOpen(false); // Always collapse rooms sidebar when opening Canvas preview
    setPreviewLoading(true);
    try {
      const token = await getAccessToken();
      const target = item.url.startsWith("http") ? item.url : `${BASE_URL}${item.url}`;
      const res = await fetch(target, { headers: token ? { Authorization: `Bearer ${token}` } : {} });
      const text = res.ok ? await res.text() : (item.preview || "Could not load artifact preview.");
      const isHtml = item.name.endsWith(".html") || /^<!doctype html|<html\b/i.test(text.trim());
      setPreviewItem({ name: item.name, content: text, isHtml, url: item.url });
    } catch {
      setPreviewItem({ name: item.name, content: item.preview || "Could not load artifact preview.", isHtml: false, url: item.url });
    } finally {
      setPreviewLoading(false);
    }
  };

  const doneCount = steps.filter((s) => ["done", "verified"].includes(String(s.status || "").toLowerCase())).length;
  const activeStep = steps.find((s) => ["running", "suspended"].includes(String(s.status || "").toLowerCase()));
  const pct = steps.length > 0 ? Math.round((doneCount / steps.length) * 100) : 0;
  const runState = String(doc?.status || "idle").toLowerCase();

  if (session === undefined) {
    return <div className="tr-shell"><main className="tr-main"><p className="tr-muted">Loading…</p></main></div>;
  }

  if (!session) {
    return (
      <div className="tr-shell">
        <main className="tr-main">
          <div className="tr-hero">
            <h1 style={{ margin: 0, fontSize: 20 }}>Sign in to view your runs</h1>
            <p className="tr-muted" style={{ margin: 0 }}>
              This minimal trial view loads your previous Kell execution rooms with zero sidebar clutter.
            </p>
            <div>
              <Link className="tr-btn tr-btn-primary" href="/sign-in?next=/trial">Sign in</Link>
            </div>
          </div>
        </main>
      </div>
    );
  }

  return (
    <div className="tr-shell" style={springVars()}>
      <header className="tr-topbar">
        <div className="tr-topbar-left">
          <button
            type="button"
            className="tr-icon-btn"
            aria-expanded={roomsOpen}
            aria-label={roomsOpen ? "Close runs sidebar" : `Open runs sidebar (${rooms.length})`}
            title={roomsOpen ? "Close runs" : `Previous runs (${rooms.length})`}
            onClick={() => setRoomsOpen((v) => !v)}
          >
            <PanelToggleIcon size={17} />
          </button>
          <h1 className="tr-title">
            {doc?.title || selectedRoom?.display_name || selectedRoom?.title || "Select a run"}
          </h1>
        </div>
        <div className="tr-topbar-right">
          {selectedRoomId && (
            <>
              <button type="button" className="tr-btn" onClick={() => void loadDoc(selectedRoomId)}>
                Refresh
              </button>
              <Link className="tr-btn" href={`/chat?room=${encodeURIComponent(selectedRoomId)}`}>
                Classic /chat →
              </Link>
            </>
          )}
        </div>
      </header>

      <main className="tr-main">
        {docLoading && !doc && <p className="tr-muted">Loading run…</p>}
        {docError && <p className="tr-muted">{docError}</p>}

        {doc && (
          <>
            {/* Hero Status + Progress + Instant Artifact Pills */}
            <section className="tr-hero" aria-label="Run overview">
              <div className="tr-hero-top">
                <span className="tr-pill" data-state={runState}>
                  {(runState === "running" || runState === "queued") && <span className="tr-pulse" aria-hidden="true" />}
                  {runState === "verified" ? "Verified ✓" : runState === "suspended" ? "Waiting on you" : runState}
                </span>
                <span className="tr-muted">
                  {doneCount} / {steps.length} steps ({pct}%)
                </span>
              </div>

              {activeStep && (
                <div style={{ fontSize: 14.5, fontWeight: 500 }}>
                  {displayNum(activeStep.coord)}. {activeStep.label}
                </div>
              )}

              <div className="tr-progress-track" aria-hidden="true">
                <div className="tr-progress-bar" style={{ width: `${pct}%` }} />
              </div>

              {artifacts.length > 0 && (
                <div className="tr-artifacts" aria-label="Artifacts">
                  {artifacts.map((art) => (
                    <div key={`${art.name}-${art.url}`} className="tr-chip">
                      <span className="tr-chip-name">{art.name}</span>
                      {art.bytes ? <span className="tr-chip-meta">{formatBytes(art.bytes)}</span> : null}
                      <button type="button" className="tr-chip-btn" onClick={() => void openPreview(art)}>
                        Open
                      </button>
                      <button type="button" className="tr-chip-btn" onClick={() => void downloadArtifact(art.url, art.name)}>
                        ↓
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </section>

            {/* Bare-Essentials 1-Line Step Timeline */}
            <section className="tr-timeline" aria-label="Execution steps">
              {steps.map((s) => {
                const st = String(s.status || "pending").toLowerCase();
                const isOpen = Boolean(expandedCoords[s.coord]);
                const num = displayNum(s.coord);
                const writes = (s.writes || [])
                  .map((k) => ({ key: k, field: doc.fields?.[k] }))
                  .filter((x) => x.field && x.field.value !== undefined && x.field.value !== null && x.field.value !== "");
                const stepArts = artifacts.filter((a) => a.authorStep === `step:${s.coord}` || a.authorStep === s.coord);

                return (
                  <div key={s.coord} className="tr-step" data-state={st}>
                    <button
                      type="button"
                      className="tr-step-row"
                      aria-expanded={isOpen}
                      onClick={() => setExpandedCoords((prev) => ({ ...prev, [s.coord]: !prev[s.coord] }))}
                    >
                      <span className="tr-step-num">
                        {st === "done" || st === "verified" ? num : st === "failed" ? "!" : num}
                      </span>
                      <span className="tr-step-label">{s.label || `Step ${num}`}</span>
                      <span className="tr-step-tag">
                        {st === "done" || st === "verified" ? "✓" : st === "running" ? "running…" : st === "suspended" ? "needs you" : st}
                        {stepArts.length > 0 ? ` · ${stepArts.length} file${stepArts.length === 1 ? "" : "s"}` : ""}
                      </span>
                    </button>

                    {isOpen && (
                      <div className="tr-step-body">
                        {stepArts.length > 0 && (
                          <div className="tr-artifacts" style={{ marginTop: 10 }}>
                            {stepArts.map((art) => (
                              <div key={art.url} className="tr-chip">
                                <span className="tr-chip-name">{art.name}</span>
                                <button type="button" className="tr-chip-btn" onClick={() => void openPreview(art)}>
                                  Open
                                </button>
                                <button type="button" className="tr-chip-btn" onClick={() => void downloadArtifact(art.url, art.name)}>
                                  ↓
                                </button>
                              </div>
                            ))}
                          </div>
                        )}
                        {writes.length > 0 ? (
                          writes.map(({ key, field }) => (
                            <pre key={key} className="tr-pre">{renderFieldText(field?.value).slice(0, 4000)}</pre>
                          ))
                        ) : (
                          <p className="tr-muted" style={{ margin: "10px 0 0" }}>
                            {st === "pending" ? "Queued — waiting for upstream steps." : "No inline output recorded."}
                          </p>
                        )}
                      </div>
                    )}
                  </div>
                );
              })}
            </section>
          </>
        )}
      </main>

      {/* Rooms Drawer — Closed by default */}
      {roomsOpen && (
        <div className="tr-drawer-backdrop" onClick={() => setRoomsOpen(false)}>
          <aside className="tr-drawer" aria-label="Previous runs" onClick={(e) => e.stopPropagation()}>
            <div className="tr-drawer-head">
              <strong>Previous Runs</strong>
              <button type="button" className="tr-btn" onClick={() => setRoomsOpen(false)}>✕</button>
            </div>
            <div className="tr-drawer-list">
              {roomsLoading && <p className="tr-muted" style={{ padding: 12 }}>Loading runs…</p>}
              {!roomsLoading && rooms.length === 0 && <p className="tr-muted" style={{ padding: 12 }}>No runs found yet.</p>}
              {rooms.map((r) => (
                <button
                  key={r.id}
                  type="button"
                  className="tr-room-item"
                  data-active={r.id === selectedRoomId ? "true" : undefined}
                  onClick={() => {
                    setSelectedRoomId(r.id);
                    setExpandedCoords({});
                    setRoomsOpen(false);
                  }}
                >
                  <span className="tr-room-name">{r.display_name || r.title}</span>
                  <span className="tr-room-sub">
                    {r.kind === "execution" ? "Procedure run" : "Room"} · {new Date(r.created_at).toLocaleDateString()}
                  </span>
                </button>
              ))}
            </div>
          </aside>
        </div>
      )}

      {/* Artifact Canvas Preview Sheet */}
      {(previewItem || previewLoading) && (
        <div className="tr-preview-backdrop" onClick={() => { setPreviewItem(null); setPreviewLoading(false); }}>
          <section className="tr-preview-sheet" aria-label="Artifact preview" onClick={(e) => e.stopPropagation()}>
            <div className="tr-drawer-head">
              <strong style={{ fontSize: 13 }}>{previewItem?.name || "Loading artifact…"}</strong>
              <div style={{ display: "flex", gap: 8 }}>
                {previewItem && (
                  <button type="button" className="tr-btn" onClick={() => void downloadArtifact(previewItem.url, previewItem.name)}>
                    Download
                  </button>
                )}
                <button type="button" className="tr-btn" onClick={() => { setPreviewItem(null); setPreviewLoading(false); }}>
                  ✕
                </button>
              </div>
            </div>
            {previewLoading ? (
              <p className="tr-muted" style={{ padding: 20 }}>Loading artifact…</p>
            ) : previewItem?.isHtml ? (
              <iframe
                className="tr-preview-frame"
                title={previewItem.name}
                sandbox="allow-scripts"
                srcDoc={previewItem.content}
              />
            ) : (
              <pre className="tr-pre" style={{ margin: 16, maxHeight: "none", flex: 1 }}>
                {previewItem?.content || ""}
              </pre>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
