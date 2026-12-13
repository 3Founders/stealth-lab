import MiniSearch from "minisearch";
import type { LegalDoc } from "@/lib/legal";

export type DocsSectionId = "start" | "canvas" | "authoring" | "tools" | "billing" | "legal";

export interface DocsSearchBlock {
  id: string;
  sectionId: DocsSectionId;
  anchorId?: string;
  href?: string;
  group: string;
  title: string;
  heading: string;
  body: string;
  keywords: string;
}

export interface SnippetPart {
  text: string;
  hit: boolean;
}

export interface DocsSearchHit {
  block: DocsSearchBlock;
  score: number;
  snippet: SnippetPart[];
}

export const DOCS_SEARCH_BLOCKS: DocsSearchBlock[] = [
  {
    id: "start-overview",
    sectionId: "start",
    group: "Using keळ",
    title: "Getting Started",
    heading: "What is a service?",
    body: "A service on keळ is a repeatable method built by someone who has already solved a hard problem — like writing a cited market brief, building a slide deck, or auditing a research paper.",
    keywords: "quickstart intro start service method way overview beginner",
  },
  {
    id: "start-pick",
    sectionId: "start",
    anchorId: "start-pick",
    group: "Using keळ",
    title: "Getting Started",
    heading: "1. Pick a service",
    body: "Search the catalogue for what you need. Open any service to preview a real example output, see who built it, and check the exact price upfront. Click Run to open a fresh, private room in Rooms.",
    keywords: "browse catalogue search preview example sample price room service method",
  },
  {
    id: "start-inputs",
    sectionId: "start",
    anchorId: "start-inputs",
    group: "Using keळ",
    title: "Getting Started",
    heading: "2. Add your inputs and press Start",
    body: "Drop in your files (PDFs, docs, images, spreadsheets) or type your topic, then click Start. Every run gets its own room in your left sidebar so your past runs stay neatly organized.",
    keywords: "upload files pdf image csv markdown drag drop start room sidebar",
  },
  {
    id: "start-checkpoints",
    sectionId: "start",
    anchorId: "start-checkpoints",
    group: "Using keळ",
    title: "Getting Started",
    heading: "3. Checkpoints and automatic recovery",
    body: "If a step needs your approval, a quick answer, or your own app key, the room pauses with a clear prompt and resumes automatically. If an AI model is busy, switch models right on that step and retry. If a paid run fails, you are automatically refunded.",
    keywords: "human checkpoint pause resume retry fallback model switch refund failed",
  },
  {
    id: "canvas-formats",
    sectionId: "canvas",
    anchorId: "canvas-formats",
    group: "Using keळ",
    title: "Reading & Saving Outputs",
    heading: "What you can inspect in Canvas",
    body: "Every report, interactive slide deck (HTML), formatted Markdown or LaTeX report with math equations, PDF, image, CSV spreadsheet, or JSON tree opens in the Canvas on the right side of your room.",
    keywords: "canvas output viewer html slides deck markdown latex math pdf image csv json",
  },
  {
    id: "canvas-export",
    sectionId: "canvas",
    anchorId: "canvas-export",
    group: "Using keळ",
    title: "Reading & Saving Outputs",
    heading: "Switching between files and saving",
    body: "Use the file bar at the top of Canvas or press [ and ] to flip between outputs from earlier steps. Use Copy, Print / PDF, Pop-out, Download, or Fullscreen right from the Canvas header.",
    keywords: "switch files step outputs copy print pdf popout download fullscreen shortcuts",
  },
  {
    id: "authoring-ways",
    sectionId: "authoring",
    anchorId: "authoring-ways",
    group: "Building on keळ",
    title: "Creating a Service",
    heading: "Three methods to build in Creator Studio",
    body: "Turn an existing ChatGPT, Gemini, Claude, or Cursor chat into a reusable service using Copy prompt, build visually step-by-step in the Guided editor, or upload a procedure.md file or fork an existing service. You only need procedure.md — goal.md is generated automatically.",
    keywords: "creator studio prompt chatgpt gemini claude cursor procedure.md goal.md fork upload service method way",
  },
  {
    id: "authoring-syntax",
    sectionId: "authoring",
    anchorId: "authoring-syntax",
    group: "Building on keळ",
    title: "Creating a Service",
    heading: "For developers: procedure.md syntax & syntax.md",
    body: "Steps use N. [Title][kind][target]: human:self, human:expert, [model][auto], [model][auto][pi] sandbox harness, [tool][exa/web_search_exa], hosted scripts via - locator: https://..., parallel 2a/2b, - sweep:, and nested services. Full spec at https://www.kell.org.in/syntax.md.",
    keywords: "syntax.md developer procedure.md human model tool pi harness locator script sweep parallel nested service",
  },
  {
    id: "tools-catalog",
    sectionId: "tools",
    anchorId: "tools-catalog",
    group: "Building on keळ",
    title: "Connecting Tools & Models",
    heading: "Using verified tools and models",
    body: "Services work out of the box with keळ's built-in web search and AI models. Open Models, tools, & MCP inside Creator Studio to browse ready-to-use search tools, connected apps (MCP / APIs), and AI models.",
    keywords: "catalog models tools mcp web search keenable exa github linear notion slack stripe supabase",
  },
  {
    id: "tools-custom",
    sectionId: "tools",
    anchorId: "tools-custom",
    group: "Building on keळ",
    title: "Connecting Tools & Models",
    heading: "Adding your own tool or custom AI model",
    body: "Paste any https:// MCP, OpenAPI, REST tool URL or OpenAI-compatible model endpoint ([model][https://host/v1::model-id] or [tool][https://host/mcp::action]). keळ tests it live, locks in its action list, and lets you set free, pay-per-use, or user-key access.",
    keywords: "custom endpoint openai vllm modal deepinfra together fireworks mcp openapi rest probe verify",
  },
  {
    id: "tools-badges",
    sectionId: "tools",
    anchorId: "tools-badges",
    group: "Building on keळ",
    title: "Connecting Tools & Models",
    heading: "Trust badges & Private mode (no-training)",
    body: "Platform (run by keळ), Verified (tested live + domain-verified), Creator-Attested (tested with creator disclosures). Private mode rooms only allow tools and models that never save or train on your files. Personal API keys are encrypted at rest.",
    keywords: "trust badge verified platform creator-attested private mode zdr zero data retention privacy security keys",
  },
  {
    id: "billing-pricing",
    sectionId: "billing",
    anchorId: "billing-pricing",
    group: "Pricing & Trust",
    title: "Pricing, Refunds & Payouts",
    heading: "How pricing works for users",
    body: "Every service's run price is measured from real AI, tool, and compute usage and shown upfront. Payment is held until the run finishes and passes its checks — failed or rolled-back runs are automatically refunded.",
    keywords: "price pricing cost rupees hold refund failed rollback user buyer service",
  },
  {
    id: "billing-payouts",
    sectionId: "billing",
    anchorId: "billing-payouts",
    group: "Pricing & Trust",
    title: "Pricing, Refunds & Payouts",
    heading: "How creators get paid",
    body: "Whenever a verified run completes, every contributor's share is recorded automatically — service authors, tool creators, and custom model hosts. Track your balance, monthly earnings summaries, and bank or UPI payouts on Account → Earnings.",
    keywords: "creator earnings payouts bank upi settlement revenue share tool creator model host",
  },
];

