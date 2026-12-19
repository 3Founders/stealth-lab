"use client";
/**
 * /account/tools: register a tool kell does not ship with, see what it declares, approve it, and give it a key.
 *
 * The page exists because a tool registration is a security decision, not a formality. The review card shows the
 * fetched manifest **before** approval, with the hash that will be pinned; a registration whose server changed
 * since approval is shown as changed and cannot be enabled until it is approved again. No key is ever shown back.
 */
import { useCallback, useEffect, useState } from "react";
import AnimatedHeading from "@/components/AnimatedHeading";
import EndpointVerificationModal from "@/components/studio/EndpointVerificationModal";
import "@/components/studio/studio.css";
import { getSession, onSessionChange, type Session } from "@/lib/session";
import {
  rupees, shortHash, toolsApi, ToolsApiError,
  type ToolRegistration,
} from "@/lib/tools-api";
import "./tools.css";

/** 1-click presets: fill the URL/kind/auth a person would otherwise have to know (S09 3.8C). */
const PRESETS: Array<{ label: string; url: string; kind: "remote_mcp" | "https"; signupUrl?: string }> = [
  { label: "Exa AI", url: "https://mcp.exa.ai/mcp", kind: "remote_mcp", signupUrl: "https://dashboard.exa.ai" },
  { label: "Tavily MCP", url: "https://mcp.tavily.com/mcp/", kind: "remote_mcp", signupUrl: "https://app.tavily.com" },
  { label: "Firecrawl MCP", url: "https://mcp.firecrawl.dev/mcp", kind: "remote_mcp", signupUrl: "https://www.firecrawl.dev/app" },
  { label: "Perplexity MCP", url: "https://api.perplexity.ai/mcp", kind: "remote_mcp", signupUrl: "https://www.perplexity.ai/settings/api" },
  { label: "Parallel", url: "https://mcp.parallel.ai/mcp", kind: "remote_mcp", signupUrl: "https://platform.parallel.ai/signup" },
  { label: "Serper Search", url: "https://google.serper.dev/search", kind: "https", signupUrl: "https://serper.dev/api-key" },
  { label: "Monid", url: "https://mcp.monid.ai/v1", kind: "remote_mcp", signupUrl: "https://app.monid.ai/access/api-keys" },
  { label: "Composio MCP", url: "https://mcp.composio.dev/mcp", kind: "remote_mcp", signupUrl: "https://app.composio.dev" },
  { label: "Hugging Face MCP", url: "https://huggingface.co/mcp", kind: "remote_mcp", signupUrl: "https://huggingface.co/settings/tokens" },
  { label: "GitHub MCP", url: "https://api.githubcopilot.com/mcp/", kind: "remote_mcp" },
  { label: "Slack", url: "https://mcp.slack.com/mcp", kind: "remote_mcp" },
  { label: "Linear", url: "https://mcp.linear.app/mcp", kind: "remote_mcp" },
  { label: "Notion", url: "https://mcp.notion.com/mcp", kind: "remote_mcp" },
  { label: "Google Drive", url: "https://drivemcp.googleapis.com/mcp/v1", kind: "remote_mcp" },
  { label: "Browserbase MCP", url: "https://mcp.browserbase.com/mcp", kind: "remote_mcp", signupUrl: "https://www.browserbase.com" },
  { label: "Cloudflare Browser", url: "https://api.cloudflare.com/client/v4", kind: "https", signupUrl: "https://dash.cloudflare.com" },
  { label: "Explee API", url: "https://api.explee.com/openapi.json", kind: "https" },
];

const card = "tools-card";
const input = "tools-input";
const row = "tools-row";
const button = "tools-btn";
const primary = "tools-btn tools-btn-primary";
const muted = "tools-muted";
const badge = (tone: "ok" | "wait" | "bad") => `tools-badge tools-badge-${tone}`;

