"use client";
// One step's locator, as a person writes it (2026-11-18).
//
// The server has always accepted a script as a step's locator (submissions/intake.py's SCRIPT_EXT, checked and run by
// review.py and sandbox.py), but the form gave one vague box -- "a website, a file or script link, or a tool name" -- so
// nobody could tell that pointing a step at their own script was allowed, what it had to look like, or why a local path
// is refused. This splits that box into the three things the server actually distinguishes, and says the rule for each
// where the person is typing instead of after they submit.
//
// What the server enforces, which the hints mirror:
//   * a script must be a URL, not a path on the person's machine (review.py:157 -- kell cannot open your disk)
//   * only Python, shell and JavaScript can run (review.py:160 / sandbox.py RUNTIMES) -- writing .rb passes intake and
//     then fails review, so that is caught here, before the step is written
//   * the script is fetched and executed, so it must be public
import { useEffect, useState } from "react";
import Link from "next/link";
import { MCP_ORIGIN } from "@/lib/connector";
import { getAccessToken } from "@/lib/session";

const SCRIPT_EXT = [".py", ".sh", ".bash", ".js", ".mjs"];
const LOCAL_PATH = /^(?:[a-zA-Z]:[\\/]|\\\\|~(?:[\\/]|$)|\/(?:Users|home|root|tmp|var|opt|mnt)\b)/;

export type LocatorKind = "url" | "script" | "tool" | "procedure";

interface DiscoveredToolReg {
  id: string;
  label: string;
  kind: string;
  approved_at?: string | null;
  tools: { name: string; definition_sha256?: string }[];
}

/** One Way a step can call as a child (S10 §3.10). */
interface WayOption {
  /** The id the locator names: the published Way's procedure row, else the submission. */
  target: string;
  label: string;
  detail: string;
}

