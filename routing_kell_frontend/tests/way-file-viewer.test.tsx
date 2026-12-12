// @vitest-environment jsdom
// One file, rendered as what it is: an image, a PDF, an HTML page, a table, formatted JSON or plain text. This is the
// shared renderer (components/chat/ArtifactView.tsx) the room's right-hand canvas uses, so what is checked here is what
// the canvas shows (tests/run-file-panel.test.tsx covers the canvas pane around it).
//
// The deck no longer has its own "View": a file row offers Open (the canvas) and Download only (owner, 2026-12-05:
// "there are 2 options view and open, remove view altogether").
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import ArtifactView from "@/components/chat/ArtifactView";
import WayRunPanel from "@/components/chat/WayRunPanel";
import type { ArtifactFile } from "@/lib/chat/run-files";

const STEPS = [{ order: 1, title: "Build the deck", price_low_paise: 0, price_high_paise: 0 }];
const RUN = { state: "done", run: { run_id: "run-1", status: "done" }, inputs: [], submission_id: "way-1", purchase: "none", can_run: true };

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); });

const base: ArtifactFile = { name: "x.md", media_type: "text/markdown", size_bytes: 10, text: true, url: "/v1/goals/runs/run-1/artifacts/x.md" };

/** Render one file through the shared reader, with the bytes it should get back. */
async function show(file: ArtifactFile, body = "CONTENT") {
  // jsdom has no object URLs; the reader hands images and PDFs to the page as one.
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:file", revokeObjectURL: () => undefined }));
  vi.stubGlobal("fetch", vi.fn(async () => ({
    ok: true,
    blob: async () => new Blob([body], { type: String(file.media_type || "text/plain") }),
    text: async () => body,
  }) as unknown as Response));
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<ArtifactView file={file} />); });
  await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
}

describe("a run's file is rendered as what it is", () => {
  it("an image is drawn, not dumped as bytes", async () => {
    await show({ ...base, name: "chart.png", media_type: "image/png", text: false });
    const img = host!.querySelector("img.dg-way-viewimg") as HTMLImageElement;
    expect(img).not.toBeNull();
    // A blob URL: the bytes were fetched with the session's token, not left to an <img> that cannot send one.
    expect(img.getAttribute("src")).toBe("blob:file");
  });

  it("a PDF uses the browser's own viewer", async () => {
    await show({ ...base, name: "talk.pdf", media_type: "application/pdf", text: false });
    const embed = host!.querySelector("embed.dg-way-viewpdf");
    expect(embed).not.toBeNull();
    expect(embed!.getAttribute("type")).toBe("application/pdf");
    expect(embed!.getAttribute("src")).toBe("blob:file");
  });

  it("an HTML page runs only inside the room's sandbox", async () => {
    await show({ ...base, name: "deck.html", media_type: "text/html", text: true });
    const frame = host!.querySelector("iframe.dg-canvas-frame") as HTMLIFrameElement;
    expect(frame).not.toBeNull();
    // No allow-same-origin: it cannot read this page, the room or the account.
    expect(frame.getAttribute("sandbox")).not.toContain("allow-same-origin");
  });

  it("a CSV becomes a table with its header row", async () => {
    await show({ ...base, name: "rows.csv", media_type: "text/csv" }, "name,score\nAda,9\nBob,7\n");
    const heads = [...host!.querySelectorAll(".dg-way-viewtable th")].map((e) => e.textContent);
    expect(heads).toEqual(["name", "score"]);
    const cells = [...host!.querySelectorAll(".dg-way-viewtable td")].map((e) => e.textContent);
    expect(cells).toEqual(["Ada", "9", "Bob", "7"]);
  });

  it("quoted commas and doubled quotes survive the table", async () => {
    await show({ ...base, name: "rows.csv", media_type: "text/csv" }, 'a,b\n"x, y","he said ""hi"""\n');
    const cells = [...host!.querySelectorAll(".dg-way-viewtable td")].map((e) => e.textContent);
    expect(cells).toEqual(["x, y", 'he said "hi"']);
  });

  it("JSON is rendered as an interactive tree", async () => {
    await show({ ...base, name: "d.json", media_type: "application/json" }, '{"a":1,"b":[2,3]}');
    const text = host!.querySelector(".kc-json-tree")!.textContent || "";
    expect(text).toContain("a");
    expect(text).toContain("1");
    expect(host!.textContent).toContain("Collapse all");
  });

  it("plain text is shown as it is", async () => {
    await show({ ...base, name: "notes.txt", media_type: "text/plain" }, "line one\nline two");
    expect(host!.querySelector(".dg-way-viewsrc")!.textContent).toContain("line two");
  });

  it("a file that cannot be shown says to download it, instead of pretending", async () => {
    await show({ ...base, name: "archive.zip", media_type: "application/zip", text: false });
    expect(host!.textContent).toContain("cannot be shown in the page");
  });

  it("a failed read names the reason", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => ({ ok: false, status: 403, text: async () => "no" }) as unknown as Response));
    host = document.createElement("div"); document.body.append(host); root = createRoot(host);
    await act(async () => { root!.render(<ArtifactView file={base} />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    expect(host!.querySelector(".dg-way-viewerr")!.textContent).toContain("could not be read");
  });
});

describe("the deck's file row", () => {
  it("offers Open and Download, and no second inline viewer", async () => {
    const file = { ...base, name: "outline.md" };
    const out = { outputs: [{ order: 1, title: "Build the deck", output: "Built.", files: [file] }], artifacts: [file], artifacts_refused: [] };
    vi.stubGlobal("fetch", vi.fn(async (url: string) => {
      const u = String(url);
      if (u.endsWith("/run")) return { ok: true, json: async () => RUN } as unknown as Response;
      if (u.includes("/steps/cost")) return { ok: true, json: async () => ({ steps: STEPS }) } as unknown as Response;
      return { ok: true, json: async () => out } as unknown as Response;
    }));
    const opened = vi.fn();
    host = document.createElement("div"); document.body.append(host); root = createRoot(host);
    await act(async () => { root!.render(<WayRunPanel roomId="room-1" wayId="way-1" title="A talk" onOpenFile={opened} />); });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });

    const row = host!.querySelector(".dg-way-filerow")!;
    const labels = [...row.querySelectorAll("button")].map((b) => b.textContent);
    expect(labels).toEqual(["Open", "Download"]);
    expect(row.textContent).not.toContain("View");

    const open = [...row.querySelectorAll("button")].find((b) => b.textContent === "Open") as HTMLButtonElement;
    opened.mockClear();
    await act(async () => { open.click(); });
    // The canvas gets the full record (its url, media type and size), not the step's trimmed copy.
    expect(opened).toHaveBeenCalledTimes(1);
    expect(opened.mock.calls[0][0].url).toBe(file.url);
  });
});
