// @vitest-environment jsdom
import React, { act } from "react";
// @ts-ignore this app does not install @types/react-dom
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
(globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

import Latex from "@/components/chat/Latex";
import { clearLatexCompileCache } from "@/lib/latex-compile";

const SAMPLE_PDF_B64 = btoa("%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF\n");

let host: HTMLElement | null = null;
let root: { render(n: React.ReactNode): void; unmount(): void } | null = null;
const wait = (ms: number) => act(async () => { await new Promise((r) => setTimeout(r, ms)); });

describe("Latex Canvas PDF compilation", () => {
  beforeEach(() => {
    clearLatexCompileCache();
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn(() => "blob:compiled-latex-pdf"),
      revokeObjectURL: vi.fn(),
    });
  });

  afterEach(() => {
    act(() => root?.unmount());
    host?.remove();
    host = null;
    root = null;
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("compiles LaTeX via /v1/latex/compile, shows fetched packages, and renders PDF viewer", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        ok: true,
        engine: "tectonic",
        digest: "abc123",
        pdf_base64: SAMPLE_PDF_B64,
        cached: false,
        packages_downloaded: ["tcolorbox.sty"],
        warnings: [],
        error: null,
        log_tail: "OK",
        duration_ms: 1400,
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    act(() => {
      root!.render(<Latex text={"\\documentclass{article}\\begin{document}Hello $x^2$\\end{document}"} title="paper.tex" />);
    });

    await wait(500);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(host.textContent).toContain("tectonic");
    expect(host.textContent).toContain("fetched tcolorbox.sty");
    expect(host.textContent).toContain("Download PDF");

    // Toggle to Fast preview shows the KaTeX HTML article
    const previewBtn = [...host.querySelectorAll("button")].find((b) => b.textContent?.includes("Fast preview"));
    expect(previewBtn).toBeTruthy();
    act(() => {
      previewBtn!.click();
    });
    expect(host.textContent).toContain("Hello");
  });

  it("falls back to fast preview with compile notice when compilation fails", async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({
        ok: false,
        engine: "pdflatex",
        pdf_base64: null,
        cached: false,
        packages_downloaded: [],
        warnings: [],
        error: "! Undefined control sequence \\boguscmd",
        log_tail: "l.3 \\boguscmd",
        duration_ms: 900,
      }),
    });
    vi.stubGlobal("fetch", fetchMock);

    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    act(() => {
      root!.render(<Latex text={"\\documentclass{article}\\begin{document}Fallback text\\end{document}"} title="broken.tex" />);
    });

    await wait(500);
    expect(host.textContent).toContain("Undefined control sequence");
    expect(host.textContent).toContain("Fallback text");
    expect(host.textContent).toContain("Retry compile");
  });
});
