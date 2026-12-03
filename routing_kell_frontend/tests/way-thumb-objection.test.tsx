// @vitest-environment jsdom
// Way thumbnails and objections (owner, 2026-12-03). The thumbnail always fills its 16:9 box: a picture, or a text tile
// coloured from the Way's name when there is no picture or it fails to load. The objection dialog sends the target,
// a standard category, the description and an optional screenshot, and refuses "Something else" with no words.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let token: string | null = "test-token";
vi.mock("@/lib/session", () => ({ getAccessToken: async () => token }));
vi.mock("@/lib/connector", () => ({ MCP_ORIGIN: "https://mcp.test" }));

import WayThumb, { thumbSrc, tileFor } from "@/components/way/WayThumb";
import ObjectionDialog from "@/components/way/ObjectionDialog";

beforeAll(() => {
  // jsdom has <dialog> but not its modal methods.
  const proto = HTMLDialogElement.prototype as unknown as { showModal: () => void; close: () => void };
  proto.showModal = function (this: HTMLDialogElement) { this.setAttribute("open", ""); };
  proto.close = function (this: HTMLDialogElement) { this.removeAttribute("open"); };
});

let root: { render: (n: React.ReactNode) => void; unmount: () => void } | null = null;
let host: HTMLDivElement | null = null;
function mount(node: React.ReactNode) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  act(() => root!.render(node));
}
afterEach(() => {
  act(() => root?.unmount());
  host?.remove();
  root = null;
  token = "test-token";
  vi.restoreAllMocks();
});
const flush = async () => { await act(async () => { await new Promise((r) => setTimeout(r, 0)); }); };

describe("WayThumb", () => {
  it("resolves a path on the API to the API's origin and keeps absolute URLs", () => {
    expect(thumbSrc("/v1/ways/thumbnails/abc.webp")).toBe("https://mcp.test/v1/ways/thumbnails/abc.webp");
    expect(thumbSrc("https://img.example/t.webp")).toBe("https://img.example/t.webp");
    expect(thumbSrc(null)).toBeNull();
  });

  it("draws the picture when there is one", () => {
    mount(<WayThumb url="https://img.example/t.webp" title="Find CVEs" />);
    const img = host!.querySelector("img")!;
    expect(img.getAttribute("src")).toBe("https://img.example/t.webp");
    expect(host!.querySelector(".way-thumb-text")).toBeNull();
  });

  it("falls back to a text tile with no picture, and when the picture fails", () => {
    mount(<WayThumb url={null} title="Plan a weekend trip" />);
    const tile = host!.querySelector(".way-thumb-text")!;
    expect(tile.textContent).toBe("");                       // no text: the card prints the name below
    expect(tile.querySelectorAll("svg circle, svg rect").length).toBeGreaterThanOrEqual(2);
    act(() => root!.unmount());
    host!.remove();
    mount(<WayThumb url="https://broken.example/x.webp" title="Broken" />);
    act(() => { host!.querySelector("img")!.dispatchEvent(new Event("error")); });
    expect(host!.querySelector(".way-thumb-text")).not.toBeNull();
  });

  it("colours the tile from the name: stable for one Way, varied across Ways", () => {
    expect(tileFor("Find CVEs")).toEqual(tileFor("find cves "));
    const colours = new Set(["a", "b", "c", "d", "e", "f", "g", "h", "i", "j", "k", "l"].map((x) => tileFor(`Way ${x}`).a));
    expect(colours.size).toBeGreaterThanOrEqual(5);
  });
});

describe("ObjectionDialog", () => {
  function open(target: "way" | "thumbnail" = "thumbnail") {
    mount(<ObjectionDialog wayId="w1" wayName="Find CVEs" open initialTarget={target} hasThumbnail onClose={() => {}} />);
  }

  it("offers the standard categories with the target preselected", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 503 }));
    open("thumbnail");
    await flush();
    const labels = [...host!.querySelectorAll(".obj-cat span")].map((s) => s.textContent);
    expect(labels).toContain("Nudity or sexual content");
    expect(labels).toContain("Harassment, bullying or abuse");
    expect(labels).toContain("Copyright or trademark infringement");
    const thumb = [...host!.querySelectorAll<HTMLInputElement>(".obj-target input")][1];
    expect(thumb.checked).toBe(true);
  });

  it("asks for words when the category is Something else", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 503 }));
    open("way");
    await flush();
    const other = [...host!.querySelectorAll<HTMLInputElement>(".obj-cat input")].find((i) => i.value === "other")!;
    act(() => other.click());
    await act(async () => { host!.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); });
    expect(host!.querySelector(".obj-error")!.textContent).toMatch(/sentence or two/);
  });

  it("sends the target, category and description, and shows what happened", async () => {
    const calls: { url: string; body?: string }[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (u: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(u), body: init?.body as string | undefined });
      if (String(u).endsWith("/objections")) {
        return new Response(JSON.stringify({ id: "abcdef123456", status: "open", hidden: true, note: "thanks: it is hidden while our team reviews it" }), { status: 200 });
      }
      return new Response("{}", { status: 503 });
    });
    open("thumbnail");
    await flush();
    const sexual = [...host!.querySelectorAll<HTMLInputElement>(".obj-cat input")].find((i) => i.value === "sexual")!;
    act(() => sexual.click());
    const ta = host!.querySelector("textarea")!;
    act(() => {
      const set = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
      set.call(ta, "Explicit picture");
      ta.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await act(async () => { host!.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })); });
    await flush();
    const sent = calls.find((c) => c.url === "https://mcp.test/v1/goals/submissions/w1/objections")!;
    expect(JSON.parse(sent.body!)).toEqual({ target: "thumbnail", category: "sexual", description: "Explicit picture" });
    expect(host!.querySelector(".obj-done-title")!.textContent).toBe("Hidden while we review it");
    expect(host!.textContent).toContain("Reference: abcdef12");
  });

  it("asks a signed-out reader to sign in", async () => {
    token = null;
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("{}", { status: 503 }));
    open("way");
    await flush();
    expect(host!.textContent).toContain("Sign in to raise an objection");
  });
});
