// @vitest-environment jsdom
// Owner, 2026-12-03: "user should be able to input things, at the start as well as in the mid run if that way asks so
// ... we should automatically handle that". Every Way asks what the person wants (with attachments), a step's question
// is answered in place (with files), and anything can be added while the run is going.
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

const READY = { state: "ready", run: null, can_run: true, purchase: "none", price_paise: 0, submission_id: "way-1", inputs: [] };
const QUESTION = {
  state: "waiting_human", run: { run_id: "run-1", status: "waiting_human" }, can_run: true, submission_id: "way-1", inputs: [],
  waiting: { kind: "question", order: 2, title: "Size it", description: "Which city should it focus on?" },
};
const RUNNING = { state: "running", run: { run_id: "run-1", status: "running" }, can_run: true, submission_id: "way-1", inputs: [] };
const FAILED = {
  state: "failed", run: { run_id: "run-1", status: "failed", error: "step 2: boom" }, can_run: true,
  submission_id: "way-1", inputs: [],
};

function spyFetch(roomState: unknown, extra: (url: string) => unknown = () => undefined) {
  const seen: { url: string; body?: string; method?: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    seen.push({ url: u, method: init?.method, body: typeof init?.body === "string" ? init.body : undefined });
    const body = extra(u) ?? (u.includes("/steps/cost") ? { steps: [{ order: 1, title: "A" }, { order: 2, title: "B" }] }
      : u.includes("/files?name=") ? { file_id: `f-${seen.length}`, name: decodeURIComponent(u.split("name=")[1]) }
      : u.includes("/v1/goals/runs/") ? { outputs: [], steps: [], additions: [] }
      : u.includes("/run/") ? { state: "running" } : roomState);
    return { ok: true, status: 200, json: async () => body } as unknown as Response;
  }));
  return seen;
}

async function mount(roomState: unknown, extra?: (url: string) => unknown) {
  const seen = spyFetch(roomState, extra);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A Way" />); });
  await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
  return seen;
}

const typeInto = (el: HTMLTextAreaElement, v: string) => {
  Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(el, v);
  el.dispatchEvent(new Event("input", { bubbles: true }));
};
const pick = (input: HTMLInputElement, files: File[]) => {
  Object.defineProperty(input, "files", { value: files, configurable: true });
  input.dispatchEvent(new Event("change", { bubbles: true }));
};
const button = (re: RegExp) => [...host!.querySelectorAll("button")].find((b) => re.test(b.textContent || "")) as HTMLButtonElement;

