/**
 * The rooms API on the hosted server (backend/app/mcp_server/room_routes.py; tables in db/157_rooms.sql): rooms and chats that
 * follow you across devices. Calls carry your website-session token as a Bearer, to the hosted MCP origin only, no cookies.
 * Rooms are OPEN rooms: keà¤³'s server can read them (that is what lets connectors such as Claude and ChatGPT join), so they are
 * not end-to-end encrypted, and the room says so.
 */
import { MCP_ORIGIN } from "@/lib/connector";
import { readSseFrames } from "@/lib/sse";

export interface ServerRoom {
  id: string; title: string; mode: "open" | "private"; role: "owner" | "admin" | "member"; created_at: string; last_seq: number;
  /** The human title, when the room has one (a Way's room does). `title` is a slug by DB constraint, so it cannot
   *  carry spaces; this is what a person should read. */
  display_name?: string | null;
  /** What kind of room it is: "execution" runs a Way (it opens on the step-by-step page), "chat" is conversation. */
  kind?: "chat" | "execution";
  /** The Way this room runs, when it runs one -- the same `way_submission_id` `kind` is derived from, so the rail can
   *  list related Ways without the URL carrying `?way=`. */
  way_id?: string | null;
  /** Who built the Way this room runs (slice02spec §3.8 #4). Only a member of the room ever receives it. */
  creator?: { sub: string; name?: string | null; username?: string | null;
    badge?: "reviewed" | "ai_reviewed" | null } | null;
  last_read_seq?: number; unread?: number; members?: number;
  last?: { handle: string; kind: "person" | "agent"; preview: string; at: string } | null;
}
export type EventKind = "msg" | "edit" | "delete" | "react" | "system" | "task" | "task_update" | "note";
export interface ServerEvent {
  id: string; room_id: string; seq: number; kind: EventKind;
  sender: { kind: "person" | "agent"; handle: string; sub: string; name: string | null; me: boolean };
  body: string; target: string | null; reply_to: string | null; lamport: number; mentions: string[]; depth: number; device_id: string | null; created_at: string;
}
export interface EventIn {
  id: string; kind: EventKind; body: string; sender_kind: "person" | "agent"; sender_handle?: string; lamport?: number; depth?: number;
  device_id?: string; target?: string; reply_to?: string;
}
export interface AppendResult { accepted: Array<{ id: string; seq: number; duplicate?: boolean }>; rejected: Array<{ id: string | null; reason: string; retry: boolean }> }
export interface EventsPage { events: ServerEvent[]; next: number; more: boolean; last_seq: number }
export interface RoomMember { kind: "person" | "agent"; sub: string | null; agent_id: string | null; name: string | null; username?: string; role: "owner" | "admin" | "member"; added_at: string; me: boolean }
export interface RoomInvite { id: string; code: string; expires_at: string; max_uses: number }

export class RoomsApiError extends Error {
  constructor(message: string, readonly status?: number) { super(message); this.name = "RoomsApiError"; }
  /** The server could not be reached (as opposed to it answering with a refusal). */
  get offline() { return this.status === undefined; }
}

export interface RoomsDeps { token(): Promise<string | null>; origin?: string; fetchImpl?: typeof fetch }

