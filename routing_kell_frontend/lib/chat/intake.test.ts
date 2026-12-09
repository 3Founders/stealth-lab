import { describe, expect, it } from "vitest";

import {
  clearDraft,
  countSize,
  diffCount,
  diffLines,
  intakeComplete,
  intakeKind,
  meterLabel,
  overLimit,
  readDraft,
  validateIntake,
  WORDS_PER_PAGE,
  writeDraft,
} from "@/lib/chat/intake";

/** A Map-backed stand-in for localStorage, so the draft tests never touch the real one. */
function storage() {
  const m = new Map<string, string>();
  return {
    getItem: (k: string) => m.get(k) ?? null,
    setItem: (k: string, v: string) => void m.set(k, v),
    removeItem: (k: string) => void m.delete(k),
    raw: m,
  };
}

describe("what control a declaration draws", () => {
  it("uses the declared kind", () => {
    for (const kind of ["text", "file", "choice", "multi", "url", "repo", "number", "json"]) {
      expect(intakeKind({ key: "k", kind })).toBe(kind);
    }
  });

  it("treats options without a kind as a choice, not a text box", () => {
    expect(intakeKind({ key: "k", choices: ["a", "b"] })).toBe("choice");
    expect(intakeKind({ key: "k", choices: ["a"], multiple: true })).toBe("multi");
  });

  it("falls back to text rather than drawing nothing", () => {
    expect(intakeKind({ key: "k", kind: "colour" })).toBe("text");
    expect(intakeKind({ key: "k" })).toBe("text");
  });
});

describe("validation", () => {
  it("requires a value only when the Way says so", () => {
    expect(validateIntake("text", "", { key: "k", required: true })).toBe("This is needed.");
    expect(validateIntake("text", "", { key: "k", required: false })).toBeNull();
    expect(validateIntake("text", "  ", { key: "k" })).toBe("This is needed.");
  });

  it("accepts a full URL and refuses a bare host", () => {
    expect(validateIntake("url", "https://example.com/report", { key: "k" })).toBeNull();
    expect(validateIntake("url", "example.com", { key: "k" })).toContain("https://");
    expect(validateIntake("url", "javascript:alert(1)", { key: "k" })).toContain("https://");
  });

  it("accepts a GitHub repository and refuses a profile or another host", () => {
    expect(validateIntake("repo", "https://github.com/anuj/kell", { key: "k" })).toBeNull();
    expect(validateIntake("repo", "https://github.com/anuj/kell.git", { key: "k" })).toBeNull();
    expect(validateIntake("repo", "https://github.com/anuj", { key: "k" })).toContain("owner/repo");
    expect(validateIntake("repo", "https://gitlab.com/anuj/kell", { key: "k" })).toContain("GitHub");
  });

  it("bounds a number by the Way's own limits", () => {
    const def = { key: "k", min: 1, max: 25 };
    expect(validateIntake("number", "12", def)).toBeNull();
    expect(validateIntake("number", "0", def)).toBe("At least 1.");
    expect(validateIntake("number", "26", def)).toBe("At most 25.");
    expect(validateIntake("number", "twelve", def)).toBe("Use a number.");
  });

  it("says when JSON does not parse", () => {
    expect(validateIntake("json", '{"a": 1}', { key: "k" })).toBeNull();
    expect(validateIntake("json", "{a: 1}", { key: "k" })).toBe("This is not valid JSON.");
  });

  it("refuses a value that is not one of the declared options", () => {
    const def = { key: "k", choices: ["slides", "report"] };
    expect(validateIntake("choice", "slides", def)).toBeNull();
    expect(validateIntake("choice", "memo", def)).toBe("Pick one of the options.");
    expect(validateIntake("multi", "slides, report", def)).toBeNull();
    expect(validateIntake("multi", "slides, memo", def)).toBe("Pick from the options.");
  });
});

describe("whether the form is complete", () => {
  const defs = [
    { key: "topic", kind: "text", required: true },
    { key: "brief", kind: "file", required: true },
    { key: "url", kind: "url", required: false },
  ];

  it("does not wait on a file (the upload checks that) or an optional field", () => {
    expect(intakeComplete(defs, { topic: "the ledger" })).toBe(true);
  });

  it("is incomplete while a required answer is missing or invalid", () => {
    expect(intakeComplete(defs, {})).toBe(false);
    expect(intakeComplete(defs, { topic: "x", url: "not a url" })).toBe(false);
  });
});

