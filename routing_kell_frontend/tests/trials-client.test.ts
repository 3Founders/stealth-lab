// The trial client: what it sends, and how it reads a stale edit.
//
// The important behaviour here is the 409. A conflict is not an error the editor may swallow: the
// kernel answers with the revision the run has moved to, and the person needs that number to merge
// rather than retype. If this test ever returns `kind: "error"` for a 409, the editor will silently
// drop what someone typed.
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import { createTrial, editField, importGithub, answerStep, isFileInput, preflight, runTrial } from "@/lib/trials";

const calls: { url: string; init: RequestInit }[] = [];

function respond(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
  } as unknown as Response;
}

beforeEach(() => {
  calls.length = 0;
  vi.stubGlobal("fetch", async (url: string, init: RequestInit = {}) => {
    calls.push({ url: String(url), init });
    const path = String(url);
    if (path.includes("/canvas/fields")) {
      const body = JSON.parse(String(init.body || "{}"));
      // The second call is the stale one.
      if (body.edits?.[0]?.key === "stale") return respond(409, { error: "stale edit", revision: 7 });
      return respond(200, { revision: 4, status: "VERIFIED", fields: {}, steps: [], suspended: [] });
    }
    if (path.includes("/human-callback")) return respond(200, { resumed: "1" });
    if (path.includes("/trials/") && path.endsWith("/run")) return respond(200, { way_run_id: "run-1" });
    if (path.includes("/import/github")) return respond(201, { room_id: "room-1", spdx: "MIT" });
    if (path.endsWith("/preflight")) return respond(200, {
      inputs: [{ key: "note", type_name: "text", sensitivity: "INTERNAL", required: true, first_read_by: "1" }],
      steps: [], implements: null,
    });
    if (path.endsWith("/v1/trials")) return respond(200, { room_id: "room-9", room_url: "/trial/room-9", title: "#trial-x" });
    return respond(404, { detail: "not found" });
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the trial client", () => {
  it("sends an edit against the revision it was made on", async () => {
    const result = await editField("room-1", "approved", true, 3);
    expect(result.kind).toBe("ok");
    const call = calls[0];
    expect(call.init.method).toBe("PATCH");
    const body = JSON.parse(String(call.init.body));
    expect(body.base_revision).toBe(3);
    expect(body.edits[0]).toMatchObject({ key: "approved", value: true, base_revision: 3 });
    expect(call.init.headers).toMatchObject({ authorization: "Bearer test-token" });
  });

  it("returns a conflict with the revision the run moved to, not an error", async () => {
    const result = await editField("room-1", "stale", 1, 3);
    expect(result.kind).toBe("conflict");
    if (result.kind === "conflict") {
      expect(result.revision).toBe(7);
    }
  });

  it("answers a suspended step with its callback id", async () => {
    const result = await answerStep("room-1", "1", "callback-abc", { reviewed: true });
    expect(result.kind).toBe("ok");
    const body = JSON.parse(String(calls[0].init.body));
    expect(body.callback_id).toBe("callback-abc");
    expect(body.payload).toEqual({ reviewed: true });
    expect(calls[0].url).toContain("/canvas/steps/1/human-callback");
  });

  it("runs a trial by asking the product, not the kernel", async () => {
    const result = await runTrial("room-1");
    expect(result.kind).toBe("ok");
    expect(calls[0].url).toContain("/v1/trials/room-1/run");
    expect(calls[0].url).not.toContain("/api/rooms");
  });

  it("imports with the mode it was given", async () => {
    const result = await importGithub("https://github.com/o/r", "publish_way", "daytona");
    expect(result.kind).toBe("ok");
    const body = JSON.parse(String(calls[0].init.body));
    expect(body).toMatchObject({
      url: "https://github.com/o/r",
      mode: "publish_way",
      preferred_sandbox: "daytona",
    });
  });
});

describe("inputs before a run", () => {
  it("asks the kernel what the document declares instead of parsing it here", async () => {
    const result = await preflight("room-1");
    expect(result.kind).toBe("ok");
    if (result.kind === "ok") {
      expect(result.data.inputs[0]).toMatchObject({ key: "note", required: true, first_read_by: "1" });
    }
    expect(calls[0].url).toContain("/v1/trials/room-1/preflight");
  });

  it("sends the collected values with the run", async () => {
    await runTrial("room-1", { note: "hello", contract: "bb://sha256/" + "a".repeat(64) });
    const body = JSON.parse(String(calls[0].init.body));
    expect(body.inputs).toEqual({ note: "hello", contract: "bb://sha256/" + "a".repeat(64) });
  });

  it("opens a trial from a pasted document", async () => {
    const result = await createTrial("---\nhtn_type: procedure\n---\n# P\n");
    expect(result.kind).toBe("ok");
    expect(JSON.parse(String(calls[0].init.body)).procedure_md).toContain("htn_type: procedure");
  });

  it("treats a declared file type as a file field", () => {
    const base = { key: "x", sensitivity: "INTERNAL", required: true, first_read_by: "1" };
    expect(isFileInput({ ...base, key: "contract", type_name: "pdf" })).toBe(true);
    expect(isFileInput({ ...base, key: "source_file", type_name: "string" })).toBe(true);
    expect(isFileInput({ ...base, key: "note", type_name: "text" })).toBe(false);
  });
});