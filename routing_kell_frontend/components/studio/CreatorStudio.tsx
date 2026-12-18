"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import Link from "next/link";
import SubmitWay from "@/components/submit/SubmitWay";
import WayListingEditor, { resolveThumbUrl } from "@/components/studio/WayListingEditor";
import CatalogExplorer from "@/components/studio/CatalogExplorer";
import ChildSuggestionDrawer from "@/components/studio/ChildSuggestionDrawer";
import StudioAssistantDrawer from "@/components/studio/StudioAssistantDrawer";
import EndpointVerificationModal from "@/components/studio/EndpointVerificationModal";
import FilePick, { type ReadResult } from "@/components/chat/FilePick";
import GithubImportDialog from "@/components/trial/GithubImportDialog";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import { useSmoothScroll } from "@/components/chat/useSmoothScroll";
import { springVars } from "@/lib/chat/spring";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken, getSession, onSessionChange, type Session } from "@/lib/session";
import { cleanInputs, submissionsApi, type SubmissionRow } from "@/lib/submissions-api";
import {
  draftToGoalMd,
  draftToProcedureMd,
  INITIAL_STUDIO_DRAFT,
  KELL_WAY_AUTHOR_PROMPT,
  parseGoalMd,
  parseProcedureMd,
  parseUploadedMarkdown,
  type WayDraft,
} from "@/lib/studio-markdown";
import "./studio.css";

type StudioTab = "create" | "ways" | "catalog" | "supply";
type AuthorMode = "split" | "guided" | "markdown";
type DocKind = "procedure" | "goal";

type QueuedUpload = {
  id: string;
  filename: string;
  draft: WayDraft;
  procedureMd: string;
  goalMd: string;
  status: "ready" | "submitting" | "submitted" | "error";
  submissionId?: string;
  error?: string;
};

const TAB_ORDER: StudioTab[] = ["create", "ways", "catalog", "supply"];
const DRAFT_KEY = "kell:submit-draft";
const GUIDE_SEEN_KEY = "kell:studio-guide-seen";

const STUDIO_DOC_LINKS = [
  {
    href: "/docs#authoring",
    title: "Authoring Ways, procedure.md & goal.md",
    desc: "Step syntax, uploading Markdown files, Specializes hierarchy, and verify checks.",
  },
  {
    href: "/docs#tools",
    title: "MCP & HTTPS Tools (Exa, Parallel, Monid)",
    desc: "1-click free-tier presets, tool: URIs, OAuth redirects, and async 202 tool jobs.",
  },
  {
    href: "/docs#models",
    title: "Models & BYO API Keys",
    desc: "Pinning DeepInfra / Hugging Face / custom models per step and step-level retries.",
  },
  {
    href: "/docs#billing",
    title: "Pricing, Quality Checks & Payouts",
    desc: "How runs are priced, verified, refunded, and settled monthly to bank or UPI.",
  },
] as const;

interface RolloutState {
  stage?: string;
  canary_pct?: number;
  shadow_report?: { passed?: number; failed?: number; total?: number; summary?: string;
                    [key: string]: unknown } | null;
  updated_at?: string | null;
}

const SUPPLY_CARDS = [
  {
    href: "/account/models",
    title: "Models & BYO Keys",
    desc: "List specialized models (DeepInfra, Hinoki, Hugging Face, custom endpoints) or manage your own API keys.",
  },
  {
    href: "/account/tools",
    title: "Registered Tools & MCP",
    desc: "Register remote MCP or HTTPS tools with pinned manifests, host-bound credentials, and OAuth.",
  },
  {
    href: "/account/earnings",
    title: "Earnings & Settlements",
    desc: "Track estimated earnings, monthly reconciled statements, and scheduled payouts to your bank or UPI.",
  },
  {
    href: "/account/sponsorships",
    title: "Sponsorships",
    desc: "Run reviewed, prepaid sponsored placements to promote your Ways, tools, or products.",
  },
];

function formatPrice(row: SubmissionRow): string {
  const p = row.pricing;
  if (!p) return "Draft";
  if (p.state === "free") return "Free";
  if (p.state === "priced" && typeof p.price_paise === "number") {
    return `₹${(p.price_paise / 100).toFixed(0)}`;
  }
  if (p.state === "pricing") return "Measuring…";
  return "Unpriced";
}

const KELL_MCP_AGENT_PROMPT = `Read Kell's official procedure syntax at https://www.kell.org.in/syntax.md.

Using our current session and workspace context (if this is a fresh chat, ask me 2 quick questions about the goal first):
1. Draft a complete, runnable Kell \`procedure.md\` (mark any step where a coding agent should answer project questions read-only with \`- assignee: coding_agent\` or \`- assignee: human_or_agent\`, and keep human-only approvals as \`- assignee: buyer\`).
2. If Kell's MCP tools (\`submit\` / \`submit_goal\`) are connected in this session, submit the procedure directly to my Kell account and share the review status and link.
3. If Kell MCP is NOT connected yet, output the full \`procedure.md\` so I can drop it into https://www.kell.org.in/studio — and remind me of the 1-time MCP setup:
   - Claude Code: \`claude mcp add --transport http kell https://mcp.kell.org.in/mcp\`
   - Claude.ai / ChatGPT Web / Cursor / Antigravity: add custom Remote MCP connector \`https://mcp.kell.org.in/mcp\` (OAuth 2.1).
4. Once connected in a coding-agent session, you can stay attached to any Kell room for read-only project Q&A via \`kell_get_room_question\`, \`kell_wait_for_question\`, and \`kell_answer_question\`.`;

function AiHelperCard({
  copied,
  onCopy,
  mcpCopied,
  onCopyMcp,
}: {
  copied: boolean;
  onCopy: () => void;
  mcpCopied: boolean;
  onCopyMcp: () => void;
}) {
  return (
    <div className="st-ai-helper" role="region" aria-label="Generate procedure.md and goal.md with your AI">
      <div className="st-ai-helper-copy">
        <div className="st-ai-logos" aria-hidden="true">
          <span className="st-ai-logo" title="Gemini">
            <img src="/icons/ai/gemini-color.svg" alt="" width={16} height={16} />
          </span>
          <span className="st-ai-logo" title="Claude">
            <img src="/icons/ai/claude-color.svg" alt="" width={16} height={16} />
          </span>
          <span className="st-ai-logo st-ai-logo-mono" title="ChatGPT">
            <img src="/icons/ai/openai.svg" alt="" width={16} height={16} />
          </span>
        </div>
        <div className="st-ai-text">
          <b>Turn any great AI session into a Way</b>
          <p className="st-ai-desc">
            Paste this prompt into Gemini, Claude, ChatGPT, or your coding assistant after a session you&apos;re proud of, then drop the generated{" "}
            <code>procedure.md</code> &amp; <code>goal.md</code> here.
          </p>
        </div>
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        <button
          type="button"
          className="st-btn st-ai-copy-btn"
          data-copied={copied || undefined}
          onClick={onCopy}
        >
          {copied ? (
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M20 6 9 17l-5-5" />
            </svg>
          ) : (
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <rect x="9" y="9" width="13" height="13" rx="2" />
              <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
            </svg>
          )}
          <span>{copied ? "Prompt copied" : "Copy format prompt"}</span>
        </button>
        <button
          type="button"
          className="st-btn st-ai-copy-btn"
          data-copied={mcpCopied || undefined}
          onClick={onCopyMcp}
          title="Copy a 1-session prompt for Antigravity, Claude Code, Cursor, Claude.ai, or ChatGPT to submit procedures and answer room Q&A via Kell MCP"
        >
          {mcpCopied ? (
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M20 6 9 17l-5-5" />
            </svg>
          ) : (
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83" />
            </svg>
          )}
          <span>{mcpCopied ? "MCP prompt copied" : "Copy MCP agent prompt"}</span>
        </button>
      </div>
    </div>
  );
}

/** S07 3.5: view and adjust the rollout stage/canary, and read the shadow-replay verdict. */
export function RolloutControls({ rollout, disabled = false, onSave }: {
  rollout: RolloutState | null;
  disabled?: boolean;
  onSave: (stage: string, canaryPct: number) => void;
}) {
  const pct = typeof rollout?.canary_pct === "number" ? rollout.canary_pct : 0;
  const [draftPct, setDraftPct] = useState(pct);
  useEffect(() => { setDraftPct(pct) }, [pct]);
  return (
    <div className="st-rollout" style={{ display: "grid", gap: 6, marginTop: 6 }}>
      <label htmlFor="st-canary" className="dim">Canary traffic</label>
      <input id="st-canary" type="range" min={0} max={100} step={5} value={draftPct} disabled={disabled}
             onChange={(e) => setDraftPct(Number(e.target.value))}
             onPointerUp={(e) => onSave(rollout?.stage ?? "stable", Number((e.currentTarget as HTMLInputElement).value))}
             onKeyUp={(e) => onSave(rollout?.stage ?? "stable", Number((e.currentTarget as HTMLInputElement).value))} />
      <p className="small dim">
        {rollout?.shadow_report
          ? `Shadow replay: ${rollout.shadow_report.passed ?? 0} passed / ${rollout.shadow_report.failed ?? 0} failed`
            + (typeof rollout.shadow_report.total === "number" ? ` of ${rollout.shadow_report.total}` : "")
          : "No shadow replay yet."}
      </p>
    </div>
  );
}

