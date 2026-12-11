// @vitest-environment jsdom
// The typed intake and the anti-fatigue triad (slice02spec §3.8 #1-#2).
//
// A Way may ask with fixed choices, a validated URL or GitHub repository, a bounded number, or a JSON block,
// and it may show a live size against the tier that was bought. A paused review step offers Accept / Edit
// inline / Redo with note instead of one bare box, and an inline edit is shown as a red/green diff.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import WayRunPanel from "@/components/chat/WayRunPanel";

let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let host: HTMLDivElement | null = null;
afterEach(() => {
  act(() => root?.unmount());
  host?.remove();
  host = null;
  root = null;
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

const TYPED = {
  state: "needs_inputs",
  run: null,
  can_run: true,
  purchase: "none",
  price_paise: 0,
  submission_id: "way-1",
  tier: { measure: "pages", limit: 25 },
  inputs: [
    { step: 1, step_title: "Shape it", key: "format", label: "Which format?", required: true, help: "",
      kind: "choice", choices: ["slides", "report"] },
    { step: 1, step_title: "Shape it", key: "source", label: "Source", required: false, help: "",
      kind: "repo" },
    { step: 1, step_title: "Shape it", key: "pages", label: "How many pages?", required: false, help: "",
      kind: "number", min: 1, max: 25, step_by: 1 },
    { step: 1, step_title: "Shape it", key: "spec", label: "Spec", required: false, help: "",
      kind: "json" },
  ],
};

const PAUSED = {
  state: "waiting_human",
  run: { run_id: "run-1", status: "WAITING_HUMAN" },
  can_run: true,
  purchase: "none",
  price_paise: 0,
  submission_id: "way-1",
  inputs: [],
  waiting: { kind: "review", order: 2, title: "Check the brief", description: "Read what it extracted" },
};

function spyFetch(state: unknown) {
  const seen: { url: string; method?: string; body?: unknown }[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    seen.push({ url: u, method: init?.method, body: init?.body as unknown });
    let body: unknown = state;
    if (u.includes("/goals/runs/run-1")) {
      body = { outputs: [{ order: 1, title: "Brief", output: "Old text" }], steps: [], artifacts: [] };
    } else if (u.includes("/canvas/document")) {
      body = { kind: "error", message: "no board in this test", status: 0 };
    } else if (u.includes("/steps/cost")) {
      body = { steps: (state as { state?: string }).state === "waiting_human"
        ? [{ order: 1, title: "Draft the brief", price_low_paise: 0, price_high_paise: 0 },
          { order: 2, title: "Check the brief", price_low_paise: 0, price_high_paise: 0 }]
        : [] };
    } else if (u.includes("/run/resume")) {
      body = {};
    }
    return { ok: true, status: 200, json: async () => body } as unknown as Response;
  });
  vi.stubGlobal("fetch", fn);
  return { seen, fn };
}

async function mount(state: unknown) {
  const spy = spyFetch(state);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />);
  });
  await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
  return spy;
}

function setValue(el: HTMLInputElement | HTMLTextAreaElement, v: string) {
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, "value")!.set!.call(el, v);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

const byLabel = (text: string) =>
  [...host!.querySelectorAll<HTMLElement>(".dg-way-inputs > li")].find((li) => li.textContent?.includes(text))!;

