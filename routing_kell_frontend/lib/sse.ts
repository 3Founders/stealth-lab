// Parses a `text/event-stream` body that arrives in arbitrary chunks, and reconnects a room's stream from where it
// stopped. The helper writes `id: <n>\nevent: <kind>\ndata: <json>\n\n` per event (htn-server's `/events` routes).
// EventSource cannot be used: /chat is a POST with a token header, and every stream here authenticates with a bearer.
//
// `id` is the resume token (WHATWG HTML, Server-sent events): a reconnect sends it back as `Last-Event-ID` and the
// producer replays what came after it. `event` names the kind, and defaults to `message` when a frame has none.
import { MCP_ORIGIN } from "@/lib/connector";

export interface SseEvent {
  /** The resume token this frame carries, when the producer sent one. */
  id?: string;
  /** The frame's `event:`, or `message` per the WHATWG grammar. */
  event: string;
  data: unknown;
}

export interface SseParser {
  /** Feed the next decoded chunk. Calls onEvent once per complete JSON event. */
  push(chunk: string): void;
  /** Flush what is left when the stream ends. */
  end(): void;
}

export function createSseParser(onEvent: (event: SseEvent) => void): SseParser {
  let buf = "";
  const dispatch = (block: string) => {
    let id: string | undefined;
    let name = "";
    const data: string[] = [];
    for (const line of block.split(/\r?\n/)) {
      if (!line || line.startsWith(":")) continue;          // blank, or a `: keep-alive` comment
      const at = line.indexOf(":");
      const field = at < 0 ? line : line.slice(0, at);
      // One optional space after the colon is part of the grammar, not the value.
      const value = at < 0 ? "" : line.slice(at + 1).replace(/^ /, "");
      if (field === "id") id = value;
      else if (field === "event") name = value;
      else if (field === "data") data.push(value);
    }
    if (!data.length) return;
    try {
      onEvent({ ...(id !== undefined ? { id } : {}), event: name || "message", data: JSON.parse(data.join("\n")) });
    } catch {
      // A frame that is not JSON is skipped: one bad event must not end the stream.
    }
  };
  return {
    push(chunk) {
      buf += chunk;
      let i: number;
      while ((i = buf.search(/\r?\n\r?\n/)) >= 0) {
        const block = buf.slice(0, i);
        buf = buf.slice(i).replace(/^\r?\n\r?\n/, "");
        dispatch(block);
      }
    },
    end() {
      if (buf.trim()) dispatch(buf);
      buf = "";
    },
  };
}

/** Reads a fetch body to the end, calling onEvent with each event's `data` (the model APIs' `data: {json}` streams). */
export async function readSse(body: ReadableStream<Uint8Array>, onEvent: (data: unknown) => void): Promise<void> {
  return drain(body, (frame) => onEvent(frame.data));
}

/** Reads a fetch body to the end, calling onEvent with the whole frame — `id`, `event` and `data`. A room stream needs
 *  the `id`: it is the resume token a reconnect sends back as `Last-Event-ID` (docs/blinkit/slice02spec.md §3.4). */
export async function readSseFrames(body: ReadableStream<Uint8Array>, onEvent: (frame: SseEvent) => void): Promise<void> {
  return drain(body, onEvent);
}

async function drain(body: ReadableStream<Uint8Array>, emit: (frame: SseEvent) => void): Promise<void> {
  const reader = body.getReader();
  const dec = new TextDecoder();
  const parser = createSseParser(emit);
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      parser.push(dec.decode(value, { stream: true }));
    }
    parser.push(dec.decode());
    parser.end();
  } finally {
    reader.releaseLock();
  }
}

/** The reconnect ladder for a stream that dropped without saying it was done: 0.5 s, 1 s, 2 s, 4 s … capped at 15 s. */
export function backoffMs(attempt: number): number {
  return Math.min(15_000, 500 * 2 ** Math.max(0, attempt));
}

