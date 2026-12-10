// The room stream's reconnect policy (revision §3A.3): a non-terminal close must advance an exponential backoff,
// and a terminal frame must stop the loop. The old code reset the counter on every successful connect, so a server
// that closed after each frame produced an endless 500 ms reconnect storm.
import { afterEach, describe, expect, it, vi } from "vitest";

import { openRoomStream } from "@/lib/sse";

afterEach(() => vi.unstubAllGlobals());

/** A response whose body is one SSE frame and then closes, like a proxy that ends the stream after a write. */
function oneFrame(event: string, id = "1"): Response {
  const text = `id: ${id}\nevent: ${event}\ndata: {"kind":"${event}","revision":${id}}\n\n`;
  const body = new ReadableStream<Uint8Array>({
    start(controller) {
      controller.enqueue(new TextEncoder().encode(text));
      controller.close();
    },
  });
  return { ok: true, status: 200, body } as unknown as Response;
}

function options(overrides: Partial<Parameters<typeof openRoomStream>[2]> = {}) {
  const waits: number[] = [];
  const events: string[] = [];
  return {
    waits,
    events,
    opts: {
      signal: new AbortController().signal,
      onEvent: (e: { event: string }) => events.push(e.event),
      wait: async (ms: number) => { waits.push(ms); },
      maxRetries: 3,
      ...overrides,
    } as Parameters<typeof openRoomStream>[2],
  };
}

describe("the room stream's reconnect policy", () => {
  it("advances the backoff when the server keeps closing, instead of reconnecting at once", async () => {
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn(async () => { calls += 1; return oneFrame("revision_updated"); }));
    const { waits, opts } = options();

    await openRoomStream("room-1", "token", opts);

    expect(calls).toBeGreaterThan(1);
    // Every close after a sub-two-second stream advances: no zero-delay retry, and the delays grow.
    expect(waits.length).toBeGreaterThan(1);
    expect(waits[0]).toBeGreaterThan(0);
    expect(waits[waits.length - 1]).toBeGreaterThanOrEqual(waits[0]);
  });

  it("stops on a terminal frame instead of reconnecting", async () => {
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn(async () => { calls += 1; return oneFrame("room_verified"); }));
    const { events, opts } = options();

    await openRoomStream("room-1", "token", opts);

    expect(calls).toBe(1);
    expect(events).toContain("room_verified");
  });

  it("does not fetch again once the caller aborts", async () => {
    const controller = new AbortController();
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn(async () => {
      calls += 1;
      controller.abort();
      return oneFrame("revision_updated");
    }));
    const { opts } = options({ signal: controller.signal });

    await openRoomStream("room-1", "token", opts);

    expect(calls).toBe(1);
  });
});
