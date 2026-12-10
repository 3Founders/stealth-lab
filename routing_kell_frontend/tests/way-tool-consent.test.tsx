// @vitest-environment jsdom
// The inline tool-consent row (S04 §3.5). A run parked on a credential must ask in the room, next to where a human
// step asks — and the key must go to the vault API, never into local state that outlives the field.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import WayRunPanel from "@/components/chat/WayRunPanel";

const PARKED = {
  state: "waiting_human",
  run: { run_id: "run-1", status: "SUSPENDED" },
  can_run: true,
  purchase: "none",
  price_paise: 0,
  submission_id: "way-1",
  inputs: [],
  waiting: { kind: "review", order: 2, title: "Review", description: "" },
  needs_credential: {
    registration: "reg-1", tool: "send_email", resource: "https://mail.example.com/mcp",
    scopes: ["write:mail"], reason: "This step needs a credential before it can run.",
  },
};

let host: HTMLDivElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let calls: Array<{ url: string; method?: string; body?: unknown }> = [];
const realLocation = window.location;
let assign = vi.fn();
/** The browser leaves for the tool's authorization server; jsdom has no navigation, so `assign` is a spy. */
function stubLocation() {
  assign = vi.fn();
  Object.defineProperty(window, "location", {
    value: { origin: "https://kell.test", assign, search: "", href: "https://kell.test/chat?room=room-1" },
    writable: true, configurable: true,
  });
}
afterEach(() => {
  act(() => root?.unmount()); host?.remove(); host = null; root = null;
  vi.unstubAllGlobals(); calls = [];
  Object.defineProperty(window, "location", { value: realLocation, writable: true, configurable: true });
});

async function mount(state: unknown) {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    let body: unknown = state;
    if (u.includes("/goals/runs/run-1")) body = { outputs: [], steps: [], artifacts: [] };
    else if (u.includes("/canvas/document")) body = { kind: "error", message: "no board", status: 0 };
    else if (u.includes("/oauth/start")) body = { authorization_url: "https://auth.example/authorize?x=1", state: "s", resource: "r" };
    else if (u.includes("/steps/cost")) body = { steps: [{ order: 1, title: "A", price_low_paise: 0, price_high_paise: 0 },
      { order: 2, title: "B", price_low_paise: 0, price_high_paise: 0 }] };
    else if (u.includes("/credentials")) body = { id: "cred-1", resumed_runs: 1 };
    return { ok: true, status: 200, json: async () => body } as unknown as Response;
  }));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />); });
  await act(async () => { await new Promise((r) => setTimeout(r, 40)); });
}

function setValue(el: HTMLInputElement, v: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, v);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

describe("a run parked on a tool credential", () => {
  it("asks in the room, naming the tool and the reason", async () => {
    await mount(PARKED);
    const row = host!.querySelector(".dg-way-consent");
    expect(row).not.toBeNull();
    expect(row!.textContent).toContain("Connect send_email");
    expect(row!.textContent).toContain("write:mail");
  });

  it("sends the pasted key to the vault and clears the field", async () => {
    await mount(PARKED);
    const field = host!.querySelector(".dg-way-consent input") as HTMLInputElement;
    await act(async () => setValue(field, "sk-live-1234"));
    await act(async () => (host!.querySelector(".dg-way-consent button[type=submit]") as HTMLButtonElement).click());
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const posted = calls.find((c) => c.url.endsWith("/v1/tools/reg-1/credentials"))!;
    expect(posted.method).toBe("POST");
    expect(posted.body).toEqual({ secret: "sk-live-1234" });
    expect((host!.querySelector(".dg-way-consent input") as HTMLInputElement).value).toBe("");
  });

  it("draws nothing when the run is not parked on a tool", async () => {
    await mount({ ...PARKED, needs_credential: null });
    expect(host!.querySelector(".dg-way-consent")).toBeNull();
  });

  it("offers OAuth only when the tool signs in with it", async () => {
    await mount(PARKED);
    const buttons = [...host!.querySelectorAll(".dg-way-consent button")];
    expect(buttons.some((b) => /OAuth/.test(b.textContent || ""))).toBe(false);
  });

  it("re-consents for exactly the missing scope and leaves for the tool's sign-in", async () => {
    stubLocation();
    await mount({
      ...PARKED,
      needs_credential: { ...PARKED.needs_credential, oauth: true, code: "TOOL_INSUFFICIENT_SCOPE" },
    });
    const button = [...host!.querySelectorAll(".dg-way-consent button")]
      .find((b) => (b.textContent || "").includes("Grant missing scopes")) as HTMLButtonElement | undefined;
    expect(button).toBeTruthy();

    await act(async () => button!.click());
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const started = calls.find((c) => c.url.endsWith("/v1/tools/reg-1/oauth/start"))!;
    expect(started.method).toBe("POST");
    // Only the scope the tool named is re-requested (exit test 11), and the return leg is this site.
    expect(started.body).toEqual({
      redirect_uri: "https://kell.test/account/tools/oauth/callback", scopes: ["write:mail"],
    });
    expect(assign).toHaveBeenCalledWith("https://auth.example/authorize?x=1");
  });

  it("keeps the key form as the alternative when OAuth is offered", async () => {
    stubLocation();
    await mount({ ...PARKED, needs_credential: { ...PARKED.needs_credential, oauth: true } });
    const button = [...host!.querySelectorAll(".dg-way-consent button")]
      .find((b) => (b.textContent || "").includes("Connect with OAuth")) as HTMLButtonElement | undefined;
    expect(button).toBeTruthy();
    // The key form is still there as the alternative, not a second question.
    expect((host!.querySelector(".dg-way-consent input") as HTMLInputElement).placeholder).toBe("Or paste a key");
  });
});