export function buildDocsIndex(legalDocs: LegalDoc[]): {
  index: MiniSearch<DocsSearchBlock>;
  byId: Map<string, DocsSearchBlock>;
} {
  const allBlocks: DocsSearchBlock[] = [
    ...DOCS_SEARCH_BLOCKS,
    ...legalDocs.map((d) => ({
      id: `legal-${d.slug}`,
      sectionId: "legal" as DocsSectionId,
      href: `/docs/legal/${d.slug}`,
      group: "Pricing & Trust",
      title: "Legal & Policies",
      heading: d.title,
      body: d.blurb,
      keywords: `legal policy ${d.slug} ${d.title}`,
    })),
  ];

  const index = new MiniSearch<DocsSearchBlock>({
    fields: ["title", "heading", "keywords", "body"],
    storeFields: ["id"],
    searchOptions: {
      boost: { title: 4, heading: 3, keywords: 2, body: 1 },
      prefix: true,
      fuzzy: 0.22,
    },
  });
  index.addAll(allBlocks);

  const byId = new Map<string, DocsSearchBlock>();
  for (const b of allBlocks) byId.set(b.id, b);
  return { index, byId };
}

function buildSnippet(text: string, terms: string[], maxLen = 148): SnippetPart[] {
  const clean = text.trim();
  if (!clean) return [];
  const lower = clean.toLowerCase();
  const validTerms = terms.map((t) => t.trim().toLowerCase()).filter((t) => t.length >= 2);
  if (!validTerms.length) {
    return [{ text: clean.length > maxLen ? `${clean.slice(0, maxLen)}…` : clean, hit: false }];
  }

  let firstAt = -1;
  for (const t of validTerms) {
    const pos = lower.indexOf(t);
    if (pos >= 0 && (firstAt === -1 || pos < firstAt)) firstAt = pos;
  }

  let start = 0;
  let end = Math.min(clean.length, maxLen);
  if (firstAt > 48) {
    start = Math.max(0, firstAt - 36);
    end = Math.min(clean.length, start + maxLen);
  }
  const windowText = (start > 0 ? "…" : "") + clean.slice(start, end) + (end < clean.length ? "…" : "");

  const escaped = validTerms
    .slice(0, 6)
    .sort((a, b) => b.length - a.length)
    .map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const re = new RegExp(`(${escaped.join("|")})`, "ig");
  const rawParts = windowText.split(re).filter(Boolean);
  return rawParts.map((part) => ({
    text: part,
    hit: validTerms.some((t) => part.toLowerCase() === t),
  }));
}

export function searchDocs(
  index: MiniSearch<DocsSearchBlock>,
  byId: Map<string, DocsSearchBlock>,
  query: string,
  limit = 8,
): DocsSearchHit[] {
  const q = query.trim();
  if (!q) return [];
  let raw = index.search(q, { combineWith: "AND", prefix: true, fuzzy: 0.22 });
  if (raw.length === 0) {
    raw = index.search(q, { combineWith: "OR", prefix: true, fuzzy: 0.25 });
  }
  const queryTerms = q.split(/\s+/).filter(Boolean);
  const out: DocsSearchHit[] = [];
  for (const r of raw.slice(0, limit)) {
    const block = byId.get(String(r.id));
    if (!block) continue;
    const matchTerms = [...new Set([...queryTerms, ...(r.terms || [])])];
    out.push({
      block,
      score: r.score,
      snippet: buildSnippet(block.body, matchTerms),
    });
  }
  return out;
}