export interface RoomStreamOptions {
  /** Resume from this event (`Last-Event-ID`). Omit for a fresh subscription, which gets a snapshot first. */
  lastEventId?: string;
  onEvent: (e: SseEvent) => void;
  /** Aborting stops the reader and stops reconnecting. */
  signal: AbortSignal;
  /** How often to try again before giving up (the caller falls back to polling). */
  maxRetries?: number;
  /** Where the API lives. Defaults to the hosted MCP origin. */
  base?: string;
  /** Test seam: the sleep between attempts. */
  wait?: (ms: number) => Promise<void>;
  /** Told the id of every frame, so a snapshot that REPLACES state can also reset the cursor it came with. */
  onId?: (id: string) => void;
}

/**
 * Watch one room's live execution events: `GET /v1/rooms/{id}/events`, resumable by `Last-Event-ID`.
 *
 * Resolves when the producer says `done`, when the caller aborts, or after `maxRetries` consecutive drops — never
 * silently. A caller that gets a rejection here should fall back to polling rather than show an empty room (§7 of
 * docs/blinkit/slice02spec.md: degraded is not broken).
 */
export async function openRoomStream(roomId: string, token: string, opts: RoomStreamOptions): Promise<void> {
  const base = (opts.base ?? MCP_ORIGIN).replace(/\/+$/, "");
  const maxRetries = opts.maxRetries ?? 5;
  const wait = opts.wait ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  let cursor = opts.lastEventId;
  let attempt = 0;
  let done = false;

  while (!opts.signal.aborted && !done && attempt <= maxRetries) {
    let res: Response;
    try {
      res = await fetch(`${base}/v1/rooms/${encodeURIComponent(roomId)}/events`, {
        method: "GET", signal: opts.signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        headers: {
          authorization: `Bearer ${token}`,
          accept: "text/event-stream",
          // The same header the browser's own EventSource sends. Omitted on a fresh subscription, which asks for a
          // snapshot instead of a replay.
          ...(cursor ? { "Last-Event-ID": cursor } : {}),
        },
      });
    } catch (err) {
      if (opts.signal.aborted || (err as { name?: string })?.name === "AbortError") return;
      attempt += 1;
      if (attempt > maxRetries) throw err;
      await sleepAbortable(backoffMs(attempt - 1), opts.signal, wait);
      continue;
    }
    if (!res.ok || !res.body) {
      // A refusal is not a drop: a 401/404 will not heal by reconnecting, and retrying it five times only delays
      // the caller's fallback to polling.
      throw new Error(`the room stream answered ${res.status}`);
    }
    const openedAt = Date.now();
    let frames = 0;
    await readSseFrames(res.body, (e) => {
      frames += 1;
      if (e.id) { cursor = e.id; opts.onId?.(e.id); }
      // Every terminal kind the server can send. The kernel's room worker says `room_verified`/`room_failed`; the
      // runner says `done`. Missing one left the caller reconnecting to a room that had already finished.
      if (e.event === "done" || e.event === "room_verified" || e.event === "room_failed") done = true;
      opts.onEvent(e);
    });
    if (done || opts.signal.aborted) return;
    // A connection is only "healthy" if it delivered something AND lasted. Resetting on every `res.ok` was the
    // 500 ms reconnect storm: a server that closes after each frame looked like a fresh start every time. A close
    // after a real stream still resets; a close before one advances the backoff.
    const healthy = frames > 0 && Date.now() - openedAt >= 2_000;
    attempt = healthy ? 0 : attempt + 1;
    if (attempt > maxRetries) return;
    // Always sleep before reconnecting, and let an abort cut the sleep short: the old code only slept for an empty
    // 200, so a stream that kept closing reconnected immediately, forever.
    await sleepAbortable(backoffMs(Math.max(0, attempt - 1)), opts.signal, wait);
  }
}

/** A backoff sleep the caller can cut short by aborting, so a closed panel does not hold a timer. */
async function sleepAbortable(ms: number, signal: AbortSignal, wait: (ms: number) => Promise<void>): Promise<void> {
  if (signal.aborted) return;
  let onAbort: (() => void) | null = null;
  const aborted = new Promise<void>((resolve) => {
    onAbort = resolve;
    signal.addEventListener("abort", onAbort, { once: true });
  });
  try {
    await Promise.race([wait(ms), aborted]);
  } finally {
    if (onAbort) signal.removeEventListener("abort", onAbort);
  }
}
