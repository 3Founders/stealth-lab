// @vitest-environment jsdom
// Owner, 2026-12-04: the Way page as a product page. A clean price card, no step list ("why would people buy then"),
// one Report button with the thumbnail and the Way inside it, "Propose an improvement" to the creator, and a rating
// whose stars all light up to the one clicked.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import WayPage from "@/components/way/WayPage";

let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let host: HTMLDivElement | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); });

const WAY = {
  id: "w1", goal_name: "Create a Research Report", description: "Turns your notes into a NeurIPS report.",
  mode: "fully_ai", mode_label: "Fully AI", status: "ai_approved", parent_procedure_id: "p1",
  price_paise: 2900, price_currency: "INR", purchase_status: "none", licence_status: "none", inputs: [],
  thumb_url: "https://example.com/t.webp",
  steps: [{ order: 1, title: "Secret step one", kind: "automated", status: "approved", revision: 0, prompt: "the secret prompt" }],
  similar: [],
};

async function mount() {
  const seen: { url: string; body?: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    seen.push({ url: u, body: typeof init?.body === "string" ? init.body : undefined });
    const body = u.includes("/reviews") ? { reviews: [], count: 0, average: null }
      : u.includes("/suggestions") ? { id: "s1", sent: true }
      : u.includes("/quote") ? { price_paise: 2900, tiers: [{ covers: "any number of pages", price_paise: 2900 }] }
      : WAY;
    return { ok: true, status: 200, json: async () => body } as unknown as Response;
  }));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<WayPage id="w1" />); });
  for (let i = 0; i < 5; i += 1) await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
  return seen;
}
const button = (re: RegExp) => [...host!.querySelectorAll("button")].find((b) => re.test(b.textContent || "")) as HTMLButtonElement;

describe("the Way page is a product page", { timeout: 20000 }, () => {
  it("shows one price and one Buy button, and never the steps", async () => {
    await mount();
    const box = host!.querySelector(".wp-pricebox")!;
    expect(box.querySelector(".wp-price")!.textContent).toContain("₹29");
    expect([...box.querySelectorAll("button")].map((b) => b.textContent)).toEqual(["Buy now"]);
    expect(host!.textContent).not.toContain("Secret step one");
    expect(host!.textContent).not.toContain("the secret prompt");
    expect(host!.textContent).not.toContain("decomposition");
  });

  it("has one Report button with the thumbnail and the Way inside it", async () => {
    await mount();
    expect([...host!.querySelectorAll("button")].filter((b) => /report/i.test(b.textContent || ""))).toHaveLength(1);
    await act(async () => { button(/^Report$/).click(); });
    expect([...host!.querySelectorAll(".wp-menu-list button")].map((b) => b.textContent)).toEqual(["The thumbnail", "This Way"]);
  });

  it("sends an improvement to the creator", async () => {
    const seen = await mount();
    await act(async () => { button(/Propose an improvement/).click(); });
    const box = host!.querySelector(".wp-suggest textarea") as HTMLTextAreaElement;
    await act(async () => {
      const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
      set.call(box, "Let me choose the citation style.");
      box.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => { button(/Send to the creator/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    const sent = seen.find((s) => s.url.endsWith("/suggestions"))!;
    expect(JSON.parse(sent.body!)).toEqual({ body: "Let me choose the citation style." });
    expect(host!.textContent).toContain("Sent to the creator");
  });

  it("lights every star up to the one clicked", async () => {
    await mount();
    expect(host!.textContent).toContain("Your rating");
    const stars = () => [...host!.querySelectorAll(".kwm-star")] as HTMLButtonElement[];
    await act(async () => { stars()[4].click(); });
    expect(stars().map((s) => s.hasAttribute("data-on"))).toEqual([true, true, true, true, true]);
    await act(async () => { stars()[1].click(); });
    expect(stars().map((s) => s.hasAttribute("data-on"))).toEqual([true, true, false, false, false]);
  });
});
