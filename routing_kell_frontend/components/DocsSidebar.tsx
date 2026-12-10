"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import type { LegalDoc } from "@/lib/legal";
import "@/app/docs/docs.css";

type SectionId = "start" | "authoring" | "tools" | "models" | "billing" | "legal";

interface DocSectionMeta {
  id: SectionId;
  group: "Quickstart" | "Creator Guides" | "Economics & Legal";
  label: string;
  kicker: string;
  keywords: string;
}

const SECTIONS = [
  {
    id: "start",
    group: "Quickstart",
    label: "Quickstart & Running",
    kicker: "Tutorial · 30-second guide",
    keywords: "quickstart start run room guided deck workspace retry artifacts",
  },
  {
    id: "authoring",
    group: "Creator Guides",
    label: "Authoring Ways & Skills",
    kicker: "How-to · Creator Studio",
    keywords: "author create procedure.md goal.md skill.md locator runner upload github specializes verify check human self expert",
  },
  {
    id: "tools",
    group: "Creator Guides",
    label: "MCP & HTTPS Tools",
    kicker: "How-to · Tools & MCP",
    keywords: "mcp tool exa parallel monid github slack linear notion google drive oauth async 202 webhook manifest",
  },
  {
    id: "models",
    group: "Creator Guides",
    label: "Models & BYO Keys",
    kicker: "Reference · Model Routing",
    keywords: "models deepinfra hinoki hugging face byo api key pin retry model",
  },
  {
    id: "billing",
    group: "Economics & Legal",
    label: "Pricing, Quality & Payouts",
    kicker: "Reference · Trust & Settlements",
    keywords: "price pricing escrow refund quality verification earnings payout bank upi sponsorship ads",
  },
  {
    id: "legal",
    group: "Economics & Legal",
    label: "Legal",
    kicker: "Reference · Policies",
    keywords: "legal terms privacy refunds acceptable use",
  },
] as const satisfies readonly DocSectionMeta[];

const GROUPS: readonly DocSectionMeta["group"][] = ["Quickstart", "Creator Guides", "Economics & Legal"];

// Keep legacy deep-links working cleanly if someone opens an older anchor.
const LEGACY_ALIASES: Record<string, SectionId> = {
  run: "start",
  publish: "authoring",
  earn: "billing",
  pay: "billing",
  feedback: "start",
  desktop: "start",
  agents: "tools",
  coding: "tools",
  teams: "models",
};

