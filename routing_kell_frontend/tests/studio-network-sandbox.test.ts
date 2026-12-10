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

  it("tells the author about network and the built-in GitHub fetch tool", () => {
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("- network: github | public_only");
    expect(KELL_WAY_AUTHOR_PROMPT).toContain("fetch_github_repo");
  });
});
