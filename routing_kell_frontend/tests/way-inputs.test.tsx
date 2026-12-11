// @vitest-environment jsdom
// A Way whose step asks the person for an answer AND a file, and the order the two are sent in.
//
// Owner, 2026-12-01: "inputs like files and answers to questions that might be important to the procedure". The rule
// that matters here is ORDER: the file is uploaded BEFORE the run is started, so a refused upload refuses the start
// instead of failing a run that has already spent the person's output.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import WayRunPanel from "@/components/chat/WayRunPanel";

let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let host: HTMLDivElement | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); });

const NEEDS_INPUTS = {
  state: "needs_inputs",
  run: null,
  can_run: true,
  purchase: "none",
  price_paise: 0,
  submission_id: "way-1",
  inputs: [
    { step: 1, step_title: "Pick the talk", key: "topic", label: "Which talk is this for?", required: true, help: "", kind: "text" },
    { step: 1, step_title: "Pick the talk", key: "brief", label: "Your source document", required: true, help: "",
      kind: "file", accept: ".pdf,.md" },
  ],
};

const OPTIONAL_INPUTS = {
  ...NEEDS_INPUTS,
  inputs: [
    { step: 1, step_title: "Pick the talk", key: "topic", label: "Which talk is this for?", required: true, help: "", kind: "text" },
    { step: 1, step_title: "Pick the talk", key: "notes", label: "Anything else?", required: false, help: "", kind: "text" },
  ],
};

/** Records every request in order, so a test can assert the upload came before the start. */
function spyFetch(overrides: (url: string) => unknown = () => undefined) {
  const seen: { url: string; body?: unknown; method?: string }[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    const custom = overrides(u);
    seen.push({ url: u, method: init?.method, body: init?.body as unknown });
    const body = custom ?? (u.includes("/steps/cost") ? { steps: [] } : u.includes("/run/start") ? { state: "running" } : NEEDS_INPUTS);
    // A custom body shaped like an error is a REFUSAL: the room's routes answer 4xx with {error}, so the mock must too,
    // or a test would prove the client handles a refusal it never actually received.
    const refused = Boolean(custom && typeof custom === "object" && "error" in (custom as object));
    return { ok: !refused, status: refused ? 413 : 200, json: async () => body } as unknown as Response;
  });
  vi.stubGlobal("fetch", fn);
  return { seen, fn };
}

async function mountPanel(overrides: (url: string) => unknown = () => undefined) {
  const spy = spyFetch(overrides);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />); });
  await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
  return spy;
}

const type = (el: HTMLInputElement, v: string) => {
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(el, v);
  el.dispatchEvent(new Event("input", { bubbles: true }));
};
const startButton = () => host!.querySelector("button.dg-way-start") as HTMLButtonElement;

describe("a Way's inputs: answers and files", () => {
  it("draws a text box for an answer and a file picker for a file, from the declared kind", async () => {
    await mountPanel();
    expect(host!.textContent).toContain("Which talk is this for?");
    expect(host!.textContent).toContain("Your source document");
    // Each row also carries an "optional" checkbox, so the controls are picked by kind, not position.
    const answer = host!.querySelector(".dg-way-inputs input:not([type=file]):not([type=checkbox])") as HTMLInputElement;
    const picker = host!.querySelector(".dg-way-inputs input[type=file]") as HTMLInputElement;
    expect(answer.type).toBe("text");
    expect(picker.type).toBe("file");
    expect(picker.getAttribute("accept")).toBe(".pdf,.md");
  });

  it("uploads the file BEFORE starting the run, and starts with the uploaded file's id", async () => {
    const spy = await mountPanel((u) => (u.includes("/files?name=") ? { file_id: "file-9", name: "brief.pdf" } : undefined));
    // The answer box is the first input; a text input carries no `type` attribute, so it is picked by position.
    type(host!.querySelector(".dg-way-inputs input:not([type=file]):not([type=checkbox])") as HTMLInputElement, "the ledger");

    const picker = host!.querySelector(".dg-way-inputs input[type=file]") as HTMLInputElement;
    const file = new File(["%PDF real bytes"], "brief.pdf", { type: "application/pdf" });
    Object.defineProperty(picker, "files", { value: [file], configurable: true });
    await act(async () => { picker.dispatchEvent(new Event("change", { bubbles: true })); });
    expect(host!.textContent).toContain("brief.pdf");                   // the chosen name is shown back

    await act(async () => { startButton().click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const uploadAt = spy.seen.findIndex((r) => r.url.includes("/files?name=brief.pdf"));
    const startAt = spy.seen.findIndex((r) => r.url.includes("/run/start"));
    expect(uploadAt).toBeGreaterThanOrEqual(0);
    expect(startAt).toBeGreaterThan(uploadAt);                          // upload first, then start

    const started = JSON.parse(String(spy.seen[startAt].body)) as { values: Record<string, unknown> };
    expect(started.values["1.topic"]).toBe("the ledger");                // the answer goes as text
    expect(started.values["1.brief"]).toEqual({ file_id: "file-9", name: "brief.pdf" });  // the file goes as its id
  });

  it("a refused upload does not start the run", async () => {
    const spy = await mountPanel((u) => (u.includes("/files?name=") ? { error: "a file is at most 25 MB here" } : undefined));
    const picker = host!.querySelector(".dg-way-inputs input[type=file]") as HTMLInputElement;
    Object.defineProperty(picker, "files", { value: [new File(["x"], "big.pdf")], configurable: true });
    await act(async () => { picker.dispatchEvent(new Event("change", { bubbles: true })); });
    await act(async () => { startButton().click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    expect(spy.seen.some((r) => r.url.includes("/run/start"))).toBe(false);
    expect(host!.textContent).toContain("25 MB");                        // the room's own refusal, said as-is
  });

  it("labels an optional input and leaves it out of the start payload when blank", async () => {
    // S10 §3.9: an optional field is drawn as optional, never blocks, and an untouched one is absent
    // from the request rather than sent as "" (which wrote an empty row on the blackboard).
    const spy = await mountPanel((u) => (u.endsWith("/run") ? OPTIONAL_INPUTS : undefined));
    const rows = [...host!.querySelectorAll(".dg-way-inputs li")];
    const optionalRow = rows.find((r) => r.textContent?.includes("Anything else?"))!;
    const requiredRow = rows.find((r) => r.textContent?.includes("Which talk is this for?"))!;
    expect(optionalRow.textContent).toContain("Optional");
    expect(requiredRow.textContent).not.toContain("Optional");

    type(host!.querySelector(".dg-way-inputs input:not([type=file]):not([type=checkbox])") as HTMLInputElement, "the ledger");
    await act(async () => startButton().click());
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const startAt = spy.seen.findIndex((r) => r.url.includes("/run/start"));
    expect(startAt).toBeGreaterThanOrEqual(0);
    const started = JSON.parse(String(spy.seen[startAt].body)) as { values: Record<string, unknown> };
    expect(started.values["1.topic"]).toBe("the ledger");
    expect("1.notes" in started.values).toBe(false);
  });
});