describe("typed intake controls", () => {
  it("draws chips for a choice and keeps the pick as the answer", async () => {
    const spy = await mount(TYPED);
    const chips = byLabel("Which format?").querySelectorAll<HTMLButtonElement>(".dg-way-chip");
    expect([...chips].map((c) => c.textContent)).toEqual(["slides", "report"]);

    await act(async () => chips[1].click());
    expect(chips[1].getAttribute("aria-checked")).toBe("true");

    await act(async () => (host!.querySelector("button.dg-way-start") as HTMLButtonElement).click());
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const start = spy.seen.find((r) => r.url.includes("/run/start"))!;
    expect(JSON.parse(String(start.body)).values["1.format"]).toBe("report");
  });

  it("validates a GitHub repository as a repository, not any address", async () => {
    await mount(TYPED);
    const field = byLabel("Source").querySelector("input") as HTMLInputElement;

    await act(async () => setValue(field, "https://github.com/anuj"));
    expect(byLabel("Source").textContent).toContain("owner/repo");

    await act(async () => setValue(field, "https://github.com/anuj/kell"));
    expect(byLabel("Source").querySelector(".dg-way-invalid")).toBeNull();
  });

  it("bounds a number with a slider when the Way gives both ends", async () => {
    await mount(TYPED);
    const row = byLabel("How many pages?");

    const number = row.querySelector('input[type="number"]') as HTMLInputElement;
    expect(number.min).toBe("1");
    expect(number.max).toBe("25");
    expect(row.querySelector('input[type="range"]')).not.toBeNull();

    await act(async () => setValue(number, "26"));
    expect(row.textContent).toContain("At most 25.");
  });

  it("says when a JSON block does not parse", async () => {
    await mount(TYPED);
    const row = byLabel("Spec");
    const box = row.querySelector("textarea") as HTMLTextAreaElement;

    await act(async () => setValue(box, "{not json"));
    expect(row.textContent).toContain("not valid JSON");

    await act(async () => setValue(box, '{"a": 1}'));
    expect(row.querySelector(".dg-way-invalid")).toBeNull();
  });

  it("shows the live size against the tier that was bought", async () => {
    await mount(TYPED);
    const meter = host!.querySelector(".dg-way-meter");

    expect(meter?.textContent).toBe("0 / 25 pages");

    await act(async () => {
      const spec = byLabel("Spec").querySelector("textarea") as HTMLTextAreaElement;
      setValue(spec, "one two three four five");
    });
    expect(host!.querySelector(".dg-way-meter")?.textContent).toBe("1 / 25 pages");
  });

  it("keeps a draft across a reload and clears it when the run starts", async () => {
    await mount(TYPED);
    const chips = byLabel("Which format?").querySelectorAll<HTMLButtonElement>(".dg-way-chip");
    await act(async () => chips[0].click());
    await act(async () => { await new Promise((r) => setTimeout(r, 300)); });

    const saved = JSON.parse(window.localStorage.getItem("kell:way-draft:room-1") || "{}");
    expect(saved["1.format"]).toBe("slides");

    // A fresh mount (a reload) reads it back before anything is typed.
    act(() => root?.unmount());
    host!.remove();
    const again = await mount(TYPED);
    const restored = byLabel("Which format?").querySelectorAll<HTMLButtonElement>(".dg-way-chip");
    expect(restored[0].getAttribute("aria-checked")).toBe("true");

    await act(async () => (host!.querySelector("button.dg-way-start") as HTMLButtonElement).click());
    // The draft is cleared once the start request resolves; under a loaded runner that is not always
    // within a fixed tick, so wait for the effect rather than for a guessed delay.
    await act(async () => {
      const begun = Date.now();
      while (window.localStorage.getItem("kell:way-draft:room-1") !== null && Date.now() - begun < 2000) {
        await new Promise((r) => setTimeout(r, 20));
      }
    });
    expect(again.seen.some((r) => r.url.includes("/run/start"))).toBe(true);
    expect(window.localStorage.getItem("kell:way-draft:room-1")).toBeNull();
  });
});

describe("the anti-fatigue triad on a paused review step", () => {
  it("offers Accept, Edit inline and Redo with note", async () => {
    await mount(PAUSED);
    const buttons = [...host!.querySelectorAll<HTMLButtonElement>(".dg-way-triad-btn")].map((b) => b.textContent);

    expect(buttons).toEqual(["Accept", "Edit inline", "Redo step with note"]);
  });

  it("Edit inline fills the box with what the step proposed and shows a red/green diff", async () => {
    await mount(PAUSED);
    const [accept, edit] = [...host!.querySelectorAll<HTMLButtonElement>(".dg-way-triad-btn")];

    await act(async () => edit.click());
    const box = host!.querySelector("#dg-way-note") as HTMLTextAreaElement;
    expect(box.value).toBe("Old text");
    expect(host!.querySelector(".dg-way-diff")?.textContent).toContain("AI proposed");
    expect(accept.getAttribute("data-on")).not.toBe("true");

    await act(async () => setValue(box, "Old text\nA new line"));
    const added = host!.querySelector('.dg-way-diff li[data-kind="add"]');
    expect(added?.textContent).toBe("A new line");
  });

  it("Accept continues without an instruction", async () => {
    const spy = await mount(PAUSED);

    await act(async () => (host!.querySelector(".dg-way-triad-btn") as HTMLButtonElement).click());
    await act(async () => (host!.querySelector("form.dg-way-pause-form button[type=submit]") as HTMLButtonElement).click());
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const sent = spy.seen.find((r) => r.url.includes("/run/resume"))!;
    expect(JSON.parse(String(sent.body)).note).toBe("");
  });

  it("Redo with note sends the note as an instruction to run the step again", async () => {
    const spy = await mount(PAUSED);
    const redo = [...host!.querySelectorAll<HTMLButtonElement>(".dg-way-triad-btn")][2];

    await act(async () => redo.click());
    const box = host!.querySelector("#dg-way-note") as HTMLTextAreaElement;
    await act(async () => setValue(box, "quote the third clause"));
    await act(async () => (host!.querySelector("form.dg-way-pause-form button[type=submit]") as HTMLButtonElement).click());
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const sent = spy.seen.find((r) => r.url.includes("/run/resume"))!;
    expect(JSON.parse(String(sent.body)).note).toBe("Redo this step: quote the third clause");
  });
});
