"use client";
import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import type { LegalDoc } from "@/lib/legal";
import { useSlideHighlight } from "@/components/chat/useSlideHighlight";
import "@/app/docs/docs.css";

type SectionId = "start" | "canvas" | "authoring" | "tools" | "billing" | "legal";

interface DocSectionMeta {
  id: SectionId;
  group: "Using keळ" | "Building on keळ" | "Pricing & Trust";
  label: string;
  kicker: string;
  keywords: string;
}

const SECTIONS = [
  {
    id: "start",
    group: "Using keळ",
    label: "Getting Started",
    kicker: "30-second guide",
    keywords: "quickstart start run room inputs retry fallback pause checkpoint",
  },
  {
    id: "canvas",
    group: "Using keळ",
    label: "Reading & Saving Outputs",
    kicker: "Canvas & files",
    keywords: "canvas output files pdf html slides markdown latex csv json download print copy switch",
  },
  {
    id: "authoring",
    group: "Building on keळ",
    label: "Creating a Way",
    kicker: "Creator Studio",
    keywords: "author create studio chat prompt procedure.md syntax.md script host github upload fork",
  },
  {
    id: "tools",
    group: "Building on keळ",
    label: "Connecting Tools & Models",
    kicker: "Tools, models & trust",
    keywords: "tools models mcp exa parallel monid github slack notion api key verified badge private zdr",
  },
  {
    id: "billing",
    group: "Pricing & Trust",
    label: "Pricing, Refunds & Payouts",
    kicker: "Trust & earnings",
    keywords: "price pricing refund hold quality earnings payout bank upi creator share",
  },
  {
    id: "legal",
    group: "Pricing & Trust",
    label: "Legal & Policies",
    kicker: "Policies",
    keywords: "legal terms privacy refunds acceptable use",
  },
] as const satisfies readonly DocSectionMeta[];

const GROUPS: readonly DocSectionMeta["group"][] = ["Using keळ", "Building on keळ", "Pricing & Trust"];

