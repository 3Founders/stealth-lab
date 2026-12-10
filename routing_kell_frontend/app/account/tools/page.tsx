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
import { getSession, onSessionChange, type Session } from "@/lib/session";
import {
  rupees, shortHash, toolsApi, ToolsApiError,
  type ToolRegistration,
} from "@/lib/tools-api";

const card = {
  display: "grid", gap: 16, padding: 22, border: "1px solid var(--rule, #ddd)", borderRadius: 12,
} as const;
const input = {
  width: "100%", padding: "8px 10px", border: "1px solid var(--rule, #ddd)", borderRadius: 6,
  font: "inherit", fontSize: 14, background: "transparent", color: "inherit",
} as const;
const row = { display: "grid", gap: 10, gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))" } as const;
const button = {
  font: "inherit", fontSize: 13, padding: "6px 14px", border: "1px solid var(--rule, #ddd)",
  borderRadius: 999, background: "transparent", color: "inherit", cursor: "pointer",
} as const;
const primary = { ...button, border: "1px solid var(--ink, #171717)", fontWeight: 500 } as const;
const muted = { fontSize: 13, opacity: 0.7, lineHeight: 1.6, margin: 0 } as const;
const badge = (tone: "ok" | "wait" | "bad") => ({
  fontSize: 11, letterSpacing: ".06em", textTransform: "uppercase" as const, padding: "3px 9px",
  borderRadius: 999, border: "1px solid var(--rule, #ddd)",
  color: tone === "bad" ? "var(--bad, #b3261e)" : tone === "wait" ? "var(--ink, #171717)" : "var(--grey, #666)",
  background: tone === "wait" ? "var(--yellow, #ffd21f)" : "transparent",
});

export default function ToolsPageView() {
  const [session, setSession] = useState<Session | null | undefined>(undefined);
  const [items, setItems] = useState<ToolRegistration[] | null>(null);
  const [error, setError] = useState<string | null>(null);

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
          {session === undefined && <p style={muted} role="status">Checking your session…</p>}
          {session === null && <p style={muted}>Sign in to add and manage tools.</p>}
          {error && <p role="alert" style={{ ...muted, color: "var(--bad, #b3261e)" }}>{error}</p>}
          {session && (
            <>
              <RegisterSection onDone={load} setError={setError} />
              {items === null ? (
                <p style={muted} role="status">Loading your tools…</p>
              ) : items.length === 0 ? (
                <p style={muted}>No custom tools registered yet.</p>
              ) : (
                <div style={{ display: "grid", gap: 16 }}>
                  {items.map((item) => (
                    <RegistrationCard key={item.id} item={item} reload={load} setError={setError} />
                  ))}
                </div>
              )}
              <DiscoverSection setError={setError} />
            </>
          )}
        </div>
      </section>
    </>
  );
}

