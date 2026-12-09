// @vitest-environment jsdom
// A run's output in the right-hand canvas: Markdown, LaTeX and a page are typeset / run in the browser rather than shown
// as raw text; a PDF or an image is handed to the browser's own viewer; a file that cannot be shown says so.
// components/chat/RunFilePanel.tsx, on the same renderer the deck's file rows open.
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

vi.mock("@/lib/session", () => ({ getAccessToken: async () => "test-token" }));

import RunFilePanel from "@/components/chat/RunFilePanel";
import { artifactKind, type ArtifactFile } from "@/lib/chat/run-files";

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
afterEach(() => { act(() => root?.unmount()); host?.remove(); host = null; root = null; vi.unstubAllGlobals(); });

const wait = (ms: number) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });

async function open(file: ArtifactFile, body = "CONTENT") {
  // jsdom has no object URLs; the panel hands images and PDFs to the page as one.
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:file", revokeObjectURL: () => undefined }));
  const fetchMock = vi.fn(async () => ({
    ok: true,
    blob: async () => new Blob([body], { type: file.media_type || "text/plain" }),
    text: async () => body,
  }) as unknown as Response);
  vi.stubGlobal("fetch", fetchMock);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => { root!.render(<RunFilePanel file={file} onClose={() => {}} />); });
  await wait(30);
  return fetchMock;
}

const at = (name: string, media_type?: string, extra: Partial<ArtifactFile> = {}): ArtifactFile =>
  ({ name, media_type, url: `/v1/goals/runs/run-1/artifacts/${name}`, ...extra });

describe("a run's output in the canvas", () => {
  it("names the file in the head, with a Download", async () => {
    await open(at("talk.md", "text/markdown"), "# The talk\n\nSparse routing.");
    expect(host!.querySelector(".dg-cv-file")!.textContent).toBe("talk.md");
    expect([...host!.querySelectorAll(".dg-canvas-tools button")].map((b) => b.textContent)).toContain("Download");
  });

  it("typesets Markdown instead of showing the source", async () => {
    await open(at("talk.md", "text/markdown"), "# The talk\n\nSparse routing.");
    const doc = host!.querySelector(".dg-canvas-doc")!;
    expect(doc.querySelector("h1, .dg-md-h")!.textContent).toContain("The talk");
    expect(doc.textContent).toContain("Sparse routing.");
    expect(doc.textContent).not.toContain("# The talk");
  });

  it("draws a JSON reply saved as a .md as the document the step declared", async () => {
    // The server converts these; a deployment older than that change sends the envelope, so the page does it too
    // (run eb831d0c's final_gate_report.md, 2026-12-06).
    await open(at("final_gate_report.md", "text/markdown"), '{"cohesivity": {"pass": true, "evidence": "Every slide"}}');
    const doc = host!.querySelector(".dg-canvas-doc")!;
    expect(doc.textContent).toContain("Cohesivity");
    expect(doc.textContent).toContain("Pass:");
    expect(doc.textContent).not.toContain('"cohesivity"');
  });

  it("typesets a LaTeX file, including its maths", async () => {
    const src = String.raw`\documentclass{article}
\title{Sums}
\begin{document}
\maketitle
\section{Intro}
We know $e^{i\pi}+1=0$.
\end{document}`;
    await open(at("paper.tex", "application/x-tex"), src);
    const doc = host!.querySelector(".dg-canvas-doc .dg-tex")!;
    expect(doc).not.toBeNull();
    expect(doc.textContent).toContain("Intro");
    expect(doc.querySelector(".dg-tex-m")).not.toBeNull();     // the equation, typeset by KaTeX
  });

  it("knows a .tex by its name when the server sends no type", async () => {
    expect(artifactKind({ name: "paper.tex" })).toBe("latex");
    expect(artifactKind({ name: "notes.md" })).toBe("markdown");
    expect(artifactKind({ name: "deck.html" })).toBe("html");
    expect(artifactKind({ name: "archive.zip" })).toBe("binary");
  });

  it("runs an HTML output in the sandboxed browser, not as source", async () => {
    await open(at("deck.html", "text/html"), "<!doctype html><title>Deck</title><h1>Hello</h1>");
    const frame = host!.querySelector("iframe.dg-canvas-frame") as HTMLIFrameElement;
    expect(frame).not.toBeNull();
    expect(frame.getAttribute("sandbox")).not.toContain("allow-same-origin");
  });

  it("gives a PDF to the browser's own viewer", async () => {
    await open(at("talk.pdf", "application/pdf"), "%PDF-1.4");
    const embed = host!.querySelector("embed.dg-way-viewpdf");
    expect(embed).not.toBeNull();
    expect(embed!.getAttribute("src")).toBe("blob:file");
  });

  it("does not fetch a file it cannot show, and says to download it", async () => {
    const fetchMock = await open(at("archive.zip", "application/zip"), "PK");
    expect(host!.textContent).toContain("cannot be shown in the page");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
