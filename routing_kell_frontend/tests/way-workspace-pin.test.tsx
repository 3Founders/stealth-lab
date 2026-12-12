// @vitest-environment jsdom
// The two views of one snapshot (S02 §3.5) and pin/unpin (§3.6). The panel now reads the kernel's blackboard
// (`/canvas/document`) and writes it through the same edit path the old trial screen used; these pin the behaviour the
// owner asked for: an author can see the graph and the fields, and a person can take a field back from the run.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import WayRunPanel from "@/components/chat/WayRunPanel";

const STEPS = [
  { order: 1, title: "Scope the talk", price_low_paise: 0, price_high_paise: 0 },
  { order: 2, title: "Build the slides", price_low_paise: 0, price_high_paise: 0 },
];

const RUN = { state: "done", run: { run_id: "run-1", status: "done" }, inputs: [], submission_id: "way-1",
  purchase: "none", can_run: true };

const FULL = {
  outputs: [
    { order: 1, title: "Scope the talk", output: "The brief is set." },
    { order: 2, title: "Build the slides", output: "The deck was built." },
  ],
  artifacts: [], artifacts_refused: [],
};

const BOARD = {
  run_id: "run-1", status: "VERIFIED", revision: 12, title: "A talk",
  fields: {
    topic: { value: "Graph memory", label: "Topic", section: "inputs", sensitivity: "INTERNAL",
             author: "human:founder", pinned: true },
    slides: { value: 14, label: "Slides", section: "outputs", sensitivity: "INTERNAL",
              author: "step:2.1", pinned: false },
  },
  steps: [
    { coord: "1.1", label: "Scope the talk", status: "DONE", depends_on: [], reads: ["topic"], writes: [] },
    { coord: "2.1", label: "Build the slides", status: "DONE", depends_on: ["1.1"], reads: ["topic"], writes: ["slides"] },
  ],
  suspended: [], escrow: { available_inr: 0, locked_inr: 0, settled_inr: 0, refunded_inr: 0 },
  outputs_json: null,
};

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let calls: Array<{ url: string; body: unknown }> = [];
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); calls = []; });

async function mount() {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    let body: unknown = FULL;
    if (u.includes("/canvas/document")) body = BOARD;
    else if (u.includes("/canvas")) body = "<html><body>ws</body></html>";
    else if (u.includes("/steps/cost")) body = { steps: STEPS };
    else if (u.endsWith("/run")) body = RUN;
    else if (u.includes("/canvas/fields")) body = { ...BOARD, revision: 13 };
    return { ok: true, json: async () => body, text: async () => String(body) } as unknown as Response;
  }));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />); });
  await act(async () => { await new Promise((r) => setTimeout(r, 40)); });
}

const click = async (el: Element | null) => { await act(async () => { (el as HTMLElement).click(); }); };

describe("the [ Guided | Workspace ] toggle", () => {
  it("opens on the deck, and the workspace shows the graph and the fields", async () => {
    await mount();
    const tabs = Array.from(host!.querySelectorAll(".dg-way-pane-tab"));
    expect(tabs.map((t) => t.textContent)).toEqual(["Guided", "Your steps", "Workspace"]);
    // Mounted from the start (so switching never re-fetches), but hidden while the deck is shown.
    expect(host!.querySelector(".dg-way-workspace")!.closest("[hidden]")).not.toBeNull();

    await click(tabs[2]);
    const ws = host!.querySelector(".dg-way-workspace");
    expect(ws).not.toBeNull();
    expect(ws!.textContent).toContain("revision 12");
    // The DAG: both steps, with what they read and write.
    const dag = ws!.querySelectorAll(".dg-way-dag li");
    expect(dag.length).toBe(2);
    expect(dag[1].textContent).toContain("after 1.1");
    expect(dag[1].textContent).toContain("writes slides");
    // The field table: the pinned one says so.
    const topicRow = ws!.querySelector('tr[data-pinned="true"]');
    expect(topicRow!.textContent).toContain("human:founder");
  });

  it("the deck is still there when you come back, and the workspace is hidden rather than gone", async () => {
    await mount();
    const tabs = () => Array.from(host!.querySelectorAll(".dg-way-pane-tab"));
    await click(tabs()[2]);
    await click(tabs()[0]);
    // Hidden, not unmounted: the inspector keeps the workspace.html it already fetched (0e989810).
    const ws = host!.querySelector(".dg-way-workspace");
    expect(ws).not.toBeNull();
    expect(ws!.closest("[hidden]")).not.toBeNull();
    expect(host!.querySelector(".wr-page")).not.toBeNull();
  });
});

