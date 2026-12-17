import { describe, expect, it } from "vitest";
import { draftToProcedureMd, parseProcedureMd } from "@/lib/studio-markdown";

describe("studio-markdown ingestion fixes", () => {
  it("preserves harness: pi on [model][auto][pi] steps with a hosted script - locator:", () => {
    const md = `# Generate a Comprehensive Test Suite from Requirements
Generates tests under a firewall.

## Steps
1. [Execute Suite, Bounded Harness Repair, and Flakiness Gate][model][auto][pi]
   - prompt: |
     Run tsg_verify_and_rtm.py with CLI flags:
     1. Execute pytest with --repeats 3.
     2. Repair harness errors without weakening assertions.
   - locator: https://drive.google.com/file/d/1Aq-apq2Dy8jji6eyzhIBSlHtYhYh3TaW/view?usp=sharing
   - outputs: run_report_json
   - check: $.harness_errors == 0 and $.flaky == false
`;
    const draft = parseProcedureMd(md);
    expect(draft.steps).toHaveLength(1);
    const step = draft.steps[0];
    expect(step.kind).toBe("automated");
    expect(step.model).toBe("auto");
    expect(step.harness).toBe("pi");
    expect(step.locator).toBe(
      "https://drive.google.com/file/d/1Aq-apq2Dy8jji6eyzhIBSlHtYhYh3TaW/view?usp=sharing",
    );
    expect(step.outputs).toBe("run_report_json");
    expect(step.check).toBe("$.harness_errors == 0 and $.flaky == false");

    // Round-trip through draftToProcedureMd keeps [model][auto][pi] + - locator: + - check:
    const outMd = draftToProcedureMd(draft);
    expect(outMd).toContain("[model][auto][pi]");
    expect(outMd).toContain("- locator: https://drive.google.com/file/d/1Aq-apq2Dy8jji6eyzhIBSlHtYhYh3TaW/view?usp=sharing");
    expect(outMd).toContain("- check: $.harness_errors == 0 and $.flaky == false");
  });

  it("parses YAML | block scalars without leaking '|' or truncating bullets, numbered lists, or blank lines", () => {
    const md = `# Test Block Scalar

## Steps
1. [Requirement-Violation Mutation Hardening][model][auto][pi]
   - prompt: |
     Check rigor_mode (case-insensitive).
     - If rigor_mode is NOT hardened:
       Write skipped JSON.
     - If rigor_mode IS hardened:
       1. Generate non-equivalent patches.
       2. Run tsg_mutate.py and record kill rate.

     Final note: never mutate test files.
   - outputs: mutation_report_json
   - check: $.total_mutants >= 0
`;
    const draft = parseProcedureMd(md);
    expect(draft.steps).toHaveLength(1);
    const prompt = draft.steps[0].prompt || "";
    expect(prompt.startsWith("|")).toBe(false);
    expect(prompt).toContain("- If rigor_mode is NOT hardened:");
    expect(prompt).toContain("- If rigor_mode IS hardened:");
    expect(prompt).toContain("1. Generate non-equivalent patches.");
    expect(prompt).toContain("2. Run tsg_mutate.py and record kill rate.");
    expect(prompt).toContain("Final note: never mutate test files.");
    expect(draft.steps[0].outputs).toBe("mutation_report_json");
    expect(draft.steps[0].check).toBe("$.total_mutants >= 0");

    // Round-trip preserves the full multiline prompt
    const back = parseProcedureMd(draftToProcedureMd(draft));
    expect(back.steps[0].prompt).toBe(prompt);
    expect(back.steps[0].check).toBe("$.total_mutants >= 0");
  });

  it("treats both /solution/<id> and /way/<id> as [procedure] sub-Way calls", () => {
    const md = `# Composite Way

## Steps
2a. [Run via solution URL][procedure][https://www.kell.org.in/solution/71bae3e0-e06d-413e-a0c7-f8878612af28]
   - prompt: Reconstruct environment if test_command is empty.
2b. [Run via way URL][procedure][https://www.kell.org.in/way/71bae3e0-e06d-413e-a0c7-f8878612af28]
   - prompt: Reconstruct environment via way URL.
`;
    const draft = parseProcedureMd(md);
    expect(draft.steps).toHaveLength(2);
    expect(draft.steps[0].sub_goal).toBe("https://www.kell.org.in/solution/71bae3e0-e06d-413e-a0c7-f8878612af28");
    expect(draft.steps[1].sub_goal).toBe("https://www.kell.org.in/way/71bae3e0-e06d-413e-a0c7-f8878612af28");

    const rendered = draftToProcedureMd(draft);
    expect(rendered).toContain("2a. [Run via solution URL][procedure][https://www.kell.org.in/solution/71bae3e0-e06d-413e-a0c7-f8878612af28]");
    expect(rendered).toContain("2b. [Run via way URL][procedure][https://www.kell.org.in/way/71bae3e0-e06d-413e-a0c7-f8878612af28]");
  });
});