export default function ToolsPageView() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [items, setItems] = useState<ToolRegistration[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [verifyModal, setVerifyModal] = useState<{
    open: boolean;
    step: 1 | 3;
    id?: string | null;
    label?: string;
    url?: string;
  }>({ open: false, step: 1 });

  useEffect(() => {
    let live = true;
    getSession().then((s) => { if (live) setSession(s); });
    const off = onSessionChange((s) => { if (live) setSession(s); });
    return () => { live = false; off(); };
  }, []);

  const load = useCallback(async () => {
    setError(null);
    try {
      const got = await toolsApi.list();
      setItems(got.registrations);
    } catch (e) {
      const status = (e as ToolsApiError).status;
      setError(status === 401 ? "Your session has ended. Sign in again." : String((e as Error)?.message || e));
    }
  }, []);
  useEffect(() => { if (session) void load(); }, [session, load]);

  return (
    <>
      <section className="page-hero frame grid">
        <div className="marker caption" style={{ gridColumn: "1 / -1" }}><b>ACCOUNT</b></div>
        <h1 className="display"><AnimatedHeading>Your tools</AnimatedHeading></h1>
        <p className="lead">
          Add a tool kell does not ship with. A Way can call it, and it pauses in the room to ask you for a key
          when one is needed.
        </p>
      </section>
      <section className="frame grid" style={{ paddingBottom: 120 }}>
        <div style={{ gridColumn: "1 / span 12", display: "grid", gap: 28 }}>
          {session === undefined && <p className={muted} role="status">Checking your session…</p>}
          {session === null && <p className={muted}>Sign in to add and manage tools.</p>}
          {error && <p role="alert" className="tools-muted tools-error">{error}</p>}
          {session && (
            <>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
                <p className={muted} style={{ margin: 0 }}>
                  Add any MCP, OpenAPI, or HTTPS REST endpoint — or use the 3-step guided Passport wizard for instant smoke-testing and domain verification.
                </p>
                <button
                  type="button"
                  className={primary}
                  onClick={() => setVerifyModal({ open: true, step: 1, id: null, label: "", url: "" })}
                >
                  + Guided Register &amp; Verify
                </button>
              </div>
              <RegisterSection onDone={load} setError={setError} />
              {items === null ? (
                <p className={muted} role="status">Loading your tools…</p>
              ) : items.length === 0 ? (
                <p className={muted}>No custom tools registered yet.</p>
              ) : (
                <div style={{ display: "grid", gap: 16 }}>
                  {items.map((item) => (
                    <RegistrationCard
                      key={item.id}
                      item={item}
                      reload={load}
                      setError={setError}
                      onVerify={() =>
                        setVerifyModal({
                          open: true,
                          step: 3,
                          id: item.id,
                          label: item.label,
                          url: item.url,
                        })
                      }
                    />
                  ))}
                </div>
              )}
              <DiscoverSection setError={setError} />
            </>
          )}
        </div>
      </section>
      <EndpointVerificationModal
        open={verifyModal.open}
        initialKind="tool"
        initialStep={verifyModal.step}
        initialEndpointId={verifyModal.id || null}
        initialLabel={verifyModal.label || ""}
        initialUrl={verifyModal.url || ""}
        onClose={() => setVerifyModal((m) => ({ ...m, open: false }))}
        onPublished={() => void load()}
      />
    </>
  );
}

