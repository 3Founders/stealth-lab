// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { act } from "react";
// @ts-ignore createRoot runtime only
import { createRoot } from "react-dom/client";

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
}));

import DocsSidebar from "@/components/DocsSidebar";
import type { LegalDoc } from "@/lib/legal";

const SAMPLE_LEGAL: LegalDoc[] = [
  { slug: "terms", title: "Terms of Service", file: "terms.md", blurb: "Rules for using Kell." },
];

let host: HTMLDivElement;
let root: ReturnType<typeof createRoot>;

beforeEach(() => {
  (globalThis as Record<string, unknown>).IS_REACT_ACT_ENVIRONMENT = true;
  window.location.hash = "";
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => { root.unmount(); });
  host.remove();
});

describe("DocsSidebar (/docs)", () => {
  it("renders the pruned 6-section Diataxis navigation without legacy desktop/connect/margin copy", async () => {
    await act(async () => {
      root.render(<DocsSidebar legalDocs={SAMPLE_LEGAL} />);
    });
    const text = host.textContent || "";
    expect(text).toContain("Getting Started");
    expect(text).toContain("Reading & Saving Outputs");
    expect(text).toContain("Creating a Way");
    expect(text).toContain("Connecting Tools & Models");
    expect(text).toContain("Pricing, Refunds & Payouts");
    expect(text).not.toContain("The desktop app");
    expect(text).not.toContain("25% of what kell receives");
  });

  it("deep-links via hash (#authoring, #tools) and supports legacy hash aliases (#publish -> authoring)", async () => {
    window.location.hash = "#publish";
    await act(async () => {
      root.render(<DocsSidebar legalDocs={SAMPLE_LEGAL} />);
    });
    expect(host.textContent).toContain("Creating a Way");
    expect(host.textContent).toContain("procedure.md");

    const toolsLink = host.querySelector('a[href="#tools"]') as HTMLAnchorElement | null;
    expect(toolsLink).not.toBeNull();
    await act(async () => { toolsLink!.click(); });
    expect(host.textContent).toContain("Connecting Tools & Models");
    expect(host.textContent).toContain("Models, tools, & MCP");
  });
});
