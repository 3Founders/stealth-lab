// @vitest-environment jsdom
// Arrow keys in the canvas: focus moves into the opened file so the keys act on it, the artifact tabs and the view switch rove with
// Left / Right, an HTML page is handed the arrows (a slide deck's own handlers), and a Beamer deck steps through its slides.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import HtmlViewer from "@/components/chat/HtmlViewer";
import Latex from "@/components/chat/Latex";
import RunFilePanel from "@/components/chat/RunFilePanel";
import type { ArtifactFile } from "@/lib/chat/run-files";

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); });
const wait = (ms: number) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });

async function mount(ui: React.ReactNode) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => { root!.render(ui); });
  await wait(120);
  return host;
}
const key = (el: Element, k: string) => act(() => { el.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true })); });

const at = (name: string, media_type: string): ArtifactFile => ({ name, media_type, url: `/v1/goals/runs/r/artifacts/${name}` });

function stubFetch(body = "# Title\n\nSome text.") {
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:file", revokeObjectURL: () => undefined }));
  vi.stubGlobal("fetch", vi.fn(async () => ({ ok: true, blob: async () => new Blob([body]), text: async () => body }) as unknown as Response));
}

describe("arrow keys in the canvas", () => {
  it("moves focus into the opened file so the arrows act on it", async () => {
    stubFetch();
    const el = await mount(<RunFilePanel file={at("notes.md", "text/markdown")} onClose={() => {}} />);
    expect(el.querySelector(".dg-canvas-file")!.contains(document.activeElement)).toBe(true);
  });

  it("takes focus from the room's chat composer, which is always focused", async () => {
    stubFetch();
    const composer = document.createElement("textarea");
    document.body.append(composer);
    composer.focus();
    const el = await mount(<RunFilePanel file={at("notes.md", "text/markdown")} onClose={() => {}} />);
    expect(el.querySelector(".dg-canvas-file")!.contains(document.activeElement)).toBe(true);
    composer.remove();
  });

  it("loads an HTML page and gives its frame focus even when the composer had it", async () => {
    const composer = document.createElement("textarea");
    document.body.append(composer);
    composer.focus();
    const el = await mount(<HtmlViewer html="<!doctype html><html><body>deck</body></html>" title="deck.html" />);
    const frame = el.querySelector("iframe") as HTMLIFrameElement;
    act(() => { frame.dispatchEvent(new Event("load")); });
    expect(document.activeElement).toBe(frame);
    composer.remove();
  });

  it("moves between a run's artifacts with Left / Right on the tabs", async () => {
    stubFetch();
    const a = at("a.md", "text/markdown"), b = at("b.md", "text/markdown");
    const picked: string[] = [];
    const el = await mount(<RunFilePanel file={a} files={[a, b]} onSelectFile={(f) => picked.push(f.name)} onClose={() => {}} />);
    const tab = el.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')!;
    act(() => tab.focus());
    key(tab, "ArrowRight");
    expect(picked).toEqual(["b.md"]);
    key(document.activeElement!, "ArrowLeft");
    expect(picked).toEqual(["b.md", "a.md"]);
  });

  it("switches Rendered / Source with Left / Right", async () => {
    stubFetch();
    const el = await mount(<RunFilePanel file={at("notes.md", "text/markdown")} onClose={() => {}} />);
    const rendered = [...el.querySelectorAll<HTMLElement>(".dg-cv-switch button")].find((b) => b.textContent === "Rendered")!;
    act(() => rendered.focus());
    key(rendered, "ArrowRight");
    await wait(60);
    expect(el.querySelector('.dg-cv-switch button[aria-pressed="true"]')!.textContent).toBe("Source");
  });

  it("hands an arrow to the page when the viewer, not the page, has focus", async () => {
    const el = await mount(<HtmlViewer html="<!doctype html><html><body>deck</body></html>" title="deck.html" />);
    const frame = el.querySelector("iframe") as HTMLIFrameElement;
    const post = vi.fn();
    Object.defineProperty(frame, "contentWindow", { value: { postMessage: post, focus: () => undefined }, configurable: true });
    key(el.querySelector(".dg-hv-stage")!, "ArrowRight");
    expect(post).toHaveBeenCalledWith({ type: "kell:key", key: "ArrowRight", shift: false }, "*");
    expect(frame.getAttribute("sandbox")).toBe("allow-scripts allow-downloads allow-forms");
  });

  it("hands arrows to the page from an empty chat box, but never while text is being typed", async () => {
    const composer = document.createElement("textarea");
    document.body.append(composer);
    const el = await mount(<div className="dg-canvas"><HtmlViewer html="<!doctype html><html><body>deck</body></html>" title="deck.html" /></div>);
    const frame = el.querySelector("iframe") as HTMLIFrameElement;
    const post = vi.fn();
    Object.defineProperty(frame, "contentWindow", { value: { postMessage: post, focus: () => undefined }, configurable: true });
    Object.defineProperty(el.querySelector(".dg-hv-stage")!, "offsetParent", { value: document.body, configurable: true });
    composer.focus();
    key(composer, "ArrowRight");
    expect(post).toHaveBeenCalledTimes(1);
    composer.value = "half a sentence";
    key(composer, "ArrowRight");
    expect(post).toHaveBeenCalledTimes(1);
    composer.remove();
  });

  it("steps through a Beamer deck's slides", async () => {
    const tex = "\\documentclass{beamer}\\begin{document}\\begin{frame}{One}a\\end{frame}\\begin{frame}{Two}b\\end{frame}\\begin{frame}{Three}c\\end{frame}\\end{document}";
    const el = await mount(<Latex text={tex} />);
    const slides = [...el.querySelectorAll<HTMLElement>("[data-slide]")];
    expect(slides).toHaveLength(3);
    const scrolled: number[] = [];
    slides.forEach((s, i) => {
      s.getBoundingClientRect = () => ({ top: i * 100, bottom: i * 100 + 90, left: 0, right: 0, width: 0, height: 90, x: 0, y: i * 100, toJSON: () => ({}) }) as DOMRect;
      s.scrollIntoView = () => { scrolled.push(i); };
    });
    const deck = el.querySelector(".dg-tex-deck")!;
    key(deck, "ArrowRight");
    expect(scrolled).toEqual([1]);
    key(deck, "End");
    expect(scrolled).toEqual([1, 2]);
    key(deck, "ArrowDown");                      // Up / Down stay with the browser's own scrolling
    expect(scrolled).toEqual([1, 2]);
  });
});