function RegisterSection({ onDone, setError }: { onDone: () => Promise<void>; setError: (m: string | null) => void }) {
  const [label, setLabel] = useState("");
  const [url, setUrl] = useState("");
  const [authUrl, setAuthUrl] = useState("");
  const [kind, setKind] = useState<"remote_mcp" | "https">("remote_mcp");
  const [visibility, setVisibility] = useState<"private" | "public">("private");
  const [pricing, setPricing] = useState<"free" | "per_call" | "byo_only">("free");
  const [price, setPrice] = useState("0");
  const [authMode, setAuthMode] = useState("auto_oauth");
  const [headerName, setHeaderName] = useState("Authorization");
  const [openapiUrl, setOpenapiUrl] = useState("");
  const [dailyCap, setDailyCap] = useState("0");
  const [executionMode, setExecutionMode] = useState<"sync" | "async_poll" | "async_webhook">("sync");
  const [asyncTimeout, setAsyncTimeout] = useState("300");
  const [busy, setBusy] = useState(false);
  const [detecting, setDetecting] = useState(false);
  const [detected, setDetected] = useState("");

  async function detect(target = url.trim()) {
    if (!target.startsWith("https://") || detecting) return;
    setDetecting(true); setDetected("");
    try {
      const p = await toolsApi.probe(target);
      setKind(p.kind);
      if (p.name && !label.trim()) setLabel(p.name.slice(0, 120));
      setAuthMode(p.auth_mode);
      if (p.openapi_url) setOpenapiUrl(p.openapi_url);
      setDetected(`${p.kind === "remote_mcp" ? "Remote MCP" : "HTTPS API"}`
        + (p.tools_count ? ` · ${p.tools_count} tools` : "")
        + (p.oauth_issuer ? " · sign-in supported" : ""));
    } catch (e) {
      setDetected(String((e as Error)?.message || e));
    } finally {
      setDetecting(false);
    }
  }

  function applyPreset(p: { label: string; url: string; kind: "remote_mcp" | "https"; signupUrl?: string }) {
    setLabel(p.label); setUrl(p.url); setKind(p.kind);
    setAuthUrl(p.signupUrl || "");
    setAuthMode(p.kind === "https" ? "api_key_header" : "auto_oauth");
  }

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await toolsApi.register({
        label: label.trim(), url: url.trim(), kind, visibility, pricing_model: pricing,
        unit_price_paise: Math.max(0, Math.round(Number(price) * 100)) || 0,
        execution_mode: executionMode,
        async_timeout_sec: Math.max(5, Math.min(3600, Number(asyncTimeout) || 300)),
        auth_url: authUrl.trim() || null,
      });
      setLabel(""); setUrl(""); setAuthUrl("");
      await onDone();
    } catch (e) {
      setError(String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className={card} onSubmit={submit} aria-labelledby="tools-add">
      <div>
        <h2 className="h3" id="tools-add">Add a tool</h2>
        <p className={muted}>
          kell fetches the tool list first and shows it to you. Nothing runs until you approve that exact list.
        </p>
      </div>
      <div className="tools-presets" aria-label="1-click presets">
        {PRESETS.map((p) => (
          <button key={p.label} type="button" className={button} onClick={() => applyPreset(p)}>
            {p.label}
          </button>
        ))}
      </div>
      <div className={row}>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Name
          <input className={input} value={label} onChange={(e) => setLabel(e.target.value)} required maxLength={120}
            placeholder="Mail" />
        </label>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          URL
          <input className={input} value={url} onChange={(e) => setUrl(e.target.value)} required type="url"
            placeholder="https://mcp.example.com/mcp"
            onPaste={(e) => { const text = e.clipboardData.getData("text").trim(); setTimeout(() => void detect(text), 0); }} />
        </label>
        <div className="tools-detect">
          <button type="button" className={button} disabled={detecting || !url.trim()}
                  onClick={() => void detect()}>{detecting ? "Detecting…" : "Detect"}</button>
          {detected && <span className={muted}>{detected}</span>}
        </div>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Auth / API-keys URL (optional)
          <input className={input} value={authUrl} onChange={(e) => setAuthUrl(e.target.value)} type="url"
            placeholder="https://dashboard.exa.ai" />
        </label>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Kind
          <select className={input} value={kind} onChange={(e) => setKind(e.target.value as "remote_mcp" | "https")}>
            <option value="remote_mcp">Remote MCP server</option>
            <option value="https">HTTPS endpoint</option>
          </select>
        </label>
      </div>
      <details className="tools-advanced">
        <summary>Advanced / Monetize</summary>
        <div className={row} style={{ marginTop: 10 }}>
          <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
            Who can use it
            <select className={input} value={visibility}
              onChange={(e) => setVisibility(e.target.value as "private" | "public")}>
              <option value="private">Only me</option>
              <option value="public">Anyone (public wholesale tool)</option>
            </select>
          </label>
          <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
            Pricing
            <select className={input} value={pricing}
              onChange={(e) => setPricing(e.target.value as "free" | "per_call" | "byo_only")}>
              <option value="free">Free</option>
              <option value="per_call">Per call</option>
              <option value="byo_only">Bring your own key</option>
            </select>
          </label>
          {visibility === "public" && pricing === "per_call" && (
            <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
              Price per call (₹)
              <input className={input} value={price} onChange={(e) => setPrice(e.target.value)} inputMode="decimal" />
            </label>
          )}
          <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
            Auth
            <select className={input} value={authMode} onChange={(e) => setAuthMode(e.target.value)}>
              <option value="auto_oauth">Automatic OAuth</option>
              <option value="bearer">Bearer token</option>
              <option value="api_key_header">API key header</option>
              <option value="none">No auth</option>
            </select>
          </label>
          {authMode === "api_key_header" && (
            <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
              Header name
              <input className={input} value={headerName} onChange={(e) => setHeaderName(e.target.value)}
                placeholder="X-API-Key" />
            </label>
          )}
          {kind === "https" && (
            <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
              OpenAPI spec URL (optional)
              <input className={input} value={openapiUrl} onChange={(e) => setOpenapiUrl(e.target.value)}
                placeholder="https://api.example.com/openapi.json" />
            </label>
          )}
          <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
            Execution
            <select className={input} value={executionMode}
                    onChange={(e) => setExecutionMode(e.target.value as typeof executionMode)}>
              <option value="sync">Sync</option>
              <option value="async_webhook">Async Webhook</option>
              <option value="async_poll">Async Poll</option>
            </select>
          </label>
          {executionMode !== "sync" && (
            <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
              Async timeout (seconds)
              <input className={input} value={asyncTimeout} onChange={(e) => setAsyncTimeout(e.target.value)}
                     inputMode="numeric" placeholder="300" />
            </label>
          )}
          <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
            Daily call cap
            <input className={input} value={dailyCap} onChange={(e) => setDailyCap(e.target.value)} inputMode="numeric" />
          </label>
        </div>
      </details>
      <div>
        <button type="submit" className={primary} disabled={busy}>{busy ? "Connecting…" : "Connect & Approve"}</button>
      </div>
    </form>
  );
}

