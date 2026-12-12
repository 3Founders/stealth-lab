import { describe, expect, it } from "vitest";
import { INITIAL_STUDIO_DRAFT, draftToProcedureMd, parseProcedureMd, KELL_WAY_AUTHOR_PROMPT, type WayDraft } from "@/lib/studio-markdown";

function draftWith(step: Record<string, unknown>): WayDraft {
  return {
    ...INITIAL_STUDIO_DRAFT,
    goal: "Summarise a repo",
    description: "Reads a GitHub repo.",
    steps: [{ kind: "automated", title: "Clone and count", prompt: "count files", locator: "https://example.com/run.py", model: "auto", inputs: [], ...step }],
  };
}

describe("script step network + sandbox round trip", () => {
  it("writes and reads `- network:` and `- sandbox:`", () => {
    const md = draftToProcedureMd(draftWith({ network: "github", sandbox: "e2b" }));
    expect(md).toContain("   - network: github");
    expect(md).toContain("   - sandbox: e2b");
    const back = parseProcedureMd(md);
    expect(back.steps[0].network).toBe("github");
    expect(back.steps[0].sandbox).toBe("e2b");
  });

  it("round-trips public_only and omits the default deny-all", () => {
    const md = draftToProcedureMd(draftWith({ network: "public_only", sandbox: "daytona" }));
    expect(parseProcedureMd(md).steps[0].network).toBe("public_only");
    expect(draftToProcedureMd(draftWith({ network: "deny-all" }))).not.toContain("- network:");
  });

  it("ignores values it does not know", () => {
    const md = draftToProcedureMd(draftWith({ network: "github" })).replace("network: github", "network: anywhere")
      + "\n";
    expect(parseProcedureMd(md).steps[0].network).toBeUndefined();
  });

  it("tells the author about built-in tools and custom endpoints", () => {
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("fetch_github_repo");
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("[tool][https://host/mcp::action_name]");
  });
});

describe("a nested Way step (S10 §3.10)", () => {
  const id = "6f1c2a3e-0000-4000-8000-000000000001";

  it("serialises a db:// procedures locator as [procedure][...] and reads it back", () => {
    const md = draftToProcedureMd(draftWith({ locator: `db://procedures/${id}`, prompt: "Run the approved Way" }));
    expect(md).toContain(`1. [Clone and count][procedure][db://procedures/${id}]`);
    const back = parseProcedureMd(md);
    expect(back.steps[0].kind).toBe("automated");
    expect(back.steps[0].sub_goal).toBe(`db://procedures/${id}`);
  });

  it("keeps a goal locator as a [goal] step", () => {
    const md = draftToProcedureMd(draftWith({ locator: `db://goals/${id}` }));
    expect(md).toContain(`1. [Clone and count][goal][db://goals/${id}]`);
    expect(parseProcedureMd(md).steps[0].sub_goal).toBe(`db://goals/${id}`);
  });

  it("serialises an HTTPS Kell Way URL as [procedure][...] and reads it back", () => {
    const url = "https://kell.org.in/way/0002529e-2c95-464a-8fce-e961cb690fee";
    const md = draftToProcedureMd({
      goal: "Nested",
      description: "",
      steps: [{ kind: "automated", title: "Run child", locator: url, prompt: "delegate" }],
    });
    expect(md).toContain(`[Run child][procedure][${url}]`);
    const back = parseProcedureMd(md);
    expect(back.steps[0].kind).toBe("automated");
    expect(back.steps[0].locator).toBe(url);
  });

  it("tells the author about custom model and tool endpoints", () => {
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("[model][https://host/v1::model-id]");
  });
});
