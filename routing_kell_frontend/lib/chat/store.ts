/**
 * Your room history, kept on this device (local-first, phase 1 of docs/rooms_design.md): every message and every relay task you
 * have seen is written to IndexedDB, so rooms and chats survive a reload, work offline, and belong to you. You can download all
 * of it, import it, or delete it.
 *
 * Each record is encrypted at rest with AES-GCM under a random per-browser DEVICE KEY that is kept as a NON-EXTRACTABLE CryptoKey
 * (same approach as lib/byok/vault.ts). The record's account, room and id are bound as additional authenticated data, so a record
 * cannot be moved to another room or account. Only the room name, a timestamp and the kind are stored in the clear: they are what
 * the index needs.
 *
 * Honest limits: this is per browser profile. It protects history at rest (disk, the devtools Application tab, backups), not
 * against script running on this site's own origin, and it does not follow you to another device: that is the sync phase. Clearing
 * site data deletes it. Transient room notices ("no agent named ...") are not kept. Server-side relay tasks expire after 7 days;
 * your local copy does not.
 */
import type { KvStore } from "@/lib/byok/vault";
import type { EventIn } from "./rooms-api";
import type { RelayTask } from "./relay-client";
import type { GroupMessage } from "./types";

export const HISTORY_DB = "kel-rooms";
export const KEEP_PER_ROOM = 2000;
const DEVICE_KEY = "device-key";

export type HistoryLine = { kind: "msg"; m: GroupMessage };

/** The things you write or keep yourself, stored like messages (encrypted on this device): canvas documents, notes, memories, knowledge files. */
export type DocKind = "canvas" | "note" | "memory" | "knowledge";

/** A message waiting to be sent to the server (kept encrypted until it is accepted, so it survives a reload while offline). */
export interface OutboxItem { id: string; room: string; event: EventIn; at: number }

interface Sealed { v: 1; kind: "msg" | "task" | "meta" | "out" | "doc"; room: string; id: string; t: number; iv: string; cipher: string }

export interface HistoryExport {
  version: 1;
  exportedAt: string;
  rooms: Record<string, { messages: GroupMessage[]; tasks: RelayTask[] }>;
  /** Canvases (and later notes) kept on this device. Absent in older exports. */
  docs?: Array<{ kind: DocKind; id: string; t: number; value: unknown }>;
}

const b64 = (bytes: Uint8Array) => { let s = ""; for (const b of bytes) s += String.fromCharCode(b); return btoa(s); };
const unb64 = (s: string) => Uint8Array.from(atob(s), (c) => c.charCodeAt(0));
const te = new TextEncoder();
const td = new TextDecoder();
const pad = (t: number) => String(Math.max(0, Math.floor(t))).padStart(15, "0");

export class HistoryStore {
  /** Singleflight for this device's id (two first loads must agree, or one device looks like two). */
  private deviceP: Promise<string> | null = null
  private bc: BroadcastChannel | null =
    typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("kel-history") : null

  constructor(private store: KvStore, private subject: string) {
    if (!subject) throw new Error("History belongs to a signed-in account.");
    // Another tab may have trimmed or written records; a cached device id is the only thing we hold.
    this.bc?.addEventListener("message", () => { this.deviceP = null })
  }

  private evKey = (room: string, t: number, id: string) => `ev:${this.subject}:${room}:${pad(t)}:${id}`;
  private evPrefix = (room?: string) => `ev:${this.subject}:${room ?? ""}`;
  private idxKey = (room: string, id: string) => `idx:${this.subject}:${room}:${id}`;
  private metaKey = (name: string) => `meta:${this.subject}:${name}`;
  private outKey = (id: string) => `out:${this.subject}:${id}`;
  private taskKey = (room: string, id: string) => `task:${this.subject}:${room}:${id}`;
  private taskPrefix = (room?: string) => `task:${this.subject}:${room ?? ""}`;
  private docKey = (kind: DocKind, id: string) => `doc:${this.subject}:${kind}:${id}`;

