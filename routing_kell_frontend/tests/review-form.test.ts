// The published form (S06 §3.2). A Way carries its own form, so these are the two decisions the renderer makes
// without a server: does this step ask anything, and what does a text-only route receive for the answers.
import { describe, expect, it } from "vitest";

import { hasFields, summarize } from "@/components/review/HumanForm";

const SCHEMA = {
  type: "object",
  required: ["decision", "reason"],
  properties: {
    decision: { type: "string", enum: ["approve", "reject"], title: "Decision" },
    reason: { type: "string", format: "textarea", title: "Reason" },
    escalate: { type: "boolean" },
  },
};

describe("a published form", () => {
  it("is empty when the Way publishes no form", () => {
    expect(hasFields({})).toBe(false);
    expect(hasFields(null)).toBe(false);
    expect(hasFields(undefined)).toBe(false);
  });

  it("asks something when it has properties", () => {
    expect(hasFields(SCHEMA)).toBe(true);
  });

  it("summarises a multi-field answer as readable lines", () => {
    const text = summarize({ decision: "approve", reason: "totals match", escalate: false }, SCHEMA);
    expect(text).toContain("Decision: approve");
    expect(text).toContain("Reason: totals match");
    expect(text).toContain("Escalate: false");
  });

  it("sends a single-field answer verbatim, because that value is the answer", () => {
    const one = { type: "object", properties: { answer: { type: "string" } } };
    expect(summarize({ answer: "the invoice is for March" }, one)).toBe("the invoice is for March");
  });

  it("leaves unanswered fields out instead of writing blanks", () => {
    const text = summarize({ decision: "reject" }, SCHEMA);
    expect(text).toBe("Decision: reject");
  });
});