export function roomsApi(deps: RoomsDeps) {
  const base = (deps.origin ?? MCP_ORIGIN).replace(/\/+$/, "");
  const doFetch = deps.fetchImpl ?? fetch;

  async function call<T>(method: string, path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
    const token = await deps.token();
    if (!token) throw new RoomsApiError("Sign in again to sync your rooms.", 401);
    let res: Response;
    try {
      res = await doFetch(`${base}/v1/rooms${path}`, {
        method, signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        headers: { authorization: `Bearer ${token}`, ...(body !== undefined ? { "content-type": "application/json" } : {}) },
        ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
      });
    } catch (err) {
      if ((err as { name?: string })?.name === "AbortError") throw err;
      throw new RoomsApiError("Couldn't reach the keà¤³ server.");
    }
    let json: unknown = null;
    try { json = await res.json(); } catch { /* no body */ }
    if (!res.ok) {
      const msg = (json as { error?: unknown } | null)?.error;
      throw new RoomsApiError(typeof msg === "string" && msg ? msg : `The server answered ${res.status}.`, res.status);
    }
    return json as T;
  }
  const e = encodeURIComponent;

  return {
    rooms: async () => (await call<{ rooms: ServerRoom[] }>("GET", "")).rooms,
    createRoom: (title: string, id?: string) => call<ServerRoom>("POST", "", { title, ...(id ? { id } : {}) }),
    renameRoom: (id: string, title: string) => call<ServerRoom>("PATCH", `/${e(id)}`, { title }),
    /** Name the run (`rooms.display_name`), leaving the unique `#slug` title alone. Any member may; `null` clears it. */
    setRoomName: (id: string, displayName: string | null) =>
      call<ServerRoom>("PATCH", `/${e(id)}`, { display_name: displayName }),
    deleteRoom: (id: string) => call<{ deleted: string; events_removed: number }>("DELETE", `/${e(id)}`),
    members: async (id: string) => (await call<{ members: RoomMember[] }>("GET", `/${e(id)}/members`)).members,
    setMemberRole: (id: string, sub: string, role: "admin" | "member") => call<{ sub: string; role: string }>("PATCH", `/${e(id)}/members/${e(sub)}`, { role }),
    removeMember: (id: string, sub: string) => call<{ removed: string }>("DELETE", `/${e(id)}/members/${e(sub)}`),
    createInvite: (id: string, days = 7, maxUses = 20) => call<RoomInvite>("POST", `/${e(id)}/invites`, { days, max_uses: maxUses }),
    revokeInvite: (id: string, inviteId: string) => call<{ revoked: string }>("DELETE", `/${e(id)}/invites/${e(inviteId)}`),
    join: (code: string) => call<{ room_id: string; title: string; already_member: boolean }>("POST", "/join", { code }),
    events: (id: string, after = 0, limit = 200, signal?: AbortSignal) => call<EventsPage>("GET", `/${e(id)}/events?after=${after}&limit=${limit}`, undefined, signal),
    append: (id: string, events: EventIn[]) => call<AppendResult>("POST", `/${e(id)}/events`, { events }),
    /** The live stream of one room (Server-Sent Events over fetch): `onEvent` fires for every frame, `onOpen` once connected. Resolves when the
     *  stream ends (about every 50 s) or is aborted; the caller reconnects with the cursor. */
    watch: async (id: string, after: number, onEvent: () => void, signal: AbortSignal, onOpen: () => void) => {
      const token = await deps.token();
      if (!token) throw new RoomsApiError("Sign in again to sync your rooms.", 401);
      const res = await doFetch(`${base}/v1/rooms/${e(id)}/stream?after=${after}`, {
        method: "GET", signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        headers: { authorization: `Bearer ${token}`, accept: "text/event-stream" },
      });
      if (!res.ok || !res.body) throw new RoomsApiError(`The server answered ${res.status}.`, res.status);
      onOpen();
      await readSseFrames(res.body, (frame) => {
        // Room-chat frames are `data: <payload>` from `/stream`; the frame's kind is a second signal, not the only one.
        const ev = frame.data as { error?: unknown } | null;
        if (ev?.error === undefined) onEvent();
      });
    },
    markRead: (id: string, seq: number) => call<{ last_read_seq: number }>("PUT", `/${e(id)}/read`, { seq }),
    /** Ask the built-in room agent (@kell) to answer in this room. The server posts the answer as a room event, so it
     *  arrives through sync like any other message; nothing is posted when it cannot answer. */
    /** A thumbs up (1), down (-1) or neither (0) on one of the agent's answers: it moves the tools that answer used in the ranking. */
    vote: (id: string, event: string, vote: -1 | 0 | 1) => call<{ recorded: boolean; vote?: number }>("POST", `/${e(id)}/agent/vote`, { event, vote }),
    agent: (id: string, text: string) => call<{ posted: boolean; text: string; tools: string[]; event: { id: string; seq: number } | null; consent?: string[]; sign_in?: string[] }>("POST", `/${e(id)}/agent`, { text }),
    /** Which Ways fit this message (the Goal catalog, the same answer as the desktop picker). An empty list means the
     *  message goes to the agent as before; a Way means the chat shows the cards and the agent waits for a pick.
     *  `desktop`: the message is for one of the person's desktop sessions, so it goes straight to @kell, which hands it over. */
    route: (id: string, text: string) =>
      call<{ goal: { id: string; name: string } | null; ways: WayChoice[]; goals?: GoalChoice[]; desktop?: boolean }>("POST", `/${e(id)}/route`, { text }),
    /** Run the Way the person picked, headless, and post its result into the room. `onEvent` hears each step start and
     *  end (`step`), the run ending (`run`), the result being posted (`posted`) and a failure (`error`). */
    runWay: async (
      id: string, wayId: string, text: string,
      onEvent: (ev: WayRunEvent) => void, signal?: AbortSignal,
      steps?: Array<{ order: number; title?: string; note?: string }>,
    ): Promise<{ posted: boolean; text: string; event: { id: string; seq: number } | null; view: WayRunView | null }> => {
      const token = await deps.token();
      if (!token) throw new RoomsApiError("Sign in again to sync your rooms.", 401);
      let res: Response;
      try {
        res = await doFetch(`${base}/v1/rooms/${e(id)}/way`, {
          method: "POST", signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
          headers: { authorization: `Bearer ${token}`, "content-type": "application/json", accept: "text/event-stream" },
          body: JSON.stringify({ way_id: wayId, text, ...(steps && steps.length ? { steps } : {}) }),
        });
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") throw err;
        throw new RoomsApiError("Couldn't reach the keà¤³ server.");
      }
      if (!res.ok || !res.body) {
        let json: unknown = null;
        try { json = await res.json(); } catch { /* no body */ }
        const msg = (json as { error?: unknown } | null)?.error;
        throw new RoomsApiError(typeof msg === "string" && msg ? msg : `The server answered ${res.status}.`, res.status);
      }
      let final: { posted: boolean; text: string; event: { id: string; seq: number } | null; view: WayRunView | null } | null = null;
      let failure: RoomsApiError | null = null;
      await readSseFrames(res.body, (event) => {
        const o = event.data as Record<string, unknown>;
        const kind = String(o.event ?? "");
        if (kind === "step") {
          onEvent({ type: "step", status: String(o.status ?? "running"), order: Number(o.order ?? 0), of: Number(o.of ?? 0),
                    title: String(o.title ?? ""), output: typeof o.output === "string" ? o.output : undefined,
                    error: typeof o.error === "string" ? o.error : undefined });
        } else if (kind === "done") {
          onEvent({ type: "run", status: String(o.status ?? ""), view: o as unknown as WayRunView });
        } else if (kind === "posted") {
          final = { posted: Boolean(o.event_row), text: String(o.text ?? ""),
                    event: (o.event_row as { id: string; seq: number } | null) ?? null,
                    view: (o.view as WayRunView | null) ?? null };
        } else if (kind === "error" && typeof o.error === "string" && o.error) {
          failure = new RoomsApiError(o.error);
        }
      });
      if (failure) throw failure;
      if (!final) throw new RoomsApiError("The run ended before its result was posted.");
      return final;
    },
    /** The person finished the human step a Way run waits on: report it (with what they did) and continue the run. */
    reportWay: async (id: string, runId: string, note: string): Promise<{ view: WayRunView | null; text: string }> => {
      const token = await deps.token();
      if (!token) throw new RoomsApiError("Sign in again to sync your rooms.", 401);
      const res = await doFetch(`${base}/v1/rooms/${e(id)}/way/report`, {
        method: "POST", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
        body: JSON.stringify({ run_id: runId, note }),
      });
      const j = (await res.json().catch(() => ({}))) as { view?: WayRunView | null; text?: string; error?: { message?: string } | string };
      if (!res.ok) {
        const msg = typeof j.error === "string" ? j.error : j.error?.message;
        throw new RoomsApiError(msg || `The server answered ${res.status}.`, res.status);
      }
      return { view: j.view ?? null, text: String(j.text || "") };
    },
    /** A fresh sign-in link for one tool (links last 10 minutes). {link} to open, or {signedIn: true} when no sign-in is needed any more. */
    toolSignIn: async (server: string): Promise<{ link?: string; signedIn?: boolean }> => {
      const token = await deps.token();
      if (!token) throw new RoomsApiError("Sign in again to sync your rooms.", 401);
      const res = await doFetch(`${base}/v1/tools/signin`, {
        method: "POST", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: JSON.stringify({ server }),
      });
      const j = (await res.json().catch(() => ({}))) as { link?: string; signed_in?: boolean; error?: { message?: string } };
      if (!res.ok) throw new RoomsApiError(j.error?.message || "Couldn't make a new sign-in link.", res.status);
      return { link: j.link, signedIn: j.signed_in === true };
    },
    /** Whether one tool's sign-in or consent has actually finished (a token sealed, or a grant recorded), without starting a new one.
     *  A closed window is not proof: the page asks this before ticking a tool. The link says which kind it was. */
    toolSignInStatus: async (server: string, link?: string): Promise<{ signedIn: boolean }> => {
      const token = await deps.token();
      if (!token) throw new RoomsApiError("Sign in again to sync your rooms.", 401);
      const res = await doFetch(`${base}/v1/tools/signin/status`, {
        method: "POST", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
        headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: JSON.stringify({ server, link }),
      });
      const j = (await res.json().catch(() => ({}))) as { signed_in?: boolean; error?: { message?: string } };
      if (!res.ok) throw new RoomsApiError(j.error?.message || "Couldn't check the sign-in.", res.status);
      return { signedIn: j.signed_in === true };
    },
    /** The Stop button, said to the server: cancels this person's running answers in the room (one agent when named). Closing the connection alone does
     *  not stop an answer, because a closed tab must not lose a reply that is already paid for. Never throws: the page has already stopped listening. */
    stopAgent: async (id: string, agentName?: string): Promise<void> => {
      try {
        const token = await deps.token();
        if (!token) return;
        await doFetch(`${base}/v1/rooms/${e(id)}/agent/stop`, {
          method: "POST", cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer", keepalive: true,
          headers: { authorization: `Bearer ${token}`, "content-type": "application/json" },
          body: JSON.stringify(agentName && agentName !== "@kell" ? { agent: agentName.replace(/^@/, "") } : {}),
        });
      } catch { /* the stop is best effort */ }
    },
    /** The same, streamed: onDelta gets the answer as it is written; resolves once it has been posted into the room. */
    agentStream: async (id: string, text: string, onDelta: (delta: string) => void, signal?: AbortSignal, agentName?: string, instructions?: string, ephemeral?: { history: Array<{ role: "user" | "assistant"; content: string }> }, canvas?: { title: string; kind: string; text: string; selection?: string } | null, onSignIn?: (tool: ToolSignIn) => void) => {
      const token = await deps.token();
      if (!token) throw new RoomsApiError("Sign in again to sync your rooms.", 401);
      let res: Response;
      try {
        res = await doFetch(ephemeral ? `${base}/v1/agent/ephemeral` : `${base}/v1/rooms/${e(id)}/agent`, {
          method: "POST", signal, cache: "no-store", credentials: "omit", referrerPolicy: "no-referrer",
          headers: { authorization: `Bearer ${token}`, "content-type": "application/json", accept: "text/event-stream" },
          body: JSON.stringify({ text, ...(agentName && agentName !== "@kell" ? { agent: agentName.replace(/^@/, "") } : {}), ...(instructions ? { instructions } : {}), ...(ephemeral ? { history: ephemeral.history } : {}), ...(canvas && !ephemeral ? { canvas } : {}), tz: localZone() }),
        });
      } catch (err) {
        if ((err as { name?: string })?.name === "AbortError") throw err;
        throw new RoomsApiError("Couldn't reach the keà¤³ server.");
      }
      if (!res.ok || !res.body) {
        let json: unknown = null;
        try { json = await res.json(); } catch { /* no body */ }
        const msg = (json as { error?: unknown } | null)?.error;
        throw new RoomsApiError(typeof msg === "string" && msg ? msg : `The server answered ${res.status}.`, res.status);
      }
      let final: { posted: boolean; text: string; tools: string[]; event: { id: string; seq: number } | null; consent: string[]; sign_in: string[]; sign_in_tools: ToolSignIn[]; memory: { used: string[]; remembered: string[] } } | null = null;
      let failure: RoomsApiError | null = null;
      await readSseFrames(res.body, (event) => {
        const o = event.data as { delta?: unknown; done?: unknown; error?: unknown; text?: unknown; tools?: unknown; event?: unknown; consent?: unknown; sign_in?: unknown; sign_in_tool?: unknown; sign_in_tools?: unknown; memory?: unknown };
        if (typeof o.error === "string" && o.error) failure = new RoomsApiError(o.error);
        if (typeof o.delta === "string" && o.delta) onDelta(o.delta);
        const asked = toSignIn(o.sign_in_tool);       // a tool asked for the person's sign-in: its button shows now, mid-answer
        if (asked) onSignIn?.(asked);
        if (o.done === true) {
          final = { posted: Boolean(o.event), text: String(o.text ?? ""), tools: Array.isArray(o.tools) ? o.tools.map(String) : [],
                    event: (o.event as { id: string; seq: number } | null) ?? null,
                    consent: Array.isArray(o.consent) ? o.consent.map(String) : [],
                    sign_in: Array.isArray(o.sign_in) ? o.sign_in.map(String) : [],
                    sign_in_tools: Array.isArray(o.sign_in_tools) ? o.sign_in_tools.flatMap((t) => { const v = toSignIn(t); return v ? [v] : []; }) : [],
                    memory: { used: Array.isArray((o.memory as { used?: unknown } | undefined)?.used) ? ((o.memory as { used: unknown[] }).used).map(String) : [], remembered: Array.isArray((o.memory as { remembered?: unknown } | undefined)?.remembered) ? ((o.memory as { remembered: unknown[] }).remembered).map(String) : [] } };
        }
      });
      if (failure) throw failure;
      const done = final as { posted: boolean; text: string; tools: string[]; event: { id: string; seq: number } | null; consent: string[]; sign_in: string[]; sign_in_tools: ToolSignIn[]; memory: { used: string[]; remembered: string[] } } | null;
      if (done === null) throw new RoomsApiError("The answer ended before it was posted.");
      return done;
    },
  };
}
export type RoomsApi = ReturnType<typeof roomsApi>;