  private keyP: Promise<CryptoKey> | null = null;
  /** True when this device's key had to be made new although records sealed under an old one are still here (the browser cleared it).
   *  Those records can never be opened again; `recoverFromKeyLoss` removes them so the account's rooms download again. */
  keyReplaced = false;
  /** One key per device. Concurrent first uses share one promise: two racing writes must never make two keys, because the later one
   *  would overwrite the first and everything sealed under it could no longer be opened. */
  private deviceKey(): Promise<CryptoKey> {
    if (!this.keyP) {
      this.keyP = (async () => {
        const existing = await this.store.get(DEVICE_KEY);
        if (existing) return existing as CryptoKey;
        const key = await crypto.subtle.generateKey({ name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"]);
        const mine = (await this.store.keys()).some((k) => k.startsWith(`ev:${this.subject}:`) || k.startsWith(`meta:${this.subject}:`));
        if (mine) this.keyReplaced = true;
        const raced = await this.store.get(DEVICE_KEY); // another tab may have made one a moment ago: keep theirs
        if (raced) return raced as CryptoKey;
        await this.store.set(DEVICE_KEY, key);
        return key;
      })().catch((e) => { this.keyP = null; throw e; });
    }
    return this.keyP;
  }

  private aad = (kind: string, room: string, id: string) => te.encode(`${this.subject}|${kind}|${room}|${id}`);

  private async seal(kind: "msg" | "task" | "meta" | "out" | "doc", room: string, id: string, t: number, value: unknown): Promise<Sealed> {
    const iv = crypto.getRandomValues(new Uint8Array(12));
    const cipher = await crypto.subtle.encrypt({ name: "AES-GCM", iv, additionalData: this.aad(kind, room, id) }, await this.deviceKey(), te.encode(JSON.stringify(value)));
    return { v: 1, kind, room, id, t, iv: b64(iv), cipher: b64(new Uint8Array(cipher)) };
  }

  private async open<T>(s: Sealed): Promise<T | null> {
    try {
      const plain = await crypto.subtle.decrypt({ name: "AES-GCM", iv: unb64(s.iv), additionalData: this.aad(s.kind, s.room, s.id) }, await this.deviceKey(), unb64(s.cipher));
      return JSON.parse(td.decode(plain)) as T;
    } catch { return null; } // tampered, moved, or the device key was cleared: skipped, never shown
  }

  /** Keeps a message. Writing the same id again is a no-op. */
  async appendMessage(m: GroupMessage): Promise<void> {
    if ((await this.store.get(this.idxKey(m.roomId, m.id))) !== undefined) return; // the same message arriving again, even with another timestamp
    await this.store.set(this.evKey(m.roomId, m.timestamp, m.id), await this.seal("msg", m.roomId, m.id, m.timestamp, m));
    await this.store.set(this.idxKey(m.roomId, m.id), m.timestamp);
  }

  /** Is this message already saved? */
  async hasMessage(room: string, id: string): Promise<boolean> {
    return (await this.store.get(this.idxKey(room, id))) !== undefined;
  }

  // ---- small encrypted records the sync engine keeps: per-room cursors, this device's id, the send queue
  async getMeta<T>(name: string): Promise<T | null> {
    const s = (await this.store.get(this.metaKey(name))) as Sealed | undefined;
    return s ? this.open<T>(s) : null;
  }

  async setMeta(name: string, value: unknown): Promise<void> {
    await this.store.set(this.metaKey(name), await this.seal("meta", "", name, 0, value));
  }

  /** An id for this browser, so a device can tell its own messages from another device's. Single-flight. */
  async deviceId(): Promise<string> {
    if (!this.deviceP) this.deviceP = this.loadOrCreateDeviceId()
    try {
      return await this.deviceP
    } catch (error) {
      this.deviceP = null
      throw error
    }
  }

  private async loadOrCreateDeviceId(): Promise<string> {
    const have = await this.getMeta<string>("device");
    if (have) return have;
    const id = crypto.randomUUID();
    await this.setMeta("device", id);
    this.bc?.postMessage({ type: "device-created" })   // other tabs adopt this id instead of minting another
    return id;
  }

  async putOutbox(item: OutboxItem): Promise<void> {
    await this.store.set(this.outKey(item.id), await this.seal("out", item.room, item.id, item.at, item));
  }

  async outbox(): Promise<OutboxItem[]> {
    const out: OutboxItem[] = [];
    const p = `out:${this.subject}:`;
    for (const k of (await this.store.keys()).filter((x) => x.startsWith(p))) {
      const s = (await this.store.get(k)) as Sealed | undefined;
      const v = s ? await this.open<OutboxItem>(s) : null;
      if (v) out.push(v);
    }
    return out.sort((a, b) => a.at - b.at);
  }

  /** Ids waiting to be sent, and how many: read from the keys, so no record is decrypted. */
  async outboxIds(): Promise<string[]> {
    const p = `out:${this.subject}:`;
    return (await this.store.keys()).filter((x) => x.startsWith(p)).map((x) => x.slice(p.length));
  }

  async delOutbox(id: string): Promise<void> {
    await this.store.delete(this.outKey(id));
  }

  /** Keeps the latest state of a relay task (replaces the earlier copy). */
  async saveTask(t: RelayTask): Promise<void> {
    await this.store.set(this.taskKey(t.room, t.id), await this.seal("task", t.room, t.id, Date.parse(t.created_at) || 0, t));
  }

  /** The room's saved messages (oldest first) and tasks. Records that fail to decrypt are skipped. */
  async load(room: string): Promise<{ messages: GroupMessage[]; tasks: RelayTask[] }> {
    const messages: GroupMessage[] = [];    const tasks: RelayTask[] = [];
    const evP = `${this.evPrefix(room)}:`;
    const tkP = `${this.taskPrefix(room)}:`;
    for (const k of (await this.store.keys()).sort()) {
      if (k.startsWith(evP)) {
        const s = (await this.store.get(k)) as Sealed | undefined;
        const v = s && s.room === room ? await this.open<GroupMessage>(s) : null;
        if (v) messages.push(v);
      } else if (k.startsWith(tkP)) {
        const s = (await this.store.get(k)) as Sealed | undefined;
        const v = s && s.room === room ? await this.open<RelayTask>(s) : null;
        if (v) tasks.push(v);
      }
    }
    const seen = new Set<string>();
    const unique = messages.filter((m) => (seen.has(m.id) ? false : (seen.add(m.id), true))); // two tabs can store one message twice
    // Bound the room: `trim` existed but nothing called it, so IndexedDB grew forever (S09 3A.3).
    await this.trim(room)
    return { messages: unique.sort((a, b) => a.timestamp - b.timestamp), tasks: tasks.sort((a, b) => a.created_at.localeCompare(b.created_at)) };
  }

  /** Rooms that have anything saved. */
  async rooms(): Promise<string[]> {
    const out = new Set<string>();
    const strip = (k: string, p: string) => k.slice(p.length).split(":")[0];
    for (const k of await this.store.keys()) {
      if (k.startsWith(`ev:${this.subject}:`)) out.add(strip(k, `ev:${this.subject}:`));
      else if (k.startsWith(`task:${this.subject}:`)) out.add(strip(k, `task:${this.subject}:`));
    }
    return [...out].sort();
  }

  /** Drops the oldest messages beyond `keep`, so a long-lived room doesn't grow without bound. */
  async trim(room: string, keep = KEEP_PER_ROOM): Promise<number> {
    const p = `${this.evPrefix(room)}:`;
    const mine = (await this.store.keys()).filter((k) => k.startsWith(p)).sort();
    const drop = mine.slice(0, Math.max(0, mine.length - keep));
    for (const k of drop) {
      await this.store.delete(k);
      await this.store.delete(this.idxKey(room, k.slice(k.lastIndexOf(":") + 1)));
    }
    return drop.length;
  }

  async clearRoom(room: string): Promise<void> {
    for (const k of await this.store.keys()) {
      if (k.startsWith(`${this.evPrefix(room)}:`) || k.startsWith(`${this.taskPrefix(room)}:`) || k.startsWith(`idx:${this.subject}:${room}:`)) await this.store.delete(k);
      else if (k.startsWith(`out:${this.subject}:`)) { // a message still waiting to be sent must not leak into a later room with the same name
        const s = (await this.store.get(k)) as Sealed | undefined;
        if (s && s.room === room) await this.store.delete(k);
      }
    }
  }

  /** The device key was lost while records sealed under it remain: they can never be read, and they would stop the same messages from being
   *  saved again (their ids are still marked as seen). Drop them and the cursors so the next sync downloads the rooms again. */
  async recoverFromKeyLoss(): Promise<void> {
    await this.clearAll();
    this.keyReplaced = false;
  }

  /**
   * Everything this account has saved on this device. Not the device key.
   *
   * `keepCursors` is for "Delete history": the messages are cleared here, but the sync positions stay, so the next pass
   * does not download the same history again. Without it (a lost key, a reset) the cursors are cleared too, so the
   * account's rooms download from the start.
   */
  async clearAll({ keepCursors = false }: { keepCursors?: boolean } = {}): Promise<void> {
    for (const k of await this.store.keys()) {
      if (k.startsWith(`ev:${this.subject}:`) || k.startsWith(`task:${this.subject}:`) || k.startsWith(`idx:${this.subject}:`)
        || k.startsWith(`out:${this.subject}:`)) await this.store.delete(k);
    }
    if (!keepCursors) await this.setMeta("cursors", {}); // the next sync downloads everything again from your account
  }

  // ---- your own documents (canvas, notes, ...): one encrypted record each, bound to this account and kind by the authenticated data
  async putDoc(kind: DocKind, id: string, value: unknown, t = Date.now()): Promise<void> {
    await this.store.set(this.docKey(kind, id), await this.seal("doc", kind, id, t, value));
  }

  async getDoc<T>(kind: DocKind, id: string): Promise<T | null> {
    const s = (await this.store.get(this.docKey(kind, id))) as Sealed | undefined;
    return s && s.room === kind ? this.open<T>(s) : null;
  }

  /** Every document of a kind, newest change first. A record that fails to decrypt is skipped, never shown. */
  async listDocs<T>(kind: DocKind): Promise<Array<{ id: string; t: number; value: T }>> {
    const out: Array<{ id: string; t: number; value: T }> = [];
    const p = `doc:${this.subject}:${kind}:`;
    for (const k of (await this.store.keys()).filter((x) => x.startsWith(p))) {
      const s = (await this.store.get(k)) as Sealed | undefined;
      const v = s && s.room === kind ? await this.open<T>(s) : null;
      if (v) out.push({ id: s!.id, t: s!.t, value: v });
    }
    return out.sort((a, b) => b.t - a.t);
  }

  async deleteDoc(kind: DocKind, id: string): Promise<void> {
    await this.store.delete(this.docKey(kind, id));
  }

  /** A readable copy of everything, for you to keep. */
  async exportAll(): Promise<HistoryExport> {
    const rooms: HistoryExport["rooms"] = {};
    for (const r of await this.rooms()) { const { messages, tasks } = await this.load(r); rooms[r] = { messages, tasks }; }
    const docs: NonNullable<HistoryExport["docs"]> = [];
    for (const kind of ["canvas", "note", "memory", "knowledge"] as DocKind[]) for (const d of await this.listDocs<unknown>(kind)) docs.push({ kind, id: d.id, t: d.t, value: d.value });
    return { version: 1, exportedAt: new Date().toISOString(), rooms, ...(docs.length ? { docs } : {}) };
  }

  /** Adds an export's contents (never removes anything). Returns how many messages and tasks were read. */
  async importAll(bundle: unknown): Promise<{ messages: number; tasks: number }> {
    const b = bundle as Partial<HistoryExport> | null;
    if (!b || b.version !== 1 || typeof b.rooms !== "object" || b.rooms === null) throw new Error("That file isn't a keळ history export.");
    let messages = 0, tasks = 0;
    for (const [room, v] of Object.entries(b.rooms)) {
      for (const m of v?.messages ?? []) {
        if (m && typeof m.id === "string" && typeof m.timestamp === "number" && m.roomId === room) { await this.appendMessage(m); messages++; }
      }
      for (const t of v?.tasks ?? []) {
        if (t && typeof t.id === "string" && t.room === room) { await this.saveTask(t); tasks++; }
      }
    }
    for (const d of b.docs ?? []) {
      if (d && typeof d.id === "string" && ["canvas", "note", "memory", "knowledge"].includes(d.kind) && typeof d.t === "number" && !(await this.getDoc(d.kind, d.id))) await this.putDoc(d.kind, d.id, d.value, d.t);
    }
    return { messages, tasks };
  }
}
