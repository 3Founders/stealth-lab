// @vitest-environment jsdom
// PanelShell after S11 3.1: a wide artifact opens generously, the divider double-click snaps 50% / 65%, and Esc leaves
// fullscreen before it closes the panel.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import PanelShell from "@/components/chat/PanelShell";

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
afterEach(() => {
  act(() => root?.unmount());
  host?.remove();
  host = null;
  root = null;
  window.localStorage.clear();
});

async function mount(ui: React.ReactNode) {
  Object.defineProperty(window, "innerWidth", { value: 1200, configurable: true });
  window.localStorage.clear();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => { root!.render(ui); });
  await act(async () => { await new Promise((r) => setTimeout(r, 60)); });
  return host;
}

describe("PanelShell", () => {
  it("opens a wide artifact at 52% of the window, up to 760px", async () => {
    const el = await mount(<PanelShell open label="Output: deck.html" wide><p>page</p></PanelShell>);
    const wrap = el.querySelector(".dg-canvas-wrap") as HTMLElement;
    expect(wrap.style.width).toBe("624px");           // 52% of 1200
    expect(wrap.getAttribute("data-wide")).toBe("true");
    expect(el.querySelector(".dg-canvas-grab")).not.toBeNull();
  });

  it("keeps a narrower default for prose", async () => {
    const el = await mount(<PanelShell open label="Output: notes.md"><p>prose</p></PanelShell>);
    expect((el.querySelector(".dg-canvas-wrap") as HTMLElement).style.width).toBe("460px");
  });

  it("double-clicks the divider to 50%, then 65%", async () => {
    const el = await mount(<PanelShell open label="Output: deck.html" wide><p>page</p></PanelShell>);
    const wrap = el.querySelector(".dg-canvas-wrap") as HTMLElement;
    const divider = el.querySelector(".dg-canvas-resizer") as HTMLElement;

    await act(async () => { divider.dispatchEvent(new MouseEvent("dblclick", { bubbles: true })); });
    expect(wrap.style.width).toBe("600px");
    await act(async () => { divider.dispatchEvent(new MouseEvent("dblclick", { bubbles: true })); });
    expect(wrap.style.width).toBe("780px");
    expect(window.localStorage.getItem("kell:canvas-width")).toBe("780");
  });

  it("Esc leaves fullscreen first and only a second Esc closes", async () => {
    const onFullscreenChange = vi.fn();
    const onClose = vi.fn();
    const el = await mount(
      <PanelShell open label="Output: deck.html" fullscreen onFullscreenChange={onFullscreenChange} onClose={onClose}>
        <p>page</p>
      </PanelShell>,
    );
    expect((el.querySelector(".dg-canvas-wrap") as HTMLElement).getAttribute("data-fullscreen")).toBe("true");

    await act(async () => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); });
    expect(onFullscreenChange).toHaveBeenCalledWith(false);
    expect(onClose).not.toHaveBeenCalled();

    // The parent answers by clearing the prop; the next Esc is now a close.
    await act(async () => {
      root!.render(
        <PanelShell open label="Output: deck.html" onFullscreenChange={onFullscreenChange} onClose={onClose}>
          <p>page</p>
        </PanelShell>,
      );
    });
    await act(async () => { document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" })); });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
