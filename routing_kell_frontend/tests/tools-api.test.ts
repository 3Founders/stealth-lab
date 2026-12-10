// The tools client (S04): the request shapes and the two display helpers. A wrong body here is how a registration
// becomes a public tool by accident, so the fields are pinned.
import { describe, expect, it, vi } from "vitest";

import { rupees, shortHash, toolsApi, ToolsApiError } from "@/lib/tools-api";

function spy(reply: unknown, status = 200) {
  const seen: Array<{ url: string; method?: string; body?: unknown }> = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    seen.push({ url: String(url), method: init?.method, body: init?.body as unknown });
    return { ok: status < 400, status, json: async () => reply } as unknown as Response;
  });
  vi.stubGlobal("fetch", fn);
  return seen;
}

describe("the tools client", () => {
  it("registers with the fields the server validates", async () => {
    const seen = spy({ id: "reg-1" });
    await toolsApi.register({ label: "Mail", kind: "remote_mcp", url: "https://m.example.com/mcp",
      visibility: "public", pricing_model: "per_call", unit_price_paise: 120 });

    expect(seen[0].method).toBe("POST");
    expect(seen[0].url).toContain("/v1/tools/registrations");
    expect(JSON.parse(String(seen[0].body))).toEqual({
      label: "Mail", kind: "remote_mcp", url: "https://m.example.com/mcp",
      visibility: "public", pricing_model: "per_call", unit_price_paise: 120 });
  });

  it("posts a credential to the tool, not to a generic endpoint", async () => {
    const seen = spy({ id: "cred-1", resumed_runs: 1 });
    await toolsApi.putCredential("reg/1", { secret: "sk" });

    expect(seen[0].url).toContain("/v1/tools/reg%2F1/credentials");
    expect(JSON.parse(String(seen[0].body))).toEqual({ secret: "sk" });
  });

  it("surfaces the server's typed refusal", async () => {
    spy({ detail: { code: "TOOL_URL_BLOCKED", message: "endpoint host is not public" } }, 422);

    await expect(toolsApi.register({ label: "x", kind: "https", url: "http://10.0.0.1/" }))
      .rejects.toMatchObject({ code: "TOOL_URL_BLOCKED", status: 422 });
  });

  it("reads an older plain-sentence refusal too", async () => {
    spy({ detail: "the tool server is unreachable" }, 502);

    await expect(toolsApi.discover("mail")).rejects.toBeInstanceOf(ToolsApiError);
  });

  it("re-consents for only the scopes the tool named", async () => {
    const seen = spy({ authorization_url: "https://auth.example/a", state: "s", resource: "r" });
    await toolsApi.oauthStart("reg-1", "https://kell.test/account/tools/oauth/callback", ["write:mail"]);

    expect(seen[0].url).toContain("/v1/tools/reg-1/oauth/start");
    expect(JSON.parse(String(seen[0].body))).toEqual({
      redirect_uri: "https://kell.test/account/tools/oauth/callback", scopes: ["write:mail"] });
  });

  it("exchanges the returned code on the callback route", async () => {
    const seen = spy({ id: "cred-1", resumed_runs: 2 });
    const saved = await toolsApi.oauthFinish("state/1", "code 2");

    expect(seen[0].url).toContain("/v1/tools/oauth/callback?state=state%2F1&code=code%202");
    expect(saved.resumed_runs).toBe(2);
  });
});

describe("display helpers", () => {
  it("shows paise as rupees and zero as Free", () => {
    expect(rupees(0)).toBe("Free");
    expect(rupees(120)).toBe("₹1.20");
    expect(rupees(50000)).toBe("₹500");
  });

  it("shortens a hash without pretending it is the whole hash", () => {
    expect(shortHash("0123456789abcdef")).toBe("0123456789ab…");
    expect(shortHash(null)).toBe("—");
  });
});
