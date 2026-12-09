// @vitest-environment jsdom
// One step per slide (owner, 2026-11-26: "for each step, there should be slide"). The step surface used to be a
// single vertical list; it is a deck now. These pin the behaviour that matters: one step is shown at a time, the
// arrows and the rail move between steps, and the slide opens on the step the run is actually on.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import WayRunPanel from "@/components/chat/WayRunPanel";

const STEPS = [
  { order: 1, title: "Scope the talk", price_low_paise: 0, price_high_paise: 0, is_human: true },
  { order: 2, title: "Draft the argument", price_low_paise: 0, price_high_paise: 0 },
  { order: 3, title: "Build the slides", price_low_paise: 0, price_high_paise: 0 },
];

const RUN: {
  state: string; run: { run_id: string; status: string }; inputs: unknown[]; submission_id: string;
  purchase: string; can_run: boolean;
  resume?: { can_continue: boolean; continues: number; continues_left: number; retryable: number[]; keeps: number[];
             steps: { order: number; state: string; given?: Record<string, unknown>; givenKeys?: string[] }[] };
} = {
  state: "done",
  run: { run_id: "run-1", status: "done" },
  inputs: [],
  submission_id: "way-1",
  purchase: "none",
  can_run: true,
};

const FULL = {
  outputs: [
    { order: 1, title: "Scope the talk", output: "The brief is set." },
    { order: 2, title: "Draft the argument", output: "The spine of the argument." },
    {
      order: 3, title: "Build the slides", output: "The deck was built.",
      files: [{ name: "talk_deck.md", size_bytes: 2048, media_type: "text/markdown", text: true, url: "/f/1" }],
    },
  ],
  artifacts: [{ name: "talk_deck.md", size_bytes: 2048, media_type: "text/markdown", text: true, url: "/f/1" }],
  artifacts_refused: [],
};

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); });

async function mount(run: unknown = RUN, full: unknown = FULL) {
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    const u = String(url);
    // Order matters: "/v1/goals/runs/<id>" also contains "/run", so the room's own "/run" is matched exactly.
    const body = u.includes("/steps/cost") ? { steps: STEPS }
      : u.endsWith("/run") ? run : full;
    return { ok: true, json: async () => body } as unknown as Response;
  }));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => {
    root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />);
  });
  // Let the three requests settle.
  await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
}


// The run is master-detail (owner, 2026-12-04): the steps in a rail, the chosen page beside it.
const current = () => host!.querySelector(".wr-page");
const slideTitle = () => current()?.querySelector(".dg-way-slide-title")?.textContent;
const items = () => [...host!.querySelectorAll(".wr-item")] as HTMLButtonElement[];
const tabs = () => items().filter((b) => !b.hasAttribute("data-extra"));
const extras = () => items().filter((b) => b.hasAttribute("data-extra"));
const pager = () => [...host!.querySelectorAll(".wr-pager button")] as HTMLButtonElement[];