describe("pin / unpin", () => {
  it("an unpin says pinned:false and sends NO value, so the field is never blanked", async () => {
    await mount();
    await click(Array.from(host!.querySelectorAll(".dg-way-pane-tab"))[2]);
    const unpin = Array.from(host!.querySelectorAll(".dg-way-fields button")).find((b) => b.textContent === "Pinned");
    await click(unpin!);
    const edit = calls.find((c) => c.url.includes("/canvas/fields"));
    expect(edit).toBeTruthy();
    const body = edit!.body as { edits: Array<{ key: string; value: unknown; pinned?: boolean }>; edit_key?: string; base_revision?: number };
    expect(body.edits[0].key).toBe("topic");
    expect(body.edits[0].pinned).toBe(false);
    expect(body.edits[0].value).toBeNull();
    expect(body.base_revision).toBe(12);
    expect(typeof body.edit_key).toBe("string");
    expect(body.edit_key!.length).toBeGreaterThan(7);
  });

  it("a pin says pinned:true for a field that was not", async () => {
    await mount();
    await click(Array.from(host!.querySelectorAll(".dg-way-pane-tab"))[2]);
    const pin = Array.from(host!.querySelectorAll(".dg-way-fields button")).find((b) => b.textContent === "Pin");
    await click(pin!);
    const body = calls.find((c) => c.url.includes("/canvas/fields"))!.body as { edits: Array<{ key: string; pinned?: boolean }> };
    expect(body.edits[0]).toEqual(expect.objectContaining({ key: "slides", pinned: true }));
  });

  it("every edit carries a fresh edit_key, so two presses are two edits", async () => {
    await mount();
    await click(Array.from(host!.querySelectorAll(".dg-way-pane-tab"))[2]);
    const buttons = () => Array.from(host!.querySelectorAll(".dg-way-fields button"))
      .filter((b) => b.textContent === "Pin" || b.textContent === "Pinned");
    await click(buttons()[0]);
    await click(buttons()[0]);
    const keys = calls.filter((c) => c.url.includes("/canvas/fields"))
      .map((c) => (c.body as { edit_key?: string }).edit_key);
    expect(keys.length).toBe(2);
    expect(keys[0]).not.toBe(keys[1]);
  });

  it("a pinned value is offered for unpinning on the step's own page too", async () => {
    await mount();
    const section = Array.from(host!.querySelectorAll(".dg-way-used")).find((s) => s.textContent?.includes("Pinned values"));
    expect(section).toBeTruthy();
    expect(section!.textContent).toContain("Graph memory");
  });

  it("switching between Guided and Workspace does not re-fetch workspace.html", async () => {
    // 0e989810: the inspector was unmounted whenever the deck was shown, so every switch back asked the kernel for
    // the whole workspace document again. Both views stay mounted now; the inactive one is hidden.
    await mount();
    const workspaceFetches = () => calls.filter((c) => c.url.endsWith("/canvas")).length;
    const tabs = () => Array.from(host!.querySelectorAll<HTMLButtonElement>(".dg-way-pane-tab"));

    expect(workspaceFetches()).toBe(1);          // loaded once, on the first mount

    await click(tabs()[2]);                      // Workspace
    await click(tabs()[0]);                      // Guided
    await click(tabs()[2]);                      // Workspace again

    expect(workspaceFetches()).toBe(1);
  });

  it("collapses duplicate prefixed inputs and file plumbing helpers by default, showing filename for blob refs", async () => {
    const noisyBoard = {
      ...BOARD,
      fields: {
        "1.focus": { value: "his CV", label: "1.focus", section: "inputs", sensitivity: "INTERNAL", author: "input", pinned: false },
        focus: { value: "his CV", label: "Focus", section: "outputs", sensitivity: "INTERNAL", author: "step:1", pinned: false },
        "1.document": { value: "bb:sha256/abc", label: "1.document", section: "inputs", sensitivity: "INTERNAL", author: "input", pinned: false },
        document: { value: "bb:sha256/abc", label: "Document", section: "outputs", sensitivity: "INTERNAL", author: "step:1", pinned: false },
        document_name: { value: "CV_Aarya.pdf", label: "Document name", section: "inputs", sensitivity: "INTERNAL", author: "input", pinned: false },
        document_text: { value: "Full extracted text", label: "Document text", section: "inputs", sensitivity: "INTERNAL", author: "input", pinned: false },
        step_2: { value: "Five-line brief", label: "Step 2", section: "outputs", sensitivity: "INTERNAL", author: "step:2", pinned: false },
      },
    };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      let body: unknown = FULL;
      if (u.includes("/canvas/document")) body = noisyBoard;
      else if (u.includes("/canvas")) body = "<html><body>ws</body></html>";
      else if (u.includes("/steps/cost")) body = { steps: STEPS };
      else if (u.endsWith("/run")) body = RUN;
      return { ok: true, json: async () => body, text: async () => String(body) } as unknown as Response;
    }));
    host = document.createElement("div"); document.body.append(host); root = createRoot(host);
    await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="Brief" />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 40)); });
    await click(Array.from(host!.querySelectorAll(".dg-way-pane-tab"))[2]);

    const rows = () => Array.from(host!.querySelectorAll(".dg-way-fields tbody tr")).map((r) => r.getAttribute("data-field-key"));
    expect(rows()).toEqual(["focus", "document", "step_2"]);
    const focusHead = host!.querySelector('tr[data-field-key="focus"] th');
    expect(focusHead!.querySelector(".dg-way-ws-label")).toBeNull();
    const docRow = host!.querySelector('tr[data-field-key="document"]');
    expect(docRow!.textContent).toContain("CV_Aarya.pdf");

    const toggle = Array.from(host!.querySelectorAll(".dg-way-workspace button"))
      .find((b) => b.textContent?.includes("Show 4 internal fields"));
    expect(toggle).toBeTruthy();
    await click(toggle!);
    expect(rows().length).toBe(7);
  });

  it("Your steps view shows only human-intervention steps and hides automated steps", async () => {
    const mixedSteps = [
      { order: 1, title: "Describe decision", is_human: true, price_low_paise: 0, price_high_paise: 0 },
      { order: 2, title: "Draft options automatically", is_human: false, price_low_paise: 0, price_high_paise: 0 },
      { order: 3, title: "Pick option checkpoint", is_human: true, price_low_paise: 0, price_high_paise: 0 },
    ];
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      let body: unknown = FULL;
      if (u.includes("/canvas/document")) body = BOARD;
      else if (u.includes("/canvas")) body = "<html><body>ws</body></html>";
      else if (u.includes("/steps/cost")) body = { steps: mixedSteps };
      else if (u.endsWith("/run")) body = { ...RUN, submission_id: "way-hitl" };
      return { ok: true, json: async () => body, text: async () => String(body) } as unknown as Response;
    }));
    host = document.createElement("div"); document.body.append(host); root = createRoot(host);
    await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-hitl" title="HITL" />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 40)); });
    await click(Array.from(host!.querySelectorAll(".dg-way-pane-tab"))[1]);

    const labels = Array.from(host!.querySelectorAll('[data-pane="human"] .wr-rail .wr-item .wr-label')).map((el) => el.textContent);
    expect(labels).toEqual(["Describe decision", "Pick option checkpoint"]);
    expect(host!.querySelector('[data-pane="human"] .wr-body')).not.toBeNull();
    expect(host!.querySelector('[data-pane="human"] .wr-page')).not.toBeNull();
  });
});
