// The review client (S06 §3.7). The paths and bodies are the contract with `backend/app/api/review.py`; a wrong one
// here is a console that silently answers the wrong job.
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import { claimLeft, reviewApi, ReviewError, rupees } from "@/lib/review-api";

afterEach(() => vi.unstubAllGlobals());

function stub(reply: unknown, status = 200) {
  const seen: Array<{ url: string; method?: string; body?: unknown }> = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    seen.push({ url: String(url), method: init?.method, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    return { ok: status < 400, status, json: async () => reply } as unknown as Response;
  }));
  return seen;
}

describe("the review client", () => {
  it("reads the queue and the tier the server allows", async () => {
    const seen = stub({ jobs: [{ id: "j-1", coord: "3.2" }], tier: "normal" });
    const got = await reviewApi.jobs();

    expect(seen[0].url).toContain("/v1/review/jobs?limit=25");
    expect(got.tier).toBe("normal");
    expect(got.jobs[0].id).toBe("j-1");
  });

  it("claims, releases and answers on the job's own paths", async () => {
    const seen = stub({ id: "j-1" });
    await reviewApi.claim("j/1");
    await reviewApi.release("j/1");
    await reviewApi.answer("j/1", { decision: "approve" }, "looks right");

    expect(seen[0].url).toContain("/v1/review/jobs/j%2F1/claim");
    expect(seen[0].method).toBe("POST");
    expect(seen[1].url).toContain("/release");
    expect(seen[2].url).toContain("/answer");
    expect(seen[2].body).toEqual({ payload: { decision: "approve" }, note: "looks right" });
  });

  it("surfaces a lost claim race as a 409, not a generic failure", async () => {
    stub({ detail: "already claimed" }, 409);
    await expect(reviewApi.claim("j-1")).rejects.toMatchObject({ status: 409 });
  });

  it("surfaces a non-reviewer as a typed 403", async () => {
    stub({ detail: "not a reviewer" }, 403);
    const error = await reviewApi.jobs().catch((e) => e);
    expect(error).toBeInstanceOf(ReviewError);
    expect(error.status).toBe(403);
    expect(error.code).toBe("FORBIDDEN");
  });
});

describe("display helpers", () => {
  it("shows paise as rupees and zero as no reward", () => {
    expect(rupees(0)).toBe("No reward");
    expect(rupees(12000)).toBe("₹120");
  });

  it("counts a claim down without inventing one", () => {
    const now = Date.parse("2026-12-10T10:00:00Z");
    expect(claimLeft(null, now)).toBeNull();
    expect(claimLeft("2026-12-10T10:20:00Z", now)).toBe("20m left");
    expect(claimLeft("2026-12-10T09:59:00Z", now)).toBe("expired");
  });
});
