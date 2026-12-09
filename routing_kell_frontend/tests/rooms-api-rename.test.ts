// The rooms client's two different renames.
//
// `renameRoom` changes the room's `#slug` title (owner only, unique). `setRoomName` changes `rooms.display_name`,
// the name a person reads, and any member may. Sending the wrong field is how a run name would silently become a
// new room, so the request body is pinned here.
import { describe, expect, it, vi } from "vitest";

import { roomsApi } from "@/lib/chat/rooms-api";

function spy() {
  const seen: { url: string; method?: string; body?: unknown }[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    seen.push({ url: String(url), method: init?.method, body: init?.body as unknown });
    return { ok: true, status: 200, json: async () => ({ id: "room-1", title: "#x" }) } as unknown as Response;
  });
  return { seen, fn };
}

describe("naming a run", () => {
  it("PATCHes display_name, never title", async () => {
    const { seen, fn } = spy();
    const api = roomsApi({ token: async () => "t", origin: "https://example.test", fetchImpl: fn as unknown as typeof fetch });

    await api.setRoomName("room-1", "Biotech Series A Check — Q3");

    expect(seen[0].method).toBe("PATCH");
    expect(seen[0].url).toBe("https://example.test/v1/rooms/room-1");
    expect(JSON.parse(String(seen[0].body))).toEqual({ display_name: "Biotech Series A Check — Q3" });
  });

  it("clears the name with null, not an empty string", async () => {
    const { seen, fn } = spy();
    const api = roomsApi({ token: async () => "t", origin: "https://example.test", fetchImpl: fn as unknown as typeof fetch });

    await api.setRoomName("room-1", null);

    expect(JSON.parse(String(seen[0].body))).toEqual({ display_name: null });
  });

  it("keeps the slug rename as its own call", async () => {
    const { seen, fn } = spy();
    const api = roomsApi({ token: async () => "t", origin: "https://example.test", fetchImpl: fn as unknown as typeof fetch });

    await api.renameRoom("room-1", "#new-slug");

    expect(JSON.parse(String(seen[0].body))).toEqual({ title: "#new-slug" });
  });
});