const DB_WAY = /^(?:https?:\/\/(?:www\.)?kell\.org\.in)?\/way\/([0-9a-fA-F-]{36}|[A-Za-z0-9_-]+)\/?(?:[?#].*)?$|^db:\/\/procedures?\//i;
const DB_GOAL = /^(db:\/\/goals?\/|goal:\/\/|goal:)/i;

let cachedToolsPromise: Promise<DiscoveredToolReg[]> | null = null;
let cachedWaysPromise: Promise<WayOption[]> | null = null;

/** Approved Ways a step can nest (S10 §3.10): the public catalogue plus the creator's own approved Ways. */
function loadWays(): Promise<WayOption[]> {
  if (cachedWaysPromise) return cachedWaysPromise;
  cachedWaysPromise = (async () => {
    const seen = new Set<string>();
    const out: WayOption[] = [];
    const add = (row: { id?: string; goal_name?: string; parent_procedure_id?: string | null; description?: string }) => {
      // `proc-<uuid>` is how the public catalogue ids a Way published as a document; the bare id is a
      // submission. Either way the locator names the Way's own procedure row when there is one.
      const bare = String(row.id || "").replace(/^proc-/, "");
      const target = String(row.parent_procedure_id || bare || "").trim();
      if (!target || seen.has(target)) return;
      seen.add(target);
      out.push({ target, label: String(row.goal_name || "Way"), detail: String(row.description || "").slice(0, 90) });
    };
    try {
      const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions/public?limit=50`);
      if (res.ok) {
        const data = (await res.json()) as { ways?: { id?: string; goal_name?: string; parent_procedure_id?: string | null; description?: string }[] };
        for (const row of data.ways || []) add(row);
      }
    } catch { /* the catalogue may be unreachable; the person can still paste an id */ }
    try {
      const token = await getAccessToken();
      if (token) {
        const res = await fetch(`${MCP_ORIGIN}/v1/goals/submissions`, {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (res.ok) {
          const data = (await res.json()) as { submissions?: { id?: string; goal_name?: string; status?: string; parent_procedure_id?: string | null; description?: string }[] };
          for (const row of data.submissions || []) {
            if (row.status === "approved" || row.status === "ai_approved") add(row);
          }
        }
      }
    } catch { /* not signed in: the public list is enough */ }
    return out;
  })();
  return cachedWaysPromise;
}

function loadDiscoveredTools(force = false): Promise<DiscoveredToolReg[]> {
  if (!force && cachedToolsPromise) return cachedToolsPromise;
  cachedToolsPromise = (async () => {
    try {
      const token = await getAccessToken();
      if (!token) return [];
      const res = await fetch(`${MCP_ORIGIN}/v1/tools/discover`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!res.ok) return [];
      const data = (await res.json()) as { tools?: DiscoveredToolReg[] };
      return Array.isArray(data.tools) ? data.tools : [];
    } catch {
      return [];
    }
  })();
  return cachedToolsPromise;
}

/** What kind a locator the person already typed looks like, so reopening a step shows the right choice. */
export function kindOf(value: string): LocatorKind {
  const v = value.trim();
  if (!v) return "url";
  if (/^tool:(?:\/\/)?/i.test(v)) return "tool";
  // A nested Way or goal is a document address (S10 §3.10), not a link to a page.
  if (DB_WAY.test(v) || DB_GOAL.test(v)) return "procedure";
  const path = v.split("?")[0].split("#")[0].toLowerCase();
  if (SCRIPT_EXT.some((e) => path.endsWith(e))) return "script";
  if (!/^https?:\/\//i.test(v) && !LOCAL_PATH.test(v)) return "tool";
  return "url";
}

/** Why this locator will not work, in the words the reviewer would use. Empty when it is fine (or still being typed). */
export function locatorProblem(kind: LocatorKind, value: string): string {
  const v = value.trim();
  if (!v) return "";
  if (kind === "procedure" && !DB_WAY.test(v) && !DB_GOAL.test(v))
    return "Pick a Way below (or paste https://kell.org.in/way/<id>) — a nested step runs another approved Way.";
  if (kind === "script") {
    if (LOCAL_PATH.test(v)) return "kell cannot open a file on your computer: link the script (a GitHub raw link works).";
    if (!/^https?:\/\//i.test(v)) return "a script locator must be a link, e.g. https://raw.githubusercontent.com/…/tool.py";
    if (!SCRIPT_EXT.some((e) => v.split("?")[0].toLowerCase().endsWith(e)))
      return "kell runs Python (.py), shell (.sh) or JavaScript (.js) scripts; this link is none of those.";
  }
  if (kind === "url" && LOCAL_PATH.test(v)) return "kell cannot open a file on your computer: give a website link instead.";
  return "";
}

const PLACEHOLDER: Record<LocatorKind, string> = {
  url: "https://example.com/page-to-read",
  script: "https://raw.githubusercontent.com/you/repo/main/tool.py",
  tool: "Paste https://… MCP/OpenAPI URL or pick a registered tool below",
  procedure: "Pick another approved Way below (https://kell.org.in/way/<id>)",
};

const HINT: Record<LocatorKind, string> = {
  url: "A page kell reads for this step.",
  script: "kell fetches this file and runs it. Python, shell or JavaScript, and public — a GitHub raw link works.",
  tool: "Paste any https:// MCP or OpenAPI URL to probe & register inline, or pick a registered tool below.",
  procedure: "This step runs another approved Way in its own room; its outputs come back to this run.",
};

export default function LocatorField({ n, value, onChange, disabled }: {
  n: number;
  value: string;
  onChange: (v: string) => void;
  disabled?: boolean;
}) {
  // The kind is both chosen and inferred: inferred from what is already typed (so reopening a step shows the right tab),
  // but once the person picks one it stays put, including on an empty box. Without the second half, clicking "Script"
  // before typing anything would appear to do nothing, which is how this control failed the first time it was written.
  const [chosen, setChosen] = useState<LocatorKind | null>(null);
  const [regs, setRegs] = useState<DiscoveredToolReg[]>([]);
  const [toolQuery, setToolQuery] = useState("");
  const [catalogItems, setCatalogItems] = useState<Array<{ server: string; slug: string; title: string; tools: string[] }>>([]);
  const [regBusy, setRegBusy] = useState(false);
  const [regMsg, setRegMsg] = useState<{ tone: "ok" | "bad"; text: string } | null>(null);
  const [ways, setWays] = useState<WayOption[]>([]);
  const [wayQuery, setWayQuery] = useState("");
  const kind = chosen ?? kindOf(value);
  const problem = locatorProblem(kind, value);
  const trimmed = value.trim();
  const isRawHttpsToolUrl = kind === "tool" && /^https:\/\/[^\s]+$/i.test(trimmed);

  useEffect(() => {
    if (kind !== "tool") return;
    let alive = true;
    void loadDiscoveredTools().then((list) => {
      if (alive) setRegs(list);
    });
    return () => { alive = false; };
  }, [kind]);

  useEffect(() => {
    if (kind !== "tool") return;
    let alive = true;
    const timer = window.setTimeout(async () => {
      try {
        const q = toolQuery.trim();
        const res = await fetch(`${MCP_ORIGIN}/v1/tools/catalog?q=${encodeURIComponent(q)}&limit=10`);
        if (!res.ok || !alive) return;
        const body = (await res.json()) as { items?: Array<{ server: string; slug: string; title: string; tools: string[] }> };
        if (alive && Array.isArray(body.items)) setCatalogItems(body.items);
      } catch { /* catalog search is best-effort */ }
    }, toolQuery.trim() ? 200 : 0);
    return () => { alive = false; window.clearTimeout(timer); };
  }, [kind, toolQuery]);

  useEffect(() => {
    if (kind !== "procedure") return;
    let alive = true;
    void loadWays().then((list) => {
      if (alive) setWays(list);
    });
    return () => { alive = false; };
  }, [kind]);

  const probeAndRegister = async (rawUrl: string) => {
    const url = rawUrl.trim();
    if (!/^https:\/\//i.test(url)) return;
    setRegBusy(true);
    setRegMsg(null);
    try {
      const token = await getAccessToken();
      if (!token) {
        setRegMsg({ tone: "bad", text: "Sign in first to register a tool." });
        return;
      }
      const headers = { Authorization: `Bearer ${token}`, "Content-Type": "application/json" };
      const probeRes = await fetch(`${MCP_ORIGIN}/v1/tools/probe`, {
        method: "POST",
        headers,
        body: JSON.stringify({ url }),
      });
      const probeData = probeRes.ok
        ? ((await probeRes.json()) as { kind?: string; name?: string; tools_count?: number })
        : {};
      let hostLabel = "Custom tool";
      try { hostLabel = new URL(url).hostname.replace(/^www\./, ""); } catch { /* ignore */ }
      const label = (probeData.name || hostLabel).slice(0, 120);
      const regKind = probeData.kind === "https" ? "https" : "remote_mcp";

      const regRes = await fetch(`${MCP_ORIGIN}/v1/tools/registrations`, {
        method: "POST",
        headers,
        body: JSON.stringify({
          label,
          kind: regKind,
          url,
          visibility: "private",
          pricing_model: "free",
        }),
      });
      const regBody = (await regRes.json().catch(() => ({}))) as {
        id?: string;
        tools?: { name: string }[];
        detail?: string | { message?: string };
      };
      if (!regRes.ok || !regBody.id) {
        const msg = typeof regBody.detail === "string"
          ? regBody.detail
          : regBody.detail?.message || `Could not register (${regRes.status}).`;
        setRegMsg({ tone: "bad", text: msg });
        return;
      }
      const fresh = await loadDiscoveredTools(true);
      setRegs(fresh);
      const matched = fresh.find((r) => r.id === regBody.id);
      const firstTool = regBody.tools?.[0]?.name || matched?.tools?.[0]?.name;
      const slug = (label.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").split("-")[0] || regBody.id);
      if (firstTool) {
        const uri = `tool:${slug}/${firstTool}`;
        onChange(uri);
        setRegMsg({ tone: "ok", text: `Registered ${label} and attached ${firstTool}.` });
      } else {
        onChange(`tool:${slug}/`);
        setRegMsg({ tone: "ok", text: `Registered ${label}. Complete sign-in in Tools if it requires OAuth, then pick its action.` });
      }
    } catch (err) {
      setRegMsg({ tone: "bad", text: err instanceof Error ? err.message : "Could not reach tool endpoint." });
    } finally {
      setRegBusy(false);
    }
  };

  const pick = (k: LocatorKind) => {
    setChosen(k);
    // A path from another kind is not carried over: a script tab holding a website reads as a mistake. The words the
    // person wrote stay where they can see them until they type over them.
    if (k === "script" && value.trim() && !SCRIPT_EXT.some((e) => value.split("?")[0].toLowerCase().endsWith(e))
        && /^https?:\/\//i.test(value.trim())) onChange("");
    // A Way tab holding a website is the same mistake: the locator must be a `db://` document address.
    if (k === "procedure" && value.trim() && !DB_WAY.test(value.trim()) && !DB_GOAL.test(value.trim())) onChange("");
  };

  const toolChips = kind === "tool"
    ? regs.flatMap((r) => {
        const slug = (r.label || "").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").split("-")[0] || r.id;
        return (r.tools || []).map((t) => ({
          uri: `tool:${slug}/${t.name}`,
          label: `${r.label} · ${t.name}`,
          kind: r.kind === "remote_mcp" ? "MCP" : "HTTPS",
        }));
      })
    : [];

  const catalogChips = kind === "tool"
    ? catalogItems.flatMap((c) =>
        (c.tools || []).slice(0, 3).map((t) => ({
          uri: `tool:${c.server}/${t}`,
          label: `${c.slug} · ${t}`,
          kind: "Catalog",
        })),
      )
    : [];

  const needle = wayQuery.trim().toLowerCase();
  const wayChips = kind === "procedure"
    ? ways.filter((w) => !needle || w.label.toLowerCase().includes(needle) || w.detail.toLowerCase().includes(needle))
    : [];

  return (
    <div className="sw-loc-field">
      <span className="sw-seg sw-loc-kind" role="radiogroup" aria-label={`What this step needs for step ${n}`}>
        {(["url", "script", "tool", "procedure"] as const).map((k) => (
          <button key={k} type="button" role="radio" aria-checked={kind === k} disabled={disabled} onClick={() => pick(k)}>
            {k === "url" ? "Link" : k === "script" ? "Script" : k === "tool" ? "Tool / MCP" : "Way"}
          </button>
        ))}
      </span>
      <input aria-label={`Link or tool for step ${n}`} value={value} disabled={disabled}
        placeholder={PLACEHOLDER[kind]} onChange={(e) => onChange(e.target.value)}
        aria-invalid={problem ? true : undefined} data-problem={problem || undefined} />
      {kind === "tool" && (
        <div className="sw-tool-picker">
          {isRawHttpsToolUrl && (
            <div className="sw-tool-inline-reg">
              <span>Unregistered URL — probe &amp; register it directly from Studio:</span>
              <button
                type="button"
                className="sw-tool-reg-btn"
                disabled={disabled || regBusy}
                onClick={() => void probeAndRegister(trimmed)}
              >
                {regBusy ? "Probing…" : "Probe & Register"}
              </button>
            </div>
          )}
          {regMsg && (
            <p className="sw-tool-reg-msg" data-tone={regMsg.tone} role="status">{regMsg.text}</p>
          )}
          <input
            aria-label={`Search tools and MCP servers for step ${n}`}
            value={toolQuery}
            disabled={disabled}
            placeholder="Search 20,000+ tools (e.g. exa, youtube, github, huggingface)…"
            onChange={(e) => setToolQuery(e.target.value)}
          />
          {(toolChips.length > 0 || catalogChips.length > 0) && (
            <div className="sw-tool-chips" role="list" aria-label="Registered and catalog MCP tools">
              {[...toolChips, ...catalogChips]
                .filter((chip, idx, arr) => arr.findIndex((x) => x.uri === chip.uri) === idx)
                .slice(0, 12)
                .map((chip) => (
                <button
                  key={chip.uri}
                  type="button"
                  className="sw-tool-chip"
                  data-active={value.trim() === chip.uri || undefined}
                  disabled={disabled}
                  onClick={() => onChange(chip.uri)}
                  title={chip.uri}
                >
                  <span className="sw-tool-badge">{chip.kind}</span>
                  <span>{chip.label}</span>
                </button>
              ))}
            </div>
          )}
          <div className="sw-tool-foot">
            <Link href="/account/tools" className="sw-tool-link">
              {toolChips.length > 0
                ? "+ Connect Exa, Parallel, Monid or another MCP server →"
                : "Connect Exa, Parallel, Monid or a custom MCP server in Tools →"}
            </Link>
          </div>
        </div>
      )}
      {kind === "procedure" && (
        <div className="sw-tool-picker">
          <input aria-label={`Search approved Ways for step ${n}`} value={wayQuery} disabled={disabled}
            placeholder="Search approved Ways by name" onChange={(e) => setWayQuery(e.target.value)} />
          {wayChips.length > 0 ? (
            <div className="sw-tool-chips" role="list" aria-label="Approved Ways">
              {wayChips.slice(0, 12).map((w) => {
                const uri = `https://kell.org.in/way/${w.target}`;
                return (
                  <button
                    key={w.target}
                    type="button"
                    className="sw-tool-chip"
                    data-active={value.trim() === uri || value.trim() === `db://procedures/${w.target}` || undefined}
                    disabled={disabled}
                    onClick={() => onChange(uri)}
                    title={w.detail ? `${w.label} — ${w.detail}` : uri}
                  >
                    <span className="sw-tool-badge">Way</span>
                    <span>{w.label}</span>
                  </button>
                );
              })}
            </div>
          ) : (
            <p className="sw-dim">
              {ways.length
                ? "No Way matches that name."
                : "No approved Ways to nest yet — publish one first."}
            </p>
          )}
          <div className="sw-tool-foot">
            <Link href="/studio" className="sw-tool-link">+ Create a new Way in Studio →</Link>
          </div>
        </div>
      )}
      <p className="sw-dim">
        {problem
          ? <span className="sw-loc-problem">{problem}</span>
          : HINT[kind]}
      </p>
    </div>
  );
}