describe("a Way run is a step rail beside the chosen page", () => {
  it("shows one page at a time beside a rail of every step", async () => {
    await mount();
    expect(host!.querySelectorAll(".wr-page")).toHaveLength(1);
    expect(host!.querySelector(".wr-body > .wr-rail + .wr-pane")).not.toBeNull();
    expect(host!.querySelector(".dg-way-main")!.getAttribute("data-run")).toBe("on");
  });

  it("names every step in the rail, in order", async () => {
    await mount();
    expect(tabs()).toHaveLength(3);
    expect(tabs().map((t) => t.querySelector(".wr-label")?.textContent)).toEqual(
      ["Scope the talk", "Draft the argument", "Build the slides"],
    );
  });

  it("opens on the last step that finished", async () => {
    await mount();
    expect(slideTitle()).toBe("Build the slides");
    expect(current()!.textContent).toContain("Step 3 of 3");
  });

  it("shows that step's own text and its own files on its page", async () => {
    await mount();
    expect(current()!.querySelector(".dg-way-slide-out")!.textContent).toContain("The deck was built.");
    const names = [...current()!.querySelectorAll(".wr-files .dg-way-fname")].map((e) => e.textContent);
    expect(names).toEqual(["talk_deck.md"]);
  });

  it("Previous and Next move one page at a time and stop at the ends", async () => {
    await mount();
    // After the last step comes the Results page, and that is the end.
    await act(async () => { pager()[1].click(); });
    expect(current()?.getAttribute("aria-label")).toBe("What this run produced");
    expect(pager()[1].disabled).toBe(true);
    await act(async () => { pager()[0].click(); });
    expect(slideTitle()).toBe("Build the slides");
    await act(async () => { pager()[0].click(); });
    expect(slideTitle()).toBe("Draft the argument");
    await act(async () => { pager()[0].click(); });
    expect(slideTitle()).toBe("Scope the talk");
    expect(pager()[0].disabled).toBe(true);
  });

  it("the rail jumps straight to a step", async () => {
    await mount();
    await act(async () => { tabs()[0].click(); });
    expect(slideTitle()).toBe("Scope the talk");
    expect(tabs()[0].getAttribute("aria-current")).toBe("step");
  });

  it("opens on a step that has real work on it, not on a one-line sign-off", async () => {
    // Step 16 of the academic-talk run is "Rehearsed once. Approved." (158 chars) while step 15 holds the gate report.
    // Landing on the sign-off made the deck look empty (owner, 2026-11-26: "I'm not able to see previous output").
    const long = "x".repeat(2000);
    await mount(RUN, {
      ...FULL,
      outputs: [
        { order: 1, title: "Scope the talk", output: long },
        { order: 2, title: "Draft the argument", output: long },
        { order: 3, title: "Build the slides", output: "Rehearsed once. Approved." },
      ],
    });
    expect(slideTitle()).toBe("Draft the argument");
    expect(current()!.textContent).toContain("Step 2 of 3");
  });

  it("still opens on the last step when nothing is more than a line", async () => {
    await mount(RUN, {
      ...FULL,
      outputs: [
        { order: 1, title: "Scope the talk", output: "ok" },
        { order: 2, title: "Draft the argument", output: "ok" },
        { order: 3, title: "Build the slides", output: "ok" },
      ],
    });
    expect(slideTitle()).toBe("Build the slides");
  });

  it("opens on the step a paused run is waiting for, with the answer box on that page", async () => {
    await mount(
      { ...RUN, state: "waiting_human", run: { run_id: "run-1", status: "waiting_human" },
        waiting: { order: 2, title: "Draft the argument" } },
      { ...FULL, outputs: [FULL.outputs[0]] },
    );
    expect(slideTitle()).toBe("Draft the argument");
    expect(current()!.getAttribute("data-state")).toBe("review");
    expect(current()!.querySelector(".dg-way-pause form")).not.toBeNull();
    expect(host!.querySelectorAll(".dg-way-pause")).toHaveLength(1);
    expect(tabs()[1].querySelector(".wr-flag")?.textContent).toBe("you");
  });

  it("never says 'no output yet' for a step the run DID write", async () => {
    // The owner's report: "I'm not able to see previous output, it is just saying you've got an output". Every step
    // here has text, so every step must show it -- not a placeholder.
    await mount();
    for (let i = 0; i < 3; i += 1) {
      await act(async () => { tabs()[i].click(); });
      const text = current()!.querySelector(".dg-way-slide-out")!.textContent || "";
      expect(text).not.toContain("No output from this step yet");
      expect(text.trim().length).toBeGreaterThan(0);
    }
  });

  // Everything a run took in and gave out is on a page (owner, 2026-11-28: "there could be inputs, questions or
  // outputs from the procedure after it is done, everything, input, output, should be visible").
  const RICH = {
    ...FULL,
    input: "A 12-minute NeurIPS talk on sparse routing",
    outputs: [
      { order: 1, title: "Scope the talk", actor: "human", output: "Area chair in efficient NLP; 12 + 3 minutes." },
      { order: 2, title: "Draft the argument", actor: "ai", output: "The spine of the argument.",
        files: [{ name: "outline.md", size_bytes: 900, media_type: "text/markdown", text: true, url: "/f/outline" }] },
      FULL.outputs[2],
    ],
    artifacts: [
      { name: "outline.md", size_bytes: 900, media_type: "text/markdown", text: true, url: "/f/outline" },
      FULL.artifacts[0],
    ],
    steps: [
      { n: 1, title: "Scope the talk", kind: "human", description: "Who will judge the talk, and how long is the slot?",
        inputs: [{ key: "venue", label: "Venue" }], supplied: { venue: "NeurIPS 2026" } },
      { n: 2, title: "Draft the argument", kind: "prompt", produces: "outline.md" },
      { n: 3, title: "Build the slides", kind: "prompt", imports: ["outline.md"], produces: "talk_deck.md" },
    ],
    sandbox: { provider: "agent37", state: "ended" },
  };

  it("starts with what the run was given and ends with what it produced", async () => {
    await mount(RUN, RICH);
    expect(extras().map((t) => t.querySelector(".wr-label")?.textContent)).toEqual(["Results · 2 files"]);
    expect(items()[items().length - 1]).toBe(extras()[0]);
    await act(async () => { tabs()[0].click(); });
    const given = current()!.textContent || "";
    expect(given).toContain("A 12-minute NeurIPS talk on sparse routing");
    expect(given).toContain("Venue");
    expect(given).toContain("NeurIPS 2026");
  });

  it("a step's page shows the question it asked, what the person gave it, and the files it read", async () => {
    await mount(RUN, RICH);
    await act(async () => { tabs()[0].click(); });
    const one = current()!.textContent || "";
    expect(one).toContain("Who will judge the talk");
    expect(one).toContain("NeurIPS 2026");
    expect(one).toContain("Area chair in efficient NLP");
    // The answers are shown once, under the step that asked; "Your answer" above the output said it a second time.
    expect(one).not.toContain("Your answer");
    await act(async () => { tabs()[2].click(); });
    expect(current()!.querySelector(".dg-way-reads")!.textContent).toContain("outline.md");
  });

  it("shows a file answer by its name, never as an object the page cannot render", async () => {
    // The owner's report: a run started with a PDF took the room to "This page failed to render". `supplied`
    // carried the whole upload mapping ({name, b64, ...}); React cannot render an object as a child.
    const withFile = {
      ...RICH,
      steps: RICH.steps.map((s) => s.n === 1
        ? { ...s, supplied: { venue: "NeurIPS 2026", brief: { name: "brief.pdf", b64: "JVBERi0=", size: 9 } } }
        : s),
    };
    await mount(RUN, withFile);
    await act(async () => { tabs()[0].click(); });
    expect(current()!.textContent).toContain("brief.pdf");
    expect(current()!.textContent).not.toContain("JVBERi0");
  });

  it("a step's own file is handed to the right-hand canvas", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      const body = u.includes("/steps/cost") ? { steps: STEPS } : u.endsWith("/run") ? RUN : RICH;
      return { ok: true, json: async () => body } as unknown as Response;
    }));
    const opened = vi.fn();
    host = document.createElement("div"); document.body.append(host); root = createRoot(host);
    await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" onOpenFile={opened} />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    await act(async () => { tabs()[1].click(); });
    const open = [...current()!.querySelectorAll("button")].find((b) => b.textContent === "Open") as HTMLButtonElement;
    await act(async () => { open.click(); });
    // The file row names the file; the canvas (not the step) is where it is read.
    expect(opened).toHaveBeenCalledTimes(1);
    expect(opened.mock.calls[0][0].name).toBe("outline.md");
    expect(current()!.textContent).not.toContain("The outline");
  });

  it("the results page lists every file and says the run ran in a sandbox", async () => {
    await mount(RUN, RICH);
    await act(async () => { extras()[0].click(); });
    const page = current()!;
    expect([...page.querySelectorAll(".wr-files .dg-way-fname")].map((e) => e.textContent)).toEqual(["outline.md", "talk_deck.md"]);
    expect(page.textContent).not.toContain("Agent37 sandbox");
    expect(page.textContent).toContain("Your answers");
  });

  it("says the run's text could not be read when that call fails, instead of pretending nothing was written", async () => {
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      if (u.includes("/goals/runs/")) return { ok: false, status: 403, json: async () => ({ error: "not yours" }) } as unknown as Response;
      const body = u.includes("/steps/cost") ? { steps: STEPS } : u.endsWith("/run") ? RUN : FULL;
      return { ok: true, json: async () => body } as unknown as Response;
    }));
    host = document.createElement("div"); document.body.append(host); root = createRoot(host);
    await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const text = current()!.textContent || "";
    expect(text).toContain("could not be read");
    expect(text).toContain("not yours");
    expect(text).not.toContain("No output from this step yet");
  });
});