function RegistrationCard({ item, reload, setError, onVerify }: {
  item: ToolRegistration; reload: () => Promise<void>; setError: (m: string | null) => void; onVerify: () => void;
}) {
  const [changed, setChanged] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [key, setKey] = useState("");
  const [note, setNote] = useState("");

  async function act(work: () => Promise<void>) {
    setBusy(true); setError(null); setNote("");
    try { await work(); } catch (e) { setError(String((e as Error)?.message || e)); } finally { setBusy(false); }
  }

  return (
    <section className={card} aria-labelledby={`tool-${item.id}`} data-changed={changed ? "true" : undefined}>
      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        <h2 className="h3" id={`tool-${item.id}`} style={{ margin: 0 }}>{item.label}</h2>
        {!item.approved_at && <span className={badge("wait")}>Unapproved</span>}
        {item.approved_at && changed === false && <span className={badge("ok")}>Approved</span>}
        {changed && <span className={badge("bad")}>Changed — approve again</span>}
        <span className={badge("ok")}>{item.visibility === "public" ? "Public" : "Private"}</span>
        <span className={muted}>
          {item.pricing_model === "byo_only" ? "BYOK / OAuth" : rupees(item.unit_price_paise)}
        </span>
      </div>
      <p className={muted}><code>{item.url}</code></p>
      <div>
        <h3 style={{ fontSize: 13, margin: "0 0 6px" }}>Pinned tools ({item.tools.length})</h3>
        <ul style={{ display: "grid", gap: 4, margin: 0, padding: 0, listStyle: "none" }}>
          {item.tools.map((tool) => (
            <li key={tool.name} style={{ display: "flex", gap: 10, flexWrap: "wrap", fontSize: 13 }}>
              <b>{tool.name}</b>
              <code style={{ opacity: 0.65 }} title={tool.definition_sha256}>{shortHash(tool.definition_sha256)}</code>
            </li>
          ))}
        </ul>
      </div>
      <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
        <button type="button" className={primary} disabled={busy}
          onClick={() => act(async () => { await toolsApi.approve(item.id); setChanged(false); await reload(); })}>
          {item.approved_at ? "Approve this manifest" : "Approve"}
        </button>
        <button type="button" className={button} disabled={busy}
          onClick={() => act(async () => { const got = await toolsApi.check(item.id); setChanged(got.changed); })}>
          Check for changes
        </button>
        <button type="button" className={button} disabled={busy} onClick={onVerify}>
          Verify Passport &amp; Smoke Test
        </button>
      </div>
      <div className={row}>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Add a key (stored sealed, bound to this host)
          <input className={input} type="password" value={key} onChange={(e) => setKey(e.target.value)}
            autoComplete="off" placeholder="sk-…" />
        </label>
        <div style={{ display: "flex", alignItems: "end" }}>
          <button type="button" className={button} disabled={busy || !key.trim()}
            onClick={() => act(async () => {
              const saved = await toolsApi.putCredential(item.id, { secret: key.trim() });
              setKey("");
              setNote(saved.resumed_runs > 0
                ? `Saved. ${saved.resumed_runs} waiting run${saved.resumed_runs === 1 ? "" : "s"} resumed.`
                : "Saved.");
            })}>
            Save key
          </button>
        </div>
      </div>
      {note && <p className={muted} role="status">{note}</p>}
    </section>
  );
}