export default function CreatorStudio() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [tab, setTab] = useState<StudioTab>("create");
  const [authorMode, setAuthorMode] = useState<AuthorMode>("split");
  const [docKind, setDocKind] = useState<DocKind>("procedure");
  const [draft, setDraft] = useState<WayDraft>(INITIAL_STUDIO_DRAFT);
  const [procedureMd, setProcedureMd] = useState<string>(() => draftToProcedureMd(INITIAL_STUDIO_DRAFT));
  const [goalMd, setGoalMd] = useState<string>(() => draftToGoalMd(INITIAL_STUDIO_DRAFT));
  const [uploadedName, setUploadedName] = useState<string>("");
  const [uploadQueue, setUploadQueue] = useState<QueuedUpload[]>([]);
  const [activeQueueId, setActiveQueueId] = useState<string | null>(null);
  const [batchSubmitting, setBatchSubmitting] = useState(false);
  const [forkSource, setForkSource] = useState<{
    id: string;
    goal: string;
    mode: "fork" | "listing";
    status?: string;
    description?: string;
    thumb_url?: string | null;
    hidden_at?: string | null;
  } | null>(null);
  const [promptCopied, setPromptCopied] = useState(false);
  const [mcpPromptCopied, setMcpPromptCopied] = useState(false);
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [assistantUndoStack, setAssistantUndoStack] = useState<Array<{ procedureMd: string; goalMd: string }>>([]);
  const [mdStatus, setMdStatus] = useState<string | null>(null);
  const [dir, setDir] = useState<"next" | "prev">("next");
  const [editingId, setEditingId] = useState<string | undefined>(undefined);
  const [editingListingId, setEditingListingId] = useState<string | undefined>(undefined);
  const [reviewMode, setReviewMode] = useState<AuthorMode>("split");
  const [reviewDocKind, setReviewDocKind] = useState<DocKind>("procedure");
  const [reviewMd, setReviewMd] = useState<string>("");
  const [reviewGoalMd, setReviewGoalMd] = useState<string>("");
  const [reviewStepCount, setReviewStepCount] = useState<number>(0);
  const [reviewBusy, setReviewBusy] = useState<boolean>(false);
  const [reviewMsg, setReviewMsg] = useState<string | null>(null);
  const [reviewRev, setReviewRev] = useState<number>(0);
  const [ways, setWays] = useState<SubmissionRow[]>([]);
  const [waysState, setWaysState] = useState<"idle" | "loading" | "ok" | "error">("idle");
  const [waysError, setWaysError] = useState<string>("");
  const [rollout, setRollout] = useState<RolloutState | null>(null);
  const [guideOpen, setGuideOpen] = useState(false);
  const guideDialogRef = useRef<HTMLDialogElement>(null);

  // Open the Studio Guide popup once on a creator's first browser visit (never blocks returning creators or jsdom tests).
  useEffect(() => {
    if (!session) return;
    try {
      const seen = window.localStorage.getItem(GUIDE_SEEN_KEY);
      if (!seen && typeof HTMLDialogElement !== "undefined" && typeof HTMLDialogElement.prototype.showModal === "function") {
        setGuideOpen(true);
      }
    } catch { /* storage blocked */ }
  }, [session]);

  useEffect(() => {
    const d = guideDialogRef.current;
    if (!d) return;
    if (guideOpen && !d.open && typeof d.showModal === "function") {
      d.showModal();
    } else if (!guideOpen && d.open && typeof d.close === "function") {
      d.close();
    }
  }, [guideOpen]);

  const closeGuide = useCallback(() => {
    try { window.localStorage.setItem(GUIDE_SEEN_KEY, "1"); } catch { /* storage blocked */ }
    setGuideOpen(false);
  }, []);

  const api = useMemo(() => submissionsApi({ token: getAccessToken }), []);
  const slide = useSlideHighlight();
  const canvasScroll = useSmoothScroll();
  const formPaneScroll = useSmoothScroll();
  const mdPaneScroll = useSmoothScroll();
  const inspectorScroll = useSmoothScroll();
  const vars = useMemo(() => springVars(), []);
  const prevTab = useRef<StudioTab>("create");
  const [savedDraft, setSavedDraft] = useState<WayDraft | null>(null);
  const dirtyRef = useRef(false);

  const activeUserId = session?.subject || "";
  const draftStorageKey = activeUserId ? `${DRAFT_KEY}:${activeUserId}` : DRAFT_KEY;
  const prevUserIdRef = useRef<string>("");

  // Clear per-creator state whenever the signed-in account changes so one creator's Ways/draft
  // never bleed into another user's Studio view on the same browser.
  useEffect(() => {
    if (prevUserIdRef.current && prevUserIdRef.current !== activeUserId) {
      setWays([]);
      setWaysState("idle");
      setWaysError("");
      setEditingId(undefined);
      setEditingListingId(undefined);
      setSavedDraft(null);
      dirtyRef.current = false;
    }
    prevUserIdRef.current = activeUserId;
  }, [activeUserId]);

  // Start fresh on open instead of silently re-hydrating old Markdown; offer an explicit Restore pill if a prior draft exists.
  useEffect(() => {
    try {
      const saved = JSON.parse(window.localStorage.getItem(draftStorageKey) || "null");
      const hasContent = Boolean(
        saved &&
        typeof saved.goal === "string" &&
        (saved.goal.trim() ||
          (Array.isArray(saved.steps) &&
            saved.steps.some((s: { title?: string; prompt?: string; description?: string }) =>
              Boolean(s?.title?.trim() || s?.prompt?.trim() || s?.description?.trim()),
            ))),
      );
      if (hasContent) {
        setSavedDraft({
          goal: saved.goal || "",
          description: saved.description || "",
          steps: Array.isArray(saved.steps) && saved.steps.length ? saved.steps : INITIAL_STUDIO_DRAFT.steps,
        });
      }
    } catch { /* storage blocked */ }
  }, [draftStorageKey]);

  useEffect(() => {
    if (!dirtyRef.current) return;
    try {
      window.localStorage.setItem(draftStorageKey, JSON.stringify(draft));
    } catch { /* storage blocked */ }
  }, [draft, draftStorageKey]);

  const resetToBlankDraft = useCallback(() => {
    dirtyRef.current = false;
    setSavedDraft(null);
    setForkSource(null);
    setEditingListingId(undefined);
    setUploadedName("");
    setUploadQueue([]);
    setActiveQueueId(null);
    setMdStatus(null);
    setDraft(INITIAL_STUDIO_DRAFT);
    setProcedureMd(draftToProcedureMd(INITIAL_STUDIO_DRAFT));
    setGoalMd(draftToGoalMd(INITIAL_STUDIO_DRAFT));
    try { window.localStorage.removeItem(draftStorageKey); } catch { /* storage blocked */ }
  }, [draftStorageKey]);

  const restoreSavedDraft = useCallback(() => {
    if (!savedDraft) return;
    dirtyRef.current = true;
    setDraft(savedDraft);
    setProcedureMd(draftToProcedureMd(savedDraft));
    setGoalMd(draftToGoalMd(savedDraft));
    setSavedDraft(null);
  }, [savedDraft]);

  const dismissSavedDraft = useCallback(() => {
    setSavedDraft(null);
    try { window.localStorage.removeItem(draftStorageKey); } catch { /* storage blocked */ }
  }, [draftStorageKey]);

  const handleFormDraftChange = useCallback((next: WayDraft) => {
    dirtyRef.current = true;
    setSavedDraft(null);
    setDraft(next);
    const nextProc = draftToProcedureMd(next);
    const nextGoal = draftToGoalMd(next);
    setProcedureMd(nextProc);
    setGoalMd(nextGoal);
    setMdStatus(null);
    if (activeQueueId) {
      setUploadQueue((prev) =>
        prev.map((q) => (q.id === activeQueueId ? { ...q, draft: next, procedureMd: nextProc, goalMd: nextGoal } : q)),
      );
    }
  }, [activeQueueId]);

  const handleMarkdownChange = useCallback((raw: string) => {
    dirtyRef.current = true;
    setSavedDraft(null);
    setMdStatus(null);
    if (docKind === "procedure") {
      setProcedureMd(raw);
      setDraft((prev) => {
        const parsed = parseProcedureMd(raw, prev);
        // Preserve per-step reviewer status/reason carried from My Ways -> Edit / Fork while editing markdown.
        const withReview: WayDraft = {
          ...parsed,
          steps: parsed.steps.map((s, idx) => {
            const old = prev.steps[idx];
            if (!old || (!old.review_status && !old.review_reason)) return s;
            return { ...s, review_status: old.review_status, review_reason: old.review_reason };
          }),
        };
        const nextGoal = draftToGoalMd(withReview);
        setGoalMd(nextGoal);
        if (activeQueueId) {
          setUploadQueue((qPrev) =>
            qPrev.map((q) => (q.id === activeQueueId ? { ...q, draft: withReview, procedureMd: raw, goalMd: nextGoal } : q)),
          );
        }
        return withReview;
      });
    } else {
      setGoalMd(raw);
      setDraft((prev) => {
        const parsed = parseGoalMd(raw, prev);
        const nextProc = draftToProcedureMd(parsed);
        setProcedureMd(nextProc);
        if (activeQueueId) {
          setUploadQueue((qPrev) =>
            qPrev.map((q) => (q.id === activeQueueId ? { ...q, draft: parsed, procedureMd: nextProc, goalMd: raw } : q)),
          );
        }
        return parsed;
      });
    }
  }, [activeQueueId, docKind]);

  const handleUploadFile = useCallback((filename: string, text: string) => {
    const isGoalFile =
      filename.toLowerCase().includes("goal") ||
      (/^##\s+verify\b/im.test(text) && !/^##\s+steps\b/im.test(text));
    // A fresh procedure.md / SKILL.md replaces the current draft cleanly (never inheriting stale
    // fields from the previously uploaded file); only a companion goal.md merges onto the active draft.
    const baseDraft = isGoalFile ? draft : INITIAL_STUDIO_DRAFT;
    const { kind, draft: parsed } = parseUploadedMarkdown(filename, text, baseDraft);
    setUploadedName(filename);
    setUploadQueue([]);
    setActiveQueueId(null);
    if (!isGoalFile) setForkSource(null);
    setDraft(parsed);
    setProcedureMd(kind === "procedure" ? text : draftToProcedureMd(parsed));
    setGoalMd(kind === "goal" ? text : draftToGoalMd(parsed));
    setDocKind(kind === "goal" ? "goal" : "procedure");
    setMdStatus(`Loaded ${filename} (${parsed.steps.length} ${parsed.steps.length === 1 ? "step" : "steps"}).`);
  }, [draft]);

  const selectQueuedUpload = useCallback((item: QueuedUpload) => {
    setActiveQueueId(item.id);
    setUploadedName(item.filename);
    setDraft(item.draft);
    setProcedureMd(item.procedureMd);
    setGoalMd(item.goalMd);
    setDocKind("procedure");
    setMdStatus(`Editing ${item.filename} (${item.draft.steps.length} ${item.draft.steps.length === 1 ? "step" : "steps"}).`);
  }, []);

  const handleUploadFiles = useCallback((results: ReadResult[]) => {
    const texts = results.filter((r): r is ReadResult & { result: string } => typeof r.result === "string");
    if (texts.length === 0) return;
    if (texts.length === 1) {
      handleUploadFile(texts[0].file.name, texts[0].result);
      return;
    }

    const parsedItems = texts.map((r) => ({
      filename: r.file.name,
      text: r.result,
      ...parseUploadedMarkdown(r.file.name, r.result, INITIAL_STUDIO_DRAFT),
    }));
    const procFiles = parsedItems.filter((p) => p.kind === "procedure");
    const goalFiles = parsedItems.filter((p) => p.kind === "goal");

    // 1 procedure.md + 1 goal.md pair -> merge into the single active Way draft.
    if (procFiles.length === 1 && goalFiles.length === 1) {
      const merged = parseGoalMd(goalFiles[0].text, procFiles[0].draft);
      setUploadQueue([]);
      setActiveQueueId(null);
      setUploadedName(`${procFiles[0].filename} + ${goalFiles[0].filename}`);
      setDraft(merged);
      setProcedureMd(procFiles[0].text);
      setGoalMd(goalFiles[0].text);
      setDocKind("procedure");
      setMdStatus(`Loaded ${procFiles[0].filename} + ${goalFiles[0].filename} (${merged.steps.length} steps).`);
      return;
    }

    const targets = procFiles.length > 0 ? procFiles : parsedItems;
    const queue: QueuedUpload[] = targets.map((item, idx) => {
      const matchedGoal = goalFiles.find(
        (g) => g.draft.goal.trim().toLowerCase() === item.draft.goal.trim().toLowerCase(),
      );
      const finalDraft = matchedGoal ? parseGoalMd(matchedGoal.text, item.draft) : item.draft;
      return {
        id: `q-${Date.now()}-${idx}`,
        filename: item.filename,
        draft: finalDraft,
        procedureMd: item.kind === "procedure" ? item.text : draftToProcedureMd(finalDraft),
        goalMd: matchedGoal ? matchedGoal.text : draftToGoalMd(finalDraft),
        status: "ready",
      };
    });

    setUploadQueue(queue);
    setActiveQueueId(queue[0].id);
    setUploadedName(`${queue.length} files queued`);
    setDraft(queue[0].draft);
    setProcedureMd(queue[0].procedureMd);
    setGoalMd(queue[0].goalMd);
    setDocKind("procedure");
    setMdStatus(`Loaded ${queue.length} procedure files — click any to edit or submit all at once.`);
  }, [handleUploadFile]);

  const [verifyDraftEndpoint, setVerifyDraftEndpoint] = useState<{
    kind: "tool" | "model";
    url: string;
    modelId?: string;
    host: string;
  } | null>(null);

  const rawCustomEndpoints = useMemo(() => {
    const out: Array<{ kind: "tool" | "model"; url: string; modelId?: string; host: string }> = [];
    const seen = new Set<string>();
    for (const st of draft.steps || []) {
      const m = (st.model || "").trim();
      if (/^https?:\/\//i.test(m)) {
        const [rawBase, rawModel] = m.includes("::") ? m.split("::", 2) : [m, ""];
        const cleanUrl = rawBase.trim();
        const key = `model:${cleanUrl}:${rawModel.trim()}`;
        if (!seen.has(key)) {
          seen.add(key);
          let host = cleanUrl;
          try { host = new URL(cleanUrl).hostname.replace(/^www\./, ""); } catch { /* ignore */ }
          out.push({ kind: "model", url: cleanUrl, modelId: rawModel.trim() || undefined, host });
        }
      }
      const locVal = typeof st.locator === "string" ? st.locator.trim() : (st.locator?.value || "").trim();
      const locType = typeof st.locator === "string" ? "" : st.locator?.type || "";
      if (locType === "tool" && /^https?:\/\//i.test(locVal)) {
        const [rawToolBase] = locVal.includes("::") ? locVal.split("::", 2) : [locVal];
        const cleanUrl = rawToolBase.trim();
        const key = `tool:${cleanUrl.replace(/\/+$/, "").toLowerCase()}`;
        if (!seen.has(key)) {
          seen.add(key);
          let host = cleanUrl;
          try { host = new URL(cleanUrl).hostname.replace(/^www\./, ""); } catch { /* ignore */ }
          out.push({ kind: "tool", url: cleanUrl, host });
        }
      }
    }
    return out;
  }, [draft.steps]);

  const loadWayIntoEditor = useCallback(async (sourceId: string, mode: "fork" | "listing") => {
    setEditingId(undefined);
    setEditingListingId(undefined);
    prevTab.current = "create";
    setTab("create");
    setDocKind("procedure");
    try {
      const token = await getAccessToken();
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/${encodeURIComponent(sourceId)}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) return;
      const orig = (await res.json()) as {
        id?: string;
        parent_procedure_id?: string | null;
        goal_name?: string;
        description?: string;
        status?: string;
        thumb_url?: string | null;
        hidden_at?: string | null;
        can_edit_thumbnail?: boolean;
        inputs?: Array<{ key: string; label?: string; required?: boolean; help?: string; kind?: "text" | "file"; accept?: string }>;
        steps?: Array<{
          coord?: string | null;
          sweep?: string | null;
          model?: string | null;
          harness?: string | null;
          check?: string | null;
          check_expr?: string | null;
          produces?: string[] | string | null;
          outputs?: string | string[] | null;
          input_bindings?: Record<string, string> | string | null;
          kind?: string;
          title?: string;
          description?: string;
          prompt?: string;
          locator?: string | { type: "url" | "file" | "script" | "tool"; value: string } | null;
          inputs?: Array<{ key: string; label?: string; required?: boolean; help?: string; kind?: "text" | "file"; accept?: string }>;
          status?: "reviewing" | "ai_approved" | "approved" | "rejected";
          reason?: string;
        }>;
      };
      const origGoal = (orig.goal_name || "").trim();
      if (!origGoal) return;
      const isCrossUserFork = !Array.isArray(orig.steps) || orig.steps.length === 0;
      const nestedTargetId = (orig.parent_procedure_id || orig.id || sourceId).replace(/^proc-/, "");
      const nestedWayUrl = `https://kell.org.in/way/${nestedTargetId}`;
      const publicInputs = Array.isArray(orig.inputs) ? orig.inputs : [];

      const mappedSteps = !isCrossUserFork
        ? orig.steps!.map((s) => {
            const checkVal = (s.check || s.check_expr || "").trim();
            const outputsVal = (() => {
              const raw = s.outputs ?? s.produces;
              if (Array.isArray(raw)) return raw.map((x) => String(x || "").trim()).filter(Boolean).join(", ");
              if (typeof raw === "string") {
                const t = raw.trim();
                if (!t) return "";
                if (t.startsWith("[")) {
                  try {
                    const arr = JSON.parse(t);
                    if (Array.isArray(arr)) return arr.map((x) => String(x || "").trim()).filter(Boolean).join(", ");
                  } catch { /* keep raw string */ }
                }
                return t;
              }
              return "";
            })();
            const bindingsVal = (() => {
              let raw: unknown = s.input_bindings;
              for (let i = 0; i < 2; i += 1) {
                if (typeof raw === "string" && raw.trim()) {
                  try { raw = JSON.parse(raw); } catch { break; }
                } else {
                  break;
                }
              }
              if (raw && typeof raw === "object" && !Array.isArray(raw)) {
                const out: Record<string, string> = {};
                for (const [bk, bv] of Object.entries(raw as Record<string, unknown>)) {
                  const k = bk.trim();
                  const v = String(bv ?? "").trim();
                  if (k && v) out[k] = v;
                }
                if (Object.keys(out).length > 0) return out;
              }
              return undefined;
            })();
            return {
              ...(s.coord ? { coord: s.coord } : {}),
              ...(s.sweep ? { sweep: s.sweep } : {}),
              ...(s.model ? { model: s.model } : {}),
              ...(s.harness ? { harness: s.harness } : {}),
              ...(checkVal ? { check: checkVal } : {}),
              ...(outputsVal ? { outputs: outputsVal } : {}),
              ...(bindingsVal ? { input_bindings: bindingsVal } : {}),
              kind: (s.kind === "human" ? "human" : "automated") as "human" | "automated",
              title: s.title || "",
              description: s.kind === "human" ? (s.description || "") : undefined,
              prompt: s.kind === "human" ? undefined : (s.prompt || ""),
              locator: s.locator ?? "",
              inputs: (() => {
                if (Array.isArray(s.inputs)) return s.inputs;
                if (typeof s.inputs === "string") {
                  try {
                    const parsed = JSON.parse(s.inputs);
                    if (Array.isArray(parsed)) return parsed;
                  } catch { /* ignore malformed JSON */ }
                }
                return [];
              })(),
              review_status: s.status,
              review_reason: s.reason || "",
            };
          })
        : [
            {
              kind: "human" as const,
              title: `Provide inputs for ${origGoal}`,
              description: `Supply the inputs required to run "${origGoal}" and any extra instructions for your customized fork.`,
              assignee: "buyer" as const,
              inputs: publicInputs.length > 0
                ? publicInputs
                : [{ key: "request", label: "Your request or input", kind: "text" as const, required: true }],
            },
            {
              kind: "automated" as const,
              title: `Run ${origGoal}`,
              prompt: `Delegate core execution to the approved Way "${origGoal}" as a nested child room and return its full output.`,
              locator: nestedWayUrl,
              sub_goal: nestedWayUrl,
              outputs: "upstream_output",
              inputs: [],
            },
            {
              kind: "automated" as const,
              title: `Customize & refine output from ${origGoal}`,
              prompt: `Using the user's inputs and the output returned by "${origGoal}" in Step 2, refine, tailor, and format the final deliverable.`,
              model: "auto",
              outputs: "final_deliverable_md",
              inputs: [],
            },
          ];
      const steps = mappedSteps;
      const cleanForkId = /^[0-9a-f-]{36}$/i.test(sourceId) ? sourceId : undefined;
      const nextDraft: WayDraft = {
        ...INITIAL_STUDIO_DRAFT,
        goal: isCrossUserFork ? `${origGoal} (Fork)` : origGoal,
        description: orig.description || "",
        specializes: isCrossUserFork ? origGoal : "",
        forked_from_id: cleanForkId,
        steps,
      };
      setForkSource({
        id: sourceId,
        goal: origGoal,
        mode,
        status: orig.status,
        description: orig.description || "",
        thumb_url: orig.thumb_url ?? null,
        hidden_at: orig.hidden_at ?? null,
      });
      setDraft(nextDraft);
      setProcedureMd(draftToProcedureMd(nextDraft));
      setGoalMd(draftToGoalMd(nextDraft));
      setMdStatus(
        isCrossUserFork
          ? `Forked "${origGoal}" as a composable Way — original steps stay private to its creator, so Step 2 invokes it as a nested Way. Add steps before or after it!`
          : `Loaded "${origGoal}" into the editor — edit procedure.md or steps directly.`,
      );
    } catch { /* ignore fetch errors */ }
  }, []);

  useEffect(() => {
    void getSession().then(setSession);
    const params = new URLSearchParams(window.location.search);
    const id = params.get("id");
    const forkId = params.get("fork");
    const extendId = params.get("extend");
    const t = params.get("tab") as StudioTab | null;
    if (id) {
      setEditingId(id);
      prevTab.current = "ways";
      setTab("ways");
    }
    if (t && TAB_ORDER.includes(t)) {
      prevTab.current = t;
      setTab(t);
    }
    if (extendId) {
      void loadWayIntoEditor(extendId, "fork");
    } else if (forkId) {
      void loadWayIntoEditor(forkId, "fork");
    }
    return onSessionChange(setSession);
  }, [loadWayIntoEditor]);

  const openWayInRoom = useCallback(async (wayId: string) => {
    const token = await getAccessToken();
    if (!token) throw new Error("Sign in to run this Way.");
    const res = await fetch(`${MCP_ORIGIN}/v1/rooms/from-way`, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify({ submission_id: wayId }),
    });
    const body = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(body?.error?.message || body?.error || `the server answered ${res.status}`);
    }
    window.location.assign(`/chat?room=${encodeURIComponent(body.room_id)}&way=${encodeURIComponent(wayId)}`);
  }, []);

  const deleteWay = useCallback(async (row: SubmissionRow) => {
    const ok = window.confirm(
      `Delete "${row.goal_name}"?\n\nOnly this procedure is withdrawn from Browse and My Ways. The shared Goal and any forks or graph edges stay intact.`,
    );
    if (!ok) return;
    try {
      await api.remove(row.id);
      setWays((prev) => prev.filter((w) => w.id !== row.id));
      if (editingId === row.id) setEditingId(undefined);
      if (editingListingId === row.id) setEditingListingId(undefined);
    } catch (err) {
      setWaysError(err instanceof Error ? err.message : "Could not delete Way.");
    }
  }, [api, editingId, editingListingId]);

  const loadWays = useCallback(async () => {
    setWaysState("loading");
    setWaysError("");
    try {
      const rows = await api.list();
      setWays(rows);
      setWaysState("ok");
    } catch (err) {
      setWaysError(err instanceof Error ? err.message : "Could not load your Ways.");
      setWaysState("error");
    }
  }, [api]);

  const submitAllQueued = useCallback(async () => {
    if (batchSubmitting || uploadQueue.length === 0) return;
    setBatchSubmitting(true);
    let submittedCount = 0;
    for (const item of uploadQueue) {
      if (item.status === "submitted") continue;
      setUploadQueue((prev) =>
        prev.map((q) => (q.id === item.id ? { ...q, status: "submitting", error: undefined } : q)),
      );
      try {
        const usableSteps = item.draft.steps.filter(
          (s) => s.title?.trim() || s.description?.trim() || s.prompt?.trim() || s.locator,
        );
        const out = await api.submit({
          goal: item.draft.goal.trim() || item.filename.replace(/\.md$/i, ""),
          description: item.draft.description.trim(),
          steps: usableSteps,
          specializes: item.draft.specializes?.trim() || undefined,
          forked_from_id: item.draft.forked_from_id?.trim() || undefined,
          raw_markdown: item.procedureMd?.trim() || undefined,
        });
        for (let i = 0; i < usableSteps.length; i += 1) {
          const inputs = cleanInputs(usableSteps[i].inputs);
          if (!inputs?.length) continue;
          try {
            await api.saveInputs(out.id, i + 1, inputs);
          } catch { /* inputs can still be adjusted on the Way page */ }
        }
        submittedCount += 1;
        setUploadQueue((prev) =>
          prev.map((q) => (q.id === item.id ? { ...q, status: "submitted", submissionId: out.id } : q)),
        );
      } catch (err) {
        setUploadQueue((prev) =>
          prev.map((q) =>
            q.id === item.id
              ? { ...q, status: "error", error: err instanceof Error ? err.message : "Failed to submit" }
              : q,
          ),
        );
      }
    }
    setBatchSubmitting(false);
    if (submittedCount > 0) {
      setMdStatus(`Submitted ${submittedCount} ${submittedCount === 1 ? "Way" : "Ways"} for review.`);
      void loadWays();
    }
  }, [api, batchSubmitting, loadWays, uploadQueue]);

  useEffect(() => {
    if (!session) return;
    void loadWays();
  }, [session, loadWays]);

  useEffect(() => {
    if (!session || !editingId) {
      setRollout(null);
      return;
    }
    const ac = new AbortController();
    void (async () => {
      try {
        const token = await getAccessToken();
        if (!token || ac.signal.aborted) return;
        const r = await fetch(`${MCP_ORIGIN}/v1/studio/rollouts/${encodeURIComponent(editingId)}`, {
          headers: { Authorization: `Bearer ${token}` },
          signal: ac.signal,
        });
        if (!r.ok) {
          setRollout(null);
          return;
        }
        const data = (await r.json()) as RolloutState;
        if (!ac.signal.aborted) setRollout(data);
      } catch {
        if (!ac.signal.aborted) setRollout(null);
      }
    })();
    return () => ac.abort();
  }, [session, editingId]);

  const [rolloutBusy, setRolloutBusy] = useState(false);
  async function saveRollout(stage: string, canaryPct: number) {
    if (!editingId) return;
    setRolloutBusy(true);
    try {
      const token = await getAccessToken();
      if (!token) return;
      const r = await fetch(`${MCP_ORIGIN}/v1/studio/rollouts/${encodeURIComponent(editingId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ stage, canary_pct: Math.max(0, Math.min(100, canaryPct)),
                               shadow_report: rollout?.shadow_report ?? null }),
      });
      if (r.ok) setRollout((await r.json()) as RolloutState);
    } finally {
      setRolloutBusy(false);
    }
  }

  const switchTab = useCallback((next: StudioTab) => {
    setTab((curr) => {
      if (next === curr) return curr;
      setDir(TAB_ORDER.indexOf(next) >= TAB_ORDER.indexOf(prevTab.current) ? "next" : "prev");
      prevTab.current = next;
      return next;
    });
    canvasScroll.scrollTo(0);
    if (typeof window !== "undefined") {
      try {
        const url = new URL(window.location.href);
        if (url.searchParams.get("tab") !== next) {
          url.searchParams.set("tab", next);
          window.history.replaceState(null, "", url.pathname + url.search);
        }
      } catch { /* ignore */ }
      window.dispatchEvent(new CustomEvent("kell:studio-tab", { detail: next }));
    }
  }, [canvasScroll]);

  useEffect(() => {
    const onStudioTab = (e: Event) => {
      const next = (e as CustomEvent<string>).detail;
      if (next === "create" || next === "ways" || next === "catalog" || next === "supply") {
        setTab((curr) => {
          if (next === curr) return curr;
          setDir(TAB_ORDER.indexOf(next) >= TAB_ORDER.indexOf(prevTab.current) ? "next" : "prev");
          prevTab.current = next;
          return next;
        });
        canvasScroll.scrollTo(0);
      }
    };
    window.addEventListener("kell:studio-tab", onStudioTab);
    return () => window.removeEventListener("kell:studio-tab", onStudioTab);
  }, [canvasScroll]);

  const openSubmittedWay = (id: string) => {
    setEditingId(id);
    setReviewMsg(null);
    void loadWays();
    switchTab("ways");
  };

  useEffect(() => {
    if (!editingId) {
      setReviewMd("");
      setReviewGoalMd("");
      setReviewStepCount(0);
      setReviewMsg(null);
      return;
    }
    let cancelled = false;
    void api.get(editingId).then((sub) => {
      if (cancelled) return;
      const mappedDraft: WayDraft = {
        ...INITIAL_STUDIO_DRAFT,
        goal: sub.goal_name || "",
        description: sub.description || "",
        steps: (sub.steps || []).map((s) => ({
          kind: s.kind === "human" ? "human" : "automated",
          title: s.title || "",
          description: s.kind === "human" ? (s.description || "") : undefined,
          prompt: s.kind === "human" ? undefined : (s.prompt || ""),
          locator: s.locator ?? "",
          inputs: Array.isArray((s as { inputs?: unknown }).inputs) ? ((s as { inputs?: WayDraft["steps"][number]["inputs"] }).inputs ?? []) : [],
          review_status: s.status,
          review_reason: s.reason || "",
        })),
      };
      setReviewStepCount(mappedDraft.steps.length);
      setReviewMd(draftToProcedureMd(mappedDraft));
      setReviewGoalMd(draftToGoalMd(mappedDraft));
    }).catch(() => {
      if (!cancelled) setReviewMsg("Could not load Markdown for this Way.");
    });
    return () => { cancelled = true; };
  }, [api, editingId, reviewRev]);

  const applyReviewMarkdown = useCallback(async () => {
    if (!editingId || reviewBusy) return;
    setReviewBusy(true);
    setReviewMsg(null);
    try {
      const parsed = reviewDocKind === "goal" ? parseGoalMd(reviewGoalMd, parseProcedureMd(reviewMd)) : parseProcedureMd(reviewMd);
      if (!parsed.steps.length) {
        setReviewMsg("Add at least one step before applying Markdown changes.");
        return;
      }
      if (parsed.steps.length === reviewStepCount) {
        const updates = parsed.steps.map((s, idx) => ({ ...s, order: idx + 1 }));
        await api.fixSteps(editingId, updates);
        setReviewRev((n) => n + 1);
        void loadWays();
        setReviewMsg("Applied Markdown updates and re-queued review.");
      } else {
        const created = await api.submit({
          goal: parsed.goal,
          description: parsed.description,
          steps: parsed.steps,
          raw_markdown: reviewDocKind === "procedure" ? reviewMd : undefined,
        });
        setEditingId(created.id);
        setReviewRev((n) => n + 1);
        void loadWays();
        setReviewMsg("Step count changed — submitted updated Markdown as a new Way.");
      }
    } catch (err) {
      setReviewMsg((err as Error).message || "Could not apply Markdown changes.");
    } finally {
      setReviewBusy(false);
    }
  }, [api, editingId, loadWays, reviewBusy, reviewDocKind, reviewGoalMd, reviewMd, reviewStepCount]);

  const activeMd = docKind === "procedure" ? procedureMd : goalMd;
  const activeFilename = docKind === "procedure" ? "procedure.md" : "goal.md";
  const isSplit = tab === "create" && authorMode === "split";

  const copyAuthorPrompt = async () => {
    try {
      await navigator.clipboard.writeText(KELL_WAY_AUTHOR_PROMPT);
      setPromptCopied(true);
      setMdStatus("Copied AI prompt — paste it into any AI with your workflow to generate procedure.md & goal.md.");
      window.setTimeout(() => setPromptCopied(false), 2400);
    } catch {
      setMdStatus("Could not copy automatically — clipboard permission was blocked.");
    }
  };

  const copyMcpAgentPrompt = async () => {
    try {
      await navigator.clipboard.writeText(KELL_MCP_AGENT_PROMPT);
      setMcpPromptCopied(true);
      setMdStatus("Copied MCP agent prompt — paste into Antigravity, Claude Code, Cursor, Claude.ai, or ChatGPT to submit procedures & answer room Q&A.");
      window.setTimeout(() => setMcpPromptCopied(false), 2600);
    } catch {
      setMdStatus("Could not copy automatically — clipboard permission was blocked.");
    }
  };

  const applyAssistantDocs = (nextProc?: string | null, nextGoal?: string | null) => {
    setAssistantUndoStack((prev) => [...prev.slice(-9), { procedureMd, goalMd }]);
    if (nextProc && nextProc.trim()) {
      setDocKind("procedure");
      handleMarkdownChange(nextProc);
    }
    if (nextGoal && nextGoal.trim()) {
      setGoalMd(nextGoal);
    }
    setMdStatus("Applied Studio AI Assistant edit — click Undo last apply to revert anytime.");
  };

  const undoAssistantApply = () => {
    setAssistantUndoStack((prev) => {
      if (prev.length === 0) return prev;
      const last = prev[prev.length - 1];
      setProcedureMd(last.procedureMd);
      setGoalMd(last.goalMd);
      setDraft(parseProcedureMd(last.procedureMd));
      setMdStatus("Reverted last Studio AI Assistant edit.");
      return prev.slice(0, -1);
    });
  };

  const copyMarkdown = async () => {
    try {
      await navigator.clipboard.writeText(activeMd);
      setMdStatus(`Copied ${activeFilename} to clipboard.`);
    } catch {
      setMdStatus("Could not copy automatically — select the text and copy.");
    }
  };

  const downloadMarkdown = () => {
    const blob = new Blob([activeMd], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = activeFilename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 10_000);
    setMdStatus(`Downloaded ${activeFilename}.`);
  };

  return (
    <section className="st-page" style={vars}>
      {session === undefined && (
        <p className="small dim" role="status" style={{ padding: 24 }}>Checking your session…</p>
      )}

      {session === null && (
        <div className="st-canvas" style={{ maxWidth: 640, height: "auto", margin: "40px auto", borderRadius: 16 }}>
          <h2 style={{ fontSize: 22, marginBottom: 10 }}>Sign in to open Creator Studio</h2>
          <p className="st-card-desc" style={{ marginBottom: 16 }}>
            Author multi-step Ways visually or in procedure.md / goal.md, import GitHub repositories with upstream royalties, and manage your models, tools, and settlements.
          </p>
          <Link href="/sign-in?redirect=/studio" className="st-btn st-btn-primary">Sign in to Studio</Link>
        </div>
      )}

      {session && (
        <div className="st-shell" data-layout="top-tabs">
          <header className="st-topbar" aria-label="Studio navigation">
            <div className="st-topbar-brand">
              <span className="st-rail-dot" aria-hidden="true" />
              <h1 className="st-topbar-title">Creator Studio</h1>
            </div>
            <nav
              className="st-nav"
              role="tablist"
              aria-label="Studio sections"
              ref={slide('.st-tab', '[aria-selected="true"]')}
            >
              <button
                type="button"
                role="tab"
                className="st-tab"
                aria-selected={tab === "create"}
                onClick={() => switchTab("create")}
              >
                <span>Author Way</span>
              </button>
              <button
                type="button"
                role="tab"
                className="st-tab"
                aria-selected={tab === "ways"}
                onClick={() => switchTab("ways")}
              >
                <span>My Ways</span>
              </button>
              <button
                type="button"
                role="tab"
                className="st-tab"
                aria-selected={tab === "catalog"}
                onClick={() => switchTab("catalog")}
              >
                <span>Models, tools, &amp; MCP</span>
              </button>
              <button
                type="button"
                role="tab"
                className="st-tab"
                aria-selected={tab === "supply"}
                onClick={() => switchTab("supply")}
              >
                <span>Supply &amp; Revenue</span>
                <span className="st-tab-count mono">04</span>
              </button>
              <Link href="/account/earnings" className="st-tab">
                <span>Earnings</span>
                <span aria-hidden="true">→</span>
              </Link>
            </nav>
          </header>

          <main
            className="st-canvas"
            data-split={isSplit || undefined}
            ref={isSplit ? undefined : canvasScroll.attach}
            data-lenis-prevent
          >
            {tab === "create" && (
              <div key="create" className={`st-pane${isSplit ? " st-pane-split" : ""}`} data-dir={dir}>
                <div className="st-author-bar">
                  <div
                    className="st-seg"
                    role="tablist"
                    aria-label="Authoring format"
                    ref={slide('button.st-seg-btn', '[aria-selected="true"]')}
                  >
                    <button
                      type="button"
                      role="tab"
                      className="st-seg-btn"
                      aria-selected={authorMode === "split"}
                      onClick={() => setAuthorMode("split")}
                    >
                      Split view
                    </button>
                    <button
                      type="button"
                      role="tab"
                      className="st-seg-btn"
                      aria-selected={authorMode === "guided"}
                      onClick={() => setAuthorMode("guided")}
                    >
                      Guided form
                    </button>
                    <button
                      type="button"
                      role="tab"
                      className="st-seg-btn"
                      aria-selected={authorMode === "markdown"}
                      onClick={() => setAuthorMode("markdown")}
                    >
                      Markdown
                    </button>
                  </div>
                  <div className="st-author-actions">
                    <button
                      type="button"
                      className={assistantOpen ? "st-btn st-btn-primary" : "st-btn"}
                      onClick={() => setAssistantOpen((v) => !v)}
                      title="Open built-in Studio AI Assistant (5 free edits/day)"
                      style={{ fontSize: 12.5, padding: "5px 12px" }}
                    >
                      {assistantOpen ? "Hide AI Assistant" : "AI Assistant"}
                    </button>
                    <button
                      type="button"
                      className="st-icon-btn"
                      onClick={resetToBlankDraft}
                      aria-label="New blank Way"
                      title="New blank Way"
                    >
                      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                        <polyline points="14 2 14 8 20 8" />
                        <line x1="12" y1="18" x2="12" y2="12" />
                        <line x1="9" y1="15" x2="15" y2="15" />
                      </svg>
                    </button>
                    <button
                      type="button"
                      className="st-icon-btn"
                      onClick={() => setGuideOpen(true)}
                      aria-label="Studio Guide"
                      title="Studio Guide"
                    >
                      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <circle cx="12" cy="12" r="10" />
                        <polygon points="16.24 7.76 14.12 14.12 7.76 16.24 9.88 9.88 16.24 7.76" />
                      </svg>
                    </button>
                    <Link
                      href="/docs"
                      className="st-icon-btn"
                      aria-label="Documentation"
                      title="Documentation"
                    >
                      <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20" />
                        <path d="M8 7h8" />
                        <path d="M8 11h6" />
                      </svg>
                    </Link>
                  </div>
                </div>

                <StudioAssistantDrawer
                  open={assistantOpen}
                  onClose={() => setAssistantOpen(false)}
                  procedureMd={procedureMd}
                  goalMd={goalMd}
                  onApplyDocs={applyAssistantDocs}
                  onUndoLastApply={undoAssistantApply}
                  canUndo={assistantUndoStack.length > 0}
                />

                {savedDraft && !forkSource && (
                  <div className="st-fork-banner" role="status" style={{ marginBottom: 14 }}>
                    <span style={{ flex: 1, minWidth: 0 }}>
                      Unsaved draft from your last session
                      {savedDraft.goal.trim() ? `: "${savedDraft.goal.trim()}"` : ""}.
                    </span>
                    <div style={{ display: "flex", gap: 6, flexShrink: 0 }}>
                      <button type="button" className="st-btn" onClick={restoreSavedDraft}>Restore draft</button>
                      <button type="button" className="st-btn" onClick={dismissSavedDraft}>Dismiss</button>
                    </div>
                  </div>
                )}

                {forkSource && (
                  <div className="st-fork-banner" role="status" style={{ marginBottom: 14 }}>
                    <div style={{ display: "flex", flexDirection: "column", gap: 6, flex: 1, minWidth: 0 }}>
                      <span>
                        Editing <Link href={`/way/${encodeURIComponent(forkSource.id)}`}><b>{forkSource.goal}</b></Link>
                        {forkSource.mode === "listing"
                          ? " · update description, visibility, or thumbnail without re-review."
                          : " · changes publish as a linked fork (original stays live)."}
                        {(() => {
                          const badCount = draft.steps.filter((s) => s.review_status === "rejected").length;
                          return badCount > 0 ? (
                            <span className="sw-step-badge sw-step-badge-rejected" style={{ marginLeft: 8 }}>
                              {badCount} {badCount === 1 ? "step needs fix" : "steps need fixes"}
                            </span>
                          ) : null;
                        })()}
                      </span>
                      <div style={{ display: "flex", gap: 6, flexWrap: "wrap", alignItems: "center" }}>
                        <button
                          type="button"
                          className="st-btn"
                          onClick={() => { setForkSource(null); setDraft((d) => ({ ...d, forked_from_id: undefined })); }}
                        >
                          Close
                        </button>
                      </div>
                    </div>
                  </div>
                )}

                {uploadQueue.length > 0 && (
                  <div className="st-fork-banner" role="region" aria-label="Queued procedure uploads" style={{ marginBottom: 14 }}>
                    <div style={{ display: "flex", flexDirection: "column", gap: 10, width: "100%" }}>
                      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <b>{uploadQueue.length} procedure files ready</b>
                        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                          <button
                            type="button"
                            className="st-btn st-btn-primary"
                            disabled={batchSubmitting || uploadQueue.every((q) => q.status === "submitted")}
                            onClick={() => void submitAllQueued()}
                          >
                            {batchSubmitting
                              ? "Submitting…"
                              : `Submit all (${uploadQueue.filter((q) => q.status !== "submitted").length})`}
                          </button>
                          <button
                            type="button"
                            className="st-btn"
                            disabled={batchSubmitting}
                            onClick={() => { setUploadQueue([]); setActiveQueueId(null); setUploadedName(""); }}
                          >
                            Clear queue
                          </button>
                        </div>
                      </div>
                      <ul style={{ listStyle: "none", margin: 0, padding: 0, display: "flex", flexDirection: "column", gap: 6 }}>
                        {uploadQueue.map((item) => (
                          <li
                            key={item.id}
                            style={{
                              display: "flex",
                              alignItems: "center",
                              justifyContent: "space-between",
                              gap: 10,
                              padding: "8px 10px",
                              borderRadius: 10,
                              background: activeQueueId === item.id ? "var(--surface)" : "transparent",
                            }}
                          >
                            <div style={{ minWidth: 0 }}>
                              <button
                                type="button"
                                onClick={() => selectQueuedUpload(item)}
                                style={{
                                  background: "none",
                                  border: "none",
                                  padding: 0,
                                  textAlign: "left",
                                  cursor: "pointer",
                                  fontWeight: 600,
                                  color: "inherit",
                                }}
                              >
                                {item.draft.goal || item.filename}
                              </button>
                              <div className="small dim mono" style={{ fontSize: 11 }}>
                                {item.filename} · {item.draft.steps.length} steps
                                {item.error ? ` · ${item.error}` : ""}
                              </div>
                            </div>
                            <div style={{ display: "flex", alignItems: "center", gap: 8, flexShrink: 0 }}>
                              {item.status === "submitted" && item.submissionId ? (
                                <Link className="st-btn" href={`/way/${encodeURIComponent(item.submissionId)}`}>
                                  Submitted →
                                </Link>
                              ) : (
                                <span className="st-status" data-state={item.status === "error" ? "needs_changes" : "reviewing"}>
                                  {item.status}
                                </span>
                              )}
                              {!batchSubmitting && (
                                <button
                                  type="button"
                                  className="st-btn"
                                  onClick={() => {
                                    setUploadQueue((prev) => {
                                      const next = prev.filter((q) => q.id !== item.id);
                                      if (activeQueueId === item.id) {
                                        if (next[0]) selectQueuedUpload(next[0]);
                                        else { setActiveQueueId(null); setUploadedName(""); }
                                      }
                                      return next;
                                    });
                                  }}
                                >
                                  Remove
                                </button>
                              )}
                            </div>
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>
                )}

                {forkSource?.mode === "listing" ? (
                  <WayListingEditor
                    way={
                      ways.find((w) => w.id === forkSource.id) || {
                        id: forkSource.id,
                        goal_name: forkSource.goal,
                        description: forkSource.description || draft.description || "",
                        status: (forkSource.status as SubmissionRow["status"]) || "approved",
                        mode: "human_ai",
                        steps: draft.steps.length,
                        rejected: 0,
                        thumb_url: forkSource.thumb_url ?? null,
                        hidden_at: forkSource.hidden_at ?? null,
                        created_at: new Date().toISOString(),
                      }
                    }
                    api={api}
                    onSaved={() => void loadWays()}
                    onClose={() => setForkSource(null)}
                  />
                ) : isSplit ? (
                  <div className="st-split">
                    <div className="st-split-pane" ref={formPaneScroll.attach} data-lenis-prevent>
                      <div className="st-import-row">
                        <FilePick
                          as="text"
                          multiple
                          accept=".md,.markdown,.txt"
                          label="Drop procedure.md / goal.md"
                          hint=""
                          value={uploadedName || undefined}
                          onClear={() => { setUploadedName(""); setUploadQueue([]); setActiveQueueId(null); }}
                          onChange={(_ev, results) => handleUploadFiles(results)}
                        />
                        <GithubImportDialog defaultMode="publish_way" />
                      </div>
                      <AiHelperCard
                        copied={promptCopied}
                        onCopy={() => void copyAuthorPrompt()}
                        mcpCopied={mcpPromptCopied}
                        onCopyMcp={() => void copyMcpAgentPrompt()}
                      />
                      {rawCustomEndpoints.length > 0 && (
                        <div className="st-verify-alert" data-tone="ok" style={{ display: "grid", gap: 8, marginBottom: 12 }}>
                          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <span style={{ fontSize: 13 }}>
                              <b>Custom endpoint{rawCustomEndpoints.length === 1 ? "" : "s"} detected in procedure.md</b> — auto-probed on submit; connect an API key or verify Passport anytime:
                            </span>
                          </div>
                          <div className="st-preset-row">
                            {rawCustomEndpoints.map((ep) => (
                              <button
                                key={`${ep.kind}:${ep.url}:${ep.modelId || ""}`}
                                type="button"
                                className="st-btn"
                                onClick={() => setVerifyDraftEndpoint(ep)}
                              >
                                Connect &amp; Verify {ep.host}{ep.modelId ? ` (${ep.modelId})` : ""}
                              </button>
                            ))}
                          </div>
                        </div>
                      )}
                      <SubmitWay
                        api={api}
                        hideTabs
                        initialView="new"
                        draft={draft}
                        rawMarkdown={procedureMd}
                        onDraftChange={handleFormDraftChange}
                        onSubmitted={openSubmittedWay}
                        key="new-split"
                      />
                    </div>

                    <div className="st-split-pane st-split-md" ref={mdPaneScroll.attach} data-lenis-prevent>
                      <div className="st-md-bar">
                        <div
                          className="st-seg"
                          role="tablist"
                          aria-label="Document file"
                          ref={slide('button.st-doc-btn', '[aria-selected="true"]')}
                        >
                          <button
                            type="button"
                            role="tab"
                            className="st-seg-btn st-doc-btn mono"
                            aria-selected={docKind === "procedure"}
                            onClick={() => { setDocKind("procedure"); setMdStatus(null); }}
                          >
                            procedure.md
                          </button>
                          <button
                            type="button"
                            role="tab"
                            className="st-seg-btn st-doc-btn mono"
                            aria-selected={docKind === "goal"}
                            onClick={() => { setDocKind("goal"); setMdStatus(null); }}
                          >
                            goal.md
                          </button>
                        </div>
                        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                          <button type="button" className="st-btn" onClick={() => void copyMarkdown()}>Copy</button>
                          <button type="button" className="st-btn st-btn-primary" onClick={downloadMarkdown}>
                            Download
                          </button>
                        </div>
                      </div>
                      <textarea
                        className="st-md-area st-md-area-fill mono"
                        aria-label={`${activeFilename} editor`}
                        value={activeMd}
                        onChange={(e) => handleMarkdownChange(e.target.value)}
                        spellCheck={false}
                      />
                      {mdStatus && <p className="small dim" role="status">{mdStatus}</p>}
                    </div>
                  </div>
                ) : authorMode === "guided" ? (
                  <>
                    <div className="st-import-row">
                      <FilePick
                        as="text"
                        multiple
                        accept=".md,.markdown,.txt"
                        label="Drop procedure.md / goal.md"
                        hint=""
                        value={uploadedName || undefined}
                        onClear={() => { setUploadedName(""); setUploadQueue([]); setActiveQueueId(null); }}
                        onChange={(_ev, results) => handleUploadFiles(results)}
                      />
                      <GithubImportDialog defaultMode="publish_way" />
                    </div>
                    <AiHelperCard
                        copied={promptCopied}
                        onCopy={() => void copyAuthorPrompt()}
                        mcpCopied={mcpPromptCopied}
                        onCopyMcp={() => void copyMcpAgentPrompt()}
                      />
                    <SubmitWay
                      api={api}
                      hideTabs
                      initialView="new"
                      draft={draft}
                      rawMarkdown={procedureMd}
                      onDraftChange={handleFormDraftChange}
                      onSubmitted={openSubmittedWay}
                      key="new-guided"
                    />
                  </>
                ) : (
                  <div className="st-md-wrap">
                    <div className="st-import-row">
                      <FilePick
                        as="text"
                        multiple
                        accept=".md,.markdown,.txt"
                        label="Drop procedure.md / goal.md"
                        hint=""
                        value={uploadedName || undefined}
                        onClear={() => { setUploadedName(""); setUploadQueue([]); setActiveQueueId(null); }}
                        onChange={(_ev, results) => handleUploadFiles(results)}
                      />
                      <GithubImportDialog defaultMode="publish_way" />
                    </div>
                    <AiHelperCard
                      copied={promptCopied}
                      onCopy={() => void copyAuthorPrompt()}
                      mcpCopied={mcpPromptCopied}
                      onCopyMcp={() => void copyMcpAgentPrompt()}
                    />
                    <div className="st-md-bar">
                      <div
                        className="st-seg"
                        role="tablist"
                        aria-label="Document file"
                        ref={slide('button.st-doc-btn', '[aria-selected="true"]')}
                      >
                        <button
                          type="button"
                          role="tab"
                          className="st-seg-btn st-doc-btn mono"
                          aria-selected={docKind === "procedure"}
                          onClick={() => { setDocKind("procedure"); setMdStatus(null); }}
                        >
                          procedure.md
                        </button>
                        <button
                          type="button"
                          role="tab"
                          className="st-seg-btn st-doc-btn mono"
                          aria-selected={docKind === "goal"}
                          onClick={() => { setDocKind("goal"); setMdStatus(null); }}
                        >
                          goal.md
                        </button>
                      </div>
                      <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                        <button type="button" className="st-btn" onClick={() => void copyMarkdown()}>Copy</button>
                        <button type="button" className="st-btn st-btn-primary" onClick={downloadMarkdown}>
                          Download {activeFilename}
                        </button>
                      </div>
                    </div>
                    <textarea
                      className="st-md-area mono"
                      aria-label={`${activeFilename} editor`}
                      value={activeMd}
                      onChange={(e) => handleMarkdownChange(e.target.value)}
                      spellCheck={false}
                    />
                    {mdStatus && <p className="small dim" role="status">{mdStatus}</p>}
                    {docKind === "procedure" && (
                      <ChildSuggestionDrawer
                        parentProcedureId={draft.goal || "draft-parent"}
                        draftRevision={procedureMd.length}
                        stepIntent={draft.goal || ""}
                        upstreamInputs={Object.fromEntries(
                          draft.steps
                            .flatMap((s) => s.inputs || [])
                            .map((inp) => [inp.key || inp.label || "input", inp.kind || "any"]),
                        )}
                        onAcceptStep={(markdownStep) => {
                          handleMarkdownChange(`${procedureMd.trimEnd()}\n\n${markdownStep}\n`);
                        }}
                      />
                    )}
                  </div>
                )}
              </div>
            )}

            {tab === "ways" && (
              <div key="ways" className="st-pane" data-dir={dir}>
                <div className="st-section-head">
                  <h2>My Ways</h2>
                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                    {editingId && !editingListingId && (
                      <div className="st-seg" role="tablist" aria-label="Review authoring mode">
                        {(["split", "guided", "markdown"] as const).map((m) => (
                          <button
                            key={m}
                            type="button"
                            role="tab"
                            className="st-seg-btn"
                            aria-selected={reviewMode === m}
                            onClick={() => setReviewMode(m)}
                          >
                            {m === "split" ? "Split" : m === "guided" ? "Guided" : "Markdown"}
                          </button>
                        ))}
                      </div>
                    )}
                    {(editingId || editingListingId) && (
                      <button
                        type="button"
                        className="st-btn"
                        onClick={() => { setEditingId(undefined); setEditingListingId(undefined); }}
                      >
                        All Ways
                      </button>
                    )}
                    <button type="button" className="st-btn" onClick={() => void loadWays()}>
                      Refresh
                    </button>
                    <button type="button" className="st-btn st-btn-primary" onClick={() => switchTab("create")}>
                      + New Way
                    </button>
                  </div>
                </div>

                {editingListingId ? (
                  (() => {
                    const target = ways.find((w) => w.id === editingListingId);
                    return target ? (
                      <WayListingEditor
                        way={target}
                        api={api}
                        onSaved={() => void loadWays()}
                        onClose={() => setEditingListingId(undefined)}
                      />
                    ) : (
                      <p className="small dim">Loading Way details…</p>
                    );
                  })()
                ) : editingId ? (
                  (() => {
                    const activeReviewMd = reviewDocKind === "goal" ? reviewGoalMd : reviewMd;
                    const activeReviewFile = reviewDocKind === "goal" ? "goal.md" : "procedure.md";
                    const mdPane = (
                      <div className="st-split-pane st-split-md" data-lenis-prevent>
                        <div className="st-md-bar">
                          <div className="st-seg" role="tablist" aria-label="Reviewed document file">
                            <button
                              type="button"
                              role="tab"
                              className="st-seg-btn st-doc-btn mono"
                              aria-selected={reviewDocKind === "procedure"}
                              onClick={() => { setReviewDocKind("procedure"); setReviewMsg(null); }}
                            >
                              procedure.md
                            </button>
                            <button
                              type="button"
                              role="tab"
                              className="st-seg-btn st-doc-btn mono"
                              aria-selected={reviewDocKind === "goal"}
                              onClick={() => { setReviewDocKind("goal"); setReviewMsg(null); }}
                            >
                              goal.md
                            </button>
                          </div>
                          <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                            <button
                              type="button"
                              className="st-btn"
                              onClick={() => {
                                void navigator.clipboard?.writeText(activeReviewMd);
                                setReviewMsg(`Copied ${activeReviewFile}.`);
                              }}
                            >
                              Copy
                            </button>
                            <button
                              type="button"
                              className="st-btn"
                              onClick={() => {
                                const blob = new Blob([activeReviewMd], { type: "text/markdown;charset=utf-8" });
                                const url = URL.createObjectURL(blob);
                                const a = document.createElement("a");
                                a.href = url;
                                a.download = activeReviewFile;
                                a.click();
                                URL.revokeObjectURL(url);
                              }}
                            >
                              Download
                            </button>
                            <button
                              type="button"
                              className="st-btn st-btn-primary"
                              disabled={reviewBusy}
                              onClick={() => void applyReviewMarkdown()}
                            >
                              {reviewBusy ? "Applying…" : "Apply Markdown fixes"}
                            </button>
                          </div>
                        </div>
                        <textarea
                          className="st-md-area st-md-area-fill mono"
                          aria-label={`Reviewed ${activeReviewFile} editor`}
                          value={activeReviewMd}
                          onChange={(e) => {
                            if (reviewDocKind === "goal") setReviewGoalMd(e.target.value);
                            else setReviewMd(e.target.value);
                          }}
                          spellCheck={false}
                        />
                        {reviewMsg && <p className="small dim" role="status">{reviewMsg}</p>}
                      </div>
                    );
                    if (reviewMode === "markdown") {
                      return <div className="st-md-wrap">{mdPane}</div>;
                    }
                    if (reviewMode === "guided") {
                      return (
                        <SubmitWay
                          api={api}
                          hideTabs
                          initial={editingId}
                          onBack={() => setEditingId(undefined)}
                          onRunInRoom={openWayInRoom}
                          key={`one-${editingId}-${reviewRev}`}
                        />
                      );
                    }
                    return (
                      <div className="st-split">
                        <div className="st-split-pane" data-lenis-prevent>
                          <SubmitWay
                            api={api}
                            hideTabs
                            initial={editingId}
                            onBack={() => setEditingId(undefined)}
                            onRunInRoom={openWayInRoom}
                            key={`one-${editingId}-${reviewRev}`}
                          />
                        </div>
                        {mdPane}
                      </div>
                    );
                  })()
                ) : (
                  <>
                    {waysState === "loading" && <p className="small dim" role="status">Loading your Ways…</p>}
                    {waysState === "error" && <p className="small" role="alert">{waysError}</p>}
                    {waysState === "ok" && ways.length === 0 && (
                      <div>
                        <p className="st-card-desc" style={{ marginBottom: 14 }}>
                          You have not submitted a Way yet. Start with a 1-line Goal, edit procedure.md, or import a GitHub repository.
                        </p>
                        <button type="button" className="st-btn st-btn-primary" onClick={() => switchTab("create")}>
                          Create your first Way
                        </button>
                      </div>
                    )}

                    {ways.length > 0 && (
                      <ul className="st-way-list">
                        {ways.map((row, i) => {
                          const isAccepted = row.status === "approved" || row.status === "ai_approved";
                          const thumb = resolveThumbUrl(row.thumb_url);
                          return (
                            <li
                              key={row.id}
                              className="st-way-row"
                              style={{ ["--st-i" as string]: i }}
                            >
                              <div className="st-way-main">
                                {isAccepted && (
                                  <div className="st-way-thumb" aria-hidden={!thumb}>
                                    {thumb ? (
                                      <img src={thumb} alt={`Thumbnail for ${row.goal_name}`} />
                                    ) : (
                                      <span className="st-way-thumb-empty">No image</span>
                                    )}
                                  </div>
                                )}
                                <div style={{ minWidth: 0 }}>
                                  <div className="st-card-title">{row.goal_name}</div>
                                  <div className="st-card-desc mono" style={{ fontSize: 12, marginTop: 4 }}>
                                    {row.steps} steps · {formatPrice(row)}
                                    {row.hidden_at ? " · Unlisted" : ""}
                                    {row.rejected > 0 ? ` · ${row.rejected} needs fix` : ""}
                                  </div>
                                </div>
                              </div>
                              <div className="st-way-actions">
                                <span className="st-status" data-state={row.status}>{row.status.replace("_", " ")}</span>
                                <button
                                  type="button"
                                  className="st-btn"
                                  onClick={() => void loadWayIntoEditor(row.id, "fork")}
                                >
                                  Edit / Fork
                                </button>
                                <button
                                  type="button"
                                  className="st-btn st-btn-danger"
                                  onClick={() => void deleteWay(row)}
                                >
                                  Delete
                                </button>
                              </div>
                            </li>
                          );
                        })}
                      </ul>
                    )}
                  </>
                )}
              </div>
            )}

            {tab === "catalog" && (
              <div key="catalog" className="st-pane" data-dir={dir}>
                <CatalogExplorer embedded />
              </div>
            )}

            {tab === "supply" && (
              <div key="supply" className="st-pane" data-dir={dir}>
                <div className="st-section-head">
                  <h2>Models, Tools & Revenue</h2>
                </div>
                <div className="st-card-grid">
                  {SUPPLY_CARDS.map((card, i) => (
                    <Link
                      key={card.href}
                      href={card.href}
                      className="st-card"
                      style={{ ["--st-i" as string]: i }}
                    >
                      <div className="st-card-top">
                        <span className="st-card-title">{card.title}</span>
                        <span className="dim" aria-hidden="true">→</span>
                      </div>
                      <p className="st-card-desc">{card.desc}</p>
                    </Link>
                  ))}
                </div>
              </div>
            )}
          </main>
        </div>
      )}

      <EndpointVerificationModal
        open={Boolean(verifyDraftEndpoint)}
        initialKind={verifyDraftEndpoint?.kind || "model"}
        initialUrl={verifyDraftEndpoint?.url || ""}
        initialModelId={verifyDraftEndpoint?.modelId || ""}
        initialLabel={verifyDraftEndpoint?.host || ""}
        onClose={() => setVerifyDraftEndpoint(null)}
        onPublished={(info) => {
          if (!verifyDraftEndpoint || !info?.handle) return;
          const targetBase = verifyDraftEndpoint.url.replace(/\/+$/, "").toLowerCase();
          if (verifyDraftEndpoint.kind === "model") {
            const targetModel = (verifyDraftEndpoint.modelId || "").toLowerCase();
            const nextSteps = (draft.steps || []).map((st) => {
              const raw = (st.model || "").trim();
              if (!/^https?:\/\//i.test(raw)) return st;
              const [b, m] = raw.includes("::") ? raw.split("::", 2) : [raw, ""];
              if (b.trim().replace(/\/+$/, "").toLowerCase() === targetBase && (!targetModel || m.trim().toLowerCase() === targetModel)) {
                return { ...st, model: info.handle };
              }
              return st;
            });
            const nextDraft = { ...draft, steps: nextSteps };
            setDraft(nextDraft);
            setProcedureMd(draftToProcedureMd(nextDraft));
            setMdStatus(`Verified & replaced ${verifyDraftEndpoint.host} with catalog model "${info.handle}" across all matching steps.`);
          } else {
            const regPrefix = info.handle.includes("/") ? info.handle.slice(0, info.handle.lastIndexOf("/") + 1) : `${info.handle}/`;
            const nextSteps = (draft.steps || []).map((st) => {
              const locVal = typeof st.locator === "string" ? st.locator.trim() : (st.locator?.value || "").trim();
              const locType = typeof st.locator === "string" ? "" : st.locator?.type || "";
              if (locType !== "tool" || !/^https?:\/\//i.test(locVal)) return st;
              const [b, action] = locVal.includes("::") ? locVal.split("::", 2) : [locVal, ""];
              if (b.trim().replace(/\/+$/, "").toLowerCase() === targetBase) {
                const nextHandle = action.trim() ? `${regPrefix}${action.trim()}` : info.handle;
                return { ...st, locator: { type: "tool" as const, value: nextHandle } };
              }
              return st;
            });
            const nextDraft = { ...draft, steps: nextSteps };
            setDraft(nextDraft);
            setProcedureMd(draftToProcedureMd(nextDraft));
            setMdStatus(`Verified & replaced ${verifyDraftEndpoint.host} with registered tool "${info.handle}" across all matching steps.`);
          }
        }}
      />

      <dialog
        ref={guideDialogRef}
        className="st-guide-dialog"
        data-lenis-prevent
        aria-labelledby="st-guide-title"
        onCancel={(e) => { e.preventDefault(); closeGuide(); }}
        onClick={(e) => { if (e.target === guideDialogRef.current) closeGuide(); }}
      >
        <div className="st-guide-frame">
          <header className="st-guide-head">
            <div>
              <span className="st-guide-kicker mono">Creator Studio · Quick Guide</span>
              <h2 id="st-guide-title">Build &amp; ship executable Ways</h2>
            </div>
            <button type="button" className="st-guide-close" aria-label="Close guide" onClick={closeGuide}>
              ×
            </button>
          </header>

          <div className="st-guide-body">
            <ol className="st-guide-steps">
              <li>
                <b>Share your expertise &amp; earn:</b> Publish repeatable Ways, tools, or custom models — every time someone runs your Way, your share is recorded automatically.
              </li>
              <li>
                <b>Start from a chat, build visually, or upload:</b> Copy our end-of-chat prompt into ChatGPT, Gemini, or Claude, edit steps visually, or drop in a <code>procedure.md</code> file.
              </li>
              <li>
                <b>Connect verified tools &amp; models:</b> Browse <b>Models, tools, &amp; MCP</b> in the sidebar or paste any <code>https://</code> endpoint to test and verify it inline.
              </li>
            </ol>

            <div className="st-guide-docs">
              <span className="st-rail-title mono">Relevant Documentation</span>
              <div className="st-guide-grid">
                {STUDIO_DOC_LINKS.map((item) => (
                  <Link
                    key={item.href}
                    href={item.href}
                    className="st-guide-doc-card"
                    onClick={closeGuide}
                  >
                    <div className="st-card-top">
                      <span className="st-guide-doc-title">{item.title}</span>
                      <span className="dim" aria-hidden="true">→</span>
                    </div>
                    <p className="st-card-desc">{item.desc}</p>
                  </Link>
                ))}
              </div>
            </div>
          </div>

          <footer className="st-guide-foot">
            <Link href="/docs" className="st-btn" onClick={closeGuide}>
              Open full Docs →
            </Link>
            <button type="button" className="st-btn st-btn-primary" onClick={closeGuide}>
              Got it, start building
            </button>
          </footer>
        </div>
      </dialog>
    </section>
  );
}
