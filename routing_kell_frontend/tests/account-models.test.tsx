// @vitest-environment jsdom
// /account/models (S03 §3.6): three sections, and the two rules this page exists to say out loud — kell's models need
// no key, and a stored key is decryptable by kell while a run uses it. A key must also never sit in the page's state
// after it is saved.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/lib/session", () => ({
  getSession: async () => ({ subject: "me" }),
  onSessionChange: () => () => {},
  getAccessToken: async () => "test-token",
}));

import ModelsPageView from "@/app/account/models/page";
import { priceLine, spendLine, suggestedBaseUrl } from "@/lib/models-api";

const PAGE = {
  platform: {
    default: { provider: "deepinfra", base_url: "https://api.deepinfra.com/v1/openai" },
    providers: [{ provider: "deepinfra", name: "DeepInfra", base_url: "https://api.deepinfra.com/v1/openai" }],
    rule: "kell's own models run capped, on public material only.",
  },
  notice: "While a run uses one of your keys, kell can decrypt it.",
  keys: [{
    id: "k1", provider: "deepinfra", base_url: "https://api.deepinfra.com/v1/openai", label: "personal",
    scope: "runs" as const, way_row_id: null, per_run_cap_paise: null, key_hint: "...3456", created_at: null,
    revoked_at: null, spend: { calls: 12, refused: 1, cost_usd: 0.041, last_at: null },
  }],
  models: [
    { id: "m1", model: "acme/large-1", display_name: "Acme Large", context_tokens: 128000,
      input_per_mtok: 0.5, output_per_mtok: 1.5, unpriced: false, provider_key: null, created_at: null },
    { id: "m2", model: "acme/trial", display_name: "", context_tokens: null,
      input_per_mtok: null, output_per_mtok: null, unpriced: true, provider_key: null, created_at: null },
  ],
};

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let posted: Array<{ url: string; body: unknown }> = [];
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); posted = []; });

async function mount() {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.body) posted.push({ url: String(url), body: JSON.parse(String(init.body)) });
    return { ok: true, status: 200, json: async () => PAGE } as unknown as Response;
  }));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<ModelsPageView />); });
  await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
}

const byText = (tag: string, text: string) =>
  Array.from(host!.querySelectorAll(tag)).find((e) => e.textContent?.trim() === text) as HTMLElement | undefined;

describe("/account/models", () => {
  it("says that kell's models need no key, and the honest cost of a stored one", async () => {
    await mount();
    expect(host!.textContent).toContain("You need no key for these");
    expect(host!.textContent).toContain("kell can decrypt it");
  });

  it("lists a key by its hint and its spend, never by the key", async () => {
    await mount();
    expect(host!.textContent).toContain("...3456");
    expect(host!.textContent).toContain("12 calls · 1 refused");
    expect(host!.textContent).toContain("sent only to https://api.deepinfra.com/v1/openai");
  });

  it("marks an unpriced model as such", async () => {
    await mount();
    expect(host!.textContent).toContain("unpriced");
    expect(host!.textContent).toContain("$0.50 in / $1.50 out per Mtok");
  });

  it("sends a new key once and clears it from the form", async () => {
    await mount();
    const inputs = Array.from(host!.querySelectorAll("input")) as HTMLInputElement[];
    const set = (el: HTMLInputElement | undefined, value: string) => {
      if (!el) throw new Error("input missing");
      const proto = Object.getPrototypeOf(el);
      Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, value);
      el.dispatchEvent(new Event("input", { bubbles: true }));
    };
    await act(async () => {
      // Provider, base URL and key are the first three inputs of the "Add a key" block (after nothing else has inputs).
      set(inputs[0], "deepinfra");
      set(inputs[1], "https://api.deepinfra.com/v1/openai");
      set(inputs[2], "sk-secret-value-9999");
    });
    await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
    await act(async () => { byText("button", "Save key")!.click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });

    expect(posted.length).toBe(1);
    expect(posted[0].url).toContain("/v1/account/models/keys");
    expect(posted[0].body).toEqual(expect.objectContaining({
      provider: "deepinfra", base_url: "https://api.deepinfra.com/v1/openai", api_key: "sk-secret-value-9999",
      scope: "runs", way_row_id: null,
    }));
    const keyInput = (Array.from(host!.querySelectorAll("input")) as HTMLInputElement[])[2];
    expect(keyInput.value).toBe("");       // the key does not stay in the page once it is stored
  });
});

describe("the formatting a person reads", () => {
  it("spendLine says what a key has cost in words", () => {
    expect(spendLine({ calls: 0, refused: 0, cost_usd: 0, last_at: null })).toBe("not used yet");
    expect(spendLine({ calls: 1, refused: 0, cost_usd: 0.002, last_at: null })).toBe("1 call · $0.0020");
  });

  it("priceLine is 'unpriced' when either price is missing", () => {
    expect(priceLine({ unpriced: true, input_per_mtok: null, output_per_mtok: null })).toBe("unpriced");
  });

  it("suggestedBaseUrl fills the host kell knows for a provider", () => {
    expect(suggestedBaseUrl("deepinfra", PAGE.platform.providers)).toBe("https://api.deepinfra.com/v1/openai");
    expect(suggestedBaseUrl("unknown-vendor", PAGE.platform.providers)).toBe("");
  });
});
