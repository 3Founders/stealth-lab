// @vitest-environment jsdom
// S10 UI: tools async fields, parked-run status note, and the canonical-document fetch gate.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.mock("@/lib/session", () => ({
  getAccessToken: async () => "test-token",
  getSession: async () => ({ user: { id: "u1" } }),
  onSessionChange: () => () => {},
}));

import WayRunPanel from "@/components/chat/WayRunPanel";
import ToolsPageView from "@/app/account/tools/page";

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
let calls: Array<{ url: string; body: unknown }> = [];

afterEach(() => {
  act(() => root?.unmount());
  host?.remove();
  host = null;
  root = null;
  vi.unstubAllGlobals();
  calls = [];
});

function stubFetch(run: Record<string, unknown>) {
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const u = String(url);
    calls.push({ url: u, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    let body: unknown = { outputs: [], artifacts: [], artifacts_refused: [] };
    if (u.includes("/canvas/document")) body = { run_id: "run-1", status: "RUNNING", revision: 1, fields: {}, steps: [] };
    else if (u.endsWith("/run")) body = run;
    else if (u.includes("/steps/cost")) body = { steps: [] };
    else if (u.includes("/v1/tools/registrations")) body = { registrations: [] };
    return { ok: true, json: async () => body, text: async () => String(body) } as unknown as Response;
  }));
}

async function render(node: React.ReactNode) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => { root!.render(node); });
  await act(async () => { await new Promise((r) => setTimeout(r, 90)); });
}

function setNative(el: HTMLInputElement | HTMLSelectElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value")?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
  el.dispatchEvent(new Event("change", { bubbles: true }));
}

describe("/account/tools async settings", () => {
  it("sends execution_mode and async_timeout_sec on register", async () => {
    stubFetch({});
    await render(<ToolsPageView />);
    const inputs = [...host!.querySelectorAll("input")] as HTMLInputElement[];
    const name = inputs.find((i) => i.placeholder === "Mail")!;
    const url = inputs.find((i) => i.placeholder?.startsWith("https://mcp"))!;
    await act(async () => {
      name.value = "Explee";
      name.dispatchEvent(new Event("input", { bubbles: true }));
      url.value = "https://mcp.example.com/mcp";
      url.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const select = [...host!.querySelectorAll("select")].find((s) => s.textContent?.includes("Async Poll")) as HTMLSelectElement;
    await act(async () => {
      setNative(select, "async_poll");
    });
    const timeout = [...host!.querySelectorAll("input")].find((i) => i.placeholder === "300") as HTMLInputElement;
    await act(async () => {
      setNative(timeout, "120");
    });
    await act(async () => {
      host!.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
    });
    const posted = calls.find((c) => c.url.includes("/v1/tools/registrations") && c.body)!;
    expect(posted).toBeTruthy();
    expect((posted.body as Record<string, unknown>).execution_mode).toBe("async_poll");
    expect((posted.body as Record<string, unknown>).async_timeout_sec).toBe(120);
  });
});

describe("WayRunPanel S10 park states", () => {
  it("shows the reason a kernel run is parked under the live subtitle", async () => {
    stubFetch({ state: "running", execution: "kernel", status_note: "waiting_tool_job",
                run: { run_id: "run-1", status: "running" }, inputs: [], submission_id: "way-1" });
    await render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />);
    expect(host!.textContent).toContain("Waiting for the external tool render");
  });

  it("skips /canvas/document for a Python run and fetches it for a kernel run", async () => {
    stubFetch({ state: "running", execution: "python", run: { run_id: "run-1", status: "running" },
                inputs: [], submission_id: "way-1" });
    await render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" />);
    expect(calls.some((c) => c.url.includes("/canvas/document"))).toBe(false);

    act(() => root?.unmount());
    host?.remove();
    calls = [];
    stubFetch({ state: "running", execution: "kernel", run: { run_id: "run-2", status: "running" },
                inputs: [], submission_id: "way-1" });
    await render(<WayRunPanel roomId="room-2" wayId="way-1" title="A talk" />);
    expect(calls.some((c) => c.url.includes("/canvas/document"))).toBe(true);
  });
});