describe("the size meter", () => {
  it("counts words by default", () => {
    expect(countSize({ a: "one two three", b: "" }, null)).toEqual({ n: 3, unit: "words" });
  });

  it("estimates pages from words at a stated rate", () => {
    const words = Array.from({ length: WORDS_PER_PAGE + 1 }, () => "w").join(" ");
    expect(countSize({ a: words }, "pages")).toEqual({ n: 2, unit: "pages" });
    expect(countSize({ a: "a b" }, "pages")).toEqual({ n: 1, unit: "pages" });
    expect(countSize({}, "pages")).toEqual({ n: 0, unit: "pages" });
  });

  it("counts rows for a table-shaped unit", () => {
    expect(countSize({ a: "1\n2\n3" }, "rows")).toEqual({ n: 3, unit: "rows" });
  });

  it("shows a denominator only when a tier was bought", () => {
    expect(meterLabel({ n: 14, unit: "pages" }, 25)).toBe("14 / 25 pages");
    expect(meterLabel({ n: 14, unit: "pages" }, null)).toBe("14 pages");
    expect(meterLabel({ n: 1, unit: "words" }, 25)).toBe("1 / 25 words");
    expect(meterLabel({ n: 1, unit: "words" }, null)).toBe("1 word");
    expect(overLimit({ n: 26, unit: "pages" }, 25)).toBe(true);
    expect(overLimit({ n: 26, unit: "pages" }, null)).toBe(false);
  });
});

describe("a paused draft", () => {
  it("round-trips the answers and drops the empty ones", () => {
    const s = storage();
    writeDraft("room-1", { "1.topic": "the ledger", "1.notes": "" }, s);

    expect(readDraft("room-1", s)).toEqual({ "1.topic": "the ledger" });
  });

  it("is per room", () => {
    const s = storage();
    writeDraft("room-1", { "1.topic": "a" }, s);
    writeDraft("room-2", { "1.topic": "b" }, s);

    expect(readDraft("room-1", s)["1.topic"]).toBe("a");
    expect(readDraft("room-2", s)["1.topic"]).toBe("b");
  });

  it("clears when there is nothing left, and on request", () => {
    const s = storage();
    writeDraft("room-1", { "1.topic": "a" }, s);
    writeDraft("room-1", { "1.topic": "" }, s);
    expect(s.raw.size).toBe(0);

    writeDraft("room-1", { "1.topic": "a" }, s);
    clearDraft("room-1", s);
    expect(readDraft("room-1", s)).toEqual({});
  });

  it("survives a corrupt or non-string draft instead of throwing", () => {
    const s = storage();
    s.setItem("kell:way-draft:room-1", "{not json");
    expect(readDraft("room-1", s)).toEqual({});

    s.setItem("kell:way-draft:room-1", JSON.stringify({ "1.topic": 42, "1.notes": "kept" }));
    expect(readDraft("room-1", s)).toEqual({ "1.notes": "kept" });
  });
});

describe("the red/green diff", () => {
  it("marks only the changed line", () => {
    const lines = diffLines("a\nb\nc", "a\nB\nc");

    expect(lines).toEqual([
      { kind: "same", text: "a" },
      { kind: "del", text: "b" },
      { kind: "add", text: "B" },
      { kind: "same", text: "c" },
    ]);
    expect(diffCount(lines)).toEqual({ added: 1, removed: 1 });
  });

  it("treats an added paragraph as additions, not a rewrite", () => {
    const lines = diffLines("one\ntwo", "one\ntwo\nthree");

    expect(diffCount(lines)).toEqual({ added: 1, removed: 0 });
    expect(lines.at(-1)).toEqual({ kind: "add", text: "three" });
  });

  it("falls back to a block replacement above the cap", () => {
    const big = Array.from({ length: 500 }, (_, i) => `line ${i}`).join("\n");

    const lines = diffLines(big, "short");

    expect(lines.some((l) => l.kind === "add")).toBe(true);
    expect(lines.some((l) => l.kind === "del")).toBe(true);
  });
});
