// @vitest-environment jsdom
// The "Built by" card in the room's right rail (slice02spec §3.8 #4).
//
// A room that runs someone else's Way should say whose it is, with the same avatar the rest of the chat uses,
// and how the Way was checked. An ordinary chat room has nobody to credit and draws nothing.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.mock("@/lib/public-ways", () => ({
  listPublicWaysPage: async () => ({ kind: "ok", data: { ways: [] } }),
}));
vi.mock("@/lib/chat/people-photos", () => ({ personPhoto: async () => null }));

import RoomRail from "@/components/chat/RoomRail";

let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let host: HTMLDivElement | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; });

async function mount(node: React.ReactNode) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => { root!.render(node); });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
}

describe("the creator card", () => {
  it("names the creator with their handle and the review badge", async () => {
    await mount(
      <RoomRail
        creator={{ sub: "sub-anuj", name: "Anuj Kell", username: "anuj", badge: "reviewed" }}
      />,
    );

    const card = host!.querySelector('[aria-label="Built by"]');
    expect(card).not.toBeNull();
    expect(card!.textContent).toContain("Anuj Kell");
    expect(card!.textContent).toContain("@anuj");
    expect(card!.querySelector(".dg-creator-badge")?.textContent).toBe("Reviewed");
    expect(card!.querySelector(".dg-avatar")).not.toBeNull();
  });

  it("says a model reviewed it, rather than calling it reviewed", async () => {
    await mount(<RoomRail creator={{ sub: "s", name: "A", username: "a", badge: "ai_reviewed" }} />);

    expect(host!.querySelector(".dg-creator-badge")?.textContent).toBe("AI reviewed");
  });

  it("draws no badge when the Way was not reviewed", async () => {
    await mount(<RoomRail creator={{ sub: "s", name: "A", username: "a", badge: null }} />);

    expect(host!.querySelector('[aria-label="Built by"]')).not.toBeNull();
    expect(host!.querySelector(".dg-creator-badge")).toBeNull();
  });

  it("falls back to the handle when there is no display name", async () => {
    await mount(<RoomRail creator={{ sub: "s", name: null, username: "anuj", badge: null }} />);

    expect(host!.querySelector(".dg-creator-name")?.textContent).toBe("anuj");
  });

  it("draws nothing for an ordinary chat room", async () => {
    await mount(<RoomRail />);

    expect(host!.querySelector('[aria-label="Built by"]')).toBeNull();
    expect(host!.querySelector('[aria-label="More Ways"]')).not.toBeNull();
  });
});
