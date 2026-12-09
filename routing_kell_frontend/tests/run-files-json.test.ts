// A JSON reply written into a document is drawn as the document the step declared.
//
// The server applies the same rule (backend/app/submissions/artifacts.py::as_document); these fixtures are the ones
// its tests use, so the two implementations cannot drift silently. The page keeps this because a deployment can lag
// the backend: run eb831d0c's final_gate_report.md was still a wall of JSON in the canvas on 2026-12-06.
import { describe, expect, it } from "vitest";

import { asDocument } from "@/lib/chat/run-files";

const JSON_REPLY = `{
  "research_question": "Does a natural-language HTN survive a renamed input field?",
  "entries": [
    {"id": "E1", "claim_or_value": "Preconditions read user_name", "verified": true},
    {"id": "E2", "claim_or_value": "The web app posts email", "verified": false}
  ],
  "gaps": ["No public baseline for the renamed case"]
}`;

const FENCED_REPLY = "```json\n{\"cohesivity\": {\"pass\": false, \"evidence\": \"Slide 3 has no bridge\"}, \"slides\": 14}\n```\n\nRe-run steps 10 and 14, then this gate again.";

describe("a JSON reply written into a document", () => {
  it("becomes headings, a table and a bullet list", () => {
    const out = asDocument(JSON_REPLY, "evidence_ledger.md");
    expect(out).toContain("## Research question");
    expect(out).toContain("## Entries");
    expect(out).toContain("| Id | Claim or value | Verified |");
    expect(out).toContain("- No public baseline for the renamed case");
    expect(out.trimStart().startsWith("{")).toBe(false);
    expect(out).not.toContain('"research_question"');
    for (const value of ["E1", "Preconditions read user_name", "yes", "no"]) expect(out).toContain(value);
  });

  it("is left alone in a .json file, which IS the JSON", () => {
    expect(asDocument(JSON_REPLY, "ledger.json")).toBe(JSON_REPLY);
  });

  it("is left alone in a .tex file", () => {
    expect(asDocument(JSON_REPLY, "main.tex")).toBe(JSON_REPLY);
  });

  it("gets the same values without markdown syntax in a .txt", () => {
    const out = asDocument(JSON_REPLY, "ledger.txt");
    expect(out).not.toContain("## ");
    expect(out).not.toContain("|");
    expect(out).toContain("Research question");
    expect(out).toContain("E2");
  });

  it("a fenced block with prose under it keeps the prose", () => {
    const out = asDocument(FENCED_REPLY, "final_gate_report.md");
    expect(out).toContain("## Cohesivity");
    expect(out).toContain("**Pass:** no");
    expect(out.trimStart().startsWith("```")).toBe(false);
    expect(out.trimEnd().endsWith("Re-run steps 10 and 14, then this gate again.")).toBe(true);
  });

  it("a fenced block that is not JSON is left alone", () => {
    const src = "```python\nprint(1)\n```\n\nA note.";
    expect(asDocument(src, "notes.md")).toBe(src);
  });

  it("prose is unchanged", () => {
    const body = "# Review\n\nSome prose that is not JSON.";
    expect(asDocument(body, "review.md")).toBe(body);
  });

  it("long values become one block per item rather than one giant table row", () => {
    const reply = JSON.stringify({ slides: [{ n: 1, script: "word ".repeat(60).trim() }, { n: 2, script: "more ".repeat(60).trim() }] });
    const out = asDocument(reply, "speaker_script.md");
    expect(out).toContain("### 1");
    expect(out).toContain("### 2");
    expect(out).not.toContain("| ---");
  });
});