function resolveSection(raw: string): SectionId | null {
  const clean = raw.replace(/^#/, "").trim().toLowerCase();
  if (SECTIONS.some((s) => s.id === clean)) return clean as SectionId;
  if (clean in LEGACY_ALIASES) return LEGACY_ALIASES[clean];
  return null;
}

function CodeCard({ filename, code }: { filename: string; code: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch { /* clipboard unavailable */ }
  };
  return (
    <div className="dk-code-card">
      <div className="dk-code-head">
        <span className="mono">{filename}</span>
        <button type="button" className="dk-code-copy" onClick={() => void copy()}>
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
      <pre className="mono"><code>{code}</code></pre>
    </div>
  );
}

const SAMPLE_PROCEDURE_MD = `# Live Web Research Brief
Query a live MCP search server and write a cited decision memo.
Specializes: Deep Research
Needs: Research question

## Steps
1. [Define the research question][human][human:self]
   - assignee: buyer
   - do: Enter the topic and constraints.
   - needs: Research question
2. [Search live sources][tool][tool://<registration_id>/web_search_exa]
   - outputs: sources_json
3. [Synthesize cited brief][model][deepseek-v4.1-flash]
   - prompt: Write a 5-point cited brief from the MCP search results.
   - outputs: memo_md
   - check: $.memo_md != ''`;

const SAMPLE_SKILL_STEP = `2. [Run codebase audit skill][model][auto]
   - locator: skill://bb:sha256/9f86d081...
   - runner: sandbox_opencode
   - prompt: Focus on auth boundaries and state transitions.
   - outputs: audit_html
   - check: $.audit_html != ''`;

export default function DocsSidebar({ legalDocs }: { legalDocs: LegalDoc[] }) {
  const [active, setActive] = useState<SectionId>("start");
  const [query, setQuery] = useState("");

  useEffect(() => {
    const sync = () => {
      const resolved = resolveSection(window.location.hash);
      if (resolved) setActive(resolved);
    };
    sync();
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  const go = (id: SectionId) => {
    setActive(id);
    if (typeof window !== "undefined") {
      window.history.replaceState(null, "", `#${id}`);
    }
  };

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return SECTIONS;
    return SECTIONS.filter(
      (s) => s.label.toLowerCase().includes(q) || s.keywords.includes(q),
    );
  }, [query]);

  const currentMeta = SECTIONS.find((s) => s.id === active) ?? SECTIONS[0];

  return (
    <div className="dk-docs-shell">
      <aside className="dk-docs-rail" aria-label="Documentation navigation">
        <input
          type="search"
          className="dk-docs-search"
          aria-label="Filter documentation topics"
          placeholder="Filter docs…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <nav className="dk-docs-nav" aria-label="Documentation sections">
          {GROUPS.map((group) => {
            const items = filtered.filter((s) => s.group === group);
            if (!items.length) return null;
            return (
              <div key={group} className="dk-docs-group">
                <span className="dk-docs-group-label mono">{group}</span>
                {items.map((s) => (
                  <a
                    key={s.id}
                    href={`#${s.id}`}
                    className="dk-docs-link"
                    aria-current={active === s.id ? "page" : undefined}
                    onClick={(e) => {
                      e.preventDefault();
                      go(s.id);
                    }}
                  >
                    <span>{s.label}</span>
                  </a>
                ))}
              </div>
            );
          })}
          {filtered.length === 0 && (
            <p className="small dim" style={{ padding: "8px 10px", margin: 0 }}>
              No matching sections.
            </p>
          )}
        </nav>
      </aside>

      <article key={active} className="dk-docs-main" id={active}>
        <span className="dk-docs-kicker mono">{currentMeta.kicker}</span>

        {active === "start" && (
          <>
            <h2>Quickstart &amp; Running a Way</h2>
            <p className="dk-docs-lead">
              A <b>Way</b> is an executable, step-by-step workflow backed by verified models, registered MCP/HTTPS tools,
              and optional human checkpoints.
            </p>

            <h3>1. Find &amp; start a Way</h3>
            <ol>
              <li>Browse published Ways on the <Link href="/task">Goals &amp; Ways catalogue</Link> and open any Way page to inspect its description, sample output, and price.</li>
              <li>Buy a run (or start a free Way) to open a fresh execution room in <Link href="/chat">Rooms</Link>.</li>
              <li>Fill in the Way&rsquo;s inputs (text or file uploads via drag-and-drop) and press <b>Start</b>.</li>
            </ol>

            <h3>2. Follow progress in Guided Deck or Workspace</h3>
            <ul>
              <li><b>Guided view:</b> Step-by-step cards with inputs, outputs, and downloadable artifacts.</li>
              <li><b>Workspace view:</b> Inspect live execution state, tool calls, and child sub-Ways.</li>
              <li><b>Every run is its own room:</b> Starting a new run opens a clean room in your left sidebar while keeping all previous runs accessible at any time.</li>
            </ul>

            <h3>3. Human checkpoints &amp; model fallback</h3>
            <p>
              If a step requires your input or a free-tier tool credential (such as Exa, Parallel, or Monid), the room pauses
              with a direct prompt and resumes automatically once you submit. If a pinned model is unavailable on a step, you
              can pick another model right on that step&rsquo;s card and retry without re-typing your inputs.
            </p>

            <div className="dk-docs-actions">
              <Link href="/task" className="dk-docs-btn dk-docs-btn-primary">Browse Ways →</Link>
              <Link href="/studio" className="dk-docs-btn">Open Creator Studio</Link>
            </div>
          </>
        )}

        {active === "authoring" && (
          <>
            <h2>Authoring Ways (<code>procedure.md</code> &amp; <code>goal.md</code>)</h2>
            <p className="dk-docs-lead">
              Every Way pairs a <b>Goal</b> (<code>goal.md</code>) with an executable multi-step <b>Procedure</b> (<code>procedure.md</code>).
              Use <Link href="/studio">Creator Studio</Link> to build visually in the Guided Form, live-edit both Markdown files
              side-by-side, copy our AI format prompt for Gemini/Claude/ChatGPT, or import a GitHub repo.
            </p>

            <h3>Ways to start in Creator Studio</h3>
            <ul>
              <li><b>Draft with your AI:</b> Click <b>Copy format prompt</b> to paste Kell&rsquo;s exact spec into Gemini, Claude, or ChatGPT with your workflow and get ready-to-drop <code>procedure.md</code> &amp; <code>goal.md</code> files.</li>
              <li><b>Upload a file:</b> Drop any <code>procedure.md</code> or <code>goal.md</code> into the upload bar to hydrate both panes.</li>
              <li><b>Starter templates &amp; GitHub import:</b> Start from a 1-click template or pin a public GitHub repo commit with upstream attribution.</li>
            </ul>

            <h3>Step types &amp; canonical syntax</h3>
            <table className="dk-docs-table">
              <thead>
                <tr>
                  <th>Step kind</th>
                  <th>Markdown target</th>
                  <th>When to use</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td><b>Buyer intake / self-step</b></td>
                  <td><code>[Title][human][human:self]</code></td>
                  <td>Collect files or answers from the person running the Way.</td>
                </tr>
                <tr>
                  <td><b>Expert review</b></td>
                  <td><code>[Title][human][human:expert]</code></td>
                  <td>Route a checkpoint to a specialist reviewer in the review queue.</td>
                </tr>
                <tr>
                  <td><b>Model step</b></td>
                  <td><code>[Title][model][auto]</code></td>
                  <td>Run an LLM step with <code>- prompt:</code>, optional model pin, and <code>- check:</code>.</td>
                </tr>
                <tr>
                  <td><b>MCP / HTTPS tool</b></td>
                  <td><code>[Title][tool][tool://&lt;reg&gt;/&lt;tool&gt;]</code></td>
                  <td>Invoke a pinned Remote MCP or HTTPS tool directly in the kernel.</td>
                </tr>
                <tr>
                  <td><b>Skill step (<code>SKILL.md</code>)</b></td>
                  <td><code>- locator: skill://...</code></td>
                  <td>Run a reusable <code>SKILL.md</code> as a step executor via a Kell model or sandbox agent harness (OpenCode / OpenHands).</td>
                </tr>
                <tr>
                  <td><b>Sub-Way (child room)</b></td>
                  <td><code>[Title][goal][goal:&lt;slug&gt;]</code></td>
                  <td>Delegate a step to another reusable Way with cycle &amp; depth guards.</td>
                </tr>
              </tbody>
            </table>

            <h3>Example: procedure.md with MCP + Verification</h3>
            <CodeCard filename="procedure.md" code={SAMPLE_PROCEDURE_MD} />

            <h3>Using a Skill (<code>SKILL.md</code>) inside a step</h3>
            <p>
              Instead of replacing a Way, a <code>SKILL.md</code> attaches as a step-level locator (alongside <b>Link</b>, <b>Script</b>,
              and <b>Tool / MCP</b>). Supply a pinned URL or uploaded digest, and optionally choose a runner (<code>model</code> by default,
              or headless <code>sandbox_opencode</code> / <code>sandbox_openhands</code> for repo/shell work).
            </p>
            <CodeCard filename="procedure.md (Skill step)" code={SAMPLE_SKILL_STEP} />

            <div className="dk-docs-callout">
              <b>Goal hierarchy &amp; forking:</b> Set <code>Specializes: &lt;Parent Goal&gt;</code> in Way settings (or fork any Way
              from its page) so specialized Ways appear right beside the original under broader goals like <i>Deep Research</i> or <i>Code Review</i>.
            </div>

            <div className="dk-docs-actions">
              <Link href="/studio" className="dk-docs-btn dk-docs-btn-primary">Create a Way in Studio →</Link>
              <a href="#tools" className="dk-docs-btn" onClick={(e) => { e.preventDefault(); go("tools"); }}>
                Next: MCP &amp; HTTPS Tools
              </a>
            </div>
          </>
        )}

        {active === "tools" && (
          <>
            <h2>MCP &amp; HTTPS Tools</h2>
            <p className="dk-docs-lead">
              Connect Remote MCP servers or HTTPS/OpenAPI endpoints on <Link href="/account/tools">Account → Tools</Link>, pin
              their manifests, and drop them into any Way step with one click.
            </p>

            <h3>1-click presets &amp; free-tier providers</h3>
            <p>
              On <Link href="/account/tools">Tools &amp; MCP</Link>, paste any MCP or OpenAPI URL to auto-detect its transport
              and auth mode, or pick a 1-click preset:
            </p>
            <ul>
              <li><b>Search &amp; Research (free tiers):</b> Exa AI (<code>https://mcp.exa.ai/mcp</code>), Parallel (<code>https://mcp.parallel.ai/mcp</code>), and Monid (<code>https://mcp.monid.ai/v1</code>).</li>
              <li><b>Workspace &amp; Engineering:</b> GitHub MCP, Slack, Linear, Notion, and Google Drive.</li>
            </ul>

            <h3>How credentials work for buyers</h3>
            <p>
              If a Way uses a BYO tool (like Exa, Parallel, or Monid) and the buyer has not connected their key yet, the
              execution room pauses with a one-click <b>Open free tier &amp; keys ↗</b> redirect and a paste/OAuth box — then
              resumes the step automatically once saved. Secrets are encrypted at rest and never exposed to prompts or logs.
            </p>

            <h3>Using a tool inside a Way</h3>
            <p>
              In Creator Studio, switch an automated step&rsquo;s locator to <b>Tool / MCP</b> and click any registered tool chip.
              Studio fills the canonical URI (<code>tool://&lt;registration_id&gt;/&lt;tool_name&gt;</code>) automatically.
            </p>

            <h3>Async tool jobs (202 Accepted)</h3>
            <p>
              Long-running external renders or research jobs can return HTTP <code>202 Accepted</code> with a <code>job_id</code>.
              The kernel parks the room without holding a worker, tracks the deadline, and resumes automatically via signed
              webhook callback or polling.
            </p>

            <div className="dk-docs-actions">
              <Link href="/account/tools" className="dk-docs-btn dk-docs-btn-primary">Connect Tools &amp; MCP →</Link>
              <Link href="/studio" className="dk-docs-btn">Use in Creator Studio</Link>
            </div>
          </>
        )}

        {active === "models" && (
          <>
            <h2>Models &amp; BYO Keys</h2>
            <p className="dk-docs-lead">
              Leave a step&rsquo;s model set to <code>auto</code> for automatic routing, or pin a specific model id per step
              for predictable reasoning, speed, and cost.
            </p>

            <h3>Adding your own keys or specialized models</h3>
            <ul>
              <li>Open <Link href="/account/models">Account → Models</Link> to add BYO provider keys (DeepInfra, OpenAI, Anthropic, Google, Hugging Face, Hinoki, or any OpenAI-compatible endpoint).</li>
              <li>Keys are sealed server-side and scoped to your account or organization.</li>
              <li>You can list specialized endpoints so your Ways (or public buyers) can call them deterministically.</li>
            </ul>

            <h3>Step-level model retry</h3>
            <p>
              If a pinned model is unavailable or rate-limited during a run, the step displays the exact error alongside a
              <b> Try another model</b> picker so you can re-run immediately on another configured model without losing your inputs.
            </p>

            <div className="dk-docs-actions">
              <Link href="/account/models" className="dk-docs-btn dk-docs-btn-primary">Manage Models &amp; Keys →</Link>
            </div>
          </>
        )}

        {active === "billing" && (
          <>
            <h2>Pricing, Quality &amp; Creator Payouts</h2>
            <p className="dk-docs-lead">
              Every paid run is protected by escrow and automated verification. Buyers only pay for verified results, and
              creators earn through transparent monthly settlements.
            </p>

            <h3>How pricing works</h3>
            <ul>
              <li><b>Measured, not guessed:</b> Paid Ways are auto-priced from real model, tool, and sandbox execution cost. Creators can also publish free Ways.</li>
              <li><b>Escrow &amp; automatic refunds:</b> Payment is held until the run finishes and passes its checks. If a run fails or rolls back, the hold is released so the buyer is not charged for a broken result.</li>
              <li><b>Prepaid balance &amp; sponsorships:</b> Free Ways can be supported by privacy-safe contextual sponsorships managed from <Link href="/account/billing">Billing &amp; Sponsorships</Link>.</li>
            </ul>

            <h3>Creator statements &amp; payouts</h3>
            <p>
              Track estimated earnings, monthly reconciled statements, and scheduled bank or UPI payouts on{" "}
              <Link href="/account/earnings">Account → Earnings</Link>. Creator shares are finalized monthly after quality and
              invalid-traffic reconciliation.
            </p>

            <div className="dk-docs-actions">
              <Link href="/account/earnings" className="dk-docs-btn dk-docs-btn-primary">View Earnings →</Link>
              <Link href="/account/billing" className="dk-docs-btn">Billing &amp; Sponsorships</Link>
            </div>
          </>
        )}

        {active === "legal" && (
          <>
            <h2>Legal</h2>
            <p className="dk-docs-lead">
              The terms, privacy policy, refund rules, and acceptable-use policies that govern Kell.
            </p>
            <ul className="dk-legal-list">
              {legalDocs.map((d) => (
                <li key={d.slug} className="dk-legal-item">
                  <Link href={`/docs/legal/${d.slug}`} style={{ fontWeight: 500 }}>{d.title}</Link>
                  <span className="dim small">{d.blurb}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </article>

      <aside className="dk-docs-aside" aria-label="Quick actions">
        <div className="dk-aside-card">
          <span className="dk-aside-title mono">Jump into Kell</span>
          <Link href="/studio" className="dk-aside-link">
            <span>Creator Studio</span>
            <span aria-hidden="true">→</span>
          </Link>
          <Link href="/account/tools" className="dk-aside-link">
            <span>Tools &amp; MCP</span>
            <span aria-hidden="true">→</span>
          </Link>
          <Link href="/account/models" className="dk-aside-link">
            <span>Models &amp; Keys</span>
            <span aria-hidden="true">→</span>
          </Link>
          <Link href="/account/earnings" className="dk-aside-link">
            <span>Earnings</span>
            <span aria-hidden="true">→</span>
          </Link>
          <Link href="/task" className="dk-aside-link">
            <span>Browse Ways</span>
            <span aria-hidden="true">→</span>
          </Link>
        </div>
      </aside>
    </div>
  );
}
