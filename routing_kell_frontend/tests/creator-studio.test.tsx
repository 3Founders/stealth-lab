// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
// @ts-ignore this app does not install @types/react-dom; the test only needs createRoot at runtime
import { createRoot } from "react-dom/client";
import {
  draftToGoalMd,
  draftToProcedureMd,
  draftToSkillMd,
  KELL_WAY_AUTHOR_PROMPT,
  parseGoalMd,
  parseProcedureMd,
  parseSkillMd,
  parseUploadedMarkdown,
  type WayDraft,
} from "@/lib/studio-markdown";

const mockList = vi.fn();
const mockGetSession = vi.fn();
const mockGetAccessToken = vi.fn();
const mockOnSessionChange = vi.fn((_cb?: unknown) => () => {});

vi.mock("@/lib/session", () => ({
  getSession: () => mockGetSession(),
  getAccessToken: () => mockGetAccessToken(),
  onSessionChange: (cb: unknown) => mockOnSessionChange(cb),
}));

vi.mock("@/lib/submissions-api", () => ({
  submissionsApi: () => ({
    list: () => mockList(),
    get: vi.fn(),
    create: vi.fn(),
    preview: vi.fn(),
    refine: vi.fn(),
    rewrite: vi.fn(),
    fixSteps: vi.fn(),
    withdraw: vi.fn(),
    suggest: vi.fn(),
    run: vi.fn(),
  }),
}));

vi.mock("@/components/submit/SubmitWay", () => ({
  default: ({
    initial,
    draft,
    onDraftChange,
  }: {
    initial?: string;
    draft?: WayDraft;
    onDraftChange?: (next: WayDraft) => void;
  }) => (
    <div data-testid="submit-way">
      <span data-testid="sw-id">SubmitWay:{initial ?? "new"}</span>
      <input
        aria-label="Mock Goal Input"
        value={draft?.goal ?? ""}
        onChange={(e) =>
          onDraftChange?.({
            goal: e.target.value,
            description: draft?.description ?? "",
            steps: draft?.steps ?? [],
          })
        }
      />
      <span data-testid="sw-steps">{draft?.steps.length ?? 0}</span>
    </div>
  ),
}));

vi.mock("@/components/submit/ThumbnailSuggestion", () => ({
  default: () => <div data-testid="thumb-suggest" />,
}));

vi.mock("@/components/trial/GithubImportDialog", () => ({
  default: () => <div data-testid="github-import" />,
}));

import CreatorStudio from "@/components/studio/CreatorStudio";

let host: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

