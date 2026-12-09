import { describe, expect, it } from "vitest";
import { createSseParser, openRoomStream } from "@/lib/sse";

type Event = { id?: string; event: string; data: unknown };

describe("createSseParser", () => {
  it("keeps the id and the event name, and joins multi-line data", () => {
    const got: Event[] = [];
    const p = createSseParser((e) => got.push(e));
    p.push('id: 7\nevent: snapshot\ndata: {"revision":\ndata: 7}\n\n');
    expect(got).toEqual([{ id: "7", event: "snapshot", data: { revision: 7 } }]);
  });

  it("defaults the event name to message, per the WHATWG grammar", () => {
    const got: Event[] = [];
    const p = createSseParser((e) => got.push(e));
    p.push('data: {"delta":"hi"}\n\n');
    expect(got).toEqual([{ event: "message", data: { delta: "hi" } }]);
  });

  it("does not carry an id forward across frames when the frame has none", () => {
    const got: Event[] = [];
    const p = createSseParser((e) => got.push(e));
    p.push("id: 5\ndata: {}\n\nevent: done\ndata: {}\n\n");
    expect(got.map((e) => e.id)).toEqual(["5", undefined]);
    expect(got[1].event).toBe("done");
  });

  it("survives an event split across chunks, mid-line and mid-frame", () => {
    const got: Event[] = [];
    const p = createSseParser((e) => got.push(e));
    p.push("id: 1\nev");
    p.push("ent: step\ndata: {\"ord");
    p.push("er\":3}\n\n");
    expect(got).toEqual([{ id: "1", event: "step", data: { order: 3 } }]);
  });

  it("skips a comment line (the keeper) without emitting anything", () => {
    const got: Event[] = [];
    const p = createSseParser((e) => got.push(e));
    p.push(": keep-alive\n\ndata: {\"ok\":true}\n\n");
    expect(got).toEqual([{ event: "message", data: { ok: true } }]);
  });

  it("skips one bad event and keeps reading the next", () => {
    const got: Event[] = [];
    const p = createSseParser((e) => got.push(e));
    p.push("data: not json\n\ndata: {\"ok\":1}\n\n");
    expect(got).toEqual([{ event: "message", data: { ok: 1 } }]);
  });
});

describe("openRoomStream", () => {
  const body = (frames: string) => new ReadableStream<Uint8Array>({
    start(c) { c.enqueue(new TextEncoder().encode(frames)); c.close(); },
  });

  it("resumes from Last-Event-ID and keeps the newest id as its cursor", async () => {
    const seen: string[] = [];
    const asks: Array<Record<string, string>> = [];
    const fetchImpl = (async (_url: string, init: RequestInit) => {
      asks.push(init.headers as Record<string, string>);
      const cursor = (init.headers as Record<string, string>)["Last-Event-ID"];
      return new Response(
        cursor
          ? body("id: 7\nevent: revision_updated\ndata: {}\n\nid: 8\nevent: done\ndata: {}\n\n")
          : body("id: 5\nevent: snapshot\ndata: {}\n\n"),
        { status: 200 });
    }) as unknown as typeof fetch;
    const real = globalThis.fetch;
    globalThis.fetch = fetchImpl;
    try {
      await openRoomStream("room-1", "tok", {
        onEvent: (e) => seen.push(`${e.id}:${e.event}`),
        signal: new AbortController().signal,
        base: "http://api.test", wait: async () => {},
      });
    } finally {
      globalThis.fetch = real;
    }
    expect(seen).toEqual(["5:snapshot", "7:revision_updated", "8:done"]);
    expect(asks[0]["Last-Event-ID"]).toBeUndefined();
    expect(asks[1]["Last-Event-ID"]).toBe("5");
    expect(asks[0].authorization).toBe("Bearer tok");
  });

  it("does not reconnect after the producer says done", async () => {
    let calls = 0;
    const fetchImpl = (async () => { calls += 1; return new Response(body("id: 1\nevent: done\ndata: {}\n\n"), { status: 200 }); }) as unknown as typeof fetch;
    const real = globalThis.fetch;
    globalThis.fetch = fetchImpl;
    try {
      await openRoomStream("room-1", "tok", { onEvent: () => {}, signal: new AbortController().signal, base: "http://api.test", wait: async () => {} });
    } finally {
      globalThis.fetch = real;
    }
    expect(calls).toBe(1);
  });

  it("gives up after five drops, so the caller can fall back to polling", async () => {
    let calls = 0;
    const fetchImpl = (async () => { calls += 1; throw new TypeError("network down"); }) as unknown as typeof fetch;
    const real = globalThis.fetch;
    globalThis.fetch = fetchImpl;
    try {
      await expect(openRoomStream("room-1", "tok", {
        onEvent: () => {}, signal: new AbortController().signal, base: "http://api.test", wait: async () => {},
      })).rejects.toThrow();
    } finally {
      globalThis.fetch = real;
    }
    expect(calls).toBe(6);          // the first try and five retries, then the caller decides
  });

  it("stops at once on a refusal a retry cannot heal", async () => {
    let calls = 0;
    const fetchImpl = (async () => { calls += 1; return new Response("{}", { status: 404 }); }) as unknown as typeof fetch;
    const real = globalThis.fetch;
    globalThis.fetch = fetchImpl;
    try {
      await expect(openRoomStream("room-1", "tok", {
        onEvent: () => {}, signal: new AbortController().signal, base: "http://api.test", wait: async () => {},
      })).rejects.toThrow(/404/);
    } finally {
      globalThis.fetch = real;
    }
    expect(calls).toBe(1);
  });
});

