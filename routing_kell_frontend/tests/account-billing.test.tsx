// @vitest-environment jsdom
// /account/billing (a person's own plan, credit and top-ups) and /pricing with the plan buttons wired to their payment blocks (NEXT_PUBLIC_KELL_BUY_PLANS=on).
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom; the test only needs createRoot at runtime
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/components/AnimatedHeading", () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock("next/link", () => ({ default: ({ href, children, className }: { href: string; children: React.ReactNode; className?: string }) => <a href={href} className={className}>{children}</a> }));
vi.mock("@/lib/session", () => ({ getAccessToken: async () => null, getSession: async () => null, onSessionChange: () => () => {} }));

import AccountBillingPage from "@/app/account/billing/page";

/** The billing surface as these tests meet it: off (503), so the built-in plan copy is shown and no network is touched. */
const stubOff = () => vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 503, json: async () => ({}) })) as unknown as typeof fetch);

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLElement | null = null;
async function render(el: React.ReactElement) {
  host = document.createElement("div"); document.body.appendChild(host);
  await act(async () => { root = createRoot(host!); root.render(el); });
  await act(async () => {});
}
beforeEach(() => { localStorage.clear(); stubOff(); });
afterEach(() => { act(() => root?.unmount()); host?.remove(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); localStorage.clear(); });
const hrefs = () => [...host!.querySelectorAll("a")].map((a) => a.getAttribute("href"));

describe("/account/billing", () => {
  it("with purchases on, signed out: the plan block and the credit packs both offer sign-in back to this page", async () => {
    vi.stubEnv("NEXT_PUBLIC_KELL_BUY_PLANS", "on");
    await render(<AccountBillingPage />);
    const t = host!.textContent ?? "";
    expect(t).toContain("Billing");
    expect(t).toContain("Your plan");
    expect(t).toContain("Sign in to see your plan");
    expect(t).toContain("Sign in to add credit");
    expect(hrefs().filter((h) => h === "/sign-in?redirect=/account/billing").length).toBe(2);
    for (const h of ["/pricing", "/docs/legal/terms", "/docs/legal/privacy", "/legal/refunds", "/contact"]) expect(hrefs()).toContain(h);
    expect(host!.querySelector("button")).toBeNull();
  });

  it("by default (purchases off), it says plans go through Contact", async () => {
    await render(<AccountBillingPage />);
    expect(host!.textContent).toContain("Plans can’t be bought online yet");
    expect(host!.textContent).not.toContain("Sign in to see your plan");
  });
});
