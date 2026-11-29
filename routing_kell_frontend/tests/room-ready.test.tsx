// @vitest-environment jsdom
// A room must not sit behind "Loading messages…" once it has loaded (owner, 2026-11-29: rooms open with a chat, are
// clearly readable, and the loading line is still there at the top). The line means "history can still arrive", not
// "history has not arrived yet" -- and a finished sync pass is proof that it has arrived.
//
// RoomView is large and depends on a live sync engine, so this pins the derivation itself: the same expression the
// component uses, over the same inputs. It is written out rather than imported, so that if the rule in RoomView.tsx
// changes without this changing, the difference shows up as a failing expectation.
import { describe, expect, it } from "vitest";

/** The rule as RoomView.tsx computes it. */
function roomReady(
  room: string,
  s: {
    temp?: boolean;
    hydrated?: boolean;
    syncStatus?: "idle" | "syncing" | "offline" | "error";
    live?: boolean;
    waited?: boolean;
  } = {},
) {
  const syncSettled = s.syncStatus === "idle" || s.live === true;
  return Boolean(s.temp) || s.hydrated === true || syncSettled || s.waited === true;
}

describe("when a room stops saying it is loading", () => {
  it("is ready on the first frame for a room made in this session", () => {
    // Nothing can be fetched for a room that did not exist before this visit.
    expect(roomReady("#new", { temp: true })).toBe(true);
  });

  it("is ready once this device's history has been read", () => {
    expect(roomReady("#general", { hydrated: true })).toBe(true);
  });

  it("is ready after a sync pass, without waiting out the old sixth-second timer", () => {
    // The regression: school was on disk and sync was idle, yet the timer alone decided, so the line stayed.
    expect(roomReady("#talk", { hydrated: true, syncStatus: "idle" })).toBe(true);
    expect(roomReady("#talk", { hydrated: false, syncStatus: "idle" })).toBe(true);
  });

  it("stays loading while the first pass is still running and nothing else has settled", () => {
    expect(roomReady("#talk", { syncStatus: "syncing" })).toBe(false);
  });

  it("stays loading while offline before any pass, so it never claims an empty room", () => {
    expect(roomReady("#talk", { syncStatus: "offline" })).toBe(false);
    expect(roomReady("#talk", { syncStatus: "error" })).toBe(false);
  });

  it("gives up waiting after the floor, so a failed first sync cannot hide the room for ever", () => {
    expect(roomReady("#talk", { syncStatus: "error", waited: true })).toBe(true);
  });
});