/** A tool that needs the person's own sign-in before it runs: its registry name, the sign-in link (shown to them only),
 *  and the card details the person needs to choose (title, one-line description, how often it has been used, an icon). */
export type ToolSignIn = {
  server: string; link: string; title?: string; description?: string; uses?: number; icon?: string
};

/** A Goal the search matched, even when it has no written Way: the room shows the result before the agent runs. */
export type GoalChoice = { id: string; name: string; score?: number; hasWay?: boolean };

/** One Way the router offered for a room message (the same shape as the desktop's picker cards). */
export type WayChoice = {
  id: string; name: string; approval: string; review?: string; why?: string; tool?: string; icon?: string;
  goal?: { id: string; name: string };
  steps: Array<{ order: number; title: string; kind?: string }>;
};

/** A Way run as the executor reports it (app/execution/way_runs.py's `view`). */
export type WayRunView = {
  run_id?: string; status?: string; step?: number; of?: number; error?: string | null; result?: string;
  steps?: Array<{ n: number; title: string; by?: string }>;
  waiting_on?: { order?: number; title?: string; description?: string } | null;
};

/** A progress frame from `runWay`. */
export type WayRunEvent =
  | { type: "step"; status: string; order: number; of: number; title: string; output?: string; error?: string }
  | { type: "run"; status: string; view: WayRunView };

