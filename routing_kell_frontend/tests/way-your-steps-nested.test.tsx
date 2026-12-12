// @vitest-environment jsdom
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/lib/session", () => ({
  getAccessToken: async () => "tok-test",
  getSession: () => ({ access_token: "tok-test" }),
}));

import WayRunPanel from "@/components/chat/WayRunPanel";

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
const wait = (ms: number) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });

describe("Your steps tab uses Guided UI and surfaces nested procedure human steps", () => {
  beforeEach(() => {
    vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  });

  afterEach(() => {
    act(() => root?.unmount());
    host?.remove();
    host = null;
    root = null;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("shows only human/input steps from root and nested child Ways in Guided wr-body layout and submits nested callback", async () => {
    const callbackCalls: Array<{ url: string; body: unknown }> = [];
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes("/human-callback")) {
        callbackCalls.push({ url, body: init?.body ? JSON.parse(String(init.body)) : null });
        return { ok: true, status: 200, json: async () => ({ ok: true }), text: async () => '{"ok":true}' } as unknown as Response;
      }
      if (url.includes("/steps/cost")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            steps: [
              { order: 1, title: "Provide topic", is_human: true, price_low_paise: 0, price_high_paise: 0 },
              { order: 2, title: "Auto research", is_human: false, price_low_paise: 0, price_high_paise: 0 },
            ],
          }),
          text: async () => "{}",
        } as unknown as Response;
      }
      if (url.includes("/children")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            children: [
              {
                run_id: "child-sub-1",
                room_key: "run-child-sub-1",
                status: "suspended",
                coord: "2",
                depth: 1,
                lineage: ["Step 2"],
                title: "Nested Verification Way",
                steps: [
                  {
                    coord: "1",
                    label: "Auto child scrape",
                    status: "done",
                    kind: "tool",
                    is_human: false,
                  },
                  {
                    coord: "2",
                    label: "Confirm nested sources",
                    status: "suspended",
                    kind: "human",
                    is_human: true,
                    description: "Verify these nested citations before compiling.",
                    callback_id: "cb-nested-98765432",
                  },
                ],
              },
            ],
            refutations: [],
          }),
          text: async () => "{}",
        } as unknown as Response;
      }
      if (url.includes("/canvas/document")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            run_id: "run-root-1",
            revision: 1,
            status: "WAITING_CHILD",
            steps: [
              { coord: "1", label: "Provide topic", status: "DONE" },
              { coord: "2", label: "Auto research", status: "RUNNING" },
            ],
            fields: {},
          }),
          text: async () => "{}",
        } as unknown as Response;
      }
      if (url.includes("/canvas")) {
        return { ok: true, status: 200, json: async () => ({}), text: async () => "<html><body>ws</body></html>" } as unknown as Response;
      }
      if (url.endsWith("/run")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            submission_id: "way-nested",
            state: "running",
            status_note: "waiting_child",
            run: { run_id: "run-root-1", status: "waiting_child" },
            inputs: [{ step: 1, key: "topic", label: "Topic", kind: "text", required: true }],
            outputs: [{ order: 1, output: "Topic: AI", actor: "human" }],
            steps: [
              { n: 1, title: "Provide topic", kind: "human", description: "Enter topic" },
              { n: 2, title: "Auto research", kind: "model", description: "Automated model step" },
            ],
          }),
          text: async () => "{}",
        } as unknown as Response;
      }
      return {
        ok: true,
        status: 200,
        json: async () => ({
          readiness: {
            submission_id: "way-nested",
            state: "running",
            status_note: "waiting_child",
            run: { run_id: "run-root-1", status: "waiting_child" },
            inputs: [{ step: 1, key: "topic", label: "Topic", kind: "text", required: true }],
            outputs: [{ order: 1, output: "Topic: AI", actor: "human" }],
            steps: [
              { n: 1, title: "Provide topic", kind: "human", description: "Enter topic" },
              { n: 2, title: "Auto research", kind: "model", description: "Automated model step" },
            ],
          },
          children: [
            {
              run_id: "child-sub-1",
              room_key: "run-child-sub-1",
              status: "suspended",
              coord: "2",
              depth: 1,
              lineage: ["Step 2"],
              title: "Nested Verification Way",
              steps: [
                { coord: "1", label: "Auto child scrape", status: "done", kind: "tool", is_human: false },
                {
                  coord: "2",
                  label: "Confirm nested sources",
                  status: "suspended",
                  kind: "human",
                  is_human: true,
                  description: "Verify these nested citations before compiling.",
                  callback_id: "cb-nested-98765432",
                },
              ],
            },
          ],
          refutations: [],
          cost: {
            steps: [
              { order: 1, title: "Provide topic", is_human: true, price_low_paise: 0, price_high_paise: 0 },
              { order: 2, title: "Auto research", is_human: false, price_low_paise: 0, price_high_paise: 0 },
            ],
          },
        }),
        text: async () => "{}",
      } as unknown as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(
        <WayRunPanel
          roomId="room-nested-1"
          wayId="way-nested"
          title="Parent Research Way"
        />,
      );
    });

    await wait(120);

    // Click the "Your steps" tab
    const yourStepsTab = [...host.querySelectorAll("button[role='tab']")].find((b) =>
      b.textContent?.includes("Your steps"),
    ) as HTMLButtonElement | undefined;
    expect(yourStepsTab).toBeTruthy();
    await act(async () => {
      yourStepsTab!.click();
    });
    await wait(60);

    const humanPane = host.querySelector("[data-pane='human']");
    expect(humanPane).not.toBeNull();
    // Exact Guided layout: wr-body + wr-rail + wr-page + wr-pager
    expect(humanPane!.querySelector(".wr-body")).not.toBeNull();
    expect(humanPane!.querySelector(".wr-rail")).not.toBeNull();
    expect(humanPane!.querySelector(".wr-page")).not.toBeNull();
    expect(humanPane!.querySelector(".wr-pager")).not.toBeNull();

    // Rail includes root human step AND nested human step, but NOT automated steps
    const railText = humanPane!.querySelector(".wr-rail")!.textContent || "";
    expect(railText).toContain("Provide topic");
    expect(railText).toContain("Confirm nested sources");
    expect(railText).not.toContain("Auto research");
    expect(railText).not.toContain("Auto child scrape");

    // Auto-focuses the suspended nested human step and submits its callback with child_run_id
    expect(humanPane!.textContent).toContain("Verify these nested citations before compiling.");
    const textarea = humanPane!.querySelector("textarea") as HTMLTextAreaElement | null;
    expect(textarea).not.toBeNull();
    act(() => {
      const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
      setter.call(textarea, "Approved all 3 sources");
      textarea!.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const submitBtn = [...humanPane!.querySelectorAll("button[type='submit']")].find((b) =>
      b.textContent?.includes("Continue"),
    ) as HTMLButtonElement | undefined;
    expect(submitBtn).toBeTruthy();
    await act(async () => {
      submitBtn!.click();
    });
    await wait(60);

    expect(callbackCalls.length).toBe(1);
    expect(callbackCalls[0].url).toContain("/canvas/steps/2/human-callback");
    expect(callbackCalls[0].body).toMatchObject({
      callback_id: "cb-nested-98765432",
      child_run_id: "child-sub-1",
      payload: { note: "Approved all 3 sources", text: "Approved all 3 sources", approved: true },
    });
  });
});
