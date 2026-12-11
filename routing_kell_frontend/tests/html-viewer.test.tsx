// @vitest-environment jsdom
// The HTML page viewer after S11 3.3: no pretend browser window, one slim bar, a sandbox with no same-origin access,
// and a script error that surfaces as a banner without hiding the page.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import HtmlViewer from "@/components/chat/HtmlViewer";

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; });

async function mount(ui: React.ReactNode) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => { root!.render(ui); });
  await act(async () => { await new Promise((r) => setTimeout(r, 10)); });
  return host;
}

const HTML = "<!doctype html><html><head><title>Deck</title></head><body><h1>Hello</h1></body></html>";

describe("HtmlViewer", () => {
  it("has no fake browser chrome", async () => {
    const el = await mount(<HtmlViewer html={HTML} title="deck.html" />);
    expect(el.querySelector(".dg-browser")).toBeNull();
    expect(el.querySelector(".dg-browser-dots")).toBeNull();
    expect(el.querySelector(".dg-browser-url")).toBeNull();
    expect(el.textContent).not.toContain("kell://");
    expect(el.querySelector('button[aria-label="Back"]')).toBeNull();
    expect(el.querySelector('button[aria-label="Forward"]')).toBeNull();
  });

  it("keeps the sandbox strict and offers the four viewports", async () => {
    const el = await mount(<HtmlViewer html={HTML} title="deck.html" />);
    const frame = el.querySelector("iframe") as HTMLIFrameElement;
    const sandbox = frame.getAttribute("sandbox") || "";
    expect(sandbox).toContain("allow-scripts");
    expect(sandbox).toContain("allow-downloads");
    expect(sandbox).toContain("allow-forms");
    expect(sandbox).not.toContain("allow-same-origin");

    const labels = [...el.querySelectorAll(".dg-hv-seg button")].map((b) => b.textContent);
    for (const want of ["Fit", "Desktop", "Tablet", "Phone"]) expect(labels).toContain(want);
    expect(el.querySelector(".dg-hv-zoom")!.textContent).toBe("100%");
  });

  it("a script error in its own frame shows a banner and can offer Source", async () => {
    const onViewSource = vi.fn();
    const el = await mount(<HtmlViewer html={HTML} title="deck.html" onViewSource={onViewSource} />);
    const frame = el.querySelector("iframe") as HTMLIFrameElement;

    await act(async () => {
      window.dispatchEvent(new MessageEvent("message", {
        data: { type: "kell:canvas-error", message: "boom", line: 7 },
        source: frame.contentWindow,
      }));
    });

    const banner = el.querySelector(".dg-hv-error")!;
    expect(banner.textContent).toContain("Script error: boom");
    expect(banner.textContent).toContain("line 7");
    await act(async () => { (banner.querySelector("button") as HTMLButtonElement).click(); });
    expect(onViewSource).toHaveBeenCalledTimes(1);
    // The page is still there: a script error explains, it does not replace the preview.
    expect(el.querySelector("iframe")).not.toBeNull();
  });

  it("ignores a message that is not from its own frame", async () => {
    const el = await mount(<HtmlViewer html={HTML} title="deck.html" />);
    await act(async () => {
      window.dispatchEvent(new MessageEvent("message", {
        data: { type: "kell:canvas-error", message: "not ours" }, source: null,
      }));
    });
    expect(el.querySelector(".dg-hv-error")).toBeNull();
  });
});