function toSignIn(v: unknown): ToolSignIn | null {
  const o = v as { server?: unknown; link?: unknown; title?: unknown; description?: unknown; uses?: unknown; icon?: unknown } | null;
  if (!o || typeof o.link !== "string" || !/^https?:\/\//.test(o.link)) return null;
  return {
    server: typeof o.server === "string" ? o.server : "", link: o.link,
    ...(typeof o.title === "string" && o.title ? { title: o.title } : {}),
    ...(typeof o.description === "string" && o.description ? { description: o.description } : {}),
    ...(typeof o.uses === "number" ? { uses: o.uses } : {}),
    ...(typeof o.icon === "string" && /^https?:\/\//.test(o.icon) ? { icon: o.icon } : {}),
  };
}

/** A registry name as people say it: "io.github.scite/scite-mcp" -> "Scite". */
export function toolLabel(server: string): string {
  const last = (server.split("/").pop() ?? "").replace(/^mcp[-_.]|[-_.](mcp|server|mcp[-_.]server)$/gi, "");
  const words = last.split(/[-_.]+/).filter(Boolean);
  return words.length ? words.map((w) => w[0].toUpperCase() + w.slice(1)).join(" ") : "This tool";
}

/** This device's time zone name (Asia/Kolkata), so the agent can be told today's date where the person is. */
function localZone(): string {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch { return ""; }
}