describe("give a run anything", () => {
  it("asks what you want on a Way that declares no inputs, and starts with the text and the uploaded files", async () => {
    const seen = await mount(READY);
    expect(host!.textContent).toContain("Anything else you want to add?");
    await act(async () => { typeInto(host!.querySelector(".dg-way-task") as HTMLTextAreaElement, "Focus on Pune"); });
    await act(async () => { pick(host!.querySelector("#dg-way-start-files") as HTMLInputElement, [new File(["a,b"], "teams.csv")]); });
    expect(host!.textContent).toContain("teams.csv");
    await act(async () => { button(/^Start/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const upload = seen.findIndex((s) => s.url.includes("/files?name=teams.csv"));
    const start = seen.findIndex((s) => s.url.endsWith("/run/start"));
    expect(upload).toBeGreaterThan(-1);
    expect(start).toBeGreaterThan(upload);                                // the upload comes first
    const values = JSON.parse(seen[start].body!).values;
    expect(values["0.task"]).toBe("Focus on Pune");
    expect(values["0.file1"]).toEqual({ file_id: expect.stringMatching(/^f-/), name: "teams.csv" });
  });

  it("shows a step's question and sends the answer with its files", async () => {
    const seen = await mount(QUESTION);
    expect(host!.textContent).toContain("Step 2 needs to know");
    expect(host!.textContent).toContain("Which city should it focus on?");
    await act(async () => { typeInto(host!.querySelector("#dg-way-note") as HTMLTextAreaElement, "Pune"); });
    await act(async () => { pick(host!.querySelector("#dg-way-answer-files") as HTMLInputElement, [new File(["x"], "map.png")]); });
    await act(async () => { button(/Answer and continue/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const resume = seen.find((s) => s.url.endsWith("/run/resume"))!;
    expect(JSON.parse(resume.body!)).toEqual({ note: "Pune", file_ids: [expect.stringMatching(/^f-/)] });
  });

  it("refuses an empty answer to a question without calling the server", async () => {
    const seen = await mount(QUESTION);
    await act(async () => { button(/Answer and continue/).click(); });
    expect(host!.querySelector(".dg-way-error")!.textContent).toMatch(/Answer the question/);
    expect(seen.some((s) => s.url.endsWith("/run/resume"))).toBe(false);
  });

  it("shows one answer box while paused, not the answer box and the add-to-run box together", async () => {
    // Owner, 2026-12-08: "I'm still seeing 2 input pages". On a paused run the step's answer box and the
    // add-to-run composer were both rendered, each posting somewhere different.
    await mount(QUESTION);
    expect(host!.querySelector("#dg-way-note")).not.toBeNull();
    expect(host!.querySelector(".wr-compose")).toBeNull();
  });

  it("retries a dropped request instead of declaring the server unreachable", async () => {
    // A deploy restarts the container: the browser's next request can be reset before any HTTP answer exists.
    // One dropped GET used to leave the room on "Could not reach the server" until a reload.
    let calls = 0;
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      calls += 1;
      if (calls === 1) throw new TypeError("Failed to fetch");
      const body = String(url).includes("/v1/rooms/") ? READY : { outputs: [], steps: [], additions: [] };
      return { ok: true, status: 200, json: async () => body } as unknown as Response;
    }));
    host = document.createElement("div"); document.body.append(host); root = createRoot(host);
    await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A Way" />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 700)); });
    expect(host!.textContent).toContain("Anything else you want to add?");
    expect(host!.textContent).not.toContain("Could not reach");
    expect(calls).toBeGreaterThan(1);
  });

  it("continuing a failed run keeps what produced, and only a produced step is offered to re-run", async () => {
    // Owner, 2026-12-08: a failed run should resume from the step that did not produce, not from step 1.
    const state = {
      ...FAILED,
      resume: {
        from_step: 2, can_continue: true, continues: 0, continues_left: 2, step_retries_left: 2,
        retryable: [1], steps: [{ order: 1, title: "A", state: "produced", retries: 0, retryable: true },
                                { order: 2, title: "B", state: "failed", retries: 0 }],
      },
    };
    const seen = await mount(state);
    await act(async () => { button(/Continue from step 2/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    expect(seen.some((s) => s.url.endsWith("/run/continue") && s.method === "POST")).toBe(true);
    await act(async () => { button(/^Step 1$/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const retry = seen.find((s) => s.url.endsWith("/run/retry"))!;
    expect(JSON.parse(retry.body!)).toEqual({ order: 1 });
  });

  it("offers to run a step the environment stopped again, with the same answers", async () => {
    // The 503: the sandbox never started, so step 2 never ran. Its inputs are already in the run.
    const state = {
      ...FAILED,
      resume: {
        from_step: 2, can_continue: true, continues: 0, continues_left: 2, step_retries_left: 2,
        retryable: [1], keeps: [2],
        steps: [{ order: 1, title: "A", state: "produced", retries: 0, retryable: true },
                { order: 2, title: "B", state: "failed", retries: 0, keeps: true,
                  given: { focus: "whaat the file is about", document: { name: "CV.pdf", sha256: "x" } } }],
      },
    };
    const seen = await mount(state);
    await act(async () => { button(/Next/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(host!.textContent).toContain("What this step was given");
    expect(host!.textContent).toContain("CV.pdf");
    await act(async () => { button(/Run step 2 again with these answers/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const retry = seen.find((s) => s.url.endsWith("/run/retry"))!;
    expect(JSON.parse(retry.body!)).toEqual({ order: 2 });
  });

  it("shows why a failed run cannot be continued once its cap is reached", async () => {
    await mount({
      ...FAILED,
      resume: { from_step: 2, can_continue: false, why: "this run has already been continued 2 times, which is the limit",
                continues: 2, continues_left: 0, step_retries_left: 2, retryable: [], steps: [] },
    });
    expect(host!.textContent).toContain("this run has already been continued 2 times");
    expect([...host!.querySelectorAll("button")].some((b) => /Continue from step/.test(b.textContent || ""))).toBe(false);
  });

  it("a finished run opens on its work, not the start form", async () => {
    // Owner, 2026-12-09: "I'm still seeing previous inputs for the same procedure, as well as input fields". A
    // finished run re-drew the run-wide box over its own result, which read as the start page again.
    await mount(FAILED, (u) => (u.includes("/v1/goals/runs/") ? {
      outputs: [{ order: 1, actor: "human", output: "anything" }],
      additions: [], steps: [], input: "focus",
    } : undefined));
    expect(host!.textContent).not.toContain("Anything else you want to add?");
    expect(host!.textContent).toContain("Run again");
  });

  it("starting again clears the previous run's history and shows the form", async () => {
    // Owner, 2026-12-08: "why are there fields given along the way, when this is the first run?" The page drew the
    // failed run's additions and error around the new run's form. The double Continue is also shown once, not twice.
    await mount(FAILED, (u) => (u.includes("/v1/goals/runs/") ? {
      outputs: [{ order: 1, actor: "human", output: "anything" }],
      additions: [
        { kind: "given", order: 1, files: [{ name: "CV.pdf", size: 10 }] },
        { kind: "given", order: 1, files: [{ name: "CV.pdf", size: 10 }] },
      ],
      steps: [], input: "focus",
    } : undefined));
    expect(host!.querySelectorAll(".dg-way-additions li")).toHaveLength(1);
    expect(host!.textContent).toContain("step 2: boom");
    await act(async () => { button(/Run again/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(host!.textContent).not.toContain("Given along the way");
    expect(host!.textContent).not.toContain("step 2: boom");
    expect(host!.textContent).toContain("Anything else you want to add?");
  });

  it("adds a note while the run is going", async () => {
    const seen = await mount(RUNNING);
    // One line pinned under the page (owner, 2026-12-04), named for screen readers rather than by a heading.
    const boxes = host!.querySelectorAll(".wr-compose .dg-way-task");
    expect(boxes).toHaveLength(1);
    expect(boxes[0].getAttribute("aria-label")).toBe("Add to this run");
    await act(async () => { typeInto(boxes[0] as HTMLTextAreaElement, "Also compare with Gurugram"); });
    await act(async () => { button(/^Add$/).click(); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const add = seen.find((s) => s.url.endsWith("/run/add"))!;
    expect(JSON.parse(add.body!)).toEqual({ text: "Also compare with Gurugram", file_ids: [] });
    expect(host!.textContent).toContain("The next steps will use it");
  });

  it("lists what the person gave the run", async () => {
    await mount(RUNNING, (u) => (u.includes("/v1/goals/runs/") ? {
      outputs: [], steps: [], additions: [
        { kind: "attachment", files: [{ name: "brief.pdf", size: 10 }] },
        { kind: "answer", order: 2, question: "Which city?", text: "Pune" },
      ] } : undefined));
    // On the first step's page, with everything else the run was given (owner, 2026-12-04).
    const first = host!.querySelector(".wr-item:not([data-extra])") as HTMLButtonElement;
    await act(async () => { first.click(); });
    const page = host!.querySelector(".wr-page")!.textContent || "";
    expect(page).toContain("Given along the way");
    expect(page).toContain("brief.pdf");
    expect(page).toContain("Asked: Which city?");
  });
});

describe("what happened to the purchase", () => {
  it("says a finished run was not charged when the quality review was not satisfied", async () => {
    const note = "kell's quality review was not satisfied with this output, so your purchase was not used up. You can run it again once at no charge.";
    await mount({ state: "done", run: { run_id: "run-1", status: "done", error: note }, can_run: true, submission_id: "way-1", inputs: [] });
    expect(host!.querySelector(".wr-outcome")!.textContent).toBe(note);
  });
});
