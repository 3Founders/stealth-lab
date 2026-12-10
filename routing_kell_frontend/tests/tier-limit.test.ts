// The tier refusal as the two pages show it (S05 §3.8). The server fails closed with
// `422 InputExceedsTier {measured, size_limit, unit, upgrade_tier}`; the banner's job is to show both numbers and to
// offer an upgrade only when the server actually named one.
import { describe, expect, it, vi } from "vitest";

import { tierLimitFrom } from "@/components/way/TierLimitBanner";

describe("reading a tier refusal", () => {
  it("reads the typed body FastAPI wraps in `detail`", () => {
    const limit = tierLimitFrom({
      detail: { code: "InputExceedsTier", message: "too large", measured: 640, size_limit: 25, unit: "pages", upgrade_tier: 2 },
    });
    expect(limit).toEqual({
      code: "InputExceedsTier", message: "too large", measured: 640, size_limit: 25, unit: "pages", upgrade_tier: 2,
    });
  });

  it("reads a body that is not wrapped", () => {
    const limit = tierLimitFrom({ code: "InputExceedsTier", measured: 12, size_limit: 10, unit: "files" });
    expect(limit?.measured).toBe(12);
    expect(limit?.size_limit).toBe(10);
    expect(limit?.upgrade_tier).toBeNull();
  });

  it("does not mistake another refusal for a tier limit", () => {
    expect(tierLimitFrom({ detail: { code: "LICENSE_REQUIRED", message: "no licence" } })).toBeNull();
    expect(tierLimitFrom({ detail: "a sentence" })).toBeNull();
    expect(tierLimitFrom(null)).toBeNull();
    expect(tierLimitFrom(undefined)).toBeNull();
  });

  it("keeps a named upgrade tier and drops a missing one", () => {
    expect(tierLimitFrom({ code: "InputExceedsTier", upgrade_tier: 3 })?.upgrade_tier).toBe(3);
    expect(tierLimitFrom({ code: "InputExceedsTier", upgrade_tier: null })?.upgrade_tier).toBeNull();
  });
});