function DiscoverSection({ setError }: { setError: (m: string | null) => void }) {
  const [q, setQ] = useState("");
  const [found, setFound] = useState<ToolRegistration[] | null>(null);

  async function search(event: React.FormEvent) {
    event.preventDefault();
    setError(null);
    try {
      const got = await toolsApi.discover(q);
      setFound(got.tools);
    } catch (e) {
      setError(String((e as Error)?.message || e));
    }
  }

  return (
    <section className={card} aria-labelledby="tools-discover">
      <div>
        <h2 className="h3" id="tools-discover">Discover</h2>
        <p className={muted}>
          Approved public tools need no key from you: the publisher pays for the credential, and the price per call
          is shown before you run anything.
        </p>
      </div>
      <form onSubmit={search} style={{ display: "flex", gap: 8 }}>
        <input className={input} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search tools" />
        <button type="submit" className={button}>Search</button>
      </form>
      {found && found.length === 0 && <p className={muted}>No tools match that.</p>}
      {found && found.length > 0 && (
        <ul style={{ display: "grid", gap: 8, margin: 0, padding: 0, listStyle: "none" }}>
          {found.map((tool) => (
            <li key={tool.id} style={{ display: "flex", gap: 10, flexWrap: "wrap", fontSize: 14 }}>
              <b>{tool.label}</b>
              <span className={muted}>{tool.tools.length} tool{tool.tools.length === 1 ? "" : "s"}</span>
              <span className={muted}>
                {tool.pricing_model === "byo_only" ? "BYOK / OAuth" : rupees(tool.unit_price_paise)}
              </span>
              {!tool.approved_at && <span className={badge("wait")}>Unapproved</span>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
