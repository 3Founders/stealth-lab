import { describe, expect, it } from "vitest";
import { CANVAS_CSP_META, pageDoc } from "@/components/chat/pageDoc";

describe("Slice 20 — Canvas iframe CSP exfiltration hardening", () => {
  it("injects strict CSP into full HTML documents blocking connect-src and external images", () => {
    const out = pageDoc("<!DOCTYPE html><html><head><title>Deck</title></head><body><h1>Hi</h1></body></html>");
    expect(out).toContain(CANVAS_CSP_META);
    expect(out).toContain("connect-src 'none'");
    expect(out).toContain("img-src data: blob:");
    expect(out).toContain("form-action 'none'");
    expect(out).toContain("object-src 'none'");
  });

  it("injects strict CSP into bare HTML fragments", () => {
    const out = pageDoc("<div><p>Standalone fragment</p></div>");
    expect(out).toContain(CANVAS_CSP_META);
    expect(out).toContain("connect-src 'none'");
  });
});