// Keep every legacy deep-link working cleanly.
const LEGACY_ALIASES: Record<string, SectionId> = {
  run: "start",
  feedback: "start",
  desktop: "start",
  outputs: "canvas",
  publish: "authoring",
  models: "tools",
  agents: "tools",
  coding: "tools",
  teams: "tools",
  earn: "billing",
  pay: "billing",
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

const SAMPLE_PROCEDURE_MD = `# Cited Market Brief
Search live web sources and produce a cited executive brief.
Specializes: Deep Research
Needs: Topic

## Steps
1. [Enter your topic][human][human:self]
   - assignee: buyer
   - do: Tell us the market, company, or question you want researched.
   - needs: Topic
2a. [Search the live web][tool][tool:web/web_search]
   - prompt: Find recent reports, numbers, and official docs for the topic.
   - outputs: web_results
2b. [Find deep research sources][tool][tool:exa/web_search_exa]
   - prompt: Find primary engineering write-ups and papers with exact URLs.
   - outputs: exa_results
3. [Write the cited brief][model][auto]
   - prompt: Combine web_results and exa_results into a crisp 5-point brief with real citations. Never invent URLs.
   - outputs: brief_md
   - produces: executive_brief.md
   - check: $.brief_md != ''`;

export default function DocsSidebar({ legalDocs }: { legalDocs: LegalDoc[] }) {
  const [active, setActive] = useState<SectionId>("start");
  const [query, setQuery] = useState("");
  const slide = useSlideHighlight();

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
        <nav
          className="dk-docs-nav"
          aria-label="Documentation sections"
          ref={slide("a.dk-docs-link", '[aria-current="page"]')}
        >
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
            <h2>Getting Started</h2>
            <p className="dk-docs-lead">
              A <b>Way</b> is a repeatable service built by someone who has already solved a hard problem — like writing a
              cited market brief, building a slide deck, or auditing a research paper.
            </p>

            <h3>1. Pick a Way</h3>
            <ol>
              <li>Search the <Link href="/task">Ways catalogue</Link> for what you need.</li>
              <li>Open any Way to preview a real sample output, see who built it, and check the exact price upfront.</li>
              <li>Click <b>Run</b> to open a fresh, private room in <Link href="/chat">Rooms</Link>.</li>
            </ol>

            <h3>2. Add your inputs and press Start</h3>
            <p>
              Drop in your files (PDFs, docs, images, spreadsheets) or type your topic, then click <b>Start</b>. Every run gets
              its own room in your left sidebar so your past runs stay neatly organized and easy to revisit.
            </p>

            <h3>3. Checkpoints and automatic recovery</h3>
            <ul>
              <li><b>Human checkpoints:</b> If a step needs your approval, a quick answer, or your own app key, the room pauses with a clear prompt and resumes automatically once you reply.</li>
              <li><b>Switch models on the fly:</b> If an AI model is busy or unavailable on a step, pick another model right on that step and retry without re-typing your inputs.</li>
              <li><b>Automatic refunds:</b> If a paid run fails or does not complete cleanly, you are not charged.</li>
            </ul>

            <div className="dk-docs-actions">
              <Link href="/task" className="dk-docs-btn dk-docs-btn-primary">Browse Ways →</Link>
              <a href="#canvas" className="dk-docs-btn" onClick={(e) => { e.preventDefault(); go("canvas"); }}>
                Next: Reading &amp; Saving Outputs
              </a>
            </div>
          </>
        )}

        {active === "canvas" && (
          <>
            <h2>Reading &amp; Saving Outputs</h2>
            <p className="dk-docs-lead">
              Every report, interactive slide deck, spreadsheet, or PDF a Way produces opens in the <b>Canvas</b> on the right
              side of your room.
            </p>

            <h3>What you can inspect in Canvas</h3>
            <ul>
              <li><b>Interactive pages &amp; slide decks (HTML):</b> Browse live slides, click controls, or open them in a full browser tab.</li>
              <li><b>Formatted reports (Markdown &amp; LaTeX):</b> Read cleanly typeset headings, tables, math equations, and citations.</li>
              <li><b>PDFs, images, spreadsheets &amp; data (CSV / JSON):</b> View pages inline, explore structured data trees, or switch to the raw source text at any time.</li>
            </ul>

            <h3>Switching between files and saving</h3>
            <ul>
              <li><b>Step switcher:</b> Use the file bar at the top of Canvas (or press <code>[</code> and <code>]</code>) to flip smoothly between outputs from earlier steps.</li>
              <li><b>Export anywhere:</b> Use <b>Copy</b>, <b>Print / PDF</b>, <b>Pop-out</b>, <b>Download</b>, or <b>Fullscreen</b> right from the Canvas header.</li>
            </ul>

            <div className="dk-docs-actions">
              <Link href="/chat" className="dk-docs-btn dk-docs-btn-primary">Open Rooms →</Link>
              <a href="#authoring" className="dk-docs-btn" onClick={(e) => { e.preventDefault(); go("authoring"); }}>
                Next: Creating a Way
              </a>
            </div>
          </>
        )}

        {active === "authoring" && (
          <>
            <h2>Creating a Way</h2>
            <p className="dk-docs-lead">
              If you solved something once in ChatGPT, Gemini, Claude, or Cursor, you can turn it into a reusable Way in under
              two minutes — no coding required.
            </p>

            <h3>Three ways to build in Creator Studio</h3>
            <ol>
              <li>
                <b>Turn an existing AI chat into a Way (Fastest):</b> In <Link href="/studio">Creator Studio</Link>, click{" "}
                <b>Copy prompt</b> and paste it at the end of your chat. Your AI will extract what worked, ask you to share links
                for any helper scripts or templates you created, and give you a clean <code>procedure.md</code> ready to paste into Studio.
              </li>
              <li>
                <b>Build visually step-by-step:</b> Use the Guided editor to add steps, pick what inputs buyers provide, write
                clear instructions, and choose the final output files.
              </li>
              <li>
                <b>Upload a file or fork a Way:</b> Drop an existing <code>.md</code> file into Studio, or fork any published Way
                to specialize it for your domain.
              </li>
            </ol>

            <div className="dk-docs-callout">
              <b>One file is enough:</b> You only ever need to write or paste <code>procedure.md</code> — Studio builds the
              matching goal &amp; verification file automatically in the background.
            </div>

            <details className="dk-dev-details">
              <summary>For developers: <code>procedure.md</code> quick reference &amp; <code>syntax.md</code></summary>
              <div className="dk-dev-body">
                <p>
                  Every step is written as <code>N. [Title][kind][target]</code>. For the complete, machine-readable spec that
                  AI assistants can fetch directly, see{" "}
                  <a href="/syntax.md" target="_blank" rel="noreferrer"><code>https://www.kell.org.in/syntax.md</code></a>.
                </p>
                <table className="dk-docs-table">
                  <thead>
                    <tr>
                      <th>Step kind</th>
                      <th>Syntax</th>
                      <th>When to use</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr>
                      <td><b>Buyer input / approval</b></td>
                      <td><code>[Title][human][human:self]</code></td>
                      <td>Ask the person running the Way for text, files, images, or a sign-off.</td>
                    </tr>
                    <tr>
                      <td><b>Expert checkpoint</b></td>
                      <td><code>[Title][human][human:expert]</code></td>
                      <td>Route a review step to a domain specialist.</td>
                    </tr>
                    <tr>
                      <td><b>AI step</b></td>
                      <td><code>[Title][model][auto]</code></td>
                      <td>Run an AI step with <code>- prompt:</code>, <code>- outputs:</code>, and <code>- check:</code>.</td>
                    </tr>
                    <tr>
                      <td><b>Code / shell / browser step</b></td>
                      <td><code>[Title][model][auto][pi]</code></td>
                      <td>Clone repos, run Python/Node scripts, compile LaTeX/PDF, or browse live pages in a sandbox.</td>
                    </tr>
                    <tr>
                      <td><b>Connected tool</b></td>
                      <td><code>[Title][tool][tool:exa/web_search_exa]</code></td>
                      <td>Call a verified search or app tool (browse live handles in Studio → <b>Models, tools, &amp; MCP</b>).</td>
                    </tr>
                    <tr>
                      <td><b>Hosted script or template</b></td>
                      <td><code>- locator: https://...</code></td>
                      <td>Attach a public GitHub, Gist, GitLab, or Google Drive script or template to a step.</td>
                    </tr>
                    <tr>
                      <td><b>Nested Way</b></td>
                      <td><code>[Title][procedure][https://www.kell.org.in/way/&lt;id&gt;]</code></td>
                      <td>Reuse another published Way as a step with built-in safety limits.</td>
                    </tr>
                  </tbody>
                </table>
                <CodeCard filename="procedure.md" code={SAMPLE_PROCEDURE_MD} />
              </div>
            </details>

            <div className="dk-docs-actions">
              <Link href="/studio" className="dk-docs-btn dk-docs-btn-primary">Open Creator Studio →</Link>
              <a href="#tools" className="dk-docs-btn" onClick={(e) => { e.preventDefault(); go("tools"); }}>
                Next: Connecting Tools &amp; Models
              </a>
            </div>
          </>
        )}

        {active === "tools" && (
          <>
            <h2>Connecting Tools &amp; Models</h2>
            <p className="dk-docs-lead">
              Ways work out of the box with keळ&rsquo;s built-in web search and AI models — buyers never need API keys unless
              a Way specifically asks for one.
            </p>

            <h3>Using verified tools and models</h3>
            <p>
              Open <b>Models, tools, &amp; MCP</b> inside <Link href="/studio?tab=catalog">Creator Studio</Link> to browse
              ready-to-use search tools, connected apps (MCP / APIs), and AI models. Click any handle to copy it straight into
              your Way.
            </p>

            <h3>Adding your own tool or custom AI model</h3>
            <ol>
              <li>
                <b>Paste the link:</b> Add a tool on <Link href="/account/tools">Account → Tools</Link> or a custom OpenAI-compatible
                model on <Link href="/account/models">Account → Models</Link> (or paste an <code>https://</code> link right inside Studio).
              </li>
              <li>
                <b>Test &amp; lock it in:</b> keळ checks the connection live and locks in the tool&rsquo;s exact list of actions so it
                cannot change unexpectedly later.
              </li>
              <li>
                <b>Set access &amp; pricing:</b> Keep it private, make it free, charge per call / per million tokens, or let buyers
                connect their own key. Verify your domain for a green <b>Verified</b> badge.
              </li>
            </ol>

            <h3>What the trust badges mean</h3>
            <ul>
              <li><b>Platform:</b> Run and maintained directly by keळ.</li>
              <li><b>Verified:</b> Tested live, checked for safety, and confirmed by the domain owner.</li>
              <li><b>Creator-Attested:</b> Tested live with the creator&rsquo;s privacy and pricing disclosures.</li>
              <li><b>Private mode (no-training):</b> Rooms marked private only allow tools and models that never save or train on your files.</li>
            </ul>

            <p className="small dim" style={{ marginTop: 14 }}>
              Long-running external tools work in the background — you can close your tab and keळ resumes the room automatically
              when the result arrives. Any personal API keys you connect are encrypted at rest and never shown in prompts or logs.
            </p>

            <div className="dk-docs-actions">
              <Link href="/studio?tab=catalog" className="dk-docs-btn dk-docs-btn-primary">Browse Models, tools, &amp; MCP →</Link>
              <a href="#billing" className="dk-docs-btn" onClick={(e) => { e.preventDefault(); go("billing"); }}>
                Next: Pricing, Refunds &amp; Payouts
              </a>
            </div>
          </>
        )}

        {active === "billing" && (
          <>
            <h2>Pricing, Refunds &amp; Payouts</h2>
            <p className="dk-docs-lead">
              Buyers only pay for completed, checked results. Creators earn automatically every time their Way, tool, or custom
              model powers a run.
            </p>

            <h3>How pricing works for buyers</h3>
            <ul>
              <li><b>Measured, not guessed:</b> Every Way&rsquo;s run price is calculated from real AI, tool, and compute usage and shown clearly before you start.</li>
              <li><b>Protected by automatic refunds:</b> Your payment is held until the run finishes and passes its checks. If a run fails or gets rolled back, you are automatically refunded.</li>
            </ul>

            <h3>How creators get paid</h3>
            <p>
              Whenever a verified run completes, every contributor&rsquo;s share is recorded automatically — whether you authored
              the Way, built a connected tool, or hosted a custom AI model. Track your live balance, monthly earnings summaries,
              and bank or UPI payouts on <Link href="/account/earnings">Account → Earnings</Link>.
            </p>

            <div className="dk-docs-actions">
              <Link href="/account/earnings" className="dk-docs-btn dk-docs-btn-primary">View Earnings →</Link>
              <Link href="/studio" className="dk-docs-btn">Open Creator Studio</Link>
            </div>
          </>
        )}

        {active === "legal" && (
          <>
            <h2>Legal &amp; Policies</h2>
            <p className="dk-docs-lead">
              The terms, privacy policy, refund rules, and acceptable-use policies that govern keळ.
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
          <span className="dk-aside-title mono">Jump into keळ</span>
          <Link href="/task" className="dk-aside-link">
            <span>Browse Ways</span>
            <span aria-hidden="true">→</span>
          </Link>
          <Link href="/studio" className="dk-aside-link">
            <span>Creator Studio</span>
            <span aria-hidden="true">→</span>
          </Link>
          <Link href="/studio?tab=catalog" className="dk-aside-link">
            <span>Models, tools, &amp; MCP</span>
            <span aria-hidden="true">→</span>
          </Link>
          <Link href="/account/earnings" className="dk-aside-link">
            <span>Earnings</span>
            <span aria-hidden="true">→</span>
          </Link>
        </div>
      </aside>
    </div>
  );
}