function setNativeValue(el: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

beforeEach(() => {
  (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
  window.localStorage.clear();
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  mockList.mockReset();
  mockGetSession.mockReset();
  mockGetAccessToken.mockReset();
  mockOnSessionChange.mockClear();
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  host.remove();
});

describe("studio-markdown two-way parser", () => {
  it("round-trips goal, description, human and automated steps, locator, and needs", () => {
    const draft: WayDraft = {
      goal: "Series A Readiness for Biotech",
      description: "Prepare investor memo from financials.",
      specializes: "Series A Readiness",
      visibility: "unlisted",
      pricing: "free",
      data_class: "strict_zdr",
      verify: "$.runway_months > 0\n$.verified == true",
      steps: [
        {
          kind: "automated",
          title: "Extract runway",
          prompt: "Compute monthly burn and runway.",
          locator: "https://example.com/model",
          model: "deepseek-ai/DeepSeek-V4.1-Flash-1017",
          context_group: "draft",
          check: "$.runway_months > 0",
          outputs: "runway_months, memo_md",
          inputs: [{ key: "financial_csv", label: "Financial CSV", kind: "file", accept: ".csv", required: false }],
        },
        {
          kind: "human",
          title: "Check clinical milestones",
          description: "Verify trial dates with founder.",
          assignee: "reviewer",
          ttl: "24h",
          inputs: [],
        },
      ],
    };

    const md = draftToProcedureMd(draft);
    expect(md).toContain("# Series A Readiness for Biotech");
    expect(md).toContain("Specializes: Series A Readiness");
    expect(md).toContain("Visibility: unlisted");
    expect(md).toContain("Pricing: free");
    expect(md).toContain("Data-Class: strict_zdr");
    expect(md).toContain("[Extract runway][model][deepseek-ai/DeepSeek-V4.1-Flash-1017]");
    expect(md).toContain("- prompt: Compute monthly burn and runway.");
    expect(md).toContain("- locator: https://example.com/model");
    expect(md).toContain("- group: draft");
    expect(md).toContain("- outputs: runway_months, memo_md");
    expect(md).toContain("- check: $.runway_months > 0");
    expect(md).toContain("[Check clinical milestones][human][human:expert]");
    expect(md).toContain("- assignee: reviewer");
    expect(md).toContain("- ttl: 24h");

    const parsed = parseProcedureMd(md, draft);
    expect(parsed.goal).toBe("Series A Readiness for Biotech");
    expect(parsed.specializes).toBe("Series A Readiness");
    expect(parsed.visibility).toBe("unlisted");
    expect(parsed.pricing).toBe("free");
    expect(parsed.data_class).toBe("strict_zdr");
    expect(parsed.description).toBe("Prepare investor memo from financials.");
    expect(parsed.steps).toHaveLength(2);
    expect(parsed.steps[0].kind).toBe("automated");
    expect(parsed.steps[0].model).toBe("deepseek-ai/DeepSeek-V4.1-Flash-1017");
    expect(parsed.steps[0].context_group).toBe("draft");
    expect(parsed.steps[0].check).toBe("$.runway_months > 0");
    expect(parsed.steps[0].outputs).toBe("runway_months, memo_md");
    expect(parsed.steps[0].inputs?.[0].kind).toBe("file");
    expect(parsed.steps[0].inputs?.[0].accept).toBe(".csv");
    expect(parsed.steps[0].inputs?.[0].required).toBe(false);
    expect(parsed.steps[1].kind).toBe("human");
    expect(parsed.steps[1].assignee).toBe("reviewer");
    expect(parsed.steps[1].ttl).toBe("24h");
    expect(parsed.steps[1].description).toBe("Verify trial dates with founder.");

    const goalMd = draftToGoalMd(parsed);
    expect(goalMd).toContain("Specializes: Series A Readiness");
    expect(goalMd).toContain("- check: $.runway_months > 0");
    const updatedFromGoal = parseGoalMd(goalMd.replace("Series A Readiness for Biotech", "Seed Deck Audit"), parsed);
    expect(updatedFromGoal.goal).toBe("Seed Deck Audit");
    expect(updatedFromGoal.steps).toHaveLength(2);
  });

  it("round-trips MCP tool:// steps and parses uploaded SKILL.md workflows", () => {
    const skillRaw = `---
name: live-mcp-research
description: Run live web search via Exa MCP and write a cited brief.
specializes: Deep Research
tools:
  - tool://77f80ff0-fb1c-48f8-af92-134ed6c89dce/get_quote
---

# Live MCP Research

## Workflow
1. **Ask the topic** (human:self)
   Give the research question.
   - needs: Research question
2. **Fetch via MCP** (\`tool://77f80ff0-fb1c-48f8-af92-134ed6c89dce/get_quote\`)
   Query the pinned MCP tool.
   - outputs: raw_quote
3. **Write brief** (\`deepseek-v4.1-flash\`)
   Synthesize the result.
   - outputs: brief_md

## Verify
- $.brief_md != ''
`;
    const detected = parseUploadedMarkdown("SKILL.md", skillRaw);
    expect(detected.kind).toBe("skill");
    expect(detected.draft.goal).toBe("Live MCP Research");
    expect(detected.draft.specializes).toBe("Deep Research");
    expect(detected.draft.steps).toHaveLength(3);
    expect(detected.draft.steps[0].kind).toBe("human");
    expect(detected.draft.steps[1].locator).toBe("tool://77f80ff0-fb1c-48f8-af92-134ed6c89dce/get_quote");

    const procMd = draftToProcedureMd(detected.draft);
    expect(procMd).toContain("[Fetch via MCP][tool][tool://77f80ff0-fb1c-48f8-af92-134ed6c89dce/get_quote]");
    const roundTripped = parseProcedureMd(procMd, detected.draft);
    expect(roundTripped.steps[1].locator).toBe("tool://77f80ff0-fb1c-48f8-af92-134ed6c89dce/get_quote");

    const skillOut = draftToSkillMd(roundTripped);
    expect(skillOut).toContain("name: live-mcp-research");
    expect(skillOut).toContain("tool://77f80ff0-fb1c-48f8-af92-134ed6c89dce/get_quote");

    expect(KELL_WAY_AUTHOR_PROMPT).toContain("procedure.md");
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("https://www.kell.org.in/syntax.md");
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("Do NOT write `goal.md`");
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("- locator:");
  });
});

describe("CreatorStudio", () => {
  it("prompts signed-out visitors to sign in with /studio redirect", async () => {
    mockGetSession.mockResolvedValue(null);
    await act(async () => { root.render(<CreatorStudio />); });
    expect(host.textContent).toContain("Sign in to open Creator Studio");
    const link = host.querySelector('a[href="/sign-in?redirect=/studio"]');
    expect(link).not.toBeNull();
  });

  it("renders StackEdit split view with live two-way sync between Guided form and procedure.md / goal.md", async () => {
    mockGetSession.mockResolvedValue({ user: { id: "u1", email: "c@example.com" } });
    mockGetAccessToken.mockResolvedValue("tok-1");
    mockList.mockResolvedValue([
      {
        id: "sub-1",
        goal_name: "Series A Readiness for Biotech",
        mode: "headless",
        status: "approved",
        created_at: "2026-12-10T00:00:00Z",
        steps: 4,
        rejected: 0,
        pricing: { state: "priced", price_paise: 14900, measured_runs: 3 },
      },
    ]);

    await act(async () => { root.render(<CreatorStudio />); });

    const section = host.querySelector(".st-page") as HTMLElement | null;
    expect(section).not.toBeNull();
    expect(section!.style.getPropertyValue("--dg-smooth")).toBeTruthy();

    const nav = host.querySelector("nav.st-nav");
    expect(nav?.classList.contains("dg-slide")).toBe(true);
    expect(host.querySelector('[data-testid="sw-id"]')?.textContent).toBe("SubmitWay:new");

    // Default Split view shows BOTH the Guided form and procedure.md editor simultaneously
    const goalInput = host.querySelector('input[aria-label="Mock Goal Input"]') as HTMLInputElement;
    const mdArea = host.querySelector('textarea[aria-label="procedure.md editor"]') as HTMLTextAreaElement;
    expect(goalInput).not.toBeNull();
    expect(mdArea).not.toBeNull();

    // Form -> Markdown live sync
    await act(async () => { setNativeValue(goalInput, "Audit SaaS Metrics"); });
    expect(mdArea.value).toContain("# Audit SaaS Metrics");

    // Markdown -> Form live sync
    await act(async () => {
      setNativeValue(
        mdArea,
        "# Ship Quarterly Report\n\n## Steps\n1. [Collect CSV][human][human:self]\n   - do: Upload Q4 revenue sheet\n2. [Draft memo][model][auto]\n   - prompt: Summarize ARR growth\n3. [Verify totals][model][auto]\n   - prompt: Check sums\n",
      );
    });
    expect(goalInput.value).toBe("Ship Quarterly Report");
    expect(host.querySelector('[data-testid="sw-steps"]')?.textContent).toBe("3");

    // goal.md -> Form live sync
    const docTabs = [...host.querySelectorAll<HTMLButtonElement>('[aria-label="Document file"] button[role="tab"]')];
    await act(async () => { docTabs[1].click(); });
    const goalMdArea = host.querySelector('textarea[aria-label="goal.md editor"]') as HTMLTextAreaElement;
    expect(goalMdArea).not.toBeNull();
    await act(async () => { setNativeValue(goalMdArea, "# Board Pack Readiness\n\n## Verify\n"); });
    expect(goalInput.value).toBe("Board Pack Readiness");

    // Switch Studio tabs: My Ways, Models, tools, & MCP, and Supply & Revenue
    const navTabs = [...host.querySelectorAll<HTMLButtonElement>('nav.st-nav button[role="tab"]')];
    expect(navTabs.length).toBe(4);
    expect(navTabs[2].textContent).toContain("Models, tools, & MCP");
    expect(host.textContent).not.toContain("Quick Surfaces");
    expect(host.querySelector('a[href="/account/billing"]')).toBeNull();

    await act(async () => { navTabs[1].click(); });
    expect(host.textContent).toContain("Series A Readiness for Biotech");
    expect(host.textContent).toContain("₹149");

    await act(async () => { navTabs[2].click(); });
    expect(host.querySelector(".st-catalog-page")).not.toBeNull();
    expect(host.querySelector('input[aria-label="Search tools catalog"]')).not.toBeNull();
    expect(host.textContent).toContain("Models, tools, & MCP");

    await act(async () => { navTabs[3].click(); });
    expect(host.textContent).toContain("Models & BYO Keys");
    expect(host.textContent).toContain("Registered Tools & MCP");
    expect(host.textContent).toContain("Earnings & Settlements");
    expect(host.textContent).not.toContain("Billing & Plans");
    expect(host.textContent).not.toContain("Expert Review");
    expect(host.textContent).not.toContain("Razorpay");
    expect(host.textContent).not.toContain("S03");
    expect(host.textContent).not.toContain("S09");
  });
});
