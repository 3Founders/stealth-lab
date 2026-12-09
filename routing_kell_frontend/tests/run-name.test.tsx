// @vitest-environment jsdom
// Naming a run in place (slice02spec §3.8 #4).
//
// `rooms.title` is the unique `#slug`; this control edits `rooms.display_name`, the line a person reads. Any
// member may rename it, an empty value clears it, and Escape abandons the edit without saving.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import RunName from "@/components/chat/RunName";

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

function setValue(el: HTMLInputElement, v: string) {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, v);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

const pencil = () => host!.querySelector(".dg-runname-edit") as HTMLButtonElement;
const field = () => host!.querySelector(".dg-runname-input") as HTMLInputElement;

describe("the run's name", () => {
  it("shows the name, or the room's label when it has none", async () => {
    await mount(<RunName name="Biotech Series A Check — Q3" fallback="#create-a-report" onSave={() => {}} />);
    expect(host!.querySelector("h1")?.textContent).toBe("Biotech Series A Check — Q3");

    act(() => root?.unmount());
    host!.remove();
    await mount(<RunName name={null} fallback="Create a report" onSave={() => {}} />);
    expect(host!.querySelector("h1")?.textContent).toBe("Create a report");
  });

  it("opens the field with the current name and saves the trimmed value", async () => {
    const saved = vi.fn();
    await mount(<RunName name="Q3" fallback="x" onSave={saved} />);

    await act(async () => pencil().click());
    expect(field().value).toBe("Q3");

    await act(async () => setValue(field(), "  Biotech Series A Check — Q3  "));
    await act(async () => {
      host!.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(saved).toHaveBeenCalledWith("Biotech Series A Check — Q3");
    expect(host!.querySelector(".dg-runname-input")).toBeNull();
  });

  it("clears the name when the field is emptied", async () => {
    const saved = vi.fn();
    await mount(<RunName name="Q3" fallback="x" onSave={saved} />);

    await act(async () => pencil().click());
    await act(async () => setValue(field(), "   "));
    await act(async () => {
      host!.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });

    expect(saved).toHaveBeenCalledWith(null);
  });

  it("does not save when Escape is pressed", async () => {
    const saved = vi.fn();
    await mount(<RunName name="Q3" fallback="x" onSave={saved} />);

    await act(async () => pencil().click());
    const box = field();
    await act(async () => setValue(box, "something else"));
    await act(async () => {
      box.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });

    expect(saved).not.toHaveBeenCalled();
    expect(host!.querySelector(".dg-runname-input")).toBeNull();
    expect(host!.querySelector("h1")?.textContent).toBe("Q3");
  });

  it("bounds what can be typed, so the server's limit is not a surprise", async () => {
    await mount(<RunName name="" fallback="x" onSave={() => {}} />);
    await act(async () => pencil().click());
    expect(field().maxLength).toBe(80);
  });
});
