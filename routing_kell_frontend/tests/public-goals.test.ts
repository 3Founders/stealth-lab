// Goal search on `/task` (S05 §3.6). The page asks for `object_types=goal` and reads `results.goal`; anything else
// is not a Goal list and must not be rendered as one.
import { afterEach, describe, expect, it, vi } from "vitest";

import { searchGoals } from "@/lib/public-goals";

afterEach(() => vi.unstubAllGlobals());

function stub(body: unknown, status = 200) {
  const seen: string[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    seen.push(String(url));
    return { ok: status < 400, status, json: async () => body } as unknown as Response;
  }));
  return seen;
}

describe("Goal search", () => {
  it("asks for Goals and reads the shape domain_search returns", async () => {
    const seen = stub({
      results: {
        goal: [{ id: "g-1", canonical_name: "market research report", aliases: ["market report"], procedure_count: 4, score: 1 }],
        procedure: [],
      },
    });

    const found = await searchGoals("market research");

    expect(seen[0]).toContain("/v1/search?");
    expect(seen[0]).toContain("object_types=goal");
    expect(seen[0]).toContain("q=market+research");
    expect(found.kind).toBe("ok");
    if (found.kind === "ok") {
      expect(found.data).toHaveLength(1);
      expect(found.data[0].canonical_name).toBe("market research report");
      expect(found.data[0].procedure_count).toBe(4);
    }
  });

  it("returns nothing for an empty query instead of asking the server", async () => {
    const seen = stub({ results: { goal: [] } });
    const found = await searchGoals("   ");
    expect(seen).toHaveLength(0);
    expect(found.kind === "ok" && found.data).toEqual([]);
  });

  it("treats a body without a goal list as no Goals", async () => {
    stub({ results: { procedure: [{ id: "p-1" }] } });
    const found = await searchGoals("anything");
    expect(found.kind === "ok" && found.data).toEqual([]);
  });

  it("reports an unreachable search as an error rather than an empty list", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => { throw new Error("offline"); }));
    const found = await searchGoals("market research");
    expect(found.kind).toBe("error");
  });
});