function RegisterSection({ onDone, setError }: { onDone: () => Promise<void>; setError: (m: string | null) => void }) {
  const [label, setLabel] = useState("");
  const [url, setUrl] = useState("");
  const [kind, setKind] = useState<"remote_mcp" | "https">("remote_mcp");
  const [visibility, setVisibility] = useState<"private" | "public">("private");
  const [pricing, setPricing] = useState<"free" | "per_call" | "byo_only">("free");
  const [price, setPrice] = useState("0");
  const [busy, setBusy] = useState(false);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await toolsApi.register({
        label: label.trim(), url: url.trim(), kind, visibility, pricing_model: pricing,
        unit_price_paise: Math.max(0, Math.round(Number(price) * 100)) || 0,
      });
      setLabel(""); setUrl("");
      await onDone();
    } catch (e) {
      setError(String((e as Error)?.message || e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form style={card} onSubmit={submit} aria-labelledby="tools-add">
      <div>
        <h2 className="h3" id="tools-add">Add a tool</h2>
        <p style={muted}>
          kell fetches the tool list first and shows it to you. Nothing runs until you approve that exact list.
        </p>
      </div>
      <div style={row}>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Name
          <input style={input} value={label} onChange={(e) => setLabel(e.target.value)} required maxLength={120}
            placeholder="Mail" />
        </label>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          URL
          <input style={input} value={url} onChange={(e) => setUrl(e.target.value)} required type="url"
            placeholder="https://mcp.example.com/mcp" />
        </label>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Kind
          <select style={input} value={kind} onChange={(e) => setKind(e.target.value as "remote_mcp" | "https")}>
            <option value="remote_mcp">Remote MCP server</option>
            <option value="https">HTTPS endpoint</option>
          </select>
        </label>
      </div>
      <div style={row}>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Who can use it
          <select style={input} value={visibility}
            onChange={(e) => setVisibility(e.target.value as "private" | "public")}>
            <option value="private">Only me</option>
            <option value="public">Anyone (public wholesale tool)</option>
          </select>
        </label>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Pricing
          <select style={input} value={pricing}
            onChange={(e) => setPricing(e.target.value as "free" | "per_call" | "byo_only")}>
            <option value="free">Free</option>
            <option value="per_call">Per call</option>
            <option value="byo_only">Bring your own key</option>
          </select>
        </label>
        {pricing === "per_call" && (
          <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
            Price per call (₹)
            <input style={input} value={price} onChange={(e) => setPrice(e.target.value)} inputMode="decimal" />
          </label>
        )}
      </div>
      <div>
        <button type="submit" style={primary} disabled={busy}>{busy ? "Fetching…" : "Fetch and review"}</button>
      </div>
    </form>
  );
}

function RegistrationCard({ item, reload, setError }: {
  item: ToolRegistration; reload: () => Promise<void>; setError: (m: string | null) => void;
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
    <section style={card} aria-labelledby={`tool-${item.id}`} data-changed={changed ? "true" : undefined}>
      <div style={{ display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
        <h2 className="h3" id={`tool-${item.id}`} style={{ margin: 0 }}>{item.label}</h2>
        {!item.approved_at && <span style={badge("wait")}>Unapproved</span>}
        {item.approved_at && changed === false && <span style={badge("ok")}>Approved</span>}
        {changed && <span style={badge("bad")}>Changed — approve again</span>}
        <span style={badge("ok")}>{item.visibility === "public" ? "Public" : "Private"}</span>
        <span style={muted}>{rupees(item.unit_price_paise)}</span>
      </div>
      <p style={muted}><code>{item.url}</code></p>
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
        <button type="button" style={primary} disabled={busy}
          onClick={() => act(async () => { await toolsApi.approve(item.id); setChanged(false); await reload(); })}>
          {item.approved_at ? "Approve this manifest" : "Approve"}
        </button>
        <button type="button" style={button} disabled={busy}
          onClick={() => act(async () => { const got = await toolsApi.check(item.id); setChanged(got.changed); })}>
          Check for changes
        </button>
      </div>
      <div style={row}>
        <label style={{ display: "grid", gap: 4, fontSize: 13 }}>
          Add a key (stored sealed, bound to this host)
          <input style={input} type="password" value={key} onChange={(e) => setKey(e.target.value)}
            autoComplete="off" placeholder="sk-…" />
        </label>
        <div style={{ display: "flex", alignItems: "end" }}>
          <button type="button" style={button} disabled={busy || !key.trim()}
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
      {note && <p style={muted} role="status">{note}</p>}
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
    <section style={card} aria-labelledby="tools-discover">
      <div>
        <h2 className="h3" id="tools-discover">Discover</h2>
        <p style={muted}>
          Approved public tools need no key from you: the publisher pays for the credential, and the price per call
          is shown before you run anything.
        </p>
      </div>
      <form onSubmit={search} style={{ display: "flex", gap: 8 }}>
        <input style={input} value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search tools" />
        <button type="submit" style={button}>Search</button>
      </form>
      {found && found.length === 0 && <p style={muted}>No tools match that.</p>}
      {found && found.length > 0 && (
        <ul style={{ display: "grid", gap: 8, margin: 0, padding: 0, listStyle: "none" }}>
          {found.map((tool) => (
            <li key={tool.id} style={{ display: "flex", gap: 10, flexWrap: "wrap", fontSize: 14 }}>
              <b>{tool.label}</b>
              <span style={muted}>{tool.tools.length} tool{tool.tools.length === 1 ? "" : "s"}</span>
              <span style={muted}>{rupees(tool.unit_price_paise)}</span>
              {!tool.approved_at && <span style={badge("wait")}>Unapproved</span>}
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
