// @vitest-environment jsdom
// S07 3.2-3.5 UI: child-room links, red vs amber refutation cards, and Studio rollout controls.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom; the test only needs createRoot at runtime
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { RefutationCard, SubWaysStrip } from "@/components/chat/WayRunPanel";
import { RolloutControls } from "@/components/studio/CreatorStudio";

(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLElement | null = null;

async function render(node: React.ReactNode) {
  host = document.createElement("div");
  document.body.appendChild(host);
  await act(async () => { root = createRoot(host!); root.render(node); });
}

afterEach(() => { act(() => root?.unmount()); host?.remove(); root = null; host = null; });

describe("S07 child rooms", () => {
  it("links each child room into its own /chat room and shows its status", async () => {
    await render(<SubWaysStrip children={[{ run_id: "run-abc", room_key: "run-abc",
      status: "waiting_child", coord: "2.1" }]} />);
    const link = host!.querySelector("a.dg-subway");
    expect(link?.getAttribute("href")).toBe("/chat?room=run-abc");
    expect(link?.textContent).toContain("2.1");
    expect(host!.querySelector(".dg-subway-status")?.getAttribute("data-status")).toBe("waiting_child");
  });
});

describe("S07 refutation proof cards", () => {
  it("a failed assertion is red and carries its counterexample and module", async () => {
    const jump = vi.fn();
    await render(<RefutationCard refutation={{ id: 1, run_id: "r", coord: "2", code: "ASSERT_FAILED",
      outcome: "failed", violated: "$.rows > 0", read_set: ["rows"], values: { rows: 0 },
      module_digest: "abcdef1234567890" }} onJump={jump} />);
    const card = host!.querySelector("article.dg-refute")!;
    expect(card.getAttribute("data-outcome")).toBe("failed");
    expect(card.textContent).toContain("Failed");
    expect(card.textContent).toContain("$.rows > 0");
    expect(card.textContent).toContain("wasm abcdef123456");
    const row = [...card.querySelectorAll("tr")].find((tr) => tr.textContent?.includes("rows"));
    expect(row?.textContent).toContain("0");
    await act(async () => { (row!.querySelector("button.dg-refute-jump") as HTMLButtonElement).click(); });
    expect(jump).toHaveBeenCalledWith("rows");
  });

  it("an unevaluable assertion is amber and says so, not 'failed'", async () => {
    await render(<RefutationCard refutation={{ id: 2, run_id: "r", coord: "3", code: "ASSERT_UNKNOWN",
      outcome: "unknown", violated: "$.missing > 1", detail: "no such path" }} onJump={() => {}} />);
    const card = host!.querySelector("article.dg-refute")!;
    expect(card.getAttribute("data-outcome")).toBe("unknown");
    expect(card.textContent).toContain("Could not evaluate");
    expect(card.textContent).not.toContain("Failed");
  });
});

describe("Studio rollout controls", () => {
  it("shows the canary percentage and the shadow-replay pass/fail summary", async () => {
    await render(<RolloutControls rollout={{ stage: "micro_canary", canary_pct: 25,
      shadow_report: { passed: 8, failed: 1, total: 9 } }} onSave={vi.fn()} />);
    expect((host!.querySelector("#st-canary") as HTMLInputElement).value).toBe("25");
    expect(host!.textContent).toContain("8 passed / 1 failed of 9");
  });

  it("saves the stage and the chosen canary percentage", async () => {
    const save = vi.fn();
    await render(<RolloutControls rollout={{ stage: "micro_canary", canary_pct: 10 }} onSave={save} />);
    const range = host!.querySelector("#st-canary") as HTMLInputElement;
    await act(async () => {
      range.value = "40";
      range.dispatchEvent(new Event("input", { bubbles: true }));
      range.dispatchEvent(new KeyboardEvent("keyup", { bubbles: true }));
    });
    expect(save).toHaveBeenCalledWith("micro_canary", 40);
  });
});
